"""Acceptance rules for the collective message-size sweep, as behaviour.

Copied from fabricgym core's tests when the report moved to this plugin.

The executable specification the retired per-methodology validator used to
be. Each test below maps to one of that validator's checks, but asserts it
in the form the check now takes, and the split is what matters:

- **Manifest structure** -- a metrics block, a sweep ``type``, a declared
  sweep dimension -- became report-scoped requirements, so an inapplicable
  run is *refused* by ``check()`` with a stated reason.
- **Methodology acceptance** -- three message sizes, five repetitions,
  positive JCT, a CV bound, a measurable bandwidth -- became criteria, so a
  run that falls short is *labeled* and still renders.
- **One advisory** -- a lossless run recorded without diagnostic telemetry
  -- became a report-scoped **finding**: a stated conclusion that neither
  refuses nor measures anything.

That distinction is why nearly every criterion test below asserts two
things: the verdict, and that ``check()`` did not refuse. Asserting only
the verdict would let labeling silently regress back into refusal, which
is the one behaviour this migration exists to change.
"""

from pathlib import Path

import pandas as pd
import pytest
from fabricgym.reporting import Compatibility, StoredRun, check

from fabricgym_kaidcb._report import REPORT
from tests.report_registries import registries
from tests.runs import kaidcb_run, stored_run, sweep_rows

pytestmark = pytest.mark.unit

NO_SUMMARY = "source 'keysight.kaidcb.sweep_summary' produced no data for this run"
"""The refusal of a run kaidcb's summary source has nothing for."""


@pytest.fixture
def golden():
    """The golden sweep: the rows of a run that meets every acceptance rule."""
    return sweep_rows()


def _stored_run(sweep: list[dict], directory: Path, name: str = "run", **run) -> StoredRun:
    """A stored run directory holding the sweep, as core's writer commits it.

    Nothing but the manifest is written: no artifact and no plot file,
    which is what pins that the acceptance rules read the manifest alone.
    """
    return stored_run(kaidcb_run(directory, name, sweep=sweep, **run))


def _check(sweep: list[dict], directory: Path, name: str = "run", **run) -> Compatibility:
    return check(REPORT, [_stored_run(sweep, directory, name, **run)], **registries())


def _criterion_result(compat: Compatibility, criterion_id: str):
    """The one result ``criterion_id`` produced, or a failure saying so.

    Indexes rather than searches for a status: a criterion silently absent
    from the report would otherwise make an ``any(...)`` assertion pass
    vacuously.
    """
    matching = [result for result in compat.criteria if result.id == criterion_id]
    assert len(matching) == 1, (
        f"expected exactly one {criterion_id!r} result, got {[r.id for r in compat.criteria]}"
    )
    return matching[0]


class TestGoldenPath:
    """The valid fixture manifest meets every acceptance rule."""

    def test_golden_passes_every_criterion(self, golden, tmp_path):
        """Was: ``validate_exp1_manifest(golden).valid`` is True."""
        compat = _check(golden, tmp_path)
        assert {result.id: result.status for result in compat.criteria} == {
            "min_message_sizes": "pass",
            "min_repetitions": "pass",
            "jct_positive": "pass",
            "cv_within_bound": "pass",
            "bandwidth_measurable": "pass",
        }

    def test_golden_is_not_refused(self, golden, tmp_path):
        """Was: ``validate_exp1_manifest(golden).errors == []``.

        The structural half of the old ``valid`` flag: the golden manifest
        satisfies every report-scoped requirement, so nothing refuses.
        """
        assert _check(golden, tmp_path).refusals == []


class TestMinimumMessageSizes:
    """At least three message sizes -- criterion ``min_message_sizes``."""

    def test_exactly_3_sizes_passes(self, golden, tmp_path):
        """Boundary: exactly 3 message sizes is the minimum required."""
        assert len(golden) == 3
        result = _criterion_result(_check(golden, tmp_path), "min_message_sizes")
        assert result.status == "pass"
        assert result.value == 3

    def test_4_sizes_passes(self, golden, tmp_path):
        m = sweep_rows()
        m.append(
            {
                "message_size_mb": 8192,
                "repetitions": 5,
                "jct_mean": 25.0,
                "jct_min": 24.0,
                "jct_max": 26.0,
                "jct_cv_pct": 4.0,
                "effective_bandwidth_gbps": 98.0,
            }
        )
        result = _criterion_result(_check(m, tmp_path), "min_message_sizes")
        assert result.status == "pass"
        assert result.value == 4

    def test_2_sizes_is_labeled_not_refused(self, golden, tmp_path):
        """Below the minimum fails the criterion -- and still reports.

        The migration in one test: the old validator returned
        ``valid=False`` here, which is what the compliance banner refused
        on. The run is now labeled instead, so the second assertion is
        load-bearing.
        """
        m = golden[:2]
        compat = _check(m, tmp_path)
        result = _criterion_result(compat, "min_message_sizes")
        assert result.status == "fail"
        assert result.value == 2
        assert compat.refusals == []

    def test_1_size_is_labeled_not_refused(self, golden, tmp_path):
        m = golden[:1]
        compat = _check(m, tmp_path)
        result = _criterion_result(compat, "min_message_sizes")
        assert result.status == "fail"
        assert result.value == 1
        assert compat.refusals == []


class TestMinimumRepetitions:
    """At least five repetitions per size -- criterion ``min_repetitions``."""

    def test_exactly_5_reps_passes(self, golden, tmp_path):
        """Boundary: exactly 5 repetitions is the minimum required."""
        for sr in golden:
            assert sr["repetitions"] == 5
        result = _criterion_result(_check(golden, tmp_path), "min_repetitions")
        assert result.status == "pass"
        assert result.value == 5

    def test_10_reps_passes(self, golden, tmp_path):
        m = sweep_rows()
        for sr in m:
            sr["repetitions"] = 10
        result = _criterion_result(_check(m, tmp_path), "min_repetitions")
        assert result.status == "pass"
        assert result.value == 10

    def test_4_reps_is_labeled_not_refused(self, golden, tmp_path):
        m = sweep_rows()
        m[0]["repetitions"] = 4
        compat = _check(m, tmp_path)
        result = _criterion_result(compat, "min_repetitions")
        assert result.status == "fail"
        assert result.value == 4
        assert compat.refusals == []

    def test_1_rep_is_labeled_not_refused(self, golden, tmp_path):
        m = sweep_rows()
        for sr in m:
            sr["repetitions"] = 1
        compat = _check(m, tmp_path)
        result = _criterion_result(compat, "min_repetitions")
        assert result.status == "fail"
        assert result.value == 1
        assert compat.refusals == []

    def test_one_size_below_the_minimum_fails_the_whole_run(self, golden, tmp_path):
        """A single short size fails the criterion for the run.

        The criterion reads the *minimum* across sizes, so the measured
        value is the offending size's own count -- which is what the
        third assertion pins. What the old error message did and this
        cannot is name *which* size fell short: an aggregated criterion
        reports one number for the run, so per-size attribution now lives
        in the Summary Table's own ``Iterations`` column rather than in
        the verdict.
        """
        m = sweep_rows()
        m[1]["repetitions"] = 3  # only the middle size
        compat = _check(m, tmp_path)
        result = _criterion_result(compat, "min_repetitions")
        assert result.status == "fail"
        assert result.value == 3
        assert compat.refusals == []


class TestErrorFreeCompletion:
    """Every size completed -- criterion ``jct_positive``.

    Untested by the retired suite: the validator checked JCT positivity but
    no test exercised it, so these are new coverage for a migrated rule.
    """

    def test_positive_jct_passes(self, golden, tmp_path):
        result = _criterion_result(_check(golden, tmp_path), "jct_positive")
        assert result.status == "pass"

    def _legacy_check(self, jct_mean, tmp_path):
        """Check a run whose written manifest holds ``jct_mean`` for the middle size.

        Core refuses to write a non-positive or missing ``jct_mean`` (the writer's
        model requires it above zero), so ``jct_positive`` can only fail on a
        manifest an older core wrote: this edits the loaded manifest in memory.
        The criterion is a legacy-only guard.
        """
        run = _stored_run(sweep_rows(), tmp_path)
        run.loader.manifest()["metrics"]["sweep_results"][1]["jct_mean"] = jct_mean
        return check(REPORT, [run], **registries())

    def test_zero_jct_in_a_legacy_manifest_is_labeled_not_refused(self, tmp_path):
        """A size that recorded no elapsed time did not complete."""
        compat = self._legacy_check(0.0, tmp_path)
        result = _criterion_result(compat, "jct_positive")
        assert result.status == "fail"
        assert result.value == 0.0
        assert compat.refusals == []


class TestReproducibility:
    """JCT variance across iterations -- criterion ``cv_within_bound``.

    Also untested by the retired suite. The bound is the RFC's own 10%
    reproducibility rule; the validator's second, laxer 25% threshold is
    gone, because it existed only to keep a binary ``valid`` flag from
    hard-failing runs the RFC merely warned about, and a criterion that
    labels rather than refuses does not need that compromise.
    """

    def test_cv_below_the_bound_passes(self, golden, tmp_path):
        result = _criterion_result(_check(golden, tmp_path), "cv_within_bound")
        assert result.status == "pass"
        assert result.value == 7.3  # the worst of the fixture's three sizes

    def test_cv_above_the_bound_is_labeled_not_refused(self, golden, tmp_path):
        m = sweep_rows()
        m[2]["jct_cv_pct"] = 18.0
        compat = _check(m, tmp_path)
        result = _criterion_result(compat, "cv_within_bound")
        assert result.status == "fail"
        assert result.value == 18.0
        assert compat.refusals == []
        # 18 is inside the 10-25 band, which is exactly where this migration
        # changed the verdict: the retired validator warned here and stayed
        # valid. Pin the *rendered* bound as well as the value, so a reader
        # of the failure learns which threshold applied rather than having
        # to guess whether the line is 10 or 25.
        assert result.bound_statement == "< 10.0"

    def test_absent_cv_is_unevaluable(self, golden, tmp_path):
        """No CV recorded is unevaluable, never a silent pass."""
        m = sweep_rows()
        for sr in m:
            del sr["jct_cv_pct"]
        compat = _check(m, tmp_path)
        assert _criterion_result(compat, "cv_within_bound").status == "unevaluable"
        assert compat.refusals == []


class TestManifestStructure:
    """The structural checks, which refuse rather than label.

    A manifest core writes always has a metrics block, a ``type`` and a
    ``sweep_dimension`` (null for a run that swept nothing), so the cases of
    those being absent are not states a run can reach; the requirements' own
    verdicts over absent fields are pinned in ``test_report_definition``.
    """

    def test_a_sweep_is_accepted_and_declares_its_dimension(self, golden, tmp_path):
        run = _stored_run(golden, tmp_path)
        metrics = run.loader.manifest()["metrics"]
        assert (metrics["type"], metrics["sweep_dimension"]) == ("sweep", "message_size")
        assert check(REPORT, [run], **registries()).refusals == []

    def test_a_run_that_swept_nothing_is_refused(self, tmp_path):
        """A run that is not a sweep is refused, where it used to warn.

        The one deliberate strengthening in the migration. A manifest
        declaring ``metrics.type == "single"`` is not a message-size
        sweep, so this report does not apply to it: refusing with a stated
        reason is more honest than rendering a sweep report over a single
        run, which is what the old warning left it doing. Core writes
        ``type: single`` and ``sweep_dimension: null`` together, for a run
        with no sweep results, which is also why an empty sweep reads as a
        single run here rather than as a sweep with nothing in it.
        """
        run = _stored_run([], tmp_path)
        metrics = run.loader.manifest()["metrics"]
        assert (metrics["type"], metrics["sweep_dimension"]) == ("single", None)
        compat = check(REPORT, [run], **registries())
        assert any("not a message-size sweep" in reason for reason in compat.refusals)
        assert any("swept no dimension" in reason for reason in compat.refusals)
        assert compat.criteria == []  # refused before anything was measured


class TestRequiredMetrics:
    """The per-size and per-iteration blocks the charts read.

    No chart reads ``effective_bandwidth_gbps`` any more -- the trends plot
    ``aggregate_bandwidth_gbps``, derived from JCT samples and host count,
    and the Summary Table has no bandwidth column. That is precisely why
    the old rule survives as the ``bandwidth_measurable`` criterion rather
    than being dropped: with the column entirely unrecorded the page looks
    identical -- both bandwidth charts still render and no placeholder
    appears -- so nothing on it would tell a reader the measurement was
    never taken. The criterion turns that silence into an unevaluable
    verdict.
    """

    def test_absent_per_iteration_samples_degrade_rather_than_refuse(self, golden, tmp_path):
        """No JCT samples: the charts that read them go unmet, nothing refuses."""
        m = sweep_rows()
        for sr in m:
            del sr["jct_samples"]
        compat = _check(m, tmp_path)
        assert compat.refusals == []
        assert any(
            "No per-iteration JCT samples available." in status.message for status in compat.unmet
        )

    def test_recorded_bandwidth_passes(self, golden, tmp_path):
        result = _criterion_result(_check(golden, tmp_path), "bandwidth_measurable")
        assert result.status == "pass"
        assert result.value == 45.5  # the slowest of the fixture's three sizes

    def test_unrecorded_bandwidth_is_unevaluable_not_a_silent_pass(self, golden, tmp_path):
        """Was: a size with no bandwidth field is an error.

        The verdict differs -- unevaluable, not fail, because nothing was
        measured -- but the operative half is preserved: the run no longer
        reads as accepted. Before this criterion existed the same manifest
        rendered a full report with a ``pass`` verdict.
        """
        m = sweep_rows()
        for sr in m:
            del sr["effective_bandwidth_gbps"]
        compat = _check(m, tmp_path)
        assert _criterion_result(compat, "bandwidth_measurable").status == "unevaluable"
        assert compat.refusals == []

    def test_non_positive_bandwidth_fails(self, golden, tmp_path):
        """A recorded zero is a measurement, and it is a failing one."""
        m = sweep_rows()
        m[0]["effective_bandwidth_gbps"] = 0.0
        compat = _check(m, tmp_path)
        result = _criterion_result(compat, "bandwidth_measurable")
        assert result.status == "fail"
        assert result.value == 0.0
        assert compat.refusals == []

    def test_throughput_gbps_is_accepted_as_a_bandwidth_fallback(self, golden, tmp_path):
        """Was: a manifest carrying only ``throughput_gbps`` stays valid.

        The fallback moved into ``build_sweep_summary``, so a run carrying
        only the older field still measures -- asserted through the
        criterion, which is what a user now sees, rather than on the frame.
        """
        m = sweep_rows()
        for sr in m:
            del sr["effective_bandwidth_gbps"]
            sr["throughput_gbps"] = 50.0
        result = _criterion_result(_check(m, tmp_path), "bandwidth_measurable")
        assert result.status == "pass"
        assert result.value == 50.0


class TestLosslessDiagnostics:
    """The retired validator's ``(B1)`` advisory, restored as a finding.

    A finding rather than a criterion or a refusal: it is a stated
    conclusion about how the run was recorded, and it must not withhold the
    report. It reads the run's recorded switch telemetry: the manifest
    ``diagnostics`` block it once read was never written by anything, so the
    advisory fired on every lossless run whatever was collected.
    """

    LOSSLESS_ADVICE = "Lossless workload detected without diagnostic telemetry"

    def _findings(self, tmp_path, name="run", **run):
        compat = _check(sweep_rows(), tmp_path, name, **run)
        assert compat.refusals == []
        return [status.message for status in compat.findings]

    def test_lossless_workload_without_diagnostics_is_flagged(self, tmp_path):
        """The default trial ran with PFC on, recorded without any switch telemetry."""
        assert any(self.LOSSLESS_ADVICE in m for m in self._findings(tmp_path))

    def _findings_with_telemetry(self, tmp_path, rows):
        """Findings for a lossless run with ``rows`` recorded as its switch telemetry."""
        return self._findings(tmp_path, timeseries=pd.DataFrame(rows))

    @staticmethod
    def _row(metric, **labels):
        return {"metric": metric, "timestamp": 0, "value": 5.0, "node": "leaf1", **labels}

    def test_lossless_with_pfc_telemetry_is_not_flagged(self, tmp_path):
        rows = [self._row("fabricgym_pfc_rx_priority3_pkts", interface="Ethernet0", queue="")]
        findings = self._findings_with_telemetry(tmp_path, rows)
        assert not any(self.LOSSLESS_ADVICE in msg for msg in findings)

    def test_lossless_with_buffer_telemetry_is_not_flagged(self, tmp_path):
        rows = [self._row("fabricgym_queue_watermark_bytes", interface="Ethernet0", queue="3")]
        findings = self._findings_with_telemetry(tmp_path, rows)
        assert not any(self.LOSSLESS_ADVICE in msg for msg in findings)

    def test_switch_telemetry_without_pfc_or_buffers_is_flagged(self, tmp_path):
        rows = [self._row("fabricgym_iface_in_octets", interface="Ethernet0", queue="")]
        findings = self._findings_with_telemetry(tmp_path, rows)
        assert any(self.LOSSLESS_ADVICE in msg for msg in findings)

    def test_a_run_with_pfc_off_is_not_flagged(self, tmp_path):
        """Lossy: the trial recorded PFC disabled, so there is nothing lossless to diagnose."""
        assert not any(
            self.LOSSLESS_ADVICE in msg for msg in self._findings(tmp_path, pfc_priorities="off")
        )

    def test_the_advisory_does_not_withhold_the_report(self, golden, tmp_path):
        """A finding is a result, never a refusal: the run still reports."""
        compat = _check(golden, tmp_path)
        assert compat.refusals == []
        assert _criterion_result(compat, "min_message_sizes").status == "pass"


class TestTopologyMetadata:
    """Topology metadata, which the disposition table gives no new form.

    The retired validator warned about a missing topology section, name or
    ``measured_bandwidth_gbps``. None of the three became a requirement or
    a criterion, so the advisory text itself is gone with no equivalent.
    What this test preserves is the operative half of a *warning* -- that
    it never blocked -- which is now the claim that such a run still
    reports and still earns its verdicts. Core always writes a topology
    block with a name, so only the one field it may leave unmeasured is
    left out.
    """

    def test_missing_measured_bandwidth_still_reports(self, golden, tmp_path):
        run = stored_run(kaidcb_run(tmp_path, "run", sweep=golden), measured_bandwidth_gbps=None)
        assert "measured_bandwidth_gbps" not in run.loader.manifest()["topology"]
        compat = check(REPORT, [run], **registries())
        assert compat.refusals == []
        assert _criterion_result(compat, "min_message_sizes").status == "pass"


class TestCombinedCheck:
    """Structure and methodology, judged in one call."""

    def test_one_check_reports_both_kinds(self, golden, tmp_path):
        """Was: ``validate_all(golden)`` merged manifest and plot results.

        The merge is gone; ``check()`` is the single call, and it answers
        both questions at once -- whether the report applies, and whether
        the run met the bar.
        """
        compat = _check(golden, tmp_path)
        assert compat.refusals == []
        assert sorted(result.id for result in compat.criteria) == [
            "bandwidth_measurable",
            "cv_within_bound",
            "jct_positive",
            "min_message_sizes",
            "min_repetitions",
        ]

    def test_no_plot_files_are_required(self, golden, tmp_path):
        """Was: ``validate_all(golden)`` with no ``plots_dir`` stayed valid.

        Now the stronger claim, and the replacement for the deleted
        ``REQUIRED_PLOTS`` checks: the run directory holds no artifact and
        no plot, and every criterion still passes.
        """
        run = _stored_run(golden, tmp_path)
        assert not (run.loader.run_path / "artifacts").exists()
        assert not list(run.loader.run_path.glob("*.png"))
        compat = check(REPORT, [run], **registries())
        assert compat.refusals == []
        assert {result.status for result in compat.criteria} == {"pass"}


# The retired suite's five `REQUIRED_PLOTS` tests are deleted, not ported:
# they demanded `rfc_4_1_1_jct_time_trend.png`, `rfc_4_1_2_effective_
# bandwidth_trend.png` and `rfc_4_1_3_fct_distribution.png`, which nothing
# has written since the report moved to inline interactive charts -- so
# that path reported non-compliant on every real run. The two combined
# tests that only re-asserted a missing plot (`test_manifest_valid_plots_
# missing`, `test_manifest_invalid_plots_valid`'s plot half) go with them;
# `test_no_plot_files_are_required` above pins the replacement rule.


class TestApplicability:
    """Which runs the report applies to: by their data, never by a tag (D6)."""

    def test_otg_run_is_refused_with_a_reason(self, golden, tmp_path):
        """An OTG collective run carries a sweep block too, but none of
        kaidcb's sources are eligible for it, so the report refuses it with
        a reason a user can read rather than rendering a page of charts
        over another producer's bandwidth."""
        run = _stored_run(golden, tmp_path, tags={"workload": "ccl"}, workload=None)
        compat = check(REPORT, [run], **registries(providers=True))
        assert compat.refusals == [NO_SUMMARY]

    def test_untagged_sweep_run_is_refused(self, golden, tmp_path):
        """A sweep run with no ``tags.workload`` predates the tag (spec D8):
        no plugin's sources are eligible for it, so it is refused the same
        way rather than read as kaidcb's."""
        run = _stored_run(golden, tmp_path, tags={})
        compat = check(REPORT, [run], **registries(providers=True))
        assert compat.refusals == [NO_SUMMARY]

    def test_a_kaidcb_run_is_not_refused(self, golden, tmp_path):
        """The contrast case: the same sweep, recorded by kaidcb."""
        compat = check(REPORT, [_stored_run(golden, tmp_path)], **registries(providers=True))
        assert compat.refusals == []
