"""The collective sweep report's end-to-end workflow: manifest -> check -> report.

Copied from fabricgym core's integration test when the report moved to this
plugin. Core's NCCL guard and supersession cases are not carried over: those
features no longer exist.
"""

import subprocess
import sys
from pathlib import Path

import pytest
from fabricgym.reporting import StoredRun, check, generate

from fabricgym_kaidcb._report import REPORT
from tests.report_registries import registries
from tests.runs import kaidcb_run, stored_run, sweep_rows

# The shapes of sweep the workflow runs over, as a kaidcb run records them: the
# valid one is the default sweep; the others record less, or fall short.
MINIMAL = [
    {
        "message_size_mb": mb,
        "repetitions": 5,
        "jct_mean": mean,
        "jct_min": mean,
        "jct_max": mean,
        "effective_bandwidth_gbps": bandwidth,
    }
    for mb, mean, bandwidth in ((256, 1.0, 40.0), (1024, 3.0, 65.0), (4096, 10.0, 88.0))
]
INVALID = [
    {
        "message_size_mb": 256,
        "repetitions": 2,
        "jct_mean": 1.0,
        "jct_min": 1.0,
        "jct_max": 1.0,
        "effective_bandwidth_gbps": 45.5,
        "bandwidth_utilization_pct": 45.5,
    }
]


def _stored_run(
    sweep: list[dict], directory: Path, name: str = "run", topology_name: str = "clos-8h"
) -> StoredRun:
    """A stored run directory holding the sweep, as core's writer commits it."""
    return stored_run(kaidcb_run(directory, name, sweep=sweep), topology_name=topology_name)


def _statuses(sweep: list[dict], directory: Path, name: str = "run") -> dict[str, str]:
    """Every acceptance criterion's verdict for ``sweep``, keyed by id."""
    compat = check(REPORT, [_stored_run(sweep, directory, name)], **registries())
    assert compat.refusals == [], compat.refusals
    return {result.id: result.status for result in compat.criteria}


@pytest.fixture
def valid_manifest():
    return sweep_rows()


@pytest.fixture
def minimal_manifest():
    return [dict(row) for row in MINIMAL]


@pytest.fixture
def invalid_manifest():
    return [dict(row) for row in INVALID]


class TestEndToEndValidManifest:
    """Full workflow with a manifest that meets every criterion."""

    def test_check_then_report(self, valid_manifest, tmp_path):
        """Load manifest -> check -> generate report."""
        # Step 1: every acceptance criterion passes
        assert set(_statuses(valid_manifest, tmp_path, "checked").values()) == {"pass"}

        # Step 2: generate the report
        report_path = generate(
            REPORT,
            [_stored_run(valid_manifest, tmp_path)],
            output_dir=tmp_path / "report",
            **registries(),
        ).html_path
        assert report_path.exists()
        content = report_path.read_text()
        assert "clos-8h" in content
        # The rendered verdict element, not the bare word: "ACCEPTED" is a
        # substring of "NOT ACCEPTED", so a plain `in` check here would hold
        # just as well for a failing report and could never catch one.
        assert '<div class="overall-status pass">ACCEPTED</div>' in content

    def test_report_workflow(self, valid_manifest, tmp_path):
        """Two fabrics compared, with the full section structure."""
        report_path = generate(
            REPORT,
            [
                _stored_run(valid_manifest, tmp_path, "first"),
                _stored_run(valid_manifest, tmp_path, "second", topology_name="clos-16h"),
            ],
            output_dir=tmp_path / "report",
            **registries(),
        ).html_path

        assert report_path.exists()
        content = report_path.read_text()
        assert "Primary Performance Trends" in content
        assert "Fabric Health Diagnostics" in content
        assert "Buffer Occupancy Analysis" in content
        assert "clos-8h" in content
        assert "clos-16h" in content

    def test_report_embeds_interactive_plots(self, valid_manifest, tmp_path):
        """Report generation should embed interactive Plotly charts in HTML."""
        report_path = generate(
            REPORT,
            [_stored_run(valid_manifest, tmp_path)],
            output_dir=tmp_path,
            **registries(),
        ).html_path

        content = report_path.read_text()
        # Should include Plotly.js CDN and embedded chart divs
        assert "plotly" in content.lower()
        assert "bandwidth_trend" in content or "jct_trend" in content.lower()


class TestEndToEndMinimalManifest:
    """Workflow with a minimal manifest: enough to judge, barely."""

    def test_minimal_meets_the_measurable_criteria(self, minimal_manifest, tmp_path):
        """Three sizes, five repetitions and a JCT pass; no CV was measured.

        The minimal fixture records no CV, so that criterion is unevaluable
        rather than passing -- an absent measurement is not a favourable one.
        Core requires a JCT of every size it writes, so unlike a hand-written
        manifest this one cannot leave it out.
        """
        assert _statuses(minimal_manifest, tmp_path) == {
            "min_message_sizes": "pass",
            "min_repetitions": "pass",
            "bandwidth_measurable": "pass",
            "jct_positive": "pass",
            "cv_within_bound": "unevaluable",
        }

    def test_minimal_generates_report(self, minimal_manifest, tmp_path):
        report_path = generate(
            REPORT,
            [_stored_run(minimal_manifest, tmp_path)],
            output_dir=tmp_path / "report",
            **registries(),
        ).html_path
        assert report_path.exists()


class TestEndToEndInvalidManifest:
    """Workflow with a manifest that falls short of the acceptance rules."""

    def test_invalid_fails_its_criteria(self, invalid_manifest, tmp_path):
        assert _statuses(invalid_manifest, tmp_path)["min_message_sizes"] == "fail"

    def test_invalid_still_generates_report(self, invalid_manifest, tmp_path):
        """A manifest that fails its criteria is still reported on.

        The whole point of the migration: acceptance is judged by the
        report's own criteria and rendered as a verdict, so a run that
        falls short is labeled rather than refused. The verdict assertion
        is what distinguishes this report from a passing run's -- without
        it the test would hold for a manifest that met every rule.
        """
        report_path = generate(
            REPORT,
            [_stored_run(invalid_manifest, tmp_path, topology_name="bad-fabric")],
            output_dir=tmp_path,
            **registries(),
        ).html_path
        assert report_path.exists()
        content = report_path.read_text()
        assert "bad-fabric" in content
        # Paired with the positive case's assertion above, and exact for the
        # same reason: the two verdicts differ by a prefix, so both sides pin
        # the rendered element rather than a word one contains.
        assert '<div class="overall-status fail">NOT ACCEPTED</div>' in content

    def test_invalid_verdicts_are_specific(self, invalid_manifest, tmp_path):
        """Both shortfalls are named: too few sizes and too few repetitions."""
        statuses = _statuses(invalid_manifest, tmp_path)
        assert statuses["min_message_sizes"] == "fail"
        assert statuses["min_repetitions"] == "fail"


@pytest.fixture
def installation(tmp_path, monkeypatch):
    """A throwaway installation the CLI finds, in place of the developer's own.

    The CLI refuses to run without one. HOME and FABRICGYM_BOOTSTRAP_DIR both
    point into ``tmp_path``, so ``~/.fabricgym`` on a developer's machine is
    neither found nor written; without this the test passes locally and fails
    in CI. ``initialize=False`` skips every plugin's environment build.
    """
    from fabricgym import installation as fg_installation

    home = tmp_path / "home"
    home.mkdir()
    bootstrap = home / ".fabricgym"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("FABRICGYM_BOOTSTRAP_DIR", str(bootstrap))
    monkeypatch.chdir(home)
    fg_installation.setup(workspace=home / "fabricgym", bootstrap_dir=bootstrap, initialize=False)
    return bootstrap


def _fabricgym(*args: str) -> subprocess.CompletedProcess[str]:
    """Run the installed ``fabricgym`` console script, as an operator would."""
    return subprocess.run(
        [str(Path(sys.executable).parent / "fabricgym"), *args],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.usefixtures("installation")
class TestEndToEndCLIWorkflow:
    """Test CLI subcommands as part of the workflow.

    The CLI finds the report by discovery, which works because this plugin
    declares its namespace.
    """

    def test_cli_check_then_report(self, valid_manifest, tmp_path):
        """Simulate: check a manifest, then generate its report."""
        # The run directory's one JSON file is core's manifest; the CLI takes its path.
        (manifest_path,) = kaidcb_run(tmp_path, "cli", sweep=valid_manifest).glob("*.json")

        result = _fabricgym("results", "check", REPORT.id, "--manifest", str(manifest_path))
        assert result.returncode == 0, result.stdout + result.stderr
        assert "ACCEPTED" in result.stdout
        assert "NOT ACCEPTED" not in result.stdout

        report_dir = tmp_path / "report"
        result = _fabricgym(
            "results",
            "generate",
            REPORT.id,
            "-m",
            str(manifest_path),
            "--output-dir",
            str(report_dir),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "Report generated" in result.stdout
        assert list(report_dir.glob("*.html"))
