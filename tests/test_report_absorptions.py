"""The absorbed special cases behave as declared requirements.

Copied from fabricgym core's tests when the report moved to this plugin;
the NCCL comparability refusal is gone with the requirement (D11).

Each of these was a branch inside the report generator being retired; the
port turns each into a declared requirement, which is what makes it
inspectable before generation and reusable by another report. The tests
are written against the ported report wherever it carries the declaration
itself, and against a stand-in provider where the declaration belongs to
whoever built the table.
"""

from __future__ import annotations

import pandas as pd
import pytest
from fabricgym.reporting import (
    CdfSpec,
    Chart,
    Column,
    GenerateResult,
    HeatmapSpec,
    Outcome,
    Report,
    RoleBinding,
    RoleSpec,
    Section,
    SourceSpec,
    TableSchema,
    custom,
    generate,
)

from fabricgym_kaidcb._report import REPORT
from fabricgym_kaidcb._reporting import PER_QP_LATENCY
from tests.html_tables import column, tables_under
from tests.report_registries import registries

pytestmark = pytest.mark.unit

LATENCY_ROLE = "acme.trafficgen.per_qp_latency"
"""A neutral publisher's per-QP latency role.

Stands in for the traffic-generator plugin that publishes the role the
ported report binds: what is under test here is that a *provider's* own
requirement reaches the elements bound to it, and is scoped to the
columns each of them reads -- neither of which is the plugin's to prove.
"""

WRAP_NOISE_NS = 5.4e9
"""Median "latency" a 32-bit timestamp field reports when nothing armed it."""

SUPPRESSED = "per-QP latency in this run is timestamp-wrap noise"

# The three single-tier sentences, verbatim from the report being ported.
# Held as constants because the claim under test is that each element
# renders *its own* explanation, which needs all three compared.
SECTION_NOTE = (
    "N/A for single-tier fabrics — these diagnostics compare behavior across "
    "fabric tiers, and a single-tier fabric has only one."
)
UPLINK_NOTE = "N/A for single-tier fabrics — there are no leaf-to-spine uplinks to aggregate."
PFC_NOTE = (
    "N/A for single-tier fabrics — PFC pause frames are compared across tiers, "
    "and a single-tier fabric has only one."
)


def _qp_frame(latency_avg_ns: float) -> pd.DataFrame:
    """A per-QP table carrying latency *and* retransmission columns.

    Both on one table, because that is the case column scoping exists for:
    the latency columns can be worthless while the ReTx counters beside
    them are perfectly good.
    """
    return pd.DataFrame(
        {
            "source_rank": [0, 0, 1, 1],
            "destination_rank": [0, 1, 0, 1],
            "latency_min_ns": [0.0, 0.0, 0.0, 0.0],
            "latency_avg_ns": [latency_avg_ns] * 4,
            "latency_max_ns": [1.07e10] * 4,
            "frames_retx": [0.0, 2.0, 1.0, 3.0],
        }
    )


def _latency_is_armed(role: str = LATENCY_ROLE):
    """The provider's own column-scoped validity rule, in miniature.

    Mirrors the shape the real provider declares: ``kind="source"`` so it
    reads the built frame, ``columns`` naming only the latency columns, and
    ``unknown="satisfied"`` so a run with no such table at all is the
    chart's own placeholder to report rather than this rule's.
    """

    def check(frame: pd.DataFrame | None) -> Outcome:
        if frame is None or "latency_avg_ns" not in frame.columns:
            return Outcome("satisfied")
        median = pd.to_numeric(frame["latency_avg_ns"], errors="coerce").dropna().median()
        if pd.isna(median) or median <= 100e6:
            return Outcome("satisfied")
        return Outcome("unmet", SUPPRESSED)

    return custom(
        "per-QP latency instrumentation was armed for this run",
        check,
        scope="chart",
        unknown="satisfied",
        kind="source",
        columns=("latency_min_ns", "latency_avg_ns", "latency_max_ns"),
        binding=role,
    )


def _latency_provider(frame: pd.DataFrame, *, role: str = LATENCY_ROLE) -> dict:
    """``generate()`` kwargs registering a provider for ``role``.

    ``role`` is a parameter so one stand-in provider serves both cases: the
    neutral role, for the scoping tests, and the role the ported report
    actually binds, for the test that the suppression reaches its charts.
    """
    kwargs = registries()
    role_registry = kwargs["role_registry"]
    if role not in role_registry.names():
        role_registry.register(
            RoleSpec(
                name=role,
                version="1.0.0",
                schema=TableSchema(
                    columns=[
                        Column(name="source_rank", dtype=int),
                        Column(name="destination_rank", dtype=int),
                        Column(name="latency_min_ns", dtype=float, unit="ns"),
                        Column(name="latency_avg_ns", dtype=float, unit="ns"),
                        Column(name="latency_max_ns", dtype=float, unit="ns"),
                    ]
                ),
            )
        )
    return {
        **kwargs,
        "extra_sources": [
            SourceSpec(
                name="acme.trafficgen.qp",
                builder=lambda _loader: frame,
                provides=[RoleBinding(role=role)],
                requirements=[_latency_is_armed(role)],
            )
        ],
    }


def _latency_and_retx_report() -> Report:
    """Two charts on one role in a *combined* section.

    Combined on purpose: the report being ported evaluated its latency
    predicate only in the per-fabric path, so a combined chart on that
    source rendered noise. Under the port the requirement applies wherever
    its columns are read, which is the first of the two differences the
    spec expects.
    """
    return Report(
        id="test.latency-scope",
        title="Latency Scope",
        sections=[
            Section(
                key="latency",
                title="Packet Latency & Flow Diagnostics",
                per_fabric=False,
                charts=[
                    Chart(
                        id="latency_cdf",
                        placeholder="No per-QP latency data available.",
                        chart=CdfSpec(
                            title="Packet Latency CDF (Per QP)",
                            role=LATENCY_ROLE,
                            columns=["latency_min_ns", "latency_avg_ns", "latency_max_ns"],
                            x_axis="Latency",
                        ),
                    ),
                    Chart(
                        id="retx_heatmap",
                        placeholder="No per-QP retransmission data available.",
                        chart=HeatmapSpec(
                            title="Per-QP-pair retransmissions",
                            role=LATENCY_ROLE,
                            row="source_rank",
                            col="destination_rank",
                            value="frames_retx",
                            agg="sum",
                        ),
                    ),
                ],
            )
        ],
    )


def _message(result: GenerateResult, key: str) -> str:
    """The one message rendered in ``key``'s slot."""
    return next(status.message for status in result.unmet if status.key == key)


def test_unarmed_latency_suppresses_only_latency_charts(sample_run, tmp_path):
    """The timestamp-wrap predicate is column-scoped: a retransmission
    heatmap on the same source still renders."""
    result = generate(
        _latency_and_retx_report(),
        [sample_run],
        output_dir=tmp_path,
        **_latency_provider(_qp_frame(WRAP_NOISE_NS)),
    )

    assert _message(result, "latency_cdf") == SUPPRESSED
    assert "latency_cdf" not in result.figure_digest
    # The heatmap reads none of the requirement's columns, so it is
    # untouched -- it drew a figure, and is not a gap.
    assert "retx_heatmap" in result.figure_digest
    assert [status.key for status in result.unmet] == ["latency_cdf"]


def test_unarmed_latency_suppresses_all_four_ported_latency_charts(sample_run, tmp_path):
    """The suppression reaches the charts it exists for, in the real report.

    The test above proves the mechanism on a two-chart report; this proves
    it arrives at ``REPORT``'s own four -- the CDF and all three
    Min/Avg/Max heatmaps, which is what the retired
    ``test_wrap_noise_suppresses_latency_heatmaps`` asserted.

    Registered under the *real* role name the report binds, with a stand-in
    provider: what is proved here is that a provider requirement reaches
    these four ids. The real predicate, ``LATENCY_IS_ARMED``, is tested in
    ``test_reporting_sources.py``.
    """
    result = generate(
        REPORT,
        [sample_run],
        output_dir=tmp_path,
        **_latency_provider(_qp_frame(WRAP_NOISE_NS), role=PER_QP_LATENCY),
    )

    suppressed = {
        status.key: status.message
        for status in result.unmet
        if status.key.startswith("packet_latency")
    }
    assert suppressed == {
        "packet_latency_cdf": SUPPRESSED,
        "packet_latency_heatmap_min": SUPPRESSED,
        "packet_latency_heatmap_avg": SUPPRESSED,
        "packet_latency_heatmap_max": SUPPRESSED,
    }
    assert [key for key in result.figure_digest if key.startswith("packet_latency")] == []


def test_armed_latency_renders_the_chart(sample_run, tmp_path):
    """The contrast case: microsecond latencies are real measurements."""
    result = generate(
        _latency_and_retx_report(),
        [sample_run],
        output_dir=tmp_path,
        **_latency_provider(_qp_frame(12_000.0)),
    )

    assert result.unmet == []
    assert "latency_cdf" in result.figure_digest


def test_quiet_buffers_render_a_finding_with_the_raw_peak(quiet_buffer_run, tmp_path):
    """Telemetry present, nothing over the noise floor: the best possible
    outcome, stated with its measured peak, and *not* a gap."""
    result = generate(REPORT, [quiet_buffer_run], output_dir=tmp_path, **registries())

    finding = next(status for status in result.findings if status.key == "buffer_watermarks")
    # 1024 B is the highest sample in the fixture's telemetry.
    assert "peak observed: 1024 B" in finding.message
    assert "full buffer headroom" in finding.message
    assert "buffer_watermarks" not in [status.key for status in result.unmet]


def test_the_quiet_buffer_finding_reaches_no_other_chart(quiet_buffer_run, tmp_path):
    """The finding is scoped to the chart that declares it.

    The retired placeholder helper was called for *every* per-fabric chart
    and had to recognise the watermark one by its source; a chart that
    reached it by mistake would have reported another chart's telemetry as
    its own. Declaring the requirement on one chart is what replaces that
    recognition, so the negative case is worth holding onto: over a run
    whose queues are quiet, a different per-fabric chart still states its
    own reason, and exactly one element carries the finding.
    """
    result = generate(REPORT, [quiet_buffer_run], output_dir=tmp_path, **registries())

    assert _message(result, "pfc_statistics") == "No PFC pause frame data available."
    quiet = [status.key for status in result.findings if "noise floor" in status.message]
    assert quiet == ["buffer_watermarks"]
    # The buffer charts for counters this switch lacks say so, and only so.
    others = {s.key: s.message for s in result.findings if s.key != "buffer_watermarks"}
    assert set(others) == {"buffer_total_watermarks", "buffer_current_occupancy"}
    assert all("does not expose" in message for message in others.values())


def test_absent_buffer_telemetry_is_an_unmet_requirement(sample_run, tmp_path):
    """No telemetry at all is a gap, and says so in the chart's own words --
    the quiet-buffer finding must not claim a peak it never read."""
    result = generate(REPORT, [sample_run], output_dir=tmp_path, **registries())

    assert _message(result, "buffer_watermarks") == (
        "No per-queue buffer occupancy data available."
    )
    # The one finding is the report's lossless advisory: the sample trial ran with
    # PFC on and recorded no switch telemetry. No buffer chart claims a peak.
    assert [(s.key, "diagnostic telemetry" in s.message) for s in result.findings] == [
        (REPORT.id, True)
    ]


def test_section_collapses_only_when_every_run_is_single_tier(
    single_tier_run, multi_tier_run, tmp_path
):
    """Section scope is quantified over satisfaction: one multi-tier run is
    enough to keep the section, and the flat fabric degrades alone."""
    both = generate(REPORT, [single_tier_run, multi_tier_run], output_dir=tmp_path, **registries())

    flat = _message(both, "uplink_utilization")
    assert flat == UPLINK_NOTE
    # The multi-tier run's item is not excluded by tier count -- it degrades
    # only because that run carries no uplink telemetry.
    multi = [
        status.message
        for status in both.unmet
        if status.key == "uplink_utilization" and status.run == multi_tier_run.label
    ]
    assert multi == ["No uplink telemetry data available."]
    # And the section itself made no statement, so it still rendered.
    assert [status.key for status in both.unmet].count("fabric_health") == 0

    # The flat fabric's own note reaches the page, since the section rendered.
    assert UPLINK_NOTE in both.html_path.read_text()

    only_flat = generate(REPORT, [single_tier_run], output_dir=tmp_path / "flat", **registries())
    assert _message(only_flat, "fabric_health") == SECTION_NOTE


def test_each_single_tier_note_explains_its_own_element(single_tier_run, tmp_path):
    """Three elements, three distinct explanations -- not one mechanical line.

    The sentence a requirement renders is what a reader gets *in place of*
    the element, so a section-wide "these diagnostics compare behavior
    across fabric tiers" and a chart-specific "there are no leaf-to-spine
    uplinks to aggregate" are different claims and both have to survive the
    port. Asserted per element and then for distinctness, because a single
    generic sentence would satisfy any one of these assertions alone.
    """
    result = generate(REPORT, [single_tier_run], output_dir=tmp_path, **registries())

    assert _message(result, "fabric_health") == SECTION_NOTE
    assert _message(result, "uplink_utilization") == UPLINK_NOTE
    assert _message(result, "pfc_statistics") == PFC_NOTE
    assert len({SECTION_NOTE, UPLINK_NOTE, PFC_NOTE}) == 3

    # In the page *body* the section states its own sentence instead of
    # expanding to two per-chart notes nobody needs to read -- which is what
    # the collapse is for. Compared against the body alone, because the
    # coverage section legitimately lists every gap with its reason, and
    # that is a second home the report being ported did not have.
    body, anchor, coverage = result.html_path.read_text().partition('<h2 id="coverage">')
    assert anchor, "the coverage section is missing, so this split proves nothing"
    assert SECTION_NOTE in body
    assert UPLINK_NOTE not in body
    assert PFC_NOTE not in body
    assert UPLINK_NOTE in coverage
    assert PFC_NOTE in coverage


def test_a_run_with_no_topology_artifact_keeps_its_fabric_health_section(sample_run, tmp_path):
    """``unknown="satisfied"`` preserves today's behaviour: a run whose tier
    count cannot be read is reported on, not excluded."""
    result = generate(REPORT, [sample_run], output_dir=tmp_path, **registries())

    assert "fabric_health" not in [status.key for status in result.unmet]
    assert _message(result, "uplink_utilization") == "No uplink telemetry data available."


def test_summary_table_renders_null_congestion_columns_without_a_provider(sample_run, tmp_path):
    """A run no congestion provider reads still renders its summary table,
    with the columns present and null -- the em dash, as today."""
    result = generate(REPORT, [sample_run], output_dir=tmp_path, **registries())

    assert "summary_table" in result.figure_digest
    # Each congestion column is null for all three swept sizes, while
    # Iterations, which does have data, is not: read per column by label.
    [table] = tables_under(result.html_path.read_text(), "Summary Table")
    for label in ("PFC Rx", "ECN CE Rx", "Frames ReTx"):
        assert column(table, label) == ["—", "—", "—"]
    assert column(table, "Iterations") == ["5", "5", "5"]
