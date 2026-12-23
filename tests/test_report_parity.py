"""The report reproduces the figure data fabricgym core's report drew.

The baseline is the figure digest (trace count, per-trace kind, point
count, endpoints and a checksum over every value the trace carries) that
core's ``fabricgym.collective_sweep`` produced over these same stored runs
before the report moved here. It is copied unchanged: the move renamed the
report, its sources and its role, and must not have changed a figure.

Three run cases:

- ``plain`` -- the stored sweep run with no telemetry and no provider,
  which is what every chart's placeholder path looks like.
- ``telemetry`` -- a multi-tier run with switch-side telemetry, the only
  case in which the uplink, PFC-by-tier and queue-watermark charts have
  anything to plot at all.
- ``retx_no_provider`` -- a run carrying a congestion table that *no
  registered provider reads*, pinning the congestion columns as present
  and null (the em dash).

The runs carry ``tags.workload: kaidcb``, as this plugin's runs do; core's
copies carried no tag. The registries hold no provider for any role, as
core's did when the baseline was captured.
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest
from fabricgym.reporting import Section, generate

from fabricgym_kaidcb._report import REPORT
from tests.html_tables import column, tables_under
from tests.report_registries import registries

pytestmark = pytest.mark.unit

BASELINE = json.loads((pathlib.Path(__file__).parent / "data" / "report_baseline.json").read_text())


def _digest(run, tmp_path) -> dict:
    return generate(REPORT, [run], output_dir=tmp_path, **registries()).figure_digest


def _assert_parity(actual: dict, case: str) -> None:
    """Every baseline figure, and *only* those, with unchanged data."""
    baseline = BASELINE[case]
    assert set(actual) == set(baseline)
    for chart_id in sorted(baseline):
        assert actual[chart_id] == baseline[chart_id], f"{chart_id} changed"


def test_every_baseline_chart_still_renders_the_same_figure_data(sample_run, tmp_path):
    _assert_parity(_digest(sample_run, tmp_path), "plain")


def test_the_telemetry_charts_still_render_the_same_figure_data(telemetry_run, tmp_path):
    actual = _digest(telemetry_run, tmp_path)
    _assert_parity(actual, "telemetry")
    # Named explicitly: if these ever stop rendering, the comparison above
    # still passes on whatever is left.
    assert {
        "uplink_utilization@clos-8h",
        "pfc_statistics@clos-8h",
        "buffer_watermarks@clos-8h",
        "buffer_total_watermarks@clos-8h",
        "buffer_current_occupancy@clos-8h",
    } <= set(actual)


def test_a_run_no_provider_reads_keeps_its_congestion_columns_null(retx_run, tmp_path):
    _assert_parity(_digest(retx_run, tmp_path), "retx_no_provider")


def test_a_registered_provider_populates_the_congestion_columns(
    retx_run, tmp_path, congestion_provider
):
    """The same table, over the same run, differs only in the numbers the
    provider supplied: the cells carry the measured value, and the figure's
    checksum moves while its shape does not."""
    result = generate(REPORT, [retx_run], output_dir=tmp_path, **congestion_provider)

    # The fixture records 41 retransmitted frames for each of the three
    # swept sizes; the column's ".0f" format renders them as "41".
    [table] = tables_under(result.html_path.read_text(), "Summary Table")
    assert column(table, "Frames ReTx") == ["41", "41", "41"]

    baseline = BASELINE["retx_no_provider"]["summary_table"]
    populated = result.figure_digest["summary_table"]
    assert populated["checksums"] != baseline["checksums"]
    for unchanged in ("traces", "points", "kinds"):
        assert populated[unchanged] == baseline[unchanged]


def test_the_report_id_carries_no_experiment_numbering():
    assert REPORT.id == "keysight.kaidcb.collective_sweep"
    assert "exp1" not in REPORT.id


def test_the_compliance_banner_stays_gone(sample_run, tmp_path):
    html = generate(REPORT, [sample_run], output_dir=tmp_path, **registries()).html_path
    assert "COMPLIANT" not in html.read_text()


# ---------------------------------------------------------------------------
# Definition invariants a figure digest cannot express
# ---------------------------------------------------------------------------

DROPPED_TITLES = [
    "Absolute JCT Time Trend (P50)",
    "Bandwidth Utilization Summary",
    "Fabric Ingress Utilization",
    "Effective Bandwidth — First W Iterations",
    "Effective Bandwidth — Steady State",
]


def _charts():
    return [
        entry
        for section in REPORT.sections
        if isinstance(section, Section)
        for entry in section.charts
    ]


def test_the_latency_section_stays_per_fabric():
    """No combined latency chart exists, so none is missing from the baseline."""
    latency = next(
        section
        for section in REPORT.sections
        if isinstance(section, Section) and section.key == "latency_diagnostics"
    )
    assert latency.per_fabric is True


def test_the_dropped_charts_stay_dropped():
    assert [entry for entry in _charts() if entry.chart.title in DROPPED_TITLES] == []


def test_every_diagnostic_section_is_a_collapsible_drilldown():
    collapsible = [
        section.key
        for section in REPORT.sections
        if isinstance(section, Section) and section.collapsible
    ]
    assert collapsible == [
        "bandwidth_diagnostics",
        "latency_diagnostics",
        "fabric_health",
        "buffer_occupancy",
    ]


def test_effective_bandwidth_charts_plot_the_fabric_aggregate():
    plotted = {
        entry.id: entry.chart.y
        for entry in _charts()
        if entry.id in {"bandwidth_trend", "eff_bw_per_size"}
    }
    assert plotted == {
        "bandwidth_trend": "aggregate_bandwidth_gbps",
        "eff_bw_per_size": "aggregate_bandwidth_gbps",
    }


def test_the_bandwidth_diagnostic_opens_on_one_series_with_a_range_slider():
    entry = next(entry for entry in _charts() if entry.id == "eff_bw_per_size")
    assert entry.chart.barmode == "group"
    assert entry.chart.rangeslider is True
    assert entry.chart.default_single_series is True


def test_the_three_latency_heatmaps_share_one_colour_range():
    from fabricgym.reporting import HeatmapSpec

    heatmaps = [
        entry.chart
        for entry in _charts()
        if isinstance(entry.chart, HeatmapSpec) and "latency" in entry.chart.value
    ]
    assert [heatmap.value for heatmap in heatmaps] == [
        "latency_min_ns",
        "latency_avg_ns",
        "latency_max_ns",
    ]
    for heatmap in heatmaps:
        assert heatmap.value_range_columns == [
            "latency_min_ns",
            "latency_avg_ns",
            "latency_max_ns",
        ]


def test_the_message_size_axis_stays_human_readable():
    entry = next(entry for entry in _charts() if entry.id == "fct_max_min_ratio")
    assert entry.chart.x == "message_size_mb"
    assert entry.chart.x_format == "msg_size"


def test_the_summary_table_orders_payload_then_overhead_then_wire_total():
    entry = next(entry for entry in _charts() if entry.id == "summary_table")
    labels = [column.label for column in entry.chart.columns]
    assert labels.index("Total Payload (GB)") < labels.index("Protocol Overhead (H)")
    assert labels.index("Protocol Overhead (H)") < labels.index("Total Data (GB)")


def test_the_fct_distribution_carries_p50_p99_and_p999(sample_run, tmp_path):
    html = generate(REPORT, [sample_run], output_dir=tmp_path, **registries()).html_path
    text = html.read_text()
    assert "P50 =" in text and "P99 =" in text and "P99.9 =" in text
    assert "P95 =" not in text


def test_the_rendered_report_names_no_external_methodology_document(sample_run, tmp_path):
    html = generate(REPORT, [sample_run], output_dir=tmp_path, **registries()).html_path
    text = html.read_text()
    assert not re.search(r"\bRFC\b", text, re.IGNORECASE)
    assert "exp1" not in text
