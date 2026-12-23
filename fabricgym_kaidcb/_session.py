"""Synchronous by-id job-control session over the DSE client.

All methods are sync Python calls driving an asynchronous remote system:
configure() returns when the server accepted the trial config, start()
when it accepted the launch, poll() is one status RPC, wait() blocks to
a terminal state emitting progress events, collect() blocks while
fetching. The grpc.aio loop lives on a DseLoop thread inside _dse.
"""

from __future__ import annotations

import asyncio
import ipaddress
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import structlog
from fabricgym.workloads import ProgressEvent, WorkloadEndpoint

from fabricgym_kaidcb import _dse
from fabricgym_kaidcb._aliases import l1_speed_mode_to_proto, speed_mode_name
from fabricgym_kaidcb._dse import _DseProgressBridge, _SizeAdjustments, _StatusSink
from fabricgym_kaidcb._params import KaiDcbParams, to_spec
from fabricgym_kaidcb._parser import attach_requested_sizes, summary_df_to_metrics
from fabricgym_kaidcb._results import KaiDcbTrialResult
from fabricgym_kaidcb._topology import derive_fabric
from fabricgym_kaidcb._trial import RankConfig, TrialSpec
from fabricgym_kaidcb._validation import (
    _svi_containing,
    validate_params,
    validate_rank_plan,
    validate_trial,
)

if TYPE_CHECKING:
    from fabricgym.fabric import DeclaredLinkAddress, DeployedTopology
    from keysight_dse_models import dse_pb2

_log = structlog.get_logger(__name__)

_START_DEADLINE_S = 30.0
_ABORT_DEADLINE_S = 60.0
_DETACHED_POLL_INTERVAL_S = 5.0

_SYNTHETIC_GW_IP = "192.168.3.1"  # moved from _runner
_SYNTHETIC_HOST_SUBNET_PREFIX = "192.168.3"


def _synthetic_host_ip(index: int) -> str:
    """Encode a per-rank index into a unique 192.168.3.0/24 dotted-decimal.

    DSE uses host_ip as a deterministic MAC seed, not a routable address;
    L2-only topologies omit IPs, so we synthesize one per rank.
    """
    last_octet = index + 2
    if last_octet > 254:
        raise ValueError(
            f"synthetic host_ip exhausted at rank {index}: "
            f"{_SYNTHETIC_HOST_SUBNET_PREFIX}.0/24 supports at most 253 ranks"
        )
    return f"{_SYNTHETIC_HOST_SUBNET_PREFIX}.{last_octet}"


def _ranks_from_endpoints(
    eps: list[WorkloadEndpoint], topology: DeployedTopology | None = None
) -> list[RankConfig]:
    # Only per-rank identity. Anything uniform across the trial is either a
    # default in _defaults or a passthrough fragment the caller fanned out
    # with helpers.for_all_ranks.
    #
    # A port the fabric declares (topology.addressing.links) takes its
    # address from that declaration — the slice-3 derivation the 2026-07-19
    # addressing design left reachable: "rank plan reads link_for() before
    # falling back to synthetic". On source: none platforms the endpoint's
    # fabric_ip is always empty, so without this a declaration that differs
    # from the synthetic scheme could never pass the tier-1 pre-flight.
    ranks = []
    for i, ep in enumerate(eps):
        rank = RankConfig(
            rank_id=i,
            chassis_ip=ep.control_address,
            port_id=ep.port_id,
            host_ip=ep.fabric_ip or _synthetic_host_ip(i),
            gw_ip=ep.peer_ip or _SYNTHETIC_GW_IP,
            speed_mode=l1_speed_mode_to_proto(ep.l1_speed_mode),
        )
        declared = (
            topology.addressing.link_for(ep.name, ep.port_id)
            if topology is not None and topology.addressing is not None
            else None
        )
        if declared is not None:
            assert topology is not None
            gw_ip = _declared_gateway(ep, declared, topology) or rank.gw_ip
            subnet = ipaddress.ip_interface(f"{declared.ip}/{declared.prefix_len}").network
            if ipaddress.ip_address(gw_ip) not in subnet:
                raise ValueError(
                    f"keysight.kaidcb: {ep.name}/{ep.port_id} declares "
                    f"{declared.ip}/{declared.prefix_len} but the fabric declares no "
                    f"gateway in {subnet} — the fallback {gw_ip} is off-subnet, so "
                    "gateway ARP could never be answered. Declare the peer switch "
                    "port's address (addressing.links) or an SVI covering this subnet."
                )
            rank = replace(rank, host_ip=declared.ip, prefix=declared.prefix_len, gw_ip=gw_ip)
        ranks.append(rank)
    return ranks


def _declared_gateway(
    ep: WorkloadEndpoint, declared: DeclaredLinkAddress, topology: DeployedTopology
) -> str | None:
    """The gateway the fabric declares for a declared port, or None.

    The peer switch port's own declared address when it shares the host's
    subnet (a per-port routed link), else the declared SVI containing the
    host (a flat L2 fabric)."""
    assert topology.addressing is not None
    subnet = ipaddress.ip_interface(f"{declared.ip}/{declared.prefix_len}").network
    node = next((n for n in topology.nodes if n.name == ep.name), None)
    iface = (
        next((f for f in node.interfaces if f.name == ep.port_id), None)
        if node is not None
        else None
    )
    if iface is not None and iface.peer is not None and iface.peer_port is not None:
        peer = topology.addressing.link_for(iface.peer, iface.peer_port)
        if peer is not None and ipaddress.ip_address(peer.ip) in subnet:
            return peer.ip
    svi = _svi_containing(topology.addressing.svis, declared.ip)
    return svi.ip if svi is not None else None


@dataclass(frozen=True)
class _Provenance:
    """What the assembled trial actually asked for, read off the proto.

    Every field here used to be read off ``KaiDcbParams`` in the runner.
    That worked only while a friendly field was each value's single writer;
    with the passthrough open, the params object no longer knows what
    reached the wire — a per-rank write, a params module, or a default can
    each supply these, and only the assembled Trial has the answer. Read
    from slot 0, which is what the run-level artifacts have always meant.
    """

    ethernet_mtu: int
    pfc_priorities: str
    dcqcn_enabled: bool
    collective_algorithm: str
    sweep_sizes: list[int]
    speed_mode: str

    @classmethod
    def of(cls, trial: dse_pb2.Trial) -> _Provenance:
        bindings = trial.binding.custom_binding.nic_bindings
        nic = bindings[0].nic_settings if bindings else None
        physical = trial.binding.custom_binding.physical_bindings
        priorities = list(nic.congestion_control.pfc.priorities) if nic else []
        sizes, collective = _dse.trial_sweep_info(trial)
        return cls(
            ethernet_mtu=nic.ethernet_mtu if nic else 0,
            pfc_priorities=(
                ",".join(str(p) for p in priorities)
                if nic and nic.congestion_control.pfc.enabled
                else "off"
            ),
            dcqcn_enabled=bool(nic and nic.congestion_control.dcqcn_rate_control.enabled),
            collective_algorithm=collective,
            sweep_sizes=sizes,
            speed_mode=speed_mode_name(physical[0].layer1.speed_mode) if physical else "",
        )


@dataclass
class _TrialRecord:
    params: TrialSpec
    request_json: str
    bridge: _DseProgressBridge | None
    provenance: _Provenance
    # What DSE announced about adjusting each size, and the one status
    # callback DSE is handed, which feeds it and the bridge (if any).
    adjustments: _SizeAdjustments = field(default_factory=_SizeAdjustments)
    status_sink: _StatusSink | None = None
    task: asyncio.Task | None = None
    fabric_model: str = "unknown"


async def _wait_for_task(task: asyncio.Task, timeout: float | None) -> None:
    await asyncio.wait_for(asyncio.shield(task), timeout)


async def _cancel_task(task: asyncio.Task) -> None:
    task.cancel()


class KaiDcbSession:
    def __init__(
        self,
        controller_host: str = "localhost",
        controller_port: int = 50001,
        storage_host: str | None = None,
        storage_port: int = 49999,
        *,
        progress: Callable[[ProgressEvent], None] | None = None,
    ) -> None:
        self._loop = _dse.DseLoop()
        self._client = self._loop.submit(
            _dse.make_client(
                controller_host,
                controller_port,
                storage_host or controller_host,
                storage_port,
            )
        )
        self._progress = progress
        self._trials: dict[str, _TrialRecord] = {}
        self._closed = False

    # -- lifecycle -----------------------------------------------------
    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._loop.close()

    def __enter__(self) -> KaiDcbSession:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def _submit(self, coro: Any, timeout: float | None = None) -> Any:
        if self._closed:
            # The caller already constructed the coroutine object; closing
            # it here (mirrors DseLoop.submit's own guard) avoids a
            # "coroutine was never awaited" warning at GC time.
            close = getattr(coro, "close", None)
            if callable(close):
                close()
            raise RuntimeError("session is closed")
        return self._loop.submit(coro, timeout)

    def _guard_no_running_trial(self) -> None:
        """Cross-trial mutual exclusion: refuse configure() while the server
        already has a trial in flight, from this session or any other. A
        DseStateUnavailable server can't be asked, so this degrades to a
        warning and lets configure() proceed (matches the legacy behavior of
        servers with no GetTrialState RPC)."""
        try:
            state = self._submit(_dse.trial_state(self._client))
        except _dse.DseStateUnavailable:
            _log.warning("kaidcb_conflict_guard_unavailable")
            return
        if state in ("CONFIGURATION_IN_PROGRESS", "RUN_IN_PROGRESS", "ABORT_IN_PROGRESS"):
            trial = self._submit(_dse.get_current_trial(self._client))
            running = _dse.uuid_from_tags(trial.tags)
            raise RuntimeError(
                f"DSE already has a trial in state {state}"
                + (f" (uuid {running})" if running else "")
                + "; wait for it, abort it, or use another controller"
            )

    # -- phases ----------------------------------------------------------
    def configure(
        self,
        params: KaiDcbParams,
        topology: DeployedTopology,
        endpoints: list[WorkloadEndpoint],
        *,
        request_dump_path: Path | None = None,
    ) -> str:
        # First, before any RPC: a params error should not cost a
        # CreateBinding RPC, and it must not depend on the conflict guard
        # (below) even reaching the server.
        validate_params(params, endpoints=endpoints)
        self._guard_no_running_trial()
        if self._trials:
            # A session addresses one configured trial at a time — all
            # by-id RPCs target "the server's current trial," and DSE just
            # replaced it. Evict rather than let attached (trusted,
            # unverified) access to a now-stale record silently return
            # data from *this* trial instead. By-id access to an evicted
            # id still works: it falls through to the detached
            # _verify_server_trial path, whose uuid check raises the
            # honest "not the trial DSE knows about" error.
            _log.info("kaidcb_session_records_evicted", evicted_trial_ids=list(self._trials))
            self._trials.clear()
        ranks = _ranks_from_endpoints(endpoints, topology)
        # The declared view, taken once here and handed to both the pre-flight
        # (below) and the post-assembly check (after prepare_trial) rather than
        # looked up twice. The pre-flight is unconditional now: the
        # addressing_override flag that used to skip it is gone, because
        # writing the addressing path IS the override, and validate_trial's
        # gateway/SVI rules read these same declared SVIs off the assembled
        # NIC — so an operator who overrides addressing is checked by value
        # instead of exempted by provenance.
        declared_svis = [] if topology.addressing is None else topology.addressing.svis
        validate_rank_plan(ranks, endpoints, topology.addressing)
        trial_id = str(uuid.uuid4())
        spec = to_spec(params, ranks, trial_id)
        # The derived fabric is a seed build_infrastructure merges before the
        # user passthrough, so infrastructure.fabric in the params overrides
        # it — that write is what replaced the fabric_override field.
        fabric = derive_fabric(topology)
        trial, request_json = self._submit(_dse.prepare_trial(self._client, spec, fabric=fabric))
        if request_dump_path is not None:
            # Provenance before anything that can fail — the RPCs below, and
            # validate_trial just after. A trial rejected as incoherent is the
            # case where an operator most needs the assembled request on disk
            # to see which value went wrong, so the dump goes first.
            try:
                request_dump_path.write_text(request_json)
                _log.info("dse_trial_request_dumped", path=str(request_dump_path))
            except OSError as exc:
                _log.warning(
                    "dse_trial_request_dump_failed",
                    path=str(request_dump_path),
                    error=str(exc),
                )
        # Value-based coherence on what was actually assembled, before the
        # configure RPC: a bad value is caught whoever wrote it, and a
        # correct override is let through.
        validate_trial(
            trial,
            svis=declared_svis,
            uuid_str=spec.uuid_str,
            n_ranks=len(spec.ranks),
        )
        # Read off the assembled trial, not the params: the sweep and the
        # iteration count can each arrive from a default, a params module or
        # a per-rank passthrough write, and only the proto has the answer.
        # This is the same source detached collect() already used.
        provenance = _Provenance.of(trial)
        bridge = None
        if self._progress is not None:
            bridge = _DseProgressBridge(
                total_sizes=len(provenance.sweep_sizes),
                total_iters=trial.kccb.benchmark.iterations,
                size_bytes_order=provenance.sweep_sizes,
                progress_emit=self._progress,
            )
        adjustments = _SizeAdjustments()
        status_sink = _StatusSink(adjustments, bridge)
        record = _TrialRecord(
            spec, request_json, bridge, provenance, adjustments=adjustments, status_sink=status_sink
        )
        record.fabric_model = next(iter(fabric))  # "clos" or "blackbox"
        self._trials[trial_id] = record
        self._submit(_dse.configure_trial(self._client, trial, status_sink))
        _log.info("kaidcb_trial_configured", trial_id=trial_id)
        return trial_id

    def start(self, trial_id: str) -> None:
        record = self._trials.get(trial_id)
        if record is None:
            raise RuntimeError(
                f"trial {trial_id!r} was not configured by this session; "
                "start() requires the configuring session (poll/wait/collect "
                "work from any session)"
            )
        record.task = self._submit(_dse.start_run(self._client, record.status_sink))
        self._await_acceptance(record, trial_id)
        _log.info("kaidcb_trial_started", trial_id=trial_id)

    def wait(self, trial_id: str, timeout: float | None = None) -> None:
        record = self._trials.get(trial_id)
        if record is not None:
            if record.task is None:
                raise RuntimeError(
                    f"trial {trial_id!r} was configured by this session but "
                    "start() was never called"
                )
            self._submit(_wait_for_task(record.task, timeout))
            self._raise_if_failed(trial_id)
            return
        # Detached: a fresh session, same server. Verify the id against the
        # server's current trial (by-id access only reaches that one trial),
        # then poll — there's no local run task to await here.
        self._verify_server_trial(trial_id)
        self._poll_until_terminal(trial_id, timeout)

    def collect(
        self, trial_id: str, *, measured_bandwidth_gbps: float | None = None
    ) -> KaiDcbTrialResult:
        record = self._trials.get(trial_id)
        if record is not None:
            provenance = record.provenance
            request_json: str | None = record.request_json
            fabric_model = record.fabric_model
        else:
            trial = self._verify_server_trial(trial_id)
            provenance = _Provenance.of(trial)
            request_json = None
            # No local record (a fresh session attaching by id): recover
            # fabric_model from the fetched trial's binding instead. A
            # server that never round-tripped an infrastructure profile
            # onto the binding leaves this oneof unset — that degrades to
            # "unknown" rather than raising; a detached collect() must not
            # fail just because this one field is unavailable.
            fabric_model = (
                trial.binding.infrastructure_profile.infrastructure.fabric.WhichOneof("type")
                or "unknown"
            )
        frames = self._submit(
            _dse.collect_frames(
                self._client,
                sweep_sizes=provenance.sweep_sizes,
                collective=provenance.collective_algorithm,
            )
        )
        metrics = summary_df_to_metrics(
            frames["summary"],
            iteration_df=frames.get("iteration_metrics"),
            measured_bandwidth_gbps=measured_bandwidth_gbps,
            congestion_frames=frames,
        )
        # A detached collect() has no status stream, so only sizes DSE did not
        # adjust (equal to a request exactly) can be tied to a request.
        attach_requested_sizes(
            metrics.sweep_results,
            provenance.sweep_sizes,
            record.adjustments.reported_to_requested() if record is not None else {},
        )
        return KaiDcbTrialResult(
            trial_id=trial_id,
            metrics=metrics,
            frames=frames,
            request_json=request_json,
            fabric_model=fabric_model,
            ethernet_mtu=provenance.ethernet_mtu,
            pfc_priorities=provenance.pfc_priorities,
            dcqcn_enabled=provenance.dcqcn_enabled,
            collective_algorithm=provenance.collective_algorithm,
            speed_mode=provenance.speed_mode,
        )

    def poll(self, trial_id: str) -> str:
        """One status RPC. Any session may poll any trial id (by-id contract):
        an id this session doesn't know about is verified against the
        server's current trial before the state is read."""
        if trial_id not in self._trials:
            self._verify_server_trial(trial_id)
        return cast(str, self._submit(_dse.trial_state(self._client)))

    def abort(self, trial_id: str) -> None:
        """Abort a trial by id, local or detached.

        Sends AbortTrial first so an interrupted caller (e.g. Ctrl-C) never
        strands a running DSE trial, then cancels this session's local run
        task (if any and still live), then waits for the server to settle
        into a terminal state — ABORTED is abort's own expected outcome, not
        a failure, unlike wait()'s default.
        """
        record = self._trials.get(trial_id)
        if record is None:
            self._verify_server_trial(trial_id)
        self._submit(_dse.abort_current_trial(self._client))
        _log.info("kaidcb_trial_abort_requested", trial_id=trial_id)
        if record is not None and record.task is not None and not record.task.done():
            self._loop.submit(_cancel_task(record.task))
        try:
            self._poll_until_terminal(
                trial_id, timeout=_ABORT_DEADLINE_S, failure_states=("ERROR", "TERMINATED")
            )
        except _dse.DseStateUnavailable:
            pass  # abort acknowledged; settling unobservable without the state RPC
        _log.info("kaidcb_trial_aborted", trial_id=trial_id)

    # -- internal helpers ------------------------------------------------
    def _verify_server_trial(self, trial_id: str) -> dse_pb2.Trial:
        """Confirm ``trial_id`` is the trial DSE currently knows about — the
        only trial a detached (by-id) call can reach."""
        trial = self._submit(_dse.get_current_trial(self._client))
        server_uuid = _dse.uuid_from_tags(trial.tags)
        if server_uuid != trial_id:
            raise RuntimeError(
                f"trial {trial_id!r} is not the trial DSE knows about "
                f"(server has {server_uuid!r}); by-id access only reaches "
                "the server's current trial"
            )
        return cast("dse_pb2.Trial", trial)

    def _poll_until_terminal(
        self,
        trial_id: str,
        timeout: float | None,
        *,
        failure_states: tuple[str, ...] = ("ERROR", "TERMINATED", "ABORTED"),
    ) -> None:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            state = self._submit(_dse.trial_state(self._client))
            if state in _dse.TERMINAL_STATES:
                if state in failure_states:
                    raise RuntimeError(f"trial {trial_id!r} ended in state {state}")
                return
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError(f"trial {trial_id!r} still {state} after {timeout}s")
            time.sleep(_DETACHED_POLL_INTERVAL_S)

    def _await_acceptance(self, record: _TrialRecord, trial_id: str) -> None:
        """start() returns when the server accepts the launch: the run task
        is live and the trial state has left the configuration phase."""
        assert record.task is not None
        deadline = time.monotonic() + _START_DEADLINE_S
        while time.monotonic() < deadline:
            if record.task.done():
                record.task.result()  # re-raises the stream failure
                return  # stream ended cleanly (very fast trial)
            try:
                state = self._submit(_dse.trial_state(self._client))
            except _dse.DseStateUnavailable:
                time.sleep(2.0)  # degraded acceptance: grace, then trust the task
                if record.task.done():
                    record.task.result()
                return
            if state not in ("CONFIGURATION_IN_PROGRESS", "CONFIGURATION_SUCCESSFUL"):
                return
            time.sleep(0.5)
        raise RuntimeError(
            f"trial {trial_id!r}: DSE did not accept the launch within {_START_DEADLINE_S:.0f}s"
        )

    def _raise_if_failed(self, trial_id: str) -> None:
        """After the run task completes, confirm the server agrees it
        succeeded. A DseStateUnavailable server trusts the task result — a
        cleanly-ended stream is the legacy success signal.

        ABORTED counts as a failure here: a trial aborted out from under the
        session (e.g. by another client) must not read as success just
        because the local run task ended cleanly. abort() treats ABORTED as
        its own expected outcome for the caller that requested it — that's
        a different code path, not this one.
        """
        try:
            state = self._submit(_dse.trial_state(self._client))
        except _dse.DseStateUnavailable:
            return
        if state in ("ERROR", "TERMINATED", "ABORTED"):
            raise RuntimeError(f"trial {trial_id!r} ended in state {state}")
