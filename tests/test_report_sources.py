"""The collective sweep report's sources: their builders and declarations.

The builder tests are fabricgym core's canonical-table tests for these three
tables, copied when the report moved to this plugin. The needs are now
keyed by kaidcb's own role names, and the NCCL guard's two tests are gone
with the guard (D11).
"""

import math

import numpy as np
import pandas as pd
import pytest
from fabricgym.reporting import Need, RunDataLoader, generate

from fabricgym_kaidcb import _report_sources
from fabricgym_kaidcb._report import REPORT
from fabricgym_kaidcb._report_sources import (
    DEFAULT_WARMUP_ITERATIONS,
    SOURCES,
    TABLE_COLUMNS,
    build_fct_samples,
    build_iteration_samples,
    build_sweep_summary,
    busbw_factor,
)
from fabricgym_kaidcb._reporting import CONGESTION_TOTALS, NAMESPACE, PROTOCOL_OVERHEAD
from tests.html_tables import column, tables_under
from tests.report_registries import registries
from tests.runs import kaidcb_run, stored_run

pytestmark = pytest.mark.unit


def make_manifest(sweep_results=None, **overrides):
    manifest = {
        "topology": {"name": "clos-4h", "type": "clos", "measured_bandwidth_gbps": 100.0},
        "workload": {"kind": "nccl", "repetitions": 20},
        "metrics": {"type": "sweep", "sweep_results": sweep_results or []},
    }
    manifest.update(overrides)
    return manifest


def _complete(row: dict) -> dict:
    """A sweep row with the fields core requires of one, for a stored run."""
    samples = row.get("jct_samples") or []
    mean = row.get("jct_mean") or (sum(samples) / len(samples) if samples else 1.0)
    return {
        "repetitions": 5,
        "jct_mean": mean,
        "jct_min": min(samples, default=mean),
        "jct_max": max(samples, default=mean),
        **row,
    }


def _stored_loader(tmp_path, sweep, *, hosts: int | None = None, **trial) -> RunDataLoader:
    """The loader of a kaidcb run core wrote for ``sweep``, on ``hosts`` host endpoints."""
    nodes = [{"name": f"host{i}", "role": "host", "tier": 0} for i in range(hosts or 0)]
    topology = {"nodes": [*nodes, {"name": "leaf1", "role": "leaf", "tier": 1}], "links": []}
    run = kaidcb_run(tmp_path, "run", sweep=[_complete(r) for r in sweep], **trial)
    return stored_run(run, topology_artifact=topology if hosts else None).loader


SWEEP = [
    {
        "message_size_mb": 128.0,
        "effective_bandwidth_gbps": 80.0,
        "jct_mean": 0.10,
        "jct_min": 0.09,
        "jct_max": 0.12,
        "jct_cv_pct": 2.0,
        "ci_95_lower": 0.095,
        "ci_95_upper": 0.105,
        "bandwidth_utilization_pct": 80.0,
        "repetitions": 20,
        "jct_samples": [0.12, 0.10, 0.10, 0.10, 0.09],
    },
    {
        "message_size_mb": 1024.0,
        "effective_bandwidth_gbps": 90.0,
        "jct_mean": 0.80,
        "jct_min": 0.78,
        "jct_max": 0.84,
        "jct_cv_pct": 1.0,
        "ci_95_lower": 0.79,
        "ci_95_upper": 0.81,
        "bandwidth_utilization_pct": 90.0,
        "repetitions": 20,
        "jct_samples": [0.84, 0.80, 0.80, 0.79, 0.78],
    },
]


def test_sweep_summary_columns_and_values():
    loader = RunDataLoader.from_manifest(make_manifest(SWEEP))
    df = build_sweep_summary(loader)
    assert list(df.columns) == TABLE_COLUMNS["sweep_summary"]
    assert len(df) == 2
    assert df["fabric"].unique().tolist() == ["clos-4h"]
    assert df["data_size_label"].tolist() == ["128 MB", "1 GB"]
    assert df["message_size_bytes"].tolist() == [128 * 1024 * 1024, 1024 * 1024 * 1024]
    row = df[df["message_size_mb"] == 128.0].iloc[0]
    assert row["effective_bandwidth_gbps"] == 80.0
    # jct_p50: median of jct_samples when no jct_median stored
    assert row["jct_p50"] == pytest.approx(0.10)
    # FCT aggregates from samples
    assert row["fct_min"] == pytest.approx(0.09)
    assert row["fct_avg"] == pytest.approx(np.mean([0.12, 0.10, 0.10, 0.10, 0.09]))
    assert row["fct_max"] == pytest.approx(0.12)
    assert row["fct_max_min_ratio"] == pytest.approx(0.12 / 0.09)
    assert row["jct_ci_lower"] == pytest.approx(0.095)
    assert row["iteration_count"] == 20


def test_sweep_summary_falls_back_to_stored_scalars_without_samples():
    sweep = [dict(SWEEP[0])]
    del sweep[0]["jct_samples"]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_sweep_summary(loader)
    row = df.iloc[0]
    assert row["fct_min"] == pytest.approx(0.09)  # from jct_min
    assert row["jct_p50"] == pytest.approx(0.10)  # falls back to jct_mean


def test_sweep_summary_none_when_no_sweep():
    loader = RunDataLoader.from_manifest(make_manifest([]))
    assert build_sweep_summary(loader) is None


def _overhead_frame(h: float) -> pd.DataFrame:
    """A ``protocol_overhead``-shaped frame carrying the factor H."""
    return pd.DataFrame({"protocol_overhead": [h]})


def _congestion_frame(totals: dict[int, float]) -> pd.DataFrame:
    """A ``congestion_totals``-shaped frame: one summed row per byte count."""
    return pd.DataFrame(
        {
            "message_size_bytes": list(totals),
            "frames_retx": list(totals.values()),
            "ecn_ce_rx": [0.0] * len(totals),
            "pfc_rx": [0.0] * len(totals),
        }
    )


def test_sweep_summary_protocol_overhead_null_without_a_provider():
    # Nothing fills the protocol_overhead role, so H is not derivable and
    # the Summary Table renders an em dash. The builder gets the loader
    # alone, so no need is satisfied at all -- the strongest form of absent.
    df = build_sweep_summary(RunDataLoader.from_manifest(make_manifest(SWEEP)))
    assert df["protocol_overhead"].isna().all()


def test_sweep_summary_total_data_fallback_includes_protocol_overhead(tmp_path):
    # Total Data: (N-1) * M * H. SWEEP rows carry no
    # total_data_transferred_bytes, so the fallback path is exercised. H
    # arrives through the protocol_overhead need; deriving it is the
    # provider's job, applying it is core's.

    loader = _stored_loader(tmp_path, SWEEP, hosts=4)
    h = 4158 / 4096
    df = build_sweep_summary(loader, needed={PROTOCOL_OVERHEAD: _overhead_frame(h)})
    assert df is not None
    expected = 3 * 128.0 * 1024 * 1024 / 1e9 * h
    assert df["total_data_gb"].iloc[0] == pytest.approx(expected)


def test_sweep_summary_total_payload_excludes_overhead(tmp_path):
    # total_payload_gb is the application-level (N-1) * M; total_data_gb is
    # the methodology's wire-level Total Payload * H.

    loader = _stored_loader(tmp_path, SWEEP, hosts=4)
    h = 4158 / 4096
    df = build_sweep_summary(loader, needed={PROTOCOL_OVERHEAD: _overhead_frame(h)})
    assert df is not None
    payload = 3 * 128.0 * 1024 * 1024 / 1e9
    assert df["total_payload_gb"].iloc[0] == pytest.approx(payload)
    assert df["total_data_gb"].iloc[0] == pytest.approx(payload * h)


def test_sweep_summary_total_data_keeps_the_payload_when_h_is_unknown(tmp_path):
    # An unknown H must not poison total_data_gb with NaN -- the unscaled
    # payload is the honest value when no provider filled the role.

    loader = _stored_loader(tmp_path, SWEEP, hosts=4)
    df = build_sweep_summary(loader)
    assert df is not None
    payload = 3 * 128.0 * 1024 * 1024 / 1e9
    assert df["total_data_gb"].iloc[0] == pytest.approx(payload)


def test_sweep_summary_total_payload_from_stored_bytes():
    sweep = [dict(SWEEP[0], total_data_transferred_bytes=2_000_000_000)]
    df = build_sweep_summary(RunDataLoader.from_manifest(make_manifest(sweep)))
    assert df["total_payload_gb"].iloc[0] == pytest.approx(2.0)
    assert df["total_data_gb"].iloc[0] == pytest.approx(2.0)  # H unknown -> unscaled


def test_sweep_summary_total_data_fallback_unscaled_when_h_unknown(tmp_path):
    # Without a recorded MTU, H is unknown (NaN); the fallback keeps the
    # historical (N-1) * M rather than poisoning total_data_gb with NaN.
    loader = _stored_loader(tmp_path, SWEEP, hosts=4)
    df = build_sweep_summary(loader)
    expected = 3 * 128.0 * 1024 * 1024 / 1e9
    assert df["total_data_gb"].iloc[0] == pytest.approx(expected)


def test_iteration_samples_derivations(tmp_path):
    # Ten warm-up iterations (the default, which a kaidcb run never overrides),
    # then three steady ones.
    samples = [0.20, 0.15, *[0.12] * 8, *[0.10] * 3]
    sweep = [
        {
            "message_size_mb": 128.0,
            "effective_bandwidth_gbps": 80.0,
            "bandwidth_utilization_pct": 80.0,
            "jct_samples": samples,
        }
    ]
    loader = _stored_loader(tmp_path, sweep)
    df = build_iteration_samples(loader)
    assert list(df.columns) == TABLE_COLUMNS["iteration_samples"]
    assert df["iteration"].tolist() == list(range(1, 14))
    # start_time_ms is the cumulative sum of preceding JCTs (seconds -> ms)
    assert df["start_time_ms"].iloc[:4].tolist() == pytest.approx([0.0, 200.0, 350.0, 470.0])
    assert df["is_warmup"].tolist() == [True] * 10 + [False] * 3
    # per-iteration bandwidth scales the stored value by mean(jct)/jct_i
    mean_jct = np.mean(samples)
    assert df["effective_bandwidth_gbps"].iloc[0] == pytest.approx(80.0 * mean_jct / 0.20)
    # per-iteration utilization scales the stored per-size value identically
    assert df["bandwidth_utilization_pct"].iloc[0] == pytest.approx(80.0 * mean_jct / 0.20)
    # deviation measured against the steady-state mean (excluding warm-up)
    steady_mean = np.mean([1 / 0.10] * 3)
    assert df["pct_deviation_from_steady"].iloc[2] == pytest.approx(
        ((1 / 0.12) / steady_mean - 1.0) * 100.0
    )


def test_iteration_samples_start_time_is_sequential_across_sizes():
    """Sizes run one after another, so the elapsed clock carries across
    sweep points instead of restarting at 0 for each size."""
    sweep = [
        {"message_size_mb": 128.0, "jct_samples": [0.20, 0.10, 0.10]},
        {"message_size_mb": 1024.0, "jct_samples": [0.50, 0.50, 0.50]},
    ]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_iteration_samples(loader)
    first = df[df["message_size_mb"] == 128.0]["start_time_ms"].tolist()
    second = df[df["message_size_mb"] == 1024.0]["start_time_ms"].tolist()
    assert first == pytest.approx([0.0, 200.0, 300.0])
    # 128 MB finished at 400 ms; 1 GB starts there, not at 0
    assert second == pytest.approx([400.0, 900.0, 1400.0])


def test_iteration_samples_offers_per_size_relative_start_time():
    """start_time_in_size_ms restarts at 0 for every message size, so a
    config can overlay sizes on a shared relative time axis instead of the
    sequential run clock in start_time_ms."""
    sweep = [
        {"message_size_mb": 128.0, "jct_samples": [0.20, 0.10, 0.10]},
        {"message_size_mb": 1024.0, "jct_samples": [0.50, 0.50, 0.50]},
    ]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_iteration_samples(loader)
    first = df[df["message_size_mb"] == 128.0]["start_time_in_size_ms"].tolist()
    second = df[df["message_size_mb"] == 1024.0]["start_time_in_size_ms"].tolist()
    assert first == pytest.approx([0.0, 200.0, 300.0])
    assert second == pytest.approx([0.0, 500.0, 1000.0])


def test_iteration_samples_size_labels_are_ordered_by_size():
    """data_size_label is an ordered categorical keyed by numeric size, so
    groupby/legend order is 128 MB < 1 GB < 2 GB rather than lexical."""
    sweep = [
        {"message_size_mb": 1024.0, "jct_samples": [0.5, 0.5, 0.5]},
        {"message_size_mb": 128.0, "jct_samples": [0.2, 0.2, 0.2]},
        {"message_size_mb": 2048.0, "jct_samples": [1.0, 1.0, 1.0]},
    ]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_iteration_samples(loader)
    assert df["data_size_label"].cat.ordered
    assert list(df["data_size_label"].cat.categories) == ["128 MB", "1 GB", "2 GB"]


def test_iteration_samples_aggregate_bandwidth_scales_per_port_by_host_count(tmp_path):
    """aggregate_bandwidth_gbps = per-port effective bandwidth x number of
    host endpoints, taken from the topology artifact's role-tagged nodes."""
    sweep = [
        {"message_size_mb": 128.0, "effective_bandwidth_gbps": 80.0, "jct_samples": [0.2, 0.2, 0.2]}
    ]
    loader = _stored_loader(tmp_path, sweep, hosts=4)
    df = build_iteration_samples(loader)
    expected = (df["effective_bandwidth_gbps"] * 4).tolist()
    assert df["aggregate_bandwidth_gbps"].tolist() == pytest.approx(expected)


def test_iteration_samples_aggregate_bandwidth_nan_without_topology_artifact():
    sweep = [
        {"message_size_mb": 128.0, "effective_bandwidth_gbps": 80.0, "jct_samples": [0.2, 0.2, 0.2]}
    ]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_iteration_samples(loader)
    assert df["aggregate_bandwidth_gbps"].isna().all()


def test_iteration_samples_default_warmup_is_10():
    sweep = [{"message_size_mb": 128.0, "jct_samples": [0.1] * 12}]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_iteration_samples(loader)
    assert df["is_warmup"].sum() == 10


def test_iteration_samples_none_without_samples():
    sweep = [{"message_size_mb": 128.0, "jct_mean": 0.1}]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    assert build_iteration_samples(loader) is None


def test_fct_samples_long_form_with_largest_flag():
    sweep = [
        {"message_size_mb": 128.0, "jct_samples": [0.1, 0.2]},
        {"message_size_mb": 1024.0, "fct_samples": [0.8, 0.9, 1.0]},
    ]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_fct_samples(loader)
    assert list(df.columns) == TABLE_COLUMNS["fct_samples"]
    assert len(df) == 5
    largest = df[df["is_largest_size"]]
    assert largest["data_size_label"].unique().tolist() == ["1 GB"]
    assert largest["fct_s"].tolist() == [0.8, 0.9, 1.0]


def test_fct_samples_falls_back_to_global_metrics_block():
    manifest = make_manifest([{"message_size_mb": 128.0}])
    manifest["metrics"]["fct_samples"] = [0.5, 0.6]
    loader = RunDataLoader.from_manifest(manifest)
    df = build_fct_samples(loader)
    assert df["fct_s"].tolist() == [0.5, 0.6]
    assert df["is_largest_size"].all()
    assert df["data_size_label"].unique().tolist() == ["128 MB"]


def test_fct_samples_none_without_any_samples():
    loader = RunDataLoader.from_manifest(make_manifest([]))
    assert build_fct_samples(loader) is None


def test_iteration_samples_short_run_uses_all_samples_for_steady_mean():
    # 3 samples with the default warm-up of 10: steady mean falls back to
    # all samples, and every iteration is flagged warm-up.
    sweep = [{"message_size_mb": 128.0, "jct_samples": [0.2, 0.1, 0.1]}]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_iteration_samples(loader)
    bw_rel = [1 / 0.2, 1 / 0.1, 1 / 0.1]
    steady_mean = np.mean(bw_rel)
    assert df["pct_deviation_from_steady"].iloc[0] == pytest.approx(
        (bw_rel[0] / steady_mean - 1.0) * 100.0
    )
    assert df["is_warmup"].all()


def test_iteration_samples_skips_sizes_with_nonpositive_jct():
    sweep = [
        {"message_size_mb": 128.0, "jct_samples": [0.1, 0.0, 0.1]},
        {"message_size_mb": 1024.0, "jct_samples": [0.8, 0.8, 0.8]},
    ]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    df = build_iteration_samples(loader)
    assert df["data_size_label"].unique().tolist() == ["1 GB"]


def test_sweep_summary_prefers_fct_samples_over_jct_samples():
    sweep = [
        {
            "message_size_mb": 128.0,
            "fct_samples": [0.5, 0.6],
            "jct_samples": [0.1, 0.2],
            "jct_mean": 0.15,
        }
    ]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    row = build_sweep_summary(loader).iloc[0]
    assert row["fct_min"] == pytest.approx(0.5)
    assert row["fct_max"] == pytest.approx(0.6)


def test_sweep_summary_zero_min_yields_nan_ratio():
    sweep = [{"message_size_mb": 128.0, "fct_samples": [0.0, 0.6]}]
    loader = RunDataLoader.from_manifest(make_manifest(sweep))
    row = build_sweep_summary(loader).iloc[0]
    assert np.isnan(row["fct_max_min_ratio"])


def test_sweep_summary_busbw_and_endpoints(tmp_path):
    """endpoint_count and avg_busbw_gbyte_s are derived from topology + collective."""
    import math

    sweep = [
        {
            "message_size_mb": 1024,
            "repetitions": 5,
            "jct_mean": 2.0,
            "effective_bandwidth_gbps": 70.0,
            "bandwidth_utilization_pct": 70.0,
        }
    ]
    loader = _stored_loader(
        tmp_path, sweep, hosts=4, collective_algorithm="ALGO_ALL_TO_ALL_PARALLEL"
    )

    df = build_sweep_summary(loader)
    assert df is not None
    row = df.iloc[0]
    assert row["endpoint_count"] == 4
    # algbw = (1024 * 1024 * 1024 bytes / 1e9 GB) / 2.0 s
    # busbw_factor all_to_all, N=4 => (4-1)/4 = 0.75
    m_gb = 1024 * 1024 * 1024 / 1e9
    expected = (m_gb / 2.0) * 0.75
    assert math.isclose(row["avg_busbw_gbyte_s"], expected, rel_tol=1e-6)


def test_sweep_summary_busbw_allreduce(tmp_path):
    """All-Reduce ring collective uses 2*(n-1)/n factor."""
    import math

    sweep = [
        {
            "message_size_mb": 1024,
            "repetitions": 5,
            "jct_mean": 2.0,
            "effective_bandwidth_gbps": 70.0,
            "bandwidth_utilization_pct": 70.0,
        }
    ]
    loader = _stored_loader(
        tmp_path, sweep, hosts=4, collective_algorithm="ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING"
    )

    df = build_sweep_summary(loader)
    assert df is not None
    row = df.iloc[0]
    # busbw_factor all_reduce, N=4 => 2*(4-1)/4 = 1.5
    m_gb = 1024 * 1024 * 1024 / 1e9
    expected = (m_gb / 2.0) * 1.5
    assert math.isclose(row["avg_busbw_gbyte_s"], expected, rel_tol=1e-6)


def test_sweep_summary_busbw_nan_without_topology(tmp_path):
    """avg_busbw_gbyte_s is NaN when no topology artifact provides host count."""
    sweep = [
        {
            "message_size_mb": 1024,
            "repetitions": 5,
            "jct_mean": 2.0,
            "effective_bandwidth_gbps": 70.0,
            "bandwidth_utilization_pct": 70.0,
        }
    ]
    loader = _stored_loader(tmp_path, sweep, collective_algorithm="ALGO_ALL_TO_ALL_PARALLEL")
    df = build_sweep_summary(loader)
    assert df is not None
    row = df.iloc[0]
    assert np.isnan(row["avg_busbw_gbyte_s"])
    assert np.isnan(row["protocol_overhead"])


def _loader_at(tmp_path, manifest: dict) -> RunDataLoader:
    """Construct a RunDataLoader rooted at tmp_path with the given manifest dict."""
    return RunDataLoader.from_manifest(manifest, run_path=tmp_path)


def test_sweep_summary_congestion_null_without_a_provider(tmp_path):
    """Nothing fills congestion_totals, so those columns come back null.

    The declared need is optional with ``on_missing="null_columns"``, so a
    run no traffic generator produced still yields its sweep rows -- with
    the three congestion columns null, which the Summary Table renders as
    an em dash.
    """

    loader = _loader_at(
        tmp_path,
        manifest={
            "topology": {"name": "clos-4h", "type": "clos", "measured_bandwidth_gbps": 100.0},
            "workload": {"repetitions": 5},
            "metrics": {
                "type": "sweep",
                "sweep_results": [
                    {
                        "message_size_mb": 128,
                        "repetitions": 5,
                        "jct_mean": 1.0,
                        "effective_bandwidth_gbps": 80.0,
                        "bandwidth_utilization_pct": 80.0,
                    }
                ],
            },
        },
    )
    df = build_sweep_summary(loader)
    assert df is not None
    row = df.iloc[0]
    assert np.isnan(row["frames_retx"])
    assert np.isnan(row["ecn_ce_rx"])
    assert np.isnan(row["pfc_rx"])


def test_sweep_summary_joins_congestion_totals_on_the_exact_byte_count(tmp_path):
    """Each size takes its own provided total; a size the provider never
    reported stays null rather than borrowing a neighbour's.

    The join key is the integer byte count, not the derived float
    ``message_size_mb``, so a non-power-of-two size lands exactly too --
    which is why 100 MB is one of the sizes here.
    """

    sizes_mb = [128.0, 100.0, 1024.0]
    loader = _loader_at(
        tmp_path,
        manifest={
            "topology": {"name": "clos-4h", "type": "clos", "measured_bandwidth_gbps": 100.0},
            "workload": {"repetitions": 5},
            "metrics": {
                "type": "sweep",
                "sweep_results": [
                    {
                        "message_size_mb": mb,
                        "repetitions": 5,
                        "jct_mean": 1.0,
                        "effective_bandwidth_gbps": 80.0,
                        "bandwidth_utilization_pct": 80.0,
                    }
                    for mb in sizes_mb
                ],
            },
        },
    )
    # The 1 GB size is deliberately absent from the provided totals.
    provided = {int(128.0 * 1024 * 1024): 6.0, int(100.0 * 1024 * 1024): 10.0}
    df = build_sweep_summary(loader, needed={CONGESTION_TOTALS: _congestion_frame(provided)})
    assert df is not None

    by_size = df.set_index("message_size_mb")["frames_retx"]
    assert by_size[128.0] == 6.0
    assert by_size[100.0] == 10.0
    assert np.isnan(by_size[1024.0])


def test_sweep_summary_sums_a_provider_reporting_one_row_per_trial(tmp_path):
    """The role contract is one summed row per size, but a provider that
    reports per-trial rows must still total correctly rather than have one
    row silently win."""

    size_bytes = int(128.0 * 1024 * 1024)
    loader = _loader_at(
        tmp_path,
        manifest={
            "topology": {"name": "clos-4h", "type": "clos", "measured_bandwidth_gbps": 100.0},
            "workload": {"repetitions": 5},
            "metrics": {
                "type": "sweep",
                "sweep_results": [
                    {
                        "message_size_mb": 128,
                        "repetitions": 5,
                        "jct_mean": 1.0,
                        "effective_bandwidth_gbps": 80.0,
                        "bandwidth_utilization_pct": 80.0,
                    }
                ],
            },
        },
    )
    per_trial = pd.DataFrame(
        {
            "message_size_bytes": [size_bytes, size_bytes],
            "frames_retx": [2.0, 4.0],
            "ecn_ce_rx": [7.0, 3.0],
            "pfc_rx": [1.0, 5.0],
        }
    )
    df = build_sweep_summary(loader, needed={CONGESTION_TOTALS: per_trial})
    assert df is not None
    row = df.iloc[0]
    assert row["frames_retx"] == 6.0
    assert row["ecn_ce_rx"] == 10.0
    assert row["pfc_rx"] == 6.0


# --- busbw_factor and the warm-up default ------------------------------------


@pytest.mark.parametrize(
    ("collective", "n", "expected"),
    [
        ("ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING", 4, 1.5),
        ("ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING", 4, 1.5),
        ("ALGO_ALL_GATHER_RING", 4, 0.75),
        ("ALGO_REDUCE_SCATTER_RING", 4, 0.75),
        ("ALGO_ALL_TO_ALL_PARALLEL", 4, 0.75),
        ("all_reduce", 4, 1.5),
        ("ring_allreduce", 4, 1.5),
        ("AllReduce", 8, 2.0 * 7 / 8),
        ("all_to_all", 4, 0.75),
        (None, 4, 0.75),
        ("", 2, 0.5),
    ],
)
def test_busbw_factor_by_collective(collective, n, expected):
    assert busbw_factor(collective, n) == pytest.approx(expected)


@pytest.mark.parametrize("n", [None, 0, 1])
def test_busbw_factor_is_nan_below_two_endpoints(n):
    assert math.isnan(busbw_factor("all_reduce", n))


def test_a_run_with_no_measured_bandwidth_falls_back_to_throughput(tmp_path):
    """Core writes ``effective_bandwidth_gbps: null`` for an unmeasured size, so the
    older ``throughput_gbps`` is read through a present-but-null key."""
    sweep = [{"message_size_mb": 128.0, "throughput_gbps": 60.0, "jct_samples": [0.2, 0.2, 0.2]}]
    loader = _stored_loader(tmp_path, sweep)
    assert loader.manifest()["metrics"]["sweep_results"][0]["effective_bandwidth_gbps"] is None
    assert build_iteration_samples(loader)["effective_bandwidth_gbps"].tolist() == pytest.approx(
        [60.0] * 3
    )
    assert build_sweep_summary(loader)["effective_bandwidth_gbps"].tolist() == [60.0]


def test_every_run_uses_the_default_warmup(tmp_path):
    """A kaidcb run records no warm-up count, so the default marks the warm-up."""
    sweep = [{"message_size_mb": 128.0, "jct_samples": [0.1] * 12}]
    df = build_iteration_samples(_stored_loader(tmp_path, sweep))
    assert df["is_warmup"].sum() == DEFAULT_WARMUP_ITERATIONS


# --- the declarations ---------------------------------------------------------


# `SWEEP` above is a sample sweep, so the handles are read off the module.
SWEEP_HANDLE = _report_sources.SWEEP
ITER_HANDLE = _report_sources.ITER
FCT_HANDLE = _report_sources.FCT


def test_the_three_sources_are_published_under_the_namespace():
    assert [spec.name for spec in SOURCES] == [
        f"{NAMESPACE}.sweep_summary",
        f"{NAMESPACE}.iteration_samples",
        f"{NAMESPACE}.fct_samples",
    ]
    assert [SWEEP_HANDLE, ITER_HANDLE, FCT_HANDLE] == [spec.name for spec in SOURCES]


def test_each_handle_names_exactly_its_builders_columns():
    assert list(SWEEP_HANDLE.columns) == TABLE_COLUMNS["sweep_summary"]
    assert list(ITER_HANDLE.columns) == TABLE_COLUMNS["iteration_samples"]
    assert list(FCT_HANDLE.columns) == TABLE_COLUMNS["fct_samples"]


def test_the_summary_needs_kaidcbs_roles_by_name_and_optionally():
    """D9: the needs name kaidcb's roles; neither stops the summary building."""
    (summary,) = (spec for spec in SOURCES if spec.name == SWEEP_HANDLE)
    assert summary.needs == [
        Need(name=CONGESTION_TOTALS, optional=True, on_missing="null_columns"),
        Need(name=PROTOCOL_OVERHEAD, optional=True, on_missing="null_columns"),
    ]
    assert all(not spec.needs for spec in SOURCES if spec.name != SWEEP_HANDLE)


def test_no_congestion_provider_leaves_columns_null(sample_run, tmp_path):
    """kaidcb's own congestion provider is installed but the run recorded no
    DSE artifact it reads: the summary still renders, its congestion columns
    an em dash, rather than the source or the report failing."""
    result = generate(REPORT, [sample_run], output_dir=tmp_path, **registries(providers=True))
    [table] = tables_under(result.html_path.read_text(), "Summary Table")
    for label in ("PFC Rx", "ECN CE Rx", "Frames ReTx"):
        assert column(table, label) == ["—", "—", "—"]
    assert column(table, "Iterations") == ["5", "5", "5"]
