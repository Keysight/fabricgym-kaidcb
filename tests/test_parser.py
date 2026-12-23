"""Unit tests for summary DataFrame → WorkloadMetrics conversion."""

from __future__ import annotations

import pandas as pd
import pytest
from structlog.testing import capture_logs

from fabricgym_kaidcb._parser import summary_df_to_metrics


def test_summary_df_to_metrics_groups_by_size():
    df = pd.DataFrame(
        {
            "Data size (B)": [1048576, 1048576, 10485760],
            "Collective Time (ms)": [10.0, 12.0, 100.0],
            "Busbw (GB/s)": [100.0, 98.0, 99.0],
            "Ideal (%)": [95.0, 93.0, 94.0],
        }
    )
    metrics = summary_df_to_metrics(df)
    assert len(metrics.sweep_results) == 2
    assert metrics.sweep_results[0]["repetitions"] == 2
    assert metrics.sweep_results[1]["repetitions"] == 1
    # 1 MiB = 1.0 MB in our scheme
    assert metrics.sweep_results[0]["message_size_mb"] == 1.0
    # mean jct for size 1048576: (10 + 12) / 2 / 1000 = 0.011 s
    assert metrics.sweep_results[0]["jct_mean"] == pytest.approx(0.011)
    assert metrics.sweep_results[0]["jct_min"] == pytest.approx(0.010)
    assert metrics.sweep_results[0]["jct_max"] == pytest.approx(0.012)
    # DSE reports Busbw in gigabytes/s; fabricgym's throughput_gbps is gigabits/s.
    # Mean Busbw of (100 + 98) / 2 = 99 GB/s → 99 * 8 = 792 Gbps.
    assert metrics.sweep_results[0]["throughput_gbps"] == pytest.approx(792.0)
    assert metrics.sweep_results[0]["effective_bandwidth_gbps"] == pytest.approx(792.0)


def test_summary_df_rejects_missing_columns():
    df = pd.DataFrame({"Data size (B)": [1], "Wrong Column": [2]})
    with pytest.raises(ValueError, match="missing expected columns"):
        summary_df_to_metrics(df)


def test_summary_df_rejects_empty():
    with pytest.raises(ValueError, match="empty"):
        summary_df_to_metrics(pd.DataFrame())


def test_summary_df_rejects_zero_collective_time():
    df = pd.DataFrame(
        {
            "Data size (B)": [1048576],
            "Collective Time (ms)": [0.0],
            "Busbw (GB/s)": [100.0],
            "Ideal (%)": [95.0],
        }
    )
    with pytest.raises(ValueError, match="non-positive Collective Time"):
        summary_df_to_metrics(df)


def test_summary_df_rejects_all_nan_size_groups():
    """Pandas groupby drops NaN keys; a DataFrame with NaN-only sizes yields zero groups."""
    df = pd.DataFrame(
        {
            "Data size (B)": [float("nan"), float("nan")],
            "Collective Time (ms)": [10.0, 12.0],
            "Busbw (GB/s)": [100.0, 98.0],
            "Ideal (%)": [95.0, 93.0],
        }
    )
    with pytest.raises(ValueError, match="no usable rows after grouping"):
        summary_df_to_metrics(df)


# --- iteration-aware path -------------------------------------------------
# DSE collapses its internal `iterations` loop to one row per data size in the
# summary file, so without the per-iteration DataFrame the sweep_results in
# the manifest carry `repetitions: 1` regardless of how many iterations DSE
# actually ran. That propagates into the RFC compliance check, which fails
# any run with < 5 reps even when DSE ran 20. When iteration_df is provided
# the parser should populate per-iteration samples and computed statistics.


def _summary_one_size_one_row() -> pd.DataFrame:
    """DSE's summary view: aggregated to a single row per size."""
    return pd.DataFrame(
        {
            "Data size (B)": [1048576],
            "Collective Time (ms)": [11.0],  # mean of 10, 12
            "Busbw (GB/s)": [99.0],
            "Ideal (%)": [94.0],
        }
    )


def _iteration_one_size_two_iters() -> pd.DataFrame:
    """DSE's iteration view for the same size: one row per internal iteration."""
    return pd.DataFrame(
        {
            "Data size (B)": [1048576, 1048576],
            "Iteration": [1, 2],
            "Collective Completion Time (ms)": [10.0, 12.0],
            "Busbw (GB/s)": [100.0, 98.0],
            "Ideal (%)": [95.0, 93.0],
        }
    )


def test_iteration_df_populates_per_iteration_samples():
    metrics = summary_df_to_metrics(
        _summary_one_size_one_row(),
        iteration_df=_iteration_one_size_two_iters(),
    )
    assert len(metrics.sweep_results) == 1
    sr = metrics.sweep_results[0]
    # repetitions reflects the iteration count, not the summary's collapsed 1.
    assert sr["repetitions"] == 2
    # jct_samples carries every iteration's Collective Completion Time, in seconds.
    assert sr["jct_samples"] == pytest.approx([0.010, 0.012])
    assert sr["jct_mean"] == pytest.approx(0.011)
    assert sr["jct_min"] == pytest.approx(0.010)
    assert sr["jct_max"] == pytest.approx(0.012)


def test_iteration_df_populates_statistical_fields():
    metrics = summary_df_to_metrics(
        _summary_one_size_one_row(),
        iteration_df=_iteration_one_size_two_iters(),
    )
    sr = metrics.sweep_results[0]
    # With n >= 2, the std/cv/ci_95/median etc. fields are real numbers
    # (NCCL pattern: calculate_repeatability_metrics from fabricgym.analysis).
    assert sr["jct_std"] > 0  # 10ms vs 12ms — non-zero spread
    assert sr["jct_cv_pct"] > 0
    assert sr["ci_95_lower"] is not None
    assert sr["ci_95_upper"] is not None
    assert sr["ci_95_lower"] <= sr["jct_mean"] <= sr["ci_95_upper"]
    assert sr["jct_median"] == pytest.approx(0.011)
    assert sr["passes_repeatability"] in (True, False)
    assert sr["outlier_count"] is not None
    assert sr["data_quality"] is not None


def test_iteration_df_groups_per_size():
    # Two sizes, three iterations the first, two the second.
    iteration_df = pd.DataFrame(
        {
            "Data size (B)": [1048576, 1048576, 1048576, 10485760, 10485760],
            "Iteration": [1, 2, 3, 1, 2],
            "Collective Completion Time (ms)": [10.0, 12.0, 11.0, 100.0, 110.0],
            "Busbw (GB/s)": [100.0, 98.0, 99.0, 99.0, 97.0],
            "Ideal (%)": [95.0, 93.0, 94.0, 94.0, 92.0],
        }
    )
    summary_df = pd.DataFrame(
        {
            "Data size (B)": [1048576, 10485760],
            "Collective Time (ms)": [11.0, 105.0],
            "Busbw (GB/s)": [99.0, 98.0],
            "Ideal (%)": [94.0, 93.0],
        }
    )
    metrics = summary_df_to_metrics(summary_df, iteration_df=iteration_df)
    assert len(metrics.sweep_results) == 2
    assert metrics.sweep_results[0]["repetitions"] == 3
    assert metrics.sweep_results[1]["repetitions"] == 2


def test_measured_bandwidth_populates_utilization_pct():
    """When the runner threads topology.measured_bandwidth_gbps through,
    each sweep_results entry carries bandwidth_utilization_pct (busbw /
    measured_bw × 100). Mirrors the NCCL plugin's behaviour so the
    report's 4.1.4 Utilization column populates for kaidcb runs too."""
    df = pd.DataFrame(
        {
            "Data size (B)": [1048576, 10485760],
            "Collective Time (ms)": [10.0, 100.0],
            # 25 GB/s = 200 Gbps and 50 GB/s = 400 Gbps; against an 800 Gbps
            # (100 GB/s) link these are cleanly 25% and 50% utilization.
            "Busbw (GB/s)": [25.0, 50.0],
            "Ideal (%)": [25.0, 50.0],
        }
    )
    metrics = summary_df_to_metrics(df, measured_bandwidth_gbps=800.0)
    assert metrics.sweep_results[0]["bandwidth_utilization_pct"] == pytest.approx(25.0)
    assert metrics.sweep_results[1]["bandwidth_utilization_pct"] == pytest.approx(50.0)


def test_no_measured_bandwidth_leaves_utilization_unset():
    """Without a topology bandwidth (e.g. an all-ixos topology where the
    iperf3 probe couldn't run and no --measured-bandwidth-gbps was passed),
    the field is omitted entirely — downstream renders "—"."""
    df = pd.DataFrame(
        {
            "Data size (B)": [1048576],
            "Collective Time (ms)": [10.0],
            "Busbw (GB/s)": [25.0],
            "Ideal (%)": [25.0],
        }
    )
    metrics = summary_df_to_metrics(df)
    assert "bandwidth_utilization_pct" not in metrics.sweep_results[0]


def test_zero_measured_bandwidth_treated_as_unset():
    """Guard against divide-by-zero if measured_bw somehow comes through
    as 0 — we leave the field unset rather than emit inf."""
    df = pd.DataFrame(
        {
            "Data size (B)": [1048576],
            "Collective Time (ms)": [10.0],
            "Busbw (GB/s)": [25.0],
            "Ideal (%)": [25.0],
        }
    )
    metrics = summary_df_to_metrics(df, measured_bandwidth_gbps=0.0)
    assert "bandwidth_utilization_pct" not in metrics.sweep_results[0]


def test_summary_df_to_metrics_groups_by_size_without_iteration_df():
    # Backward-compat: the no-iteration_df path is unchanged.
    df = pd.DataFrame(
        {
            "Data size (B)": [1048576, 1048576, 10485760],
            "Collective Time (ms)": [10.0, 12.0, 100.0],
            "Busbw (GB/s)": [100.0, 98.0, 99.0],
            "Ideal (%)": [95.0, 93.0, 94.0],
        }
    )
    metrics = summary_df_to_metrics(df)
    assert metrics.sweep_results[0]["repetitions"] == 2
    assert metrics.sweep_results[1]["repetitions"] == 1


# --- per-size congestion metrics -----------------------------------------
# Task 12: the trial can now reach congestion configs it couldn't before
# (PFC, ECN/DCQCN), so the results must show what those configs did.
# Decision 12: columns are discovered per source frame, never required —
# a missing column omits the key for that row, it never zeroes it.


def _summary_two_sizes() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Data size (B)": [1024, 2048],
            "Collective Time (ms)": [10.0, 20.0],
            "Busbw (GB/s)": [25.0, 50.0],
            "Ideal (%)": [90.0, 95.0],
        }
    )


def _qp_frame():
    return pd.DataFrame(
        {
            "Data size (B)": [1024, 1024, 2048, 2048],
            "ECN CE Rx": [1, 2, 10, 20],
            "CNP Tx": [3, 4, 30, 40],
            "Frames ReTx": [0, 0, 5, 5],
        }
    )


class TestCongestionColumns:
    def test_present_columns_are_summed_per_size(self):
        metrics = summary_df_to_metrics(
            _summary_two_sizes(), congestion_frames={"qp_metrics": _qp_frame()}
        )
        by_size = {r["message_size_mb"]: r for r in metrics.sweep_results}
        assert by_size[1024 / 1048576]["ecn_ce_rx"] == 3
        assert by_size[2048 / 1048576]["cnp_tx"] == 70

    def test_an_absent_column_is_simply_omitted(self):
        frame = _qp_frame().drop(columns=["CNP Tx"])
        metrics = summary_df_to_metrics(
            _summary_two_sizes(), congestion_frames={"qp_metrics": frame}
        )
        assert "cnp_tx" not in metrics.sweep_results[0]
        assert "ecn_ce_rx" in metrics.sweep_results[0]

    def test_an_absent_column_logs_at_debug(self):
        frame = _qp_frame().drop(columns=["CNP Tx"])
        with capture_logs() as logs:
            summary_df_to_metrics(_summary_two_sizes(), congestion_frames={"qp_metrics": frame})
        events = [
            log
            for log in logs
            if log["event"] == "kaidcb_metric_column_absent" and log["log_level"] == "debug"
        ]
        assert any(log["column"] == "CNP Tx" for log in events)

    def test_an_unlabeled_frame_contributes_nothing(self):
        """A PORT_METRICS frame whose size labels could not be restored must
        not have its whole-trial totals attributed to one size."""
        frame = pd.DataFrame({"Pause Frames Rx": [7, 8]})
        metrics = summary_df_to_metrics(
            _summary_two_sizes(), congestion_frames={"port_metrics": frame}
        )
        assert all("pfc_pause_frames_rx" not in r for r in metrics.sweep_results)

    def test_a_size_missing_from_the_congestion_frame_omits_rather_than_zeroes(self):
        frame = _qp_frame()[_qp_frame()["Data size (B)"] == 1024]
        metrics = summary_df_to_metrics(
            _summary_two_sizes(), congestion_frames={"qp_metrics": frame}
        )
        by_size = {r["message_size_mb"]: r for r in metrics.sweep_results}
        assert by_size[1024 / 1048576]["ecn_ce_rx"] == 3
        assert "ecn_ce_rx" not in by_size[2048 / 1048576]

    def test_duty_cycle_pct_is_averaged_not_summed(self):
        frame = pd.DataFrame(
            {
                "Data size (B)": [1024, 1024],
                "Duty Cycle (%)": [40.0, 60.0],
            }
        )
        metrics = summary_df_to_metrics(
            _summary_two_sizes(), congestion_frames={"datasize_breakdown": frame}
        )
        by_size = {r["message_size_mb"]: r for r in metrics.sweep_results}
        assert by_size[1024 / 1048576]["duty_cycle_pct"] == pytest.approx(50.0)

    def test_no_congestion_frames_leaves_the_rows_exactly_as_before(self):
        before = summary_df_to_metrics(_summary_two_sizes())
        after = summary_df_to_metrics(_summary_two_sizes(), congestion_frames={})
        assert before.sweep_results == after.sweep_results
