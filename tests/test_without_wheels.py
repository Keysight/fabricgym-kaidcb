"""kaidcb installs, registers and reports without the Keysight DSE wheels.

Each check runs a fresh interpreter with a meta-path finder that refuses the
three wheels, so it holds whether or not this venv has them. Running the
workload without them fails with an install hint, never a raw ImportError.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

import pytest
from fabricgym.workloads import WorkloadError

from fabricgym_kaidcb import _dse_available
from tests.dse import DSE_REASON

pytest_plugins = ["pytester"]

INSTALL_HINT = (
    "kaidcb needs the Keysight DSE packages keysight-dse-client, keysight-dse-models "
    "and keysight-chakra, which Keysight provides directly; install them, then run again."
)

BLOCKER = textwrap.dedent(
    """
    import sys

    class _BlockDse:
        def find_spec(self, name, path=None, target=None):
            if name.partition(".")[0] in {
                "keysight_dse_client", "keysight_dse_models", "keysight_chakra"
            }:
                raise ImportError(f"blocked for the test: {name}")
            return None

    sys.meta_path.insert(0, _BlockDse())
    """
)


def _run_without_wheels(code: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-c", BLOCKER + textwrap.dedent(code)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_package_imports_without_wheels():
    proc = _run_without_wheels(
        """
        import fabricgym_kaidcb
        import fabricgym_kaidcb._reporting, fabricgym_kaidcb._report
        import fabricgym_kaidcb._report_sources, fabricgym_kaidcb.site_files
        assert "keysight_dse_client" not in sys.modules
        """
    )
    assert proc.returncode == 0, proc.stderr


def test_workload_registers_without_wheels():
    proc = _run_without_wheels(
        """
        from fabricgym import testing
        import fabricgym_kaidcb
        problems = testing.plugin_problems("fabricgym-kaidcb")
        assert problems == [], problems
        assert fabricgym_kaidcb.workload_definition.qualified_name == "keysight.kaidcb"
        """
    )
    assert proc.returncode == 0, proc.stderr


def test_run_without_wheels_names_the_packages():
    proc = _run_without_wheels(
        """
        from fabricgym.workloads import RuntimeContext, WorkloadError
        from fabricgym_kaidcb import workload_definition
        try:
            workload_definition.runner_factory(RuntimeContext())
        except WorkloadError as exc:
            print(str(exc))
        else:
            sys.exit("runner_factory built a runner without the wheels")
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == INSTALL_HINT


def test_preflight_without_wheels_names_the_packages():
    """``fabricgym run`` calls this before it deploys, so the hint costs no deploy."""
    proc = _run_without_wheels(
        """
        from fabricgym.workloads import WorkloadError
        from fabricgym_kaidcb import workload_definition
        try:
            workload_definition.preflight()
        except WorkloadError as exc:
            print(str(exc))
        else:
            sys.exit("preflight passed without the wheels")
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == INSTALL_HINT


def test_session_api_without_wheels_names_the_packages():
    proc = _run_without_wheels(
        """
        from fabricgym.workloads import WorkloadError
        try:
            from fabricgym_kaidcb import KaiDcbSession
        except WorkloadError as exc:
            print(str(exc))
        else:
            sys.exit("KaiDcbSession imported without the wheels")
        """
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == INSTALL_HINT


def test_install_hint_is_the_one_require_dse_raises():
    assert _dse_available.INSTALL_HINT == INSTALL_HINT


def test_require_dse_chains_the_import_error(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(_dse_available, "DSE_MODULES", ("fabricgym_kaidcb_absent_module",))
    assert not _dse_available.dse_available()
    with pytest.raises(WorkloadError) as exc:
        _dse_available.require_dse()
    assert str(exc.value) == INSTALL_HINT
    assert isinstance(exc.value.__cause__, ImportError)


@pytest.fixture
def dse_skip(pytester: pytest.Pytester) -> pytest.Pytester:
    """A session holding one test that skips the way a wheel-bound test does."""
    pytester.makepyfile(
        **{
            "tests/test_needs_wheels": f"""
                import pytest

                def test_needs_wheels():
                    pytest.skip({DSE_REASON!r})
            """
        }
    )
    return pytester


def test_dse_skip_forbidden_without_allowance(
    dse_skip: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FABRICGYM_TEST_FORBID_SKIPS", "1")
    monkeypatch.delenv("KAIDCB_DSE_ABSENT_OK", raising=False)
    result = dse_skip.runpytest("-p", "tests._skip_gate")
    result.assert_outcomes(skipped=1)
    assert result.ret == pytest.ExitCode.TESTS_FAILED


def test_dse_skip_allowed_when_wheels_may_be_absent(
    dse_skip: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("FABRICGYM_TEST_FORBID_SKIPS", "1")
    monkeypatch.setenv("KAIDCB_DSE_ABSENT_OK", "1")
    result = dse_skip.runpytest("-p", "tests._skip_gate")
    result.assert_outcomes(skipped=1)
    assert result.ret == pytest.ExitCode.OK


def test_other_skips_stay_forbidden_when_wheels_may_be_absent(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    pytester.makepyfile(
        **{
            "tests/test_other": """
                import pytest

                def test_other():
                    pytest.skip("some other reason")
            """
        }
    )
    monkeypatch.setenv("FABRICGYM_TEST_FORBID_SKIPS", "1")
    monkeypatch.setenv("KAIDCB_DSE_ABSENT_OK", "1")
    result = pytester.runpytest("-p", "tests._skip_gate")
    assert result.ret == pytest.ExitCode.TESTS_FAILED
