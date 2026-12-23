"""How a site's ``plugins.kaidcb`` block reaches a trial, beside flags and params modules.

The block's schema, hook and the definition's declarations are in ``test_site_block``.
"""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

import dataclasses
import json
from unittest.mock import MagicMock, patch

import pandas as pd
from fabricgym.workloads import Workload

from fabricgym_kaidcb._aliases import l1_speed_mode_to_proto
from fabricgym_kaidcb._runner import KaiDcbRunner
from fabricgym_kaidcb._session import KaiDcbTrialResult
from tests.test_runner import _fake_metrics, _fake_summary_df, _host, _topology
from tests.test_session import _fake_client

pytestmark = pytest.mark.dse


@pytest.fixture
def session_cls():
    with (
        patch("fabricgym_kaidcb._runner._ensure_dse_running"),
        patch("fabricgym_kaidcb._runner.KaiDcbSession") as MockSession,
    ):
        session = MagicMock()
        session.configure.return_value = "uuid-1"
        session.collect.return_value = KaiDcbTrialResult(
            trial_id="uuid-1",
            metrics=_fake_metrics(),
            frames={"summary": _fake_summary_df(), "qp_metrics": pd.DataFrame({"x": [1]})},
            request_json="{}",
            fabric_model="blackbox",
            ethernet_mtu=9000,
            pfc_priorities="off",
            dcqcn_enabled=False,
            collective_algorithm="ALGO_ALL_TO_ALL_PARALLEL",
        )
        MockSession.return_value = session
        yield MockSession, session


def _run(tmp_path, flags, block):
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))
    topo = topo.model_copy(update={"plugins": {"kaidcb": block} if block is not None else {}})
    wl = Workload(kind="kaidcb", message_sizes_mb=[1.0], extra={"keysight.kaidcb": flags})
    return KaiDcbRunner(artifacts_dir=tmp_path).run(wl, topo)


def test_block_supplies_controller_and_storage(tmp_path, session_cls):
    MockSession, _ = session_cls
    _run(tmp_path, {}, {"controller": "dse.lab:50011", "storage": "st.lab:49909"})
    MockSession.assert_called_once_with("dse.lab", 50011, "st.lab", 49909, progress=None)


def test_flag_overrides_block(tmp_path, session_cls):
    MockSession, _ = session_cls
    result = _run(
        tmp_path,
        {"controller": "flag:1", "storage": "fs:2"},
        {"controller": "dse.lab:50011", "storage": "st.lab:49909"},
    )
    MockSession.assert_called_once_with("flag", 1, "fs", 2, progress=None)
    assert result.metrics.artifacts["controller"] == "flag:1"
    assert result.metrics.artifacts["storage"] == "fs:2"


def test_no_block_no_flag_keeps_today_defaults(tmp_path, session_cls):
    MockSession, _ = session_cls
    result = _run(tmp_path, {}, None)
    MockSession.assert_called_once_with("localhost", 50001, "localhost", 49999, progress=None)
    assert result.metrics.artifacts["controller"] == "localhost:50001"
    assert result.metrics.artifacts["storage"] == "localhost:49999"


def test_block_storage_defaults_to_controller_host_when_absent(tmp_path, session_cls):
    MockSession, _ = session_cls
    _run(tmp_path, {}, {"controller": "dse.lab:50011"})
    MockSession.assert_called_once_with("dse.lab", 50011, "dse.lab", 49999, progress=None)


def test_block_mtu_and_speed_mode_reach_the_trial(tmp_path, session_cls):
    _, session = session_cls
    _run(tmp_path, {}, {"controller": "d:1", "ethernet_mtu": 4500, "speed_mode": "100g_nrz_rs_fec"})
    params = session.configure.call_args.args[0]
    custom = params.trial["binding"]["custom_binding"]
    assert [b["nic_settings"]["ethernet_mtu"] for b in custom["nic_bindings"]] == [4500]
    assert [b["layer1"]["speed_mode"] for b in custom["physical_bindings"]] == [
        l1_speed_mode_to_proto("100g_nrz_rs_fec")
    ]


def test_provenance_speed_mode_is_the_one_the_session_read_off_the_trial(tmp_path, session_cls):
    _, session = session_cls
    session.collect.return_value = dataclasses.replace(
        session.collect.return_value, speed_mode="MODE_100GE_NRZ_RS_FEC"
    )
    result = _run(tmp_path, {}, {"controller": "d:1", "speed_mode": "400g_pam4_106g_kp4_fec"})
    assert result.metrics.artifacts["speed_mode"] == "MODE_100GE_NRZ_RS_FEC"


_MODULE_MTU_AND_SPEED = (
    "from fabricgym_kaidcb import helpers\n"
    "def params(n_ranks):\n"
    "    return {'trial': helpers.for_all_ranks(\n"
    "        n_ranks, nic=helpers.mtu(4500), layer1=helpers.speed_mode('100g_nrz_rs_fec'))}\n"
)


@pytest.fixture
def real_session():
    """The real KaiDcbSession over a fake DSE client: the trial is really assembled."""
    with (
        patch("fabricgym_kaidcb._runner._ensure_dse_running"),
        patch("fabricgym_kaidcb._dse.Client", return_value=_fake_client()) as client,
    ):
        yield client


def _run_real(tmp_path, flags, block):
    topo = _topology(
        _host("h1", "192.0.2.20", "192.0.2.21", "1.1"),
        _host("h2", "192.0.2.22", "192.0.2.23", "1.2"),
    )
    topo = topo.model_copy(update={"plugins": {"kaidcb": block}})
    wl = Workload(kind="kaidcb", message_sizes_mb=[1.0], extra={"keysight.kaidcb": flags})
    dump = tmp_path / "plugin"
    dump.mkdir()
    result = KaiDcbRunner(artifacts_dir=tmp_path, plugin_dir=dump).run(wl, topo)
    sent = json.loads((dump / "trial_request.json").read_text())
    return result, sent


def _sent_mtus(sent):
    """The two ranks' MTUs; the fake binding has spare slots beyond them."""
    bindings = sent["binding"]["custom_binding"]["nic_bindings"][:2]
    return [b["nic_settings"]["ethernet_mtu"] for b in bindings]


def test_params_module_beats_block(tmp_path, real_session):
    """Precedence is flag > params module > site block > default."""
    module = tmp_path / "mod.py"
    module.write_text(_MODULE_MTU_AND_SPEED)
    block = {"controller": "d:1", "ethernet_mtu": 9000, "speed_mode": "400g_pam4_106g_kp4_fec"}
    result, sent = _run_real(tmp_path, {"params_module": str(module)}, block)
    assert _sent_mtus(sent) == [4500, 4500]
    assert result.metrics.artifacts["ethernet_mtu"] == "4500"
    assert result.metrics.artifacts["speed_mode"] == "MODE_100GE_NRZ_RS_FEC"


def test_flag_beats_params_module_and_block(tmp_path, real_session):
    module = tmp_path / "mod.py"
    module.write_text(_MODULE_MTU_AND_SPEED)
    block = {"controller": "d:1", "ethernet_mtu": 9000}
    result, sent = _run_real(tmp_path, {"params_module": str(module), "ethernet_mtu": 1600}, block)
    assert _sent_mtus(sent) == [1600, 1600]
    assert result.metrics.artifacts["ethernet_mtu"] == "1600"


def test_provenance_speed_mode_is_never_empty_when_a_speed_applies(tmp_path, real_session):
    """With no flag, block or module speed, the topology's seed applies and is recorded."""
    result, _ = _run_real(tmp_path, {}, {"controller": "d:1"})
    assert result.metrics.artifacts["speed_mode"].startswith("MODE_")


def test_falsy_flag_mtu_beats_block_in_run(tmp_path, session_cls):
    _, session = session_cls
    _run(tmp_path, {"ethernet_mtu": 0}, {"controller": "d:1", "ethernet_mtu": 4500})
    assert "4500" not in str(session.configure.call_args.args[0].trial)
