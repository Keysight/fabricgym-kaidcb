"""Fail a CI session on any skip that is not on the allow-list.

A skip in CI is a test that silently did not run: an extra the job forgot to
install, a fixture that found nothing, a tool missing from the runner. CI sets
``FABRICGYM_TEST_FORBID_SKIPS=1``; with it, the session fails when a test
skips for a reason not listed in ``ALLOWED``. Without it (local development),
this plugin does nothing.

The one allowance is a test needing the Keysight DSE wheels (``tests/dse.py``),
and only while ``KAIDCB_DSE_ABSENT_OK=1``: the job that runs without them.

``tests/conftest.py`` imports the hooks, so every tier under ``tests/`` has
them. A test can load this module on its own with ``-p tests._skip_gate``.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass

import pytest

from tests.dse import DSE_REASON

ENV = "FABRICGYM_TEST_FORBID_SKIPS"


@dataclass(frozen=True)
class Allowed:
    """A skip CI accepts: node ids matching ``nodeid`` (fnmatch), with exactly ``reason``.

    With ``env`` set, accepted only while that environment variable is ``"1"``.
    """

    nodeid: str
    reason: str
    why: str
    env: str | None = None


DSE_ABSENT_OK = "KAIDCB_DSE_ABSENT_OK"
"""Set to ``1`` only by the CI job that runs without the DSE wheels."""

ALLOWED: tuple[Allowed, ...] = (
    Allowed("tests/*", DSE_REASON, "the wheels never go to GitHub", env=DSE_ABSENT_OK),
)


def _reason(report: pytest.TestReport | pytest.CollectReport) -> str:
    longrepr = report.longrepr
    reason = longrepr[2] if isinstance(longrepr, tuple) else str(longrepr)
    return reason.removeprefix("Skipped: ")


def _allowed(nodeid: str, reason: str) -> bool:
    return any(
        fnmatch.fnmatchcase(nodeid, a.nodeid)
        and reason == a.reason
        and (a.env is None or os.environ.get(a.env) == "1")
        for a in ALLOWED
    )


def _forbidden_skips(config: pytest.Config) -> list[tuple[str, str]]:
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return []
    skipped = [r for r in reporter.stats.get("skipped", []) if not hasattr(r, "wasxfail")]
    return [(r.nodeid, reason) for r in skipped if not _allowed(r.nodeid, reason := _reason(r))]


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if os.environ.get(ENV) != "1":
        return
    forbidden = _forbidden_skips(session.config)
    if not forbidden:
        return
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_sep("=", f"{len(forbidden)} skip(s) not allowed ({ENV}=1)", red=True)
        for nodeid, reason in forbidden:
            reporter.write_line(f"{nodeid}: {reason}")
        reporter.write_line(
            "Install what the test needs, or add it to ALLOWED in tests/_skip_gate.py."
        )
    if session.exitstatus == pytest.ExitCode.OK:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
