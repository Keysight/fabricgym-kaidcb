"""Unit tests for the DSE controller-container ensure/preflight.

The direct-gRPC cutover (commit "refactor(runner): call DSE gRPC API
directly instead of docker exec + pytest") removed the old
``_ensure_containers_running`` along with the dcb-test sidecar handling,
so a dead ``dse`` container left the runner hanging forever on a gRPC
connect with nothing listening. These tests pin the restored behavior:
when DSE is local and down, bring it up (or fail fast), instead of hanging.
"""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


from unittest.mock import MagicMock, patch

from fabricgym_kaidcb import _runner as runner_mod

pytestmark = pytest.mark.dse


def _completed(returncode: int = 0, stdout: str = "") -> MagicMock:
    result = MagicMock()
    result.returncode = returncode
    result.stdout = stdout
    return result


def test_ensure_skips_for_remote_controller_host():
    """A non-local controller is operator-owned; we must not docker-manage it."""
    with (
        patch.object(runner_mod, "_container_state") as state,
        patch.object(runner_mod, "subprocess") as sp,
    ):
        runner_mod._ensure_dse_running("dse.lab")

    state.assert_not_called()
    sp.run.assert_not_called()


def test_ensure_noop_when_already_running():
    with (
        patch.object(runner_mod, "_container_state", return_value=(True, True)),
        patch.object(runner_mod, "subprocess") as sp,
    ):
        runner_mod._ensure_dse_running("localhost")

    sp.run.assert_not_called()


def test_ensure_starts_existing_stopped_container():
    """Stopped-but-present container (our 5-days-dead case) → `docker start dse`,
    not a compose recreate that could clobber operator config."""
    states = [(True, False), (True, True)]
    with (
        patch.object(runner_mod, "_container_state", side_effect=states),
        patch.object(runner_mod, "subprocess") as sp,
        patch.object(runner_mod, "time") as t,
    ):
        sp.run.return_value = _completed(0)
        t.monotonic.side_effect = [0.0, 0.0, 0.0]
        runner_mod._ensure_dse_running("localhost")

    cmds = [call.args[0] for call in sp.run.call_args_list]
    assert ["docker", "start", "dse"] in cmds
    assert not any("compose" in cmd for cmd in cmds)


def test_ensure_creates_via_compose_when_absent():
    """No such container → bring it up from the plugin's compose file."""
    states = [(False, False), (True, True)]
    with (
        patch.object(runner_mod, "_container_state", side_effect=states),
        patch.object(runner_mod, "subprocess") as sp,
        patch.object(runner_mod, "time") as t,
    ):
        sp.run.return_value = _completed(0)
        t.monotonic.side_effect = [0.0, 0.0, 0.0]
        runner_mod._ensure_dse_running("localhost")

    cmds = [call.args[0] for call in sp.run.call_args_list]
    compose_cmds = [c for c in cmds if "compose" in c]
    assert len(compose_cmds) == 1
    cmd = compose_cmds[0]
    assert cmd[:3] == ["docker", "compose", "-f"]
    assert cmd[-2:] == ["up", "-d"] or cmd[-3:] == ["up", "-d", "dse"]
    assert "dse" in cmd


def test_ensure_raises_when_container_never_becomes_running():
    """Container started but never reaches Running within the deadline → fail
    fast with an actionable error, not an infinite hang."""
    with (
        patch.object(runner_mod, "_container_state", return_value=(True, False)),
        patch.object(runner_mod, "subprocess") as sp,
        patch.object(runner_mod, "time") as t,
    ):
        sp.run.return_value = _completed(0)
        t.sleep.return_value = None
        t.monotonic.side_effect = [0.0] + [float(i) for i in range(1, 200)]
        with pytest.raises(RuntimeError, match="did not reach Running"):
            runner_mod._ensure_dse_running("localhost", timeout_s=5)
