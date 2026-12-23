"""What one collected kaidcb trial is, and how a run stores it.

Wheel-free: report tests and callers that only store results need no DSE
packages. ``KaiDcbSession`` produces a ``KaiDcbTrialResult``; the runner (or a
caller driving the session itself) stores it with ``workload_result``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import structlog
from fabricgym.workloads import WorkloadResult

if TYPE_CHECKING:
    import pandas as pd
    from fabricgym.workloads import WorkloadMetrics

_log = structlog.get_logger(__name__)

PLUGIN_NAMESPACE = "keysight.kaidcb"

# Maps collect_frames' enum-derived frame keys onto the legacy TrialArtifacts
# attribute names KAI DCBuilder's per-trial export used, so CSV filenames and
# the manifest's `files` keys are unchanged from the pre-session-API runner.
# Frames not in this map (an artifact type we didn't previously special-case)
# pass through under their own name.
_CSV_KIND_BY_FRAME = {
    "summary": "summary",
    "qp_metrics": "qp",
    "port_metrics": "port",
    "iteration_metrics": "iteration",
    "flow_metrics": "flow",
    "data_chunk": "flow_data_chunks",
    "datasize_breakdown": "interval",
}


@dataclass(frozen=True)
class KaiDcbTrialResult:
    """Everything one DSE trial produced. No file paths — the session
    owns no filesystem; persistence is the caller's concern."""

    trial_id: str
    metrics: WorkloadMetrics
    frames: dict[str, pd.DataFrame]
    request_json: str | None
    fabric_model: str
    ethernet_mtu: int
    pfc_priorities: str
    dcqcn_enabled: bool
    collective_algorithm: str
    speed_mode: str = ""
    """Rank 0's L1 speed mode name as the assembled trial set it (flag, params
    module, site block or the topology's seed); empty only without ranks."""


def workload_result(
    result: KaiDcbTrialResult,
    artifacts_dir: Path,
    *,
    label: str,
    provenance: Mapping[str, str] | None = None,
) -> WorkloadResult:
    """One collected trial as the results a run stores: CSVs plus manifest block.

    Writes each of the trial's frames to ``artifacts_dir`` as
    ``<label>_<kind>.csv`` and returns the trial's metrics -- stamped with
    what actually reached the wire -- beside the ``keysight.kaidcb``
    plugin block that names those files. This is the CLI runner's own
    persistence step, public so a caller driving ``KaiDcbSession`` itself
    (a ``run_trials()`` callable returning this) stores the same run the
    CLI would.

    The block's paths are relative to the run directory, so
    ``artifacts_dir`` is expected to be the run's ``artifacts/`` directory.
    """
    files: dict[str, str] = {}
    for frame_name, df in result.frames.items():
        kind = _CSV_KIND_BY_FRAME.get(frame_name, frame_name)
        path = artifacts_dir / f"{label}_{kind}.csv"
        df.to_csv(path, index=False)
        _log.info("kaidcb_saved_artifact", kind=kind, path=str(path))
        files[kind] = f"artifacts/{label}_{kind}.csv"
    plugin_block = {
        "plugins": {
            PLUGIN_NAMESPACE: {
                "schema_version": "1.0.0",
                "trials": [{"tag": label, "files": files}],
            }
        }
    }
    metrics = result.metrics
    _log.info("kaidcb_trial_uuid", kaidcb_uuid=result.trial_id)
    if "artifacts" in type(metrics).model_fields:
        merged = dict(metrics.artifacts)
        # Read off the assembled trial by the session, not off the params:
        # with the passthrough open a per-rank write or a params module can
        # supply any of these, and the params object no longer knows what
        # actually reached the wire.
        merged.update(
            {
                "kaidcb_uuid": result.trial_id,
                "ethernet_mtu": str(result.ethernet_mtu),
                "pfc_priorities": result.pfc_priorities,
                "dcqcn_enabled": str(result.dcqcn_enabled).lower(),
                "collective_algorithm": result.collective_algorithm,
                "fabric_model": result.fabric_model,
                "speed_mode": result.speed_mode,
                **(provenance or {}),
            }
        )
        metrics = metrics.model_copy(update={"artifacts": merged})
    return WorkloadResult(metrics=metrics, manifest_artifacts=plugin_block)
