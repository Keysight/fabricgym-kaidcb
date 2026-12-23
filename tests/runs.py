"""Stored runs built by core's own writer, for the report tests.

``finished_run(result=...)`` writes the manifest a real run commits, through
the same code, so a core release that changes what it writes breaks these
tests rather than leaving them reading a shape nothing writes any more. The
result is built the way the runner builds it: a collected trial through
``workload_result``.

The one block ``finished_run`` fixes is the topology (``lab``, containerlab),
so ``stored_run`` sets the fabric's name and measured bandwidth on the
loaded manifest, in memory, and points it at a ``topology.json`` when a
test needs one. Nothing is written to a manifest by hand.
"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path
from typing import Any

import pandas as pd
from fabricgym import testing
from fabricgym.reporting import StoredRun
from fabricgym.workloads import WorkloadMetrics, WorkloadResult

from fabricgym_kaidcb import KaiDcbTrialResult, workload_definition, workload_result
from tests.report_registries import WORKLOAD_TAG

WINDOW = {"start": "1970-01-01T00:00:00+00:00", "end": "1970-01-01T00:00:10+00:00"}
"""A workload window around the epoch-millisecond timestamps the fixtures' telemetry
carries (1000..3000), so core's window trim keeps every row."""

SWEEP: list[dict[str, Any]] = [
    {
        "message_size_mb": 256,
        "repetitions": 5,
        "jct_mean": 1.094,
        "jct_min": 1.01,
        "jct_max": 1.22,
        "jct_std": 0.08,
        "jct_cv_pct": 7.3,
        "ci_95_lower": 0.995,
        "ci_95_upper": 1.193,
        "passes_repeatability": True,
        "jct_median": 1.07,
        "effective_bandwidth_gbps": 45.5,
        "bandwidth_utilization_pct": 45.5,
        "total_data_transferred_bytes": 3221225472,
        "jct_samples": [1.01, 1.05, 1.07, 1.12, 1.22],
    },
    {
        "message_size_mb": 1024,
        "repetitions": 5,
        "jct_mean": 3.5,
        "jct_min": 3.2,
        "jct_max": 3.8,
        "jct_std": 0.25,
        "jct_cv_pct": 7.1,
        "ci_95_lower": 3.19,
        "ci_95_upper": 3.81,
        "passes_repeatability": True,
        "jct_median": 3.45,
        "effective_bandwidth_gbps": 72.0,
        "bandwidth_utilization_pct": 72.0,
        "total_data_transferred_bytes": 12884901888,
        "jct_samples": [3.2, 3.35, 3.45, 3.7, 3.8],
    },
    {
        "message_size_mb": 4096,
        "repetitions": 5,
        "jct_mean": 12.5,
        "jct_min": 12.0,
        "jct_max": 13.1,
        "jct_std": 0.4,
        "jct_cv_pct": 3.2,
        "ci_95_lower": 12.0,
        "ci_95_upper": 13.0,
        "passes_repeatability": True,
        "jct_median": 12.5,
        "effective_bandwidth_gbps": 95.5,
        "bandwidth_utilization_pct": 95.5,
        "total_data_transferred_bytes": 51539607552,
        "jct_samples": [12.0, 12.3, 12.5, 12.8, 13.1],
    },
]
"""The golden sweep: three sizes, five JCT samples each, every acceptance rule met."""

SAMPLE_SWEEP: list[dict[str, Any]] = [
    {
        "message_size_mb": 256,
        "repetitions": 5,
        "jct_mean": 1.094,
        "jct_min": 1.05,
        "jct_max": 1.146,
        "jct_samples": [1.05, 1.08, 1.094, 1.10, 1.146],
        "effective_bandwidth_gbps": 45.5,
        "bandwidth_utilization_pct": 45.5,
    },
    {
        "message_size_mb": 1024,
        "repetitions": 5,
        "jct_mean": 3.5,
        "jct_min": 3.40,
        "jct_max": 3.60,
        "jct_samples": [3.40, 3.45, 3.50, 3.55, 3.60],
        "effective_bandwidth_gbps": 72.0,
        "bandwidth_utilization_pct": 72.0,
    },
    {
        "message_size_mb": 4096,
        "repetitions": 5,
        "jct_mean": 12.5,
        "jct_min": 12.0,
        "jct_max": 13.0,
        "jct_samples": [12.0, 12.3, 12.5, 12.7, 13.0],
        "effective_bandwidth_gbps": 95.5,
        "bandwidth_utilization_pct": 95.5,
    },
]
"""The plain sweep the report-shape tests share (the one the parity baseline was
captured over): no variance statistics recorded."""

FCT_SAMPLES = [12.0, 12.3, 12.5, 12.8, 13.1]


def sweep_rows() -> list[dict[str, Any]]:
    """A fresh copy of the golden ``SWEEP`` a test may mutate."""
    return copy.deepcopy(SWEEP)


def trial_result(
    sweep: list[dict[str, Any]],
    *,
    frames: dict[str, pd.DataFrame] | None = None,
    artifacts: dict[str, str] | None = None,
    ethernet_mtu: int = 9000,
    pfc_priorities: str = "3",
    collective_algorithm: str = "ALGO_ALL_TO_ALL_PARALLEL",
) -> KaiDcbTrialResult:
    """One collected trial: the sweep, FCT samples and what reached the wire."""
    return KaiDcbTrialResult(
        trial_id="00000000-0000-4000-8000-000000000001",
        metrics=WorkloadMetrics(
            jct_seconds=12.5,
            sweep_results=sweep,
            fct_samples=FCT_SAMPLES if sweep else [],
            artifacts=artifacts or {},
        ),
        frames=frames or {},
        request_json=None,
        fabric_model="blackbox",
        ethernet_mtu=ethernet_mtu,
        pfc_priorities=pfc_priorities,
        dcqcn_enabled=True,
        collective_algorithm=collective_algorithm,
    )


def run_result(
    staging: Path,
    sweep: list[dict[str, Any]],
    **trial: Any,
) -> tuple[WorkloadResult, dict[str, pd.DataFrame]]:
    """``workload_result`` for the trial, and the CSVs it wrote as run artifacts.

    ``workload_result`` writes the trial's frames beside the run; here they land in
    ``staging`` and come back as frames, which ``finished_run`` writes under the run.
    """
    artifacts_dir = staging / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    result = workload_result(trial_result(sweep, **trial), artifacts_dir, label="t0")
    return result, {p.stem: pd.read_csv(p) for p in sorted(artifacts_dir.glob("*.csv"))}


def kaidcb_run(
    base: Path,
    run_id: str = "run",
    *,
    sweep: list[dict[str, Any]] | None = None,
    tags: dict[str, Any] | None = None,
    frames: dict[str, pd.DataFrame] | None = None,
    artifacts: dict[str, pd.DataFrame] | None = None,
    timeseries: pd.DataFrame | None = None,
    workload: Any = workload_definition,
    **trial: Any,
) -> Path:
    """A run directory a kaidcb run would commit, under ``base/run_id``.

    ``frames`` are the trial's collected frames (``summary``, ``qp_metrics`` ...);
    ``artifacts`` are extra CSVs written as they are. An empty ``sweep`` is a run
    that swept nothing.
    """
    with tempfile.TemporaryDirectory() as staging:
        result, written = run_result(
            Path(staging), SAMPLE_SWEEP if sweep is None else sweep, frames=frames, **trial
        )
    return testing.finished_run(
        base,
        run_id,
        tags=tags if tags is not None else {"workload": WORKLOAD_TAG},
        timeseries=timeseries,
        artifacts={**written, **(artifacts or {})},
        result=result,
        workload=workload,
        **WINDOW,
    )


def stored_run(
    run_dir: Path,
    *,
    topology_name: str = "clos-8h",
    measured_bandwidth_gbps: float | None = 100.0,
    topology_artifact: dict | None = None,
) -> StoredRun:
    """The run as a report reads it, on a named fabric.

    ``finished_run`` writes topology ``lab``; the name (and the measured
    bandwidth, and the ``topology.json`` pointer a real run records) are set on
    the loaded manifest in memory.
    """
    run = StoredRun.from_dir(run_dir)
    topology = run.loader.manifest().setdefault("topology", {})
    topology["name"] = topology_name
    if measured_bandwidth_gbps is not None:
        topology["measured_bandwidth_gbps"] = measured_bandwidth_gbps
    if topology_artifact is not None:
        (run_dir / "topology.json").write_text(json.dumps(topology_artifact))
        topology["topology_artifact"] = "topology.json"
    return run
