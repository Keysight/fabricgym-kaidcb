"""Convert a DSE summary DataFrame into a fabricgym WorkloadMetrics.

``Client.get_artifact()`` returns the trial's summary report as a pandas
DataFrame with columns: Data size (B), Collective Time (ms), Busbw (GB/s),
Ideal (%). DSE collapses its internal ``iterations`` loop to one row per
data size in this summary — so without the per-iteration DataFrame the
sweep_results carry ``repetitions: 1`` regardless of how many iterations
DSE actually ran (which then misleads the RFC compliance check). When the
per-iteration DataFrame is also passed, every iteration's
``Collective Completion Time (ms)`` becomes a ``jct_samples`` entry and
the full repeatability / robustness / distribution statistics are
populated (NCCL plugin pattern, using the helpers in fabricgym.analysis).

Units note: DSE's ``Busbw (GB/s)`` is gigabytes per second (capital B,
NCCL/nccl-tests convention). fabricgym's ``throughput_gbps`` and
``measured_bandwidth_gbps`` are gigabits per second. Every Busbw value
read from the DataFrame is multiplied by 8 before it leaves the parser.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any, Optional

import pandas as pd
import structlog
from fabricgym.analysis import (
    calculate_repeatability_metrics,
    calculate_robust_metrics,
    validate_distribution,
)
from fabricgym.workloads import WorkloadMetrics

_log = structlog.get_logger(__name__)

_REQUIRED_SUMMARY_COLUMNS = {
    "Data size (B)",
    "Collective Time (ms)",
    "Busbw (GB/s)",
    "Ideal (%)",
}
_REQUIRED_ITERATION_COLUMNS = {
    "Data size (B)",
    "Collective Completion Time (ms)",
    "Busbw (GB/s)",
}


def _validate_summary_df(df: pd.DataFrame) -> None:
    if df.empty:
        raise ValueError("Summary DataFrame is empty — workload may have failed")
    missing = _REQUIRED_SUMMARY_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(
            f"DataFrame missing expected columns {sorted(missing)}; got {sorted(df.columns)}"
        )


def _validate_iteration_df(df: pd.DataFrame) -> None:
    missing = _REQUIRED_ITERATION_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(
            f"iteration_df missing expected columns {sorted(missing)}; got {sorted(df.columns)}"
        )


def _iteration_jcts_for_size(iteration_df: pd.DataFrame, size_b: int) -> list[float]:
    """Per-iteration JCTs (seconds) for a single data size, in DataFrame order."""
    rows = iteration_df[iteration_df["Data size (B)"] == size_b]
    return [float(v) / 1000.0 for v in rows["Collective Completion Time (ms)"]]


def _iteration_bws_for_size(iteration_df: pd.DataFrame, size_b: int) -> list[float]:
    """Per-iteration bandwidths for a single data size, in DataFrame order, in Gbps.

    DSE reports Busbw as gigabytes per second (capital B, NCCL/nccl-tests
    convention); fabricgym's throughput_gbps is gigabits per second. Convert
    on the way out.
    """
    rows = iteration_df[iteration_df["Data size (B)"] == size_b]
    return [float(v) * 8 for v in rows["Busbw (GB/s)"]]


def _attach_sample_statistics(result: dict[str, Any], jcts: list[float]) -> None:
    """Populate jct_std / cv_pct / ci_95_* / jct_median / outlier_count /
    distribution_flag using the same helpers the NCCL plugin uses
    (`fabricgym.analysis`)."""
    repeat = calculate_repeatability_metrics(jcts)
    result["jct_std"] = repeat["std"]
    result["jct_cv_pct"] = repeat["cv_pct"]
    result["ci_95_lower"] = repeat["ci_95_lower"]
    result["ci_95_upper"] = repeat["ci_95_upper"]
    result["passes_repeatability"] = repeat["passes_repeatability"]

    robust = calculate_robust_metrics(jcts)
    result["jct_median"] = robust["median"]
    result["outlier_count"] = robust["outlier_count"]
    result["data_quality"] = robust["data_quality"]

    dist = validate_distribution(jcts)
    result["distribution_flag"] = dist["distribution_flag"]


_CONGESTION_COLUMNS: dict[str, list[tuple[str, str, str]]] = {
    # frame -> [(sweep_results key, column, aggregation)]
    "qp_metrics": [
        ("ecn_ce_rx", "ECN CE Rx", "sum"),
        ("cnp_tx", "CNP Tx", "sum"),
        ("cnp_rx", "CNP Rx", "sum"),
        ("nack_rx", "NACK Rx", "sum"),
        ("frames_retx", "Frames ReTx", "sum"),
    ],
    "port_metrics": [("pfc_pause_frames_rx", "Pause Frames Rx", "sum")],
    "datasize_breakdown": [("duty_cycle_pct", "Duty Cycle (%)", "mean")],
}


def _congestion_by_size(
    frames: Mapping[str, pd.DataFrame],
) -> dict[int, dict[str, float]]:
    """Aggregate whichever candidate columns are present, keyed by data size.

    Discovered rather than required: DSE has rotted these columns before
    (storage v1 -> v2), and a hard requirement would turn a vendor upgrade
    into an outage. An absent frame, an absent size label, or an absent
    column contributes nothing — never a zero, which would read as
    "measured no congestion".
    """
    out: dict[int, dict[str, float]] = {}
    for frame_name, candidates in _CONGESTION_COLUMNS.items():
        df = frames.get(frame_name)
        if df is None or df.empty or "Data size (B)" not in df.columns:
            if df is not None:
                _log.debug("kaidcb_metric_frame_unlabeled", frame=frame_name)
            continue
        for key, column, how in candidates:
            if column not in df.columns:
                _log.debug("kaidcb_metric_column_absent", frame=frame_name, column=column)
                continue
            grouped = df.groupby("Data size (B)")[column]
            series = grouped.sum() if how == "sum" else grouped.mean()
            for size_b, value in series.items():
                out.setdefault(int(size_b), {})[key] = float(value)
    return out


def attach_requested_sizes(
    sweep_results: list[dict[str, Any]],
    requested_bytes: Collection[int],
    reported_to_requested: Mapping[int, int],
) -> None:
    """Put ``requested_size_bytes`` on each row that can be tied to a request.

    DSE reports the size it actually sent, a few IB MTUs over the request, and
    the rows come back ascending whatever order the sizes ran in -- so neither
    value equality nor row position says which request a row answers. Two
    things do: the adjustment DSE announced (``reported_to_requested``), and a
    row whose size equals a request exactly, which DSE never announced because
    it changed nothing. A row matching neither is left without the field:
    unknown stays unknown rather than becoming a guess.
    """
    requested = set(requested_bytes)
    for row in sweep_results:
        reported = round(row["message_size_mb"] * 1024 * 1024)
        candidate = reported_to_requested.get(reported)
        if candidate is None and reported in requested:
            candidate = reported
        if candidate in requested:
            row["requested_size_bytes"] = candidate


def summary_df_to_metrics(
    df: pd.DataFrame,
    iteration_df: Optional[pd.DataFrame] = None,
    measured_bandwidth_gbps: Optional[float] = None,
    *,
    congestion_frames: Optional[Mapping[str, pd.DataFrame]] = None,
) -> WorkloadMetrics:
    _validate_summary_df(df)
    if iteration_df is not None:
        _validate_iteration_df(iteration_df)
    congestion = _congestion_by_size(congestion_frames or {})

    sweep_results: list[dict[str, Any]] = []
    all_jct_s: list[float] = []
    all_bw_gbps: list[float] = []

    for size_b, size_rows in df.groupby("Data size (B)"):
        if iteration_df is not None:
            jcts = _iteration_jcts_for_size(iteration_df, int(size_b))
            bws = _iteration_bws_for_size(iteration_df, int(size_b))
            if not jcts:
                # The summary mentions this size but the iteration file
                # doesn't — better to surface that loudly than to silently
                # fall back and lose the repetitions=N expectation.
                raise ValueError(
                    f"iteration_df has no rows for Data size (B)={int(size_b)} "
                    "but the summary does; iteration data is incomplete"
                )
            # Ideals aren't strictly needed downstream; use summary's value.
            ideals = [float(v) for v in size_rows["Ideal (%)"]]
        else:
            jcts = [float(v) / 1000.0 for v in size_rows["Collective Time (ms)"]]
            # GB/s (gigaBytes/s) → Gbps (gigabits/s); see _iteration_bws_for_size.
            bws = [float(v) * 8 for v in size_rows["Busbw (GB/s)"]]
            ideals = [float(v) for v in size_rows["Ideal (%)"]]

        mean_bw = sum(bws) / len(bws)
        result: dict[str, Any] = {
            "message_size_mb": int(size_b) / (1024 * 1024),
            "repetitions": len(jcts),
            # Canonical fabricgym sweep_results shape (matches NCCL plugin).
            # See fabricgym/domain/schemas_v3.py:from_sweep_results — jct_mean
            # is hard-indexed, throughput_gbps is .get-accessed.
            "jct_mean": sum(jcts) / len(jcts),
            "jct_min": min(jcts),
            "jct_max": max(jcts),
            "jct_samples": jcts,
            "throughput_gbps": mean_bw,
            "effective_bandwidth_gbps": mean_bw,
            # DSE-specific extra: % of ideal (no-contention) bandwidth.
            "ideal_pct_mean": sum(ideals) / len(ideals),
        }
        # bandwidth_utilization_pct = mean_bw / measured_bw × 100. Both
        # operands are in Gbps here (mean_bw has been converted from DSE's
        # native GB/s above), matching how NCCL populates this field. The
        # topology object isn't visible inside the parser, so the runner
        # threads topology.measured_bandwidth_gbps through. When absent,
        # the field stays out of the manifest (downstream renders "—").
        if measured_bandwidth_gbps is not None and measured_bandwidth_gbps > 0:
            result["bandwidth_utilization_pct"] = mean_bw / measured_bandwidth_gbps * 100
        result.update(congestion.get(int(size_b), {}))
        _attach_sample_statistics(result, jcts)
        sweep_results.append(result)
        all_jct_s.extend(jcts)
        all_bw_gbps.extend(bws)

    if not all_jct_s:
        raise ValueError(
            "Summary DataFrame contained no usable rows after grouping by data size; "
            "trial may have produced an empty result"
        )
    if any(jct <= 0 for jct in all_jct_s):
        raise ValueError(
            "Summary DataFrame contains non-positive Collective Time (ms) values; "
            "DSE reported a zero or negative trial time"
        )

    return WorkloadMetrics(
        jct_seconds=sum(all_jct_s) / len(all_jct_s),
        throughput_gbps=sum(all_bw_gbps) / len(all_bw_gbps),
        fct_samples=all_jct_s,
        sweep_results=sweep_results,
    )
