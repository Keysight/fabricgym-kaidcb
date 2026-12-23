"""KAI DCBuilder workload runner — thin adapter over ``KaiDcbSession``.

Needs the Keysight DSE packages; ``_definition`` (what the
``fabricgym.workloads`` entry point registers) imports it only once they are
present. The runner coerces the workload's plugin extras into a
``KaiDcbParams``, drives one trial through ``KaiDcbSession``
(configure/start/wait/collect), writes the returned per-trial DataFrames to
CSV, and returns a ``WorkloadResult`` (whose ``manifest_artifacts`` declares
the CSVs written to ``artifacts/``).
"""

from __future__ import annotations

import importlib.util
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import structlog
from fabricgym.workloads import (
    ProgressEvent,
    WorkloadResult,
    endpoints,
)

from fabricgym_kaidcb import _helpers as helpers
from fabricgym_kaidcb._helpers import deep_merge
from fabricgym_kaidcb._params import KaiDcbParams
from fabricgym_kaidcb._results import PLUGIN_NAMESPACE, workload_result
from fabricgym_kaidcb._session import KaiDcbSession
from fabricgym_kaidcb._site import effective_settings

if TYPE_CHECKING:
    from fabricgym.fabric import DeployedTopology
    from fabricgym.workloads import Workload

_log = structlog.get_logger(__name__)

# DSE controller container — both the compose service name and the
# explicit container_name in docker/docker-compose.yml.
_DSE_CONTAINER = "dse"
# Controller hosts we treat as "DSE runs on this docker host" and may
# therefore docker-manage. Anything else is operator-owned and left alone.
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", ""})
_REPO_DIR = Path(__file__).parent.parent
_COMPOSE_FILE = _REPO_DIR / "docker" / "docker-compose.yml"
_ENSURE_TIMEOUT_S = 60.0


def _split_hostport(value: str, default_port: int) -> tuple[str, int]:
    host, _, port = value.partition(":")
    return host or "localhost", int(port) if port else default_port


# Plugin extras that name a connection setting, not trial config: excluded
# from the typo check in _coerce_params (params_module also names itself so
# it isn't mistaken for a trial parameter).
_CONNECTION_KEYS = frozenset({"controller", "storage", "params_module"})


def _sizes_fragment(value: object) -> dict[str, Any]:
    """CLI size syntax -> a ``helpers.sizes`` fragment.

    Three spellings, unchanged from the ``--sizes`` flag's own contract:
    one size ('512MB'), a comma-separated explicit list ('512MB,1GB'), or a
    geometric sweep 'START..END[:STEP]'. The sweep-vs-list choice is the
    one expansion no passthrough write can express, which is why it is a
    helper rather than a dict literal here.
    """
    text = str(value).strip()
    if ".." in text:
        span, _, step = text.partition(":")
        start, _, end = span.partition("..")
        return helpers.sizes(start=start.strip(), end=end.strip(), step=int(step) if step else 2)
    if "," in text:
        return helpers.sizes(values=[part.strip() for part in text.split(",") if part.strip()])
    return helpers.sizes(start=text, end=text)


def _parse_priorities(value: object) -> tuple[int, ...]:
    if value is None or value == "":
        return ()
    if isinstance(value, (list, tuple)):
        return tuple(int(v) for v in value)
    return tuple(int(part) for part in str(value).split(",") if part.strip())


def _module_paths(value: object) -> list[Path]:
    """The --params-module chain, in the order the user gave it.

    Accepts a list (the programmatic ``workload_params=`` path) or a
    comma-separated string (the CLI path — fabricgym's option builder has
    no repeatable-flag form, so ordering is expressed inside one value).
    """
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [Path(str(v)) for v in value]
    return [Path(part.strip()) for part in str(value).split(",") if part.strip()]


def load_and_merge(paths: Sequence[Path], *, n_ranks: int) -> dict[str, Any]:
    """Import each params module and deep-merge its fragment, left to right.

    A module exposes ``params(n_ranks) -> dict`` returning a mapping with
    ``trial`` and/or ``infrastructure`` keys. Splitting configs across
    modules is the point: the fabric's DSCP/PFC contract, a congestion-control
    operating point, and a workload shape are three different concerns with
    three different review cadences, and composing them beats copying the
    first two into every file.
    """
    fragments: list[Mapping[str, Any]] = []
    for path in paths:
        if not path.is_file():
            # --params-file got this free from click.Path(exists=True);
            # --params-module is a plain string, so a typo would otherwise
            # surface as a bare FileNotFoundError. The message leads with the
            # path rather than the flag: this function is also the
            # programmatic entry point, and a caller passing Paths directly
            # never typed a flag to be told about.
            raise ValueError(
                f"keysight.kaidcb: params module {path} is not a file. Pass "
                "the path to a Python module exposing params(n_ranks) -> "
                "{'trial': ..., 'infrastructure': ...} (via --params-module "
                "on the CLI)."
            )
        spec = importlib.util.spec_from_file_location(path.stem, path)
        if spec is None or spec.loader is None:
            raise ValueError(f"params module {path} could not be loaded")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not hasattr(module, "params"):
            raise ValueError(f"params module {path} defines no params(n_ranks) function")
        fragment = module.params(n_ranks)
        if not isinstance(fragment, Mapping):
            raise ValueError(
                f"params module {path}: params() returned "
                f"{type(fragment).__name__}, expected a mapping"
            )
        unknown = set(fragment) - {"trial", "infrastructure"}
        if unknown:
            raise ValueError(
                f"params module {path}: unknown top-level keys {sorted(unknown)}; "
                "expected 'trial' and/or 'infrastructure'"
            )
        _check_fan_out_width(path, fragment, n_ranks)
        fragments.append(fragment)
    return deep_merge(*fragments) if fragments else {}


def _get(node: Any, *names: str) -> Any:
    """First present key among ``names`` (snake_case and lowerCamelCase
    spellings reach the same proto field, so the check below must too)."""
    if not isinstance(node, Mapping):
        return None
    for name in names:
        if name in node:
            return node[name]
    return None


def _check_fan_out_width(path: Path, fragment: Mapping[str, Any], n_ranks: int) -> None:
    """A module's per-rank fan-out must match the run's rank count exactly.

    With per-module fan-out, a module that hardcodes a width — and the
    equivalence test composes at 2 ranks, the obvious copy-paste source —
    would otherwise merge cleanly into a wider run and leave the remaining
    ranks unconfigured, silently: the element-wise merge has nothing to
    merge onto the extra slots and raises nothing.

    Exact, not "at least", and deliberately so: a short list is exactly
    what a hardcoded width looks like, so accepting one would give up the
    check. That does mean the subset-write idiom ``deep_merge`` and
    ``merge_dict`` both document — a ``None`` entry leaves a slot as it is
    — has to be written at full width, ``[None, {...}]`` rather than
    ``[{...}]`` offset by hand. The message says so, because a module
    narrowing a fragment to some ranks is a legitimate thing to be doing
    and "pass n_ranks through" is not the remedy for it.
    """
    custom = _get(_get(_get(fragment, "trial"), "binding"), "custom_binding", "customBinding")
    for field in ("nic_bindings", "nicBindings", "physical_bindings", "physicalBindings"):
        slots = _get(custom, field)
        if isinstance(slots, (list, tuple)) and len(slots) != n_ranks:
            raise ValueError(
                f"params module {path}: {field} fans out to {len(slots)} "
                f"slot(s) but this run has {n_ranks} ranks. Every rank needs "
                "a slot, including the ones this module leaves alone: the "
                "merge is element-wise, so it has nothing to merge onto a "
                "slot that is not there and the remaining ranks would go "
                "unconfigured with no error. Pass params()'s n_ranks "
                "argument through to for_all_ranks instead of hardcoding a "
                "width — or, to configure only some ranks, pad the list to "
                f"{n_ranks} with None entries, which leave a slot exactly "
                "as it is."
            )


def _coerce_params(
    plugin: Mapping[str, Any],
    *,
    n_ranks: int,
    block: Mapping[str, Any] | None = None,
) -> KaiDcbParams:
    """Build a KaiDcbParams from the workload's keysight.kaidcb extras.

    Everyday flags are sugar: each one emits a helper fragment into the
    single ``trial`` root. An unpassed flag emits nothing, so the defaults
    in _defaults.py are what applies — the flags do not carry their own.

    ``block`` is the site block's settings (flags already merged over it);
    its ``ethernet_mtu`` and ``speed_mode`` apply where no flag gave one, as
    a layer under the params module: flag > params module > site block >
    default.

    ``n_ranks`` is the endpoint count ``run()`` resolves just above the
    call (``eps = endpoints(topology)``); both the flag fan-out and
    ``load_and_merge`` need it, and it is known before ``CreateBinding``.
    """
    data = {key: value for key, value in plugin.items() if value is not None}
    module_paths = _module_paths(data.pop("params_module", None))
    file_params = load_and_merge(module_paths, n_ranks=n_ranks)
    file_trial = file_params.get("trial", {})
    file_infra = file_params.get("infrastructure", {})

    fragments: list[Mapping[str, Any]] = []
    if (value := data.pop("collective", None)) is not None:
        fragments.append(helpers.collective(value))
    if (value := data.pop("sizes", None)) is not None:
        fragments.append(_sizes_fragment(value))
    vlan_priority = data.pop("vlan_priority", None)
    if (value := data.pop("iteration", None)) is not None:
        fragments.append(helpers.iterations(value, data.pop("iteration_delay", None)))
    elif (value := data.pop("iteration_delay", None)) is not None:
        fragments.append({"kccb": {"benchmark": {"iteration_append_delay": value}}})

    nic_fragments: list[Mapping[str, Any]] = []
    if (value := data.pop("ethernet_mtu", None)) is not None:
        nic_fragments.append(helpers.mtu(value))
    if (value := data.pop("dscp", None)) is not None:
        nic_fragments.append(helpers.dscp(value))
    if (value := data.pop("pfc_priorities", None)) is not None:
        nic_fragments.append(helpers.pfc(_parse_priorities(value)))
    if (vlan_id := data.pop("vlan_id", None)) is not None:
        nic_fragments.append(helpers.vlan(vlan_id, vlan_priority or 0))
    elif vlan_priority is not None:
        # Named, not silently dropped: the old carrier accepted it and quietly
        # ignored it, which is the failure mode this package exists to
        # prevent. The wording deliberately does not claim the priority
        # "reaches nothing" — a params module may well have written a VLAN
        # this flag does not compose with, and only the module can set that
        # VLAN's priority.
        raise ValueError(
            "keysight.kaidcb: --vlan-priority only takes effect alongside "
            "--vlan-id, which was not given. Pass --vlan-id too, or — to set "
            "the priority of a VLAN that a params module writes — set the "
            "priority in that module, e.g. helpers.vlan(100, priority=3)."
        )
    layer1_fragments: list[Mapping[str, Any]] = []
    if (value := data.pop("speed_mode", None)) is not None:
        layer1_fragments.append(helpers.speed_mode(value))
    if nic_fragments or layer1_fragments:
        fragments.append(
            helpers.for_all_ranks(
                n_ranks,
                nic=deep_merge(*nic_fragments) if nic_fragments else None,
                layer1=deep_merge(*layer1_fragments) if layer1_fragments else None,
            )
        )
    if (value := data.pop("tag", None)) is not None:
        fragments.append({"tags": [value]})

    infra_fragments: list[Mapping[str, Any]] = [file_infra]
    if (value := data.pop("npu_per_host", None)) is not None:
        infra_fragments.append({"host": {"generic": {"npu_count": value}}})

    # Anything left that is not a connection key is a typo. The old path got
    # this for free from model_validate + extra="forbid"; without this raise
    # a misspelled flag would become a silent no-op — the exact failure mode
    # this package exists to prevent.
    unknown = set(data) - _CONNECTION_KEYS
    if unknown:
        raise ValueError(
            f"keysight.kaidcb: unknown workload params {sorted(unknown)} — "
            "the friendly fields are gone; see fabricgym_kaidcb/docs/params-reference.md for "
            "the flags, helpers, and the passthrough shape."
        )

    # Block values first, file values second, flags last: "individual flags
    # override file values", and a params module overrides the site's.
    return KaiDcbParams(
        trial=deep_merge(_block_fragment(block or {}, plugin, n_ranks), file_trial, *fragments),
        infrastructure=deep_merge(*infra_fragments),
    )


def _block_fragment(
    block: Mapping[str, Any], flags: Mapping[str, Any], n_ranks: int
) -> dict[str, Any]:
    """The site block's MTU and speed mode no flag gave, fanned out to every rank."""
    mtu, speed = (
        block.get(key) if flags.get(key) is None else None for key in ("ethernet_mtu", "speed_mode")
    )
    if mtu is None and speed is None:
        return {}
    return helpers.for_all_ranks(
        n_ranks,
        nic=helpers.mtu(mtu) if mtu is not None else None,
        layer1=helpers.speed_mode(speed) if speed is not None else None,
    )


def _container_state(name: str) -> tuple[bool, bool]:
    """Return ``(exists, running)`` for a docker container by name.

    Uses the ``docker`` CLI (no python-docker dependency). A non-zero return
    code from ``docker inspect`` means no such container exists.
    """
    result = subprocess.run(
        ["docker", "inspect", "--format", "{{.State.Running}}", name],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        return (False, False)
    return (True, result.stdout.strip() == "true")


def _ensure_dse_running(host: str, *, timeout_s: float = _ENSURE_TIMEOUT_S) -> None:
    """Ensure the local DSE controller container is Running before the gRPC trial.

    Restores the preflight lost in the direct-gRPC cutover: a dead ``dse``
    container otherwise leaves the runner hanging indefinitely on a gRPC
    connect with nothing listening on the published port. Only applies when
    the controller is local (``localhost``/loopback) — a remote controller is
    operator-owned and must not be docker-managed from here.

    An existing-but-stopped container is started in place (``docker start``) to
    preserve its operator-provided config; a fresh one is synthesized from the
    plugin compose file only when none exists. Raises if it never reaches
    Running within ``timeout_s`` rather than letting the gRPC client hang.
    """
    if host not in _LOCAL_HOSTS:
        _log.debug("kaidcb_dse_ensure_skipped_remote", host=host)
        return

    exists, running = _container_state(_DSE_CONTAINER)
    if running:
        return

    if exists:
        _log.info("kaidcb_dse_container_start", container=_DSE_CONTAINER)
        subprocess.run(
            ["docker", "start", _DSE_CONTAINER],
            check=True,
            capture_output=True,
            text=True,
        )
    else:
        _log.info("kaidcb_dse_container_compose_up", compose=str(_COMPOSE_FILE))
        subprocess.run(
            ["docker", "compose", "-f", str(_COMPOSE_FILE), "up", "-d", _DSE_CONTAINER],
            check=True,
            cwd=str(_COMPOSE_FILE.parent),
            capture_output=True,
            text=True,
        )

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if _container_state(_DSE_CONTAINER)[1]:
            return
        time.sleep(1)
    raise RuntimeError(
        f"DSE controller container {_DSE_CONTAINER!r} did not reach Running within "
        f"{timeout_s:.0f}s. Inspect with `docker logs {_DSE_CONTAINER}` or "
        f"`docker compose -f {_COMPOSE_FILE} logs {_DSE_CONTAINER}`."
    )


class KaiDcbRunner:
    """Run the Keysight DSE collective benchmark via ``KaiDcbSession``."""

    def __init__(
        self,
        *,
        artifacts_dir: Path | None = None,
        plugin_dir: Path | None = None,
        progress_emit: Callable[[ProgressEvent], None] | None = None,
    ) -> None:
        self._artifacts_dir = artifacts_dir
        self._plugin_dir = plugin_dir
        self._progress_emit = progress_emit

    def run(self, workload: "Workload", topology: "DeployedTopology") -> WorkloadResult:
        eps = endpoints(topology)
        if not eps:
            raise RuntimeError("No host endpoints found in topology")
        flags = workload.extra.get(PLUGIN_NAMESPACE, {})
        settings = effective_settings(flags, topology.plugins.get("kaidcb", {}))
        controller = settings["controller"] or "localhost:50001"
        host, port = _split_hostport(controller, 50001)
        storage_host, storage_port = _split_hostport(settings["storage"] or f"{host}:49999", 49999)
        provenance = {"controller": controller, "storage": f"{storage_host}:{storage_port}"}
        params = _coerce_params(flags, n_ranks=len(eps), block=settings)
        _ensure_dse_running(host)  # docker preflight stays adapter-side: deployment concern
        if self._artifacts_dir is None:
            raise RuntimeError(
                "kaidcb requires RuntimeContext.artifacts_dir; trial data is "
                "the primary output (drive KaiDcbSession directly for "
                "in-memory results)"
            )
        dump = self._plugin_dir / "trial_request.json" if self._plugin_dir else None
        session = KaiDcbSession(
            host, port, storage_host, storage_port, progress=self._progress_emit
        )
        try:
            trial_id = session.configure(params, topology, eps, request_dump_path=dump)
            try:
                session.start(trial_id)
                session.wait(trial_id)
            except KeyboardInterrupt:
                _log.warning("kaidcb_trial_interrupted", trial_id=trial_id)
                session.abort(trial_id)
                raise
            result = session.collect(
                trial_id, measured_bandwidth_gbps=topology.measured_bandwidth_gbps
            )
        finally:
            session.close()

        # The artifact label is the first trial tag: TRIAL_DEFAULTS seeds
        # ["single"], --tag and a passthrough tags write replace it. ("tags"
        # is a single word, so there is no lowerCamelCase spelling to miss.)
        run_label = (params.trial.get("tags") or ["single"])[0]
        return workload_result(result, self._artifacts_dir, label=run_label, provenance=provenance)
