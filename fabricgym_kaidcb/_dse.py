"""Direct DSE controller orchestration — protobuf builders + async trial runner.

Ports the logic of ``DCB-test/tests/test_collective.py``'s pytest fixtures
into plain Python so fabricgym can drive the DSE gRPC API without going
through pytest. The DSE controller container is still required (it owns
the chassis license and the gRPC endpoint); only the pytest harness
container disappears.
"""

from __future__ import annotations

import asyncio
import inspect as _inspect
import re
import threading
from collections.abc import Callable, Coroutine, Iterable
from typing import Any, TypeVar, cast

import grpc
import grpc.aio
import pandas as pd
import structlog
from fabricgym.workloads import ProgressEvent

# Side-effect imports: register well-known-type descriptors in the default
# pool so MessageToJson can resolve google.protobuf.Any-wrapped fields. The
# Trial proto carries Struct / Value / ListValue / Timestamp payloads in
# tags + status; without these imports serialization fails with
# "Can not find message descriptor by type_url: type.googleapis.com/...".
from google.protobuf import duration_pb2 as _  # noqa: F401
from google.protobuf import json_format as _json_format
from google.protobuf import struct_pb2 as _  # noqa: F401, F811
from google.protobuf import timestamp_pb2 as _  # noqa: F401, F811
from keysight_dse_client import Client
from keysight_dse_models import dse_pb2

# NOTE: read_dataframe requires the dse_models WRAPPER enum, not the raw
# storage_v2_pb2 ints — a raw int reaches the wire as DATATYPE_UNDEFINED and
# the server resolves the filename to "unknown.feather" (empty response).
from keysight_dse_models.dse_models import StorageV2_DataFileType

from fabricgym_kaidcb import _trial, _validation
from fabricgym_kaidcb._aliases import collective_from_proto
from fabricgym_kaidcb._trial import TrialSpec, parse_data_size, sweep_sizes  # noqa: F401

_log = structlog.get_logger(__name__)

_T = TypeVar("_T")


# protobuf renamed the "print defaults" knob from ``including_default_value_fields``
# to ``always_print_fields_with_no_presence`` in 5.26 and dropped the old
# name. Feature-detect at module load so the call site has no try/except
# (which previously masked unrelated TypeError causes inside MessageToJson).
_PROTOBUF_DEFAULTS_KWARG_NAME = (
    "always_print_fields_with_no_presence"
    if "always_print_fields_with_no_presence"
    in _inspect.signature(_json_format.MessageToJson).parameters
    else "including_default_value_fields"
)


def _serialize_trial_json(trial) -> str:
    """Serialize the full Trial protobuf to JSON for audit.

    Emitting default-value fields is the load-bearing behavior — silent
    defaults like ack_dscp=0 are exactly what we want to make visible.
    """
    return cast(
        str,
        _json_format.MessageToJson(
            trial,
            preserving_proto_field_name=True,
            sort_keys=True,
            **{_PROTOBUF_DEFAULTS_KWARG_NAME: True},
        ),
    )


# Two spellings of the line that names the size a segment is about to run:
# the original "Running for data size N", and DSE 2.22's "Data size K -
# Starting trial for data size N". Both carry the REQUESTED byte count (the
# adjusted one is logged on its own line), so the exact lookup against the
# requested sweep order works. "Completed trial for data size N" and
# "Retrieving results for data size N" also name a size but are not
# announcements, hence the required prefix.
_DSE_DATA_SIZE = re.compile(r"(?:Running for|Starting trial for) data size (\d+)")
# DSE 2.19 dropped the size line: each sweep-size segment opened with
# "Running for N iterations" and never named it, so the size had to be
# inferred from the sweep order. That inference remains as the fallback for a
# stream that carries no size line.
_DSE_SEGMENT_START = re.compile(r"Running for \d+ iterations", re.IGNORECASE)
_DSE_ITERATION = re.compile(r"Completed iteration (\d+)")

# Phase-boundary patterns. Each maps a DSE log_messages substring to a
# short "what's happening now" detail string surfaced via the "trial"
# level. Case-insensitive because DSE's capitalization isn't consistent
# (e.g. "Configuring Trial" vs the lowercase "configuring trial" we
# originally matched).
_DSE_PHASES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Configuring trial", re.IGNORECASE), "configuring on test ports"),
    (re.compile(r"Pre-flight Checks", re.IGNORECASE), "pre-flight checks"),
    (re.compile(r"Connecting to test appliance", re.IGNORECASE), "connecting to test appliance"),
    (re.compile(r"Preparing test ports", re.IGNORECASE), "preparing test ports"),
    (re.compile(r"Starting trial", re.IGNORECASE), "starting trial run"),
]


def _bytes_to_label(n: int) -> str:
    if n >= 1 << 20:
        return f"{n >> 20} MB"
    if n >= 1 << 10:
        return f"{n >> 10} KB"
    return f"{n} B"


def _restore_port_size_labels(
    port: pd.DataFrame, sizes: list[int], collective: str
) -> pd.DataFrame:
    """Reconstruct the per-size label columns on a PORT_METRICS frame.

    DSE >= 2.16 (storage-v2) dropped ``Data size (B)`` and ``Collective``
    from the port artifact while keeping one row per (port, size), written
    as size-major blocks in sweep order — each block lists every chassis
    port exactly once. When the frame matches that shape exactly, label
    each block with the corresponding sweep size; otherwise return the
    frame unchanged (an unlabeled whole-trial table is still valid, and
    guessing labels would silently corrupt per-size sums downstream).
    """
    if "Data size (B)" in port.columns or "Chassis Port" not in port.columns:
        return port
    n_ports = port["Chassis Port"].nunique()
    if not sizes or n_ports == 0 or len(port) != n_ports * len(sizes):
        _log.warning(
            "dse_port_size_labels_not_restored",
            rows=len(port),
            ports=n_ports,
            sizes=len(sizes),
        )
        return port
    for i in range(len(sizes)):
        block = port["Chassis Port"].iloc[i * n_ports : (i + 1) * n_ports]
        if block.nunique() != n_ports:
            _log.warning("dse_port_size_labels_not_restored", reason="non_size_major_blocks")
            return port
    out = port.copy()
    out["Data size (B)"] = [s for s in sizes for _i in range(n_ports)]
    out["Collective"] = collective
    return out


class _DseProgressBridge:
    """Translates DSE controller status text into ProgressEvents.

    Uses "completed counts" semantics: a level's ``current`` value is
    the number of work units finished so far, not the 1-indexed
    position. During the first iteration of size 1, the event reads
    ``size=0/N, iter=0/M``; after that iteration completes,
    ``size=0/N, iter=1/M``; after the last iter of size 1, the next
    "Running for data size" emits ``size=1/N, iter=0/M``.

    Phase markers (configuring, pre-flight, finalizing) emit as a
    ``("trial", 1, 1, <detail>)`` level that the renderer interprets
    as indeterminate. Phase events include the latest known size/iter
    state so the operator doesn't lose context during mid-sweep
    configuration. Unknown text is logged once at DEBUG per unique
    pattern — the dse_status DEBUG line above already captures the
    full stream, so this is a developer signal, not a user warning."""

    def __init__(
        self,
        *,
        total_sizes: int,
        total_iters: int,
        size_bytes_order: list[int],
        progress_emit: Callable[[ProgressEvent], None],
    ) -> None:
        self._total_sizes = total_sizes
        self._total_iters = total_iters
        self._size_order = list(size_bytes_order)
        self._size_index: dict[int, int] = {b: i + 1 for i, b in enumerate(size_bytes_order)}
        # "completed counts" semantics:
        #   _sizes_completed:  number of sizes fully done (0..total_sizes)
        #   _iters_completed:  number of iters done in the current size
        #   _current_size_bytes: which size we're currently on (for the
        #                       "8 MB" detail string)
        self._sizes_completed: int = 0
        self._iters_completed: int = 0
        self._current_size_bytes: int | None = None
        # Latest known phase string. Cleared once iterations start
        # (steady-state work) so the trial bar disappears.
        self._current_phase: str | None = None
        self._emit = progress_emit
        self._unparsed_logged: set[str] = set()

    @property
    def total_sizes(self) -> int:
        """Read-only: the sweep length this bridge was constructed with —
        an explicit ``sizes: [...]`` list bypasses the geometric sweep, so a
        caller (or a test) confirming the bridge saw the right length can't
        just recompute it from start/end/step."""
        return self._total_sizes

    @property
    def size_bytes_order(self) -> list[int]:
        """Read-only: the sweep order (bytes) this bridge was constructed
        with, in the same order DSE will report sizes in."""
        return list(self._size_order)

    def __call__(self, status: object) -> None:
        text = getattr(status, "log_messages", "") or ""

        # Always preserve the existing DEBUG line for -v users.
        _log.debug("dse_status", log_messages=text)

        # First, before the phase patterns: DSE 2.22's size announcement,
        # "Data size N - Starting trial for data size B", contains "Starting
        # trial", which the phase patterns would claim and return on, so the
        # size would never be seen.
        if m := _DSE_DATA_SIZE.search(text):
            size_bytes = int(m.group(1))
            # sizes_completed = the 0-indexed position of this size in
            # the sweep order. Look up via the 1-indexed _size_index
            # built at construction time and subtract one. If DSE
            # emits a size we didn't enumerate (shouldn't happen for a
            # normal run), fall back to incrementing from where we were.
            idx = self._size_index.get(size_bytes)
            if idx is not None:
                self._sizes_completed = idx - 1
            elif self._current_size_bytes is not None:
                self._sizes_completed = min(self._sizes_completed + 1, self._total_sizes)
            self._current_size_bytes = size_bytes
            self._iters_completed = 0
            # Size transition implies steady-state work is starting.
            self._current_phase = None
            self._emit_state()
            return

        for pattern, detail in _DSE_PHASES:
            if pattern.search(text):
                self._current_phase = detail
                self._emit_state()
                return

        if _DSE_SEGMENT_START.search(text):
            # New-format (2.19+) size-segment boundary. Advance to the
            # next size in the sweep order only when the current
            # segment has finished iterations — on versions that emit
            # both this line and "Running for data size N", the
            # explicit data-size line stays authoritative and this
            # marker must not double-advance.
            if self._current_size_bytes is None:
                self._sizes_completed = 0
            elif self._iters_completed > 0:
                last_idx = min(self._total_sizes, len(self._size_order)) - 1
                self._sizes_completed = min(self._sizes_completed + 1, last_idx)
            else:
                return
            if self._size_order:
                self._current_size_bytes = self._size_order[
                    min(self._sizes_completed, len(self._size_order) - 1)
                ]
            self._iters_completed = 0
            self._current_phase = None
            self._emit_state()
            return

        if m := _DSE_ITERATION.search(text):
            # DSE emits "Completed iteration N" with 1-indexed N — N is
            # the iteration that just finished, which equals the number
            # of iterations done so far. (Earlier code added 1 here on
            # a mistaken 0-indexed assumption; real DSE output is
            # 1-indexed and the +1 produced "60% after iter 2 of 5".)
            self._iters_completed = int(m.group(1))
            # Steady-state work — trial-level phase is implicit; clear it.
            self._current_phase = None
            if 0 <= self._iters_completed <= self._total_iters:
                self._emit_state()
            # End-of-trial: after the last iteration of the last size,
            # promote sizes_completed to total and surface a finalizing
            # trial phase so the bars don't sit at 100% while DSE wraps
            # up (CSV aggregation, RPC roundtrips, license return).
            if (
                self._iters_completed == self._total_iters
                and self._sizes_completed == self._total_sizes - 1
            ):
                self._sizes_completed = self._total_sizes
                self._current_phase = "finalizing trial"
                self._emit_state()
            return

        # Unknown — log once per unique pattern at DEBUG.
        key = text[:80]
        if key not in self._unparsed_logged:
            self._unparsed_logged.add(key)
            _log.debug("dse_status_unparsed", text=text)

    def _emit_state(self) -> None:
        """Build and emit a ProgressEvent reflecting accumulated state.

        Levels are included only when their state is established —
        e.g., during pre-flight there's no size yet, so we emit
        ``trial`` alone. Once "Running for data size" has fired,
        size and iteration both join."""
        triples: list[tuple] = []
        if self._current_phase is not None:
            triples.append(("trial", 1, 1, self._current_phase))
        if self._current_size_bytes is not None:
            triples.append(
                (
                    "size",
                    self._sizes_completed,
                    self._total_sizes,
                    _bytes_to_label(self._current_size_bytes),
                )
            )
            triples.append(("iteration", self._iters_completed, self._total_iters))
        if not triples:
            return
        try:
            event = ProgressEvent.of(*triples)
        except ValueError as exc:
            _log.warning("dse_progress_event_invalid", error=str(exc))
            return
        self._safe_emit(event)

    def _safe_emit(self, event: ProgressEvent) -> None:
        try:
            self._emit(event)
        except Exception as exc:
            _log.warning("dse_progress_emit_failed", error=str(exc))


def _debug_status(x: object) -> None:
    """Legacy DEBUG-only status sink used when no callback is supplied."""
    _log.debug("dse_status", log_messages=getattr(x, "log_messages", str(x)))


# DSE adjusts every data size before sending it (MTU, QP and message-size
# aware) and says so: "Automatically adjusting Data Size from 268435456B to
# 268443648B." The first number is what was requested, the second is what
# the result rows report -- an exact map, unlike comparing sizes.
_DSE_SIZE_ADJUSTMENT = re.compile(
    r"Automatically adjusting Data Size from (\d+)B to (\d+)B", re.IGNORECASE
)


class _SizeAdjustments:
    """The requested -> reported size pairs DSE announced on its status stream.

    Fed from every status message whether or not anyone asked for progress:
    the mapping is about the result rows, not the progress bar. Delivery is
    sparse, so a size can be missing; the caller treats that as unknown."""

    def __init__(self) -> None:
        self._pairs: set[tuple[int, int]] = set()

    def observe(self, text: str) -> None:
        for match in _DSE_SIZE_ADJUSTMENT.finditer(text):
            self._pairs.add((int(match.group(1)), int(match.group(2))))

    def reported_to_requested(self) -> dict[int, int]:
        """``{reported bytes: requested bytes}``.

        A reported size that two different requests adjusted to is dropped:
        offering either would be a guess about which row answers which."""
        by_reported: dict[int, set[int]] = {}
        for requested, reported in self._pairs:
            by_reported.setdefault(reported, set()).add(requested)
        return {rep: next(iter(reqs)) for rep, reqs in by_reported.items() if len(reqs) == 1}


class _StatusSink:
    """The one status callback DSE is handed.

    Every message goes to the size-adjustment recorder first, then on to the
    progress bridge (or the DEBUG sink when nobody asked for progress), so
    recording never depends on progress being enabled and can never stop a
    status reaching the bridge."""

    def __init__(self, adjustments: _SizeAdjustments, inner: object | None) -> None:
        self._adjustments = adjustments
        self._inner = inner

    def __call__(self, status: object) -> None:
        try:
            self._adjustments.observe(getattr(status, "log_messages", "") or "")
        except Exception as exc:  # recording must never starve the bridge
            _log.warning("dse_size_adjustment_record_failed", error=str(exc))
        (self._inner or _debug_status)(status)  # type: ignore[operator]


async def prepare_trial(
    client: Client,
    spec: TrialSpec,
    *,
    fabric: dict[str, Any] | None = None,
) -> tuple[dse_pb2.Trial, str]:
    """Build the full Trial proto (with bindings applied) and its audit JSON.

    Owns the CreateBinding RPC and the rank/npu divisibility check; the
    assembly itself is pure and lives in _trial. Does not perform the
    request-dump-to-disk side effect — the session owns that decision — and
    issues no configure/run RPCs.
    """
    npu_per_host = _trial.npu_count_of(spec.infrastructure)
    if len(spec.ranks) % npu_per_host != 0:
        raise ValueError(
            f"ranks count ({len(spec.ranks)}) not divisible by npu_per_host ({npu_per_host})"
        )
    num_host = len(spec.ranks) // npu_per_host
    infra = _trial.build_infrastructure(spec, num_host=num_host, fabric=fabric)
    # Before the RPC, for the same reason validate_trial runs before configure:
    # Infrastructure never appears in the Trial, so this is the only place the
    # vendor's declared constraints can be read over it.
    _validation.validate_infrastructure(infra)
    resp = await client.create_binding(
        infrastructure_profile=_trial.build_infrastructure_profile(infra),
        platform=_trial.PLATFORM,
    )
    trial = _trial.build_trial(resp.binding, spec)
    trial_request_json = _serialize_trial_json(trial)
    _log.info("dse_trial_request_prepared", size_bytes=len(trial_request_json))
    return trial, trial_request_json


async def configure_trial(
    client: Client, trial: dse_pb2.Trial, status_callback: object | None
) -> None:
    """Configure ``trial`` on the server. Falls back to the legacy
    DEBUG-only sink when the caller has no status callback of its own."""
    await client.configure_trial(trial, status_callback=status_callback or _debug_status)


async def start_run(client: Client, status_callback: object | None) -> asyncio.Task:
    """Schedule the RunTrial stream on the running loop; the caller owns the task.

    ``Client.run_trial`` is a SYNC method that already schedules the stream and
    returns the ``asyncio.Task`` itself (``-> Union[asyncio.Task, None]``). It
    must NOT be wrapped in ``asyncio.create_task`` again — that raises
    ``TypeError: a coroutine was expected, got <Task ...>`` and kills every
    real run right after the trial is configured.
    """
    callback = status_callback or _debug_status
    task = client.run_trial(status_callback=callback)
    if task is None:
        # The vendor signature admits None. It should not happen for a
        # configured trial, but returning it would break the annotation and
        # surface downstream as a bare assert in _await_acceptance -- far
        # from the cause, and mute about it.
        raise RuntimeError(
            "DSE client returned no run task: the RunTrial stream was never scheduled"
        )
    # The vendor package ships no type information, so run_trial() is Any to
    # mypy however precise its own annotation is.
    return cast("asyncio.Task[Any]", task)


TERMINAL_STATES = frozenset({"RUN_SUCCESSFUL", "ERROR", "ABORTED", "TERMINATED"})


class DseStateUnavailable(RuntimeError):
    """The DSE server does not implement GetTrialState (internal marker)."""


async def trial_state(client: Client) -> str:
    """One status RPC. The vendor Client has no wrapper; use the raw stub."""
    try:
        resp = await client._dse_client.GetTrialState(dse_pb2.GetTrialStateRequest())
    except grpc.aio.AioRpcError as exc:
        if exc.code() == grpc.StatusCode.UNIMPLEMENTED:
            raise DseStateUnavailable(str(exc)) from exc
        raise
    return cast(str, dse_pb2.TrialState.Name(resp.state))


async def get_current_trial(client: Client) -> dse_pb2.Trial:
    """Fetch the server's current trial (whatever DSE has configured/running,
    regardless of which session — or process — configured it)."""
    return await client.get_trial()


def uuid_from_tags(tags: Iterable[str]) -> str | None:
    """The ``uuid:<value>`` tag among ``tags``, if any."""
    for tag in tags:
        if tag.startswith("uuid:"):
            return tag[len("uuid:") :]
    return None


async def abort_current_trial(client: Client) -> None:
    resp = await client.abort_trial()
    if resp.state == dse_pb2.ABORT_ERROR:
        raise RuntimeError(f"DSE refused the abort: {resp}")


_NON_DATAFRAME_TYPES = frozenset(
    {
        StorageV2_DataFileType.DATATYPE_UNDEFINED,
        StorageV2_DataFileType.CUSTOM_BINARY_FILE,
        # TRIAL_CONFIG is the trial's config blob, not a feather frame:
        # read_dataframe on it fails with "Not a Feather V1 or Arrow IPC
        # file" on every run, costing an RPC and logging a bogus
        # dse_artifact_unavailable warning.
        StorageV2_DataFileType.TRIAL_CONFIG,
    }
)


async def collect_frames(
    client: Client, *, sweep_sizes: list[int], collective: str
) -> dict[str, pd.DataFrame]:
    """Fetch every DataFileType the trial produced.

    Enum-driven: tries every ``StorageV2_DataFileType`` member except the
    non-DataFrame ones, skips absent artifacts, and degrades a per-type
    fetch failure to a warning rather than aborting the whole collection.
    The summary artifact is the one exception — its absence means the
    trial failed silently, so it is fatal.
    """
    details = await client.get_trial_report_details()
    result_id = details.result_id
    frames: dict[str, pd.DataFrame] = {}
    summary_error: Exception | None = None
    for file_type in StorageV2_DataFileType:
        if file_type in _NON_DATAFRAME_TYPES:
            continue
        try:
            df = await client.results.read_dataframe(result_id, file_type)
        except Exception as exc:
            _log.warning("dse_artifact_unavailable", kind=file_type.name, error=str(exc))
            if file_type is StorageV2_DataFileType.SUMMARY:
                # Summary is mandatory — a fetch failure here (as opposed to
                # a merely-absent artifact) is the real cause of the fatal
                # error below, and every remaining type would be a wasted
                # RPC once we already know we're going to raise.
                summary_error = exc
                break
            continue
        if df is None:
            continue
        if file_type is StorageV2_DataFileType.PORT_METRICS:
            df = _restore_port_size_labels(df, sweep_sizes, collective)
        frames[file_type.name.lower()] = df
    if "summary" not in frames:
        raise RuntimeError(
            "DSE trial produced no summary artifact; the trial likely failed "
            "silently (check DSE controller logs for the trial's tags)"
        ) from summary_error
    return frames


def trial_sweep_info(trial: dse_pb2.Trial) -> tuple[list[int], str]:
    """Recover sweep sizes (bytes) and the collective name from a fetched
    Trial — used by detached collect(), which has no local TrialSpec.

    ``sweep_sizes`` rejects a malformed geometric range outright, which is
    the right behavior for a range fabricgym is about to construct — but
    this range came from whatever client configured the server's current
    trial, not from us, and detached collect() has no way to fix it up
    before the fact. A degenerate step (0 or 1, "never converges") falls
    back to the single ``start`` size rather than propagating: collect()
    still needs *a* size to label port metrics with, and raising here would
    turn "another client's trial had an odd datasize range" into "detached
    collect() cannot fetch this trial's data at all."
    """
    bench = trial.kccb.benchmark
    which = bench.WhichOneof("datasizes")
    if which == "datasize_list":
        sizes = list(bench.datasize_list.size_bytes)
    else:
        d = bench.datasize
        try:
            sizes = sweep_sizes(_trial.SizeSweep(d.start, d.end, d.step))
        except ValueError as exc:
            _log.warning(
                "dse_degenerate_datasize_range",
                start=d.start,
                end=d.end,
                step=d.step,
                error=str(exc),
            )
            sizes = [d.start] if d.start > 0 else []
    return sizes, collective_from_proto(bench.collective_algorithm.system)


class DseLoop:
    """A dedicated asyncio loop on a daemon thread.

    Every grpc.aio object (channel, calls, tasks) must be created and
    awaited on this loop — the loop-binding footgun stays inside _dse.
    """

    def __init__(self) -> None:
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._loop.run_forever, name="kaidcb-dse-loop", daemon=True
        )
        self._thread.start()

    def submit(self, coro: Coroutine[Any, Any, _T], timeout: float | None = None) -> _T:
        if self._loop.is_closed() or not self._thread.is_alive():
            coro.close()  # avoid a "coroutine was never awaited" warning
            raise RuntimeError("loop is not running")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return future.result(timeout)
        except TimeoutError:
            # The coroutine is still running on the loop thread; a bare
            # timeout here must not leave it dangling.
            future.cancel()
            raise

    def close(self) -> None:
        if self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(timeout=5)
        if not self._thread.is_alive():
            self._loop.close()


async def make_client(host: str, port: int, storage_host: str, storage_port: int) -> Client:
    """Construct the vendor client on the running loop (grpc.aio binds at
    construction time — the invariant the old in-loop construction test pinned)."""
    return Client(
        server_address=host,
        server_port=port,
        storage_address=storage_host,
        storage_port=storage_port,
        secure=False,
    )
