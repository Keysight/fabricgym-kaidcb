"""KaiDcbSession: sync by-id job control over the DSE client."""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


import asyncio
import itertools
import json
from types import SimpleNamespace
from unittest import mock
from unittest.mock import AsyncMock, MagicMock

import grpc
import grpc.aio
import pandas as pd
from fabricgym.fabric import (
    DeclaredAddressing,
    DeclaredLinkAddress,
    DeclaredSvi,
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
    NodeRole,
)
from fabricgym.workloads import endpoints
from keysight_dse_models import bind_pb2, common_pb2, dse_infra_pb2, dse_pb2, kccb_pb2
from keysight_dse_models.dse_models import StorageV2_DataFileType
from pydantic import ValidationError
from structlog.testing import capture_logs

from fabricgym_kaidcb import _dse, helpers
from fabricgym_kaidcb._aliases import collective_to_proto
from fabricgym_kaidcb._params import KaiDcbParams
from fabricgym_kaidcb._session import KaiDcbSession, KaiDcbTrialResult, _ranks_from_endpoints
from tests.dse_fakes import dse_client_fake

pytestmark = pytest.mark.dse

# -- test helpers (mirrors tests/test_runner.py / tests/test_dse.py) --------


def _host(name, fabric_ip, peer_ip, port_id, l1=None, control="192.0.2.10", peer_port="eth1"):
    return DeployedNode(
        name=name,
        role=NodeRole.HOST,
        tier=-1,
        profile="netshoot-host",
        kind="linux",
        nos_version="latest",
        fabric_ip=fabric_ip,
        control_address=control,
        interfaces=[
            DeployedInterface(
                name=port_id,
                ip=fabric_ip,
                prefix_len=31,
                peer="switch1",
                peer_port=peer_port,
                peer_ip=peer_ip,
                l1_speed_mode=l1,
            ),
        ],
        executor=ExecutorConfig(type="ssh", host=control),
    )


def _topology(*hosts):
    return DeployedTopology(
        name="t",
        state=DeploymentState.DEPLOYED,
        platform="nic-host",
        nodes=list(hosts),
        links=[],
    )


def _endpoints():
    return endpoints(_topology())


def _topology_with_conflicting_addressing():
    """An L2-only topology whose declaration is incomplete: host1's port is
    declared, host2's is not. Ranks derive their addresses from the
    declaration, so a declared port can no longer disagree with the plan —
    an undeclared one is what the pre-flight still has to block (tier 1 is
    complete-or-error)."""
    topo = _topology(
        _host("host1", fabric_ip=None, peer_ip=None, port_id="1.1", control="127.0.0.1"),
        _host("host2", fabric_ip=None, peer_ip=None, port_id="1.2", control="127.0.0.1"),
    )
    return topo.model_copy(
        update={
            "addressing": DeclaredAddressing(
                links=[
                    DeclaredLinkAddress(
                        node="host1", interface="1.1", ip="192.168.3.5", prefix_len=24
                    )
                ]
            )
        }
    )


def _routed_topology():
    """Two chassis ports, each its own routed /30 on the switch — the
    per-port layout a lab with pre-existing routed switch ports declares.
    No address here falls inside the synthetic 192.168.3.0/24 scheme, so a
    rank can only carry these values by reading them from the declaration."""
    topo = _topology(
        _host("host1", None, None, "11", peer_port="Ethernet224"),
        _host("host2", None, None, "12", peer_port="Ethernet232"),
    )
    return topo.model_copy(
        update={
            "addressing": DeclaredAddressing(
                links=[
                    DeclaredLinkAddress(node="host1", interface="11", ip="21.1.1.2", prefix_len=30),
                    DeclaredLinkAddress(
                        node="switch1", interface="Ethernet224", ip="21.1.1.1", prefix_len=30
                    ),
                    DeclaredLinkAddress(node="host2", interface="12", ip="22.1.1.2", prefix_len=30),
                    DeclaredLinkAddress(
                        node="switch1", interface="Ethernet232", ip="22.1.1.1", prefix_len=30
                    ),
                ]
            )
        }
    )


def _resp_from(states_iter):
    """Async GetTrialState reader: pulls the next queued state from
    ``states_iter``. Pass an already-repeating iterator (e.g.
    ``itertools.chain(states, itertools.repeat(last))``) if more calls than
    queued states might occur."""

    async def _read(*_args, **_kwargs):
        return dse_pb2.GetTrialStateResponse(state=next(states_iter))

    return _read


def _unimplemented_rpc_error() -> grpc.aio.AioRpcError:
    return grpc.aio.AioRpcError(grpc.StatusCode.UNIMPLEMENTED, MagicMock(), MagicMock())


def _trial_proto_with_kccb() -> "dse_pb2.Trial":
    """A server-side Trial as detached collect() would fetch it: a real kccb
    config (exercising trial_sweep_info) plus the uuid tag by-id access
    verifies against."""
    kccb = kccb_pb2.Config(
        benchmark=kccb_pb2.Benchmark(
            collective_algorithm=common_pb2.Algorithm(system=collective_to_proto("all_to_all")),
            datasize=kccb_pb2.Datasize(start=2 * 1024**3, step=2, end=2 * 1024**3),
            iterations=1,
        )
    )
    return dse_pb2.Trial(kccb=kccb, tags=["uuid:detached-id"])


def _fake_binding(slots: int = 8) -> "bind_pb2.Binding":
    """``slots`` generous enough to cover every rank count exercised in this
    file (single-host preflight fixtures through two-host Clos topologies)
    without every caller having to know its own rank count up front."""
    fake_binding = bind_pb2.Binding()
    for _ in range(slots):
        fake_binding.custom_binding.physical_bindings.add()
        fake_binding.custom_binding.nic_bindings.add()
    return fake_binding


def _fake_summary_df() -> pd.DataFrame:
    """Minimal summary DataFrame accepted by summary_df_to_metrics."""
    return pd.DataFrame(
        {
            "Data size (B)": [1048576],
            "Collective Time (ms)": [10.0],
            "Busbw (GB/s)": [100.0],
            "Ideal (%)": [95.0],
        }
    )


def _fake_client(state=dse_pb2.UNCONFIGURED):
    client = dse_client_fake()
    client.create_binding.configure_mock(
        return_value=dse_pb2.CreateBindingResponse(binding=_fake_binding())
    )
    run_started = asyncio.Event()

    async def _run_trial_stream(status_callback=None):
        run_started.set()

    # The real run_trial is sync and returns the Task it scheduled.
    client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
        _run_trial_stream(status_callback)
    )
    client._run_started = run_started
    client._dse_client.GetTrialState = AsyncMock(
        return_value=dse_pb2.GetTrialStateResponse(state=state)
    )
    client.get_trial_report_details.configure_mock(return_value=MagicMock(result_id="rid"))

    async def _read(result_id, ft):
        return _fake_summary_df() if ft is StorageV2_DataFileType.SUMMARY else None

    client.results.read_dataframe.configure_mock(side_effect=_read)
    return client


def _session_with(client):
    with mock.patch("fabricgym_kaidcb._dse.Client", return_value=client):
        return KaiDcbSession("localhost", 50001, "localhost", 49999)


def _switch(name, role, tier, port_count, l1="800g_pam4_212g_kp4_fec"):
    return DeployedNode(
        name=name,
        role=role,
        tier=tier,
        profile="switch",
        kind="sonic",
        nos_version="latest",
        control_address="192.0.2.20",
        interfaces=[
            DeployedInterface(
                name=f"Ethernet{i}",
                peer="x",
                peer_port="y",
                l1_speed_mode=l1,
            )
            for i in range(port_count)
        ],
        executor=ExecutorConfig(type="ssh", host="192.0.2.20"),
    )


def _clos_topology():
    """Two hosts under a two-tier leaf/spine fabric."""
    return _topology(
        _host("h1", "192.168.3.2", "192.168.3.1", "1.1", l1="400g_pam4_106g_kp4_fec"),
        _host("h2", "192.168.3.3", "192.168.3.1", "1.2", l1="400g_pam4_106g_kp4_fec"),
        _switch("l1", NodeRole.LEAF, 1, 32),
        _switch("s1", NodeRole.SPINE, 2, 64),
    )


def _bound_infrastructure(client):
    """The Infrastructure the session asked CreateBinding to bind."""
    return client.create_binding.await_args.kwargs["infrastructure_profile"].infrastructure


# -- rank derivation (moved from tests/test_runner.py) -----------------------


def test_ranks_from_endpoints_uses_fabric_ips_when_present():
    topo = _topology(
        _host("h1", "192.0.2.20", "192.0.2.21", "p1", l1="100g_pam4_rs_fec"),
        _host("h2", "192.0.2.22", "192.0.2.23", "p2", l1="100g_pam4_rs_fec"),
    )
    ranks = _ranks_from_endpoints(endpoints(topo))
    assert ranks[0].host_ip == "192.0.2.20"
    assert ranks[0].gw_ip == "192.0.2.21"
    assert ranks[0].chassis_ip == "192.0.2.10"
    assert ranks[0].port_id == "p1"


def test_ranks_from_endpoints_synthesizes_ips_for_l2_only():
    """L2-only platforms omit IPs; the runner must synthesize parseable ones."""
    topo = _topology(
        _host("h1", None, None, "1.1", l1="100g_pam4_rs_fec"),
        _host("h2", None, None, "1.2", l1="100g_pam4_rs_fec"),
    )
    ranks = _ranks_from_endpoints(endpoints(topo))
    host_ips = [r.host_ip for r in ranks]
    assert "" not in host_ips
    assert len(set(host_ips)) == len(host_ips)
    for ip in host_ips:
        assert len(ip.split(".")) == 4


class TestRanksDeriveFromDeclaredLinks:
    """Slice-3 derivation: the rank plan reads the fabric's declared per-port
    addresses before falling back to the synthetic scheme. Before it, a
    fabric declaring anything but the synthetic addresses could never pass
    the tier-1 pre-flight, because ranks were built without looking."""

    def test_each_rank_takes_its_ports_address_prefix_and_gateway(self):
        topo = _routed_topology()
        ranks = _ranks_from_endpoints(endpoints(topo), topo)
        assert [(r.host_ip, r.prefix, r.gw_ip) for r in ranks] == [
            ("21.1.1.2", 30, "21.1.1.1"),
            ("22.1.1.2", 30, "22.1.1.1"),
        ]

    def test_gateway_falls_back_to_the_svi_containing_the_host(self):
        topo = _topology(_host("host1", None, None, "1.1")).model_copy(
            update={
                "addressing": DeclaredAddressing(
                    links=[
                        DeclaredLinkAddress(
                            node="host1", interface="1.1", ip="10.20.0.5", prefix_len=24
                        )
                    ],
                    svis=[
                        DeclaredSvi(
                            node="switch1", vlan=7, ip="10.20.0.1", prefix_len=24, tagged=False
                        )
                    ],
                )
            }
        )
        (rank,) = _ranks_from_endpoints(endpoints(topo), topo)
        assert (rank.host_ip, rank.gw_ip) == ("10.20.0.5", "10.20.0.1")

    def test_an_off_subnet_switch_port_address_does_not_shadow_the_svi(self):
        """The peer port is declared, but for some other subnet — it is not
        this host's gateway, so the covering SVI still is."""
        topo = _topology(_host("host1", None, None, "1.1", peer_port="Ethernet8")).model_copy(
            update={
                "addressing": DeclaredAddressing(
                    links=[
                        DeclaredLinkAddress(
                            node="host1", interface="1.1", ip="10.20.0.5", prefix_len=24
                        ),
                        DeclaredLinkAddress(
                            node="switch1", interface="Ethernet8", ip="10.99.0.1", prefix_len=24
                        ),
                    ],
                    svis=[
                        DeclaredSvi(
                            node="switch1", vlan=7, ip="10.20.0.1", prefix_len=24, tagged=False
                        )
                    ],
                )
            }
        )
        (rank,) = _ranks_from_endpoints(endpoints(topo), topo)
        assert rank.gw_ip == "10.20.0.1"

    def test_a_declared_host_with_no_gateway_in_its_subnet_is_an_error(self):
        """Without a declared switch port or SVI to take a gateway from, the
        fallback is the synthetic 192.168.3.1 — off-subnet for this host, so
        gateway ARP could never be answered. That must fail loudly here, not
        surface mid-run as an ACK timeout."""
        topo = _topology(_host("host1", None, None, "11")).model_copy(
            update={
                "addressing": DeclaredAddressing(
                    links=[
                        DeclaredLinkAddress(
                            node="host1", interface="11", ip="21.1.1.2", prefix_len=24
                        )
                    ]
                )
            }
        )
        with pytest.raises(ValueError, match=r"host1.*21\.1\.1\.2/24.*gateway"):
            _ranks_from_endpoints(endpoints(topo), topo)

    def test_an_undeclared_port_keeps_the_synthetic_address(self):
        topo = _topology_with_conflicting_addressing()
        ranks = _ranks_from_endpoints(endpoints(topo), topo)
        assert [r.host_ip for r in ranks] == ["192.168.3.5", "192.168.3.3"]

    def test_an_incomplete_declaration_fails_preflight_on_the_undeclared_port_only(self):
        topo = _topology_with_conflicting_addressing()
        session = _session_with(_fake_client())
        try:
            with pytest.raises(ValueError) as excinfo:
                session.configure(KaiDcbParams(), topo, endpoints(topo))
        finally:
            session.close()
        message = str(excinfo.value)
        assert "(1 of 2 ports differ)" in message
        assert "host2 / 1.2" in message and "NOT DECLARED" in message

    def test_a_per_port_routed_fabric_configures_with_its_declared_addresses(self):
        topo = _routed_topology()
        client = _fake_client()
        session = _session_with(client)
        try:
            session.configure(KaiDcbParams(), topo, endpoints(topo))
        finally:
            session.close()
        configured = client.configure_trial.await_args.args[0]
        wire = [
            (a.ip_address, a.ip_prefix, a.ip_gateway_address)
            for a in (
                b.nic_settings.ipv4_addressing
                for b in configured.binding.custom_binding.nic_bindings[:2]
            )
        ]
        assert wire == [("21.1.1.2", 30, "21.1.1.1"), ("22.1.1.2", 30, "22.1.1.1")]


# -- KaiDcbSession -----------------------------------------------------------


def test_configure_derives_ranks_runs_preflight_and_returns_id():
    client = _fake_client()
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        assert isinstance(trial_id, str) and len(trial_id) == 36  # uuid4
        client.configure_trial.assert_awaited_once()
        trial = client.configure_trial.await_args.args[0]
        assert f"uuid:{trial_id}" in list(trial.tags)
    finally:
        session.close()


def test_configure_dumps_request_before_configure_rpc(tmp_path):
    client = _fake_client()
    dump = tmp_path / "trial_request.json"
    client.configure_trial.configure_mock(side_effect=RuntimeError("boom"))
    session = _session_with(client)
    try:
        with pytest.raises(RuntimeError, match="boom"):
            session.configure(KaiDcbParams(), _topology(), _endpoints(), request_dump_path=dump)
        assert dump.exists() and json.loads(dump.read_text())
    finally:
        session.close()


def test_configure_preflight_failure_is_valueerror_before_any_rpc():
    client = _fake_client()
    session = _session_with(client)
    topo = _topology_with_conflicting_addressing()
    try:
        with pytest.raises(ValueError):
            session.configure(KaiDcbParams(), topo, endpoints(topo))
        client.create_binding.assert_not_awaited()
    finally:
        session.close()


def test_start_wait_collect_happy_path():
    client = _fake_client()
    # The first call is configure()'s conflict-guard check (UNCONFIGURED: no
    # trial already running); state then flips to terminal once the run
    # task has fired.
    states = itertools.chain(
        [dse_pb2.UNCONFIGURED, dse_pb2.RUN_IN_PROGRESS], itertools.repeat(dse_pb2.RUN_SUCCESSFUL)
    )
    client._dse_client.GetTrialState = AsyncMock(side_effect=_resp_from(states))
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)
        session.wait(trial_id, timeout=10)
        result = session.collect(trial_id, measured_bandwidth_gbps=100.0)
        assert result.trial_id == trial_id
        assert "summary" in result.frames
        assert result.metrics.jct_seconds > 0
        assert result.request_json and json.loads(result.request_json)
        assert isinstance(result, KaiDcbTrialResult)
    finally:
        session.close()


def test_start_unknown_id_raises():
    session = _session_with(_fake_client())
    try:
        with pytest.raises(RuntimeError, match="configure"):
            session.start("not-a-configured-trial")
    finally:
        session.close()


def test_wait_raises_when_start_was_never_called():
    """A locally-known record with no task yet (configure() ran, start()
    didn't) is a local-usage error, not a detached-access case."""
    session = _session_with(_fake_client())
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        with pytest.raises(RuntimeError, match=r"start\(\) was never called"):
            session.wait(trial_id)
    finally:
        session.close()


def test_wait_surfaces_run_task_error():
    # Fixed at CONFIGURATION_SUCCESSFUL (never leaves the "still configuring"
    # set) so _await_acceptance's loop can only exit by observing the run
    # task's failure — the default UNCONFIGURED state would let it exit via
    # the state check before the task has had a chance to fail, making the
    # test racy.
    client = _fake_client(state=dse_pb2.CONFIGURATION_SUCCESSFUL)

    async def _run_trial_stream(status_callback=None):
        raise RuntimeError("stream died")

    # The real run_trial is sync and returns the Task it scheduled.
    client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
        _run_trial_stream(status_callback)
    )
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        with pytest.raises(RuntimeError, match="stream died"):
            session.start(trial_id)  # acceptance check surfaces the failure
    finally:
        session.close()


def test_start_await_acceptance_trusts_task_when_state_unavailable(monkeypatch):
    """DseStateUnavailable during acceptance polling: grace period, then
    trust the (still-running) task rather than failing the launch."""
    client = _fake_client()
    hold = asyncio.Event()

    async def _run_trial_stream(status_callback=None):
        await hold.wait()

    # The real run_trial is sync and returns the Task it scheduled.
    client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
        _run_trial_stream(status_callback)
    )
    client._dse_client.GetTrialState = AsyncMock(side_effect=_unimplemented_rpc_error())
    sleeps: list[float] = []
    monkeypatch.setattr("fabricgym_kaidcb._session.time.sleep", sleeps.append)
    session = _session_with(client)
    record = None
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)  # must not raise: grace period, then trust the task
        assert sleeps == [2.0]
        record = session._trials[trial_id]
    finally:
        if record is not None:
            # Let the still-running task finish before the loop is torn down.
            async def _release():
                hold.set()
                await record.task

            session._loop.submit(_release(), timeout=5)
        session.close()


def test_start_raises_after_acceptance_deadline(monkeypatch):
    """The acceptance deadline is the only guard against start() hanging
    forever on a wedged DSE that never leaves the configuration phase (and
    whose run task never finishes either). Pin the state at
    CONFIGURATION_IN_PROGRESS and shrink the deadline so the loop exhausts
    it in real time on the order of milliseconds, not 30s.

    The first GetTrialState call is configure()'s own conflict-guard check
    (reads UNCONFIGURED, so it doesn't itself think a trial is already
    running); every call after that is _await_acceptance's polling loop,
    pinned at CONFIGURATION_IN_PROGRESS forever."""
    client = _fake_client()
    states = itertools.chain(
        [dse_pb2.UNCONFIGURED], itertools.repeat(dse_pb2.CONFIGURATION_IN_PROGRESS)
    )
    client._dse_client.GetTrialState = AsyncMock(side_effect=_resp_from(states))
    hold = asyncio.Event()

    async def _run_trial_stream(status_callback=None):
        await hold.wait()

    # The real run_trial is sync and returns the Task it scheduled.
    client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
        _run_trial_stream(status_callback)
    )
    monkeypatch.setattr("fabricgym_kaidcb._session._START_DEADLINE_S", 0.01)
    monkeypatch.setattr("fabricgym_kaidcb._session.time.sleep", lambda _s: None)
    session = _session_with(client)
    record = None
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        with pytest.raises(RuntimeError, match="did not accept the launch"):
            session.start(trial_id)
        record = session._trials[trial_id]
    finally:
        if record is not None:

            async def _release():
                hold.set()
                await record.task

            session._loop.submit(_release(), timeout=5)
        session.close()


def test_wait_timeout_raises_but_trial_keeps_running():
    """wait()'s timeout is advisory: asyncio.shield keeps the run task alive
    across a TimeoutError so a caller's short poll doesn't abort the trial."""
    client = _fake_client()
    hold = asyncio.Event()

    async def _run_trial_stream(status_callback=None):
        await hold.wait()

    # The real run_trial is sync and returns the Task it scheduled.
    client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
        _run_trial_stream(status_callback)
    )
    session = _session_with(client)
    record = None
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)
        with pytest.raises(TimeoutError):
            session.wait(trial_id, timeout=0.05)
        record = session._trials[trial_id]
        assert not record.task.done()
    finally:
        if record is not None:

            async def _finish():
                hold.set()
                await record.task

            session._loop.submit(_finish(), timeout=5)
        session.close()


def test_wait_raises_when_trial_ends_in_error_state():
    """_raise_if_failed: ERROR is a failure even though the run task itself
    ended cleanly (the stream can close normally while the server-side
    trial still failed)."""
    # Pinned constant (not an iterator) rather than a state sequence: the
    # acceptance loop may or may not consume a trial_state call before the
    # run task completes (task-completion timing is a race from the
    # caller's thread), so a sequence risks _raise_if_failed reading the
    # wrong queued element. A pinned state is read identically no matter
    # how many times — or when — it's polled.
    client = _fake_client(state=dse_pb2.ERROR)
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)
        with pytest.raises(RuntimeError, match="ERROR"):
            session.wait(trial_id, timeout=10)
    finally:
        session.close()


def test_wait_raises_when_trial_ends_aborted():
    """_raise_if_failed: a trial ABORTED out from under the session (e.g. by
    another client) must not read as success just because the local run
    task ended cleanly."""
    client = _fake_client(state=dse_pb2.ABORTED)
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)
        with pytest.raises(RuntimeError, match="ABORTED"):
            session.wait(trial_id, timeout=10)
    finally:
        session.close()


def test_wait_trusts_clean_task_when_state_unavailable_post_run(monkeypatch):
    """_raise_if_failed: GetTrialState raising UNIMPLEMENTED after the run
    task completes cleanly is trusted (legacy success signal) rather than
    treated as a failure."""
    client = _fake_client()
    client._dse_client.GetTrialState = AsyncMock(side_effect=_unimplemented_rpc_error())
    # _await_acceptance's DseStateUnavailable branch sleeps 2s for real
    # grace; mock it so this test doesn't pay that wall-clock cost whether
    # or not acceptance happens to hit that branch before the run task
    # (which completes almost immediately) is observed as done.
    monkeypatch.setattr("fabricgym_kaidcb._session.time.sleep", lambda _s: None)
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)
        session.wait(trial_id, timeout=10)  # must not raise
    finally:
        session.close()


def test_wait_raises_on_detached_trial_id_not_known_to_server():
    """A detached id that doesn't match the server's current trial is
    rejected before any polling — by-id access only reaches the server's
    current trial."""
    client = _fake_client()
    client.get_trial.configure_mock(return_value=dse_pb2.Trial(tags=["uuid:some-other-trial"]))
    session = _session_with(client)
    try:
        with pytest.raises(RuntimeError, match="not the trial DSE knows about"):
            session.wait("some-other-session-trial-id")
    finally:
        session.close()


def test_collect_raises_on_detached_trial_id_not_known_to_server():
    client = _fake_client()
    client.get_trial.configure_mock(return_value=dse_pb2.Trial(tags=["uuid:some-other-trial"]))
    session = _session_with(client)
    try:
        with pytest.raises(RuntimeError, match="not the trial DSE knows about"):
            session.collect("some-other-session-trial-id")
    finally:
        session.close()


def test_progress_bridge_attached_when_progress_given():
    client = _fake_client()
    events = []
    with mock.patch("fabricgym_kaidcb._dse.Client", return_value=client):
        session = KaiDcbSession(progress=events.append)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        callback = client.configure_trial.await_args.kwargs["status_callback"]
        callback(SimpleNamespace(log_messages="Running for data size 2147483648"))
        assert events and events[-1].levels[-1].label == "iteration"
        assert trial_id
    finally:
        session.close()


def test_context_manager_closes_loop():
    client = _fake_client()
    with mock.patch("fabricgym_kaidcb._dse.Client", return_value=client):
        with KaiDcbSession() as session:
            assert session is not None
    # after close, submitting is impossible: methods raise cleanly.
    with pytest.raises(RuntimeError, match="session is closed"):
        session.poll("x")


def test_session_close_is_idempotent():
    client = _fake_client()
    session = _session_with(client)
    session.close()
    session.close()  # must not raise


# -- poll / abort / conflict guard / detached by-id --------------------------


def test_poll_returns_state_name_and_verifies_id_when_detached():
    client = _fake_client(state=dse_pb2.RUN_IN_PROGRESS)
    client.get_trial.configure_mock(return_value=dse_pb2.Trial(tags=["fabricgym", "uuid:known-id"]))
    session = _session_with(client)
    try:
        assert session.poll("known-id") == "RUN_IN_PROGRESS"
        with pytest.raises(RuntimeError, match="unknown-id"):
            session.poll("unknown-id")
    finally:
        session.close()


def test_configure_refuses_while_a_trial_runs():
    client = _fake_client(state=dse_pb2.RUN_IN_PROGRESS)
    client.get_trial.configure_mock(return_value=dse_pb2.Trial(tags=["uuid:other-trial"]))
    session = _session_with(client)
    try:
        with pytest.raises(RuntimeError, match="other-trial"):
            session.configure(KaiDcbParams(), _topology(), _endpoints())
        client.create_binding.assert_not_awaited()
    finally:
        session.close()


def test_configure_proceeds_with_warning_when_state_rpc_unimplemented():
    client = _fake_client()
    client._dse_client.GetTrialState = AsyncMock(side_effect=_unimplemented_rpc_error())
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        assert trial_id
    finally:
        session.close()


def test_configure_evicts_prior_trial_records_so_stale_ids_are_rejected():
    """A session addresses one configured trial at a time. After a second
    configure(), by-id access to the first (now stale) trial id must not
    silently return the second trial's data — it must be rejected via the
    same honest uuid-mismatch error detached access uses. The current
    trial's attached (unverified) access keeps working unchanged."""
    client = _fake_client()
    # First call is configure(trial 1)'s conflict-guard check (UNCONFIGURED:
    # nothing running yet); flips to RUN_IN_PROGRESS then terminal once
    # trial 1's run task fires and wait() observes it; stays terminal
    # (including for configure(trial 2)'s own guard check, and trial 2's
    # own poll()).
    states = itertools.chain(
        [dse_pb2.UNCONFIGURED, dse_pb2.RUN_IN_PROGRESS], itertools.repeat(dse_pb2.RUN_SUCCESSFUL)
    )
    client._dse_client.GetTrialState = AsyncMock(side_effect=_resp_from(states))
    session = _session_with(client)
    try:
        trial1_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial1_id)
        session.wait(trial1_id, timeout=10)  # trial 1 now terminal

        trial2_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        assert trial1_id not in session._trials  # evicted

        # The server's current trial is now trial 2 — by-id access to the
        # stale trial1_id must verify against it and fail, not silently
        # return trial 2's data under trial 1's id.
        client.get_trial.configure_mock(return_value=dse_pb2.Trial(tags=[f"uuid:{trial2_id}"]))
        with pytest.raises(RuntimeError, match="not the trial DSE knows about"):
            session.poll(trial1_id)
        with pytest.raises(RuntimeError, match="not the trial DSE knows about"):
            session.collect(trial1_id)
        with pytest.raises(RuntimeError, match="not the trial DSE knows about"):
            session.abort(trial1_id)

        # trial 2's own attached (current) access is unaffected.
        assert session.poll(trial2_id) == "RUN_SUCCESSFUL"
    finally:
        session.close()


def test_abort_sends_rpc_then_cancels_local_task_and_settles():
    """ABORTED is abort()'s own expected settling state, not a failure —
    unlike wait()'s default failure_states, which does treat ABORTED as a
    failure (see test_wait_raises_when_trial_ends_aborted and
    test_detached_wait_raises_when_trial_ends_aborted)."""
    client = _fake_client(state=dse_pb2.ABORTED)
    client.abort_trial.configure_mock(
        return_value=dse_pb2.AbortTrialResponse(state=dse_pb2.ABORT_INITIATED)
    )
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)
        session.abort(trial_id)  # must not raise despite settling at ABORTED
        client.abort_trial.assert_awaited_once()
    finally:
        session.close()


def test_abort_cancels_live_task_after_sending_rpc():
    """The cancel branch (record.task is not None and not done()) is
    otherwise untested: _fake_client's default _run_trial returns
    immediately, so by the time abort() runs in the other abort tests the
    run task is already done and _cancel_task is never invoked. Hold the
    run task open on an asyncio.Event (same pattern as
    test_start_await_acceptance_trusts_task_when_state_unavailable) so
    abort() has a live task to cancel, and confirm the abort RPC fires
    before the local task is cancelled."""
    client = _fake_client(state=dse_pb2.ABORTED)
    hold = asyncio.Event()
    call_order: list[str] = []

    async def _run_trial_stream(status_callback=None):
        await hold.wait()

    # The real run_trial is sync and returns the Task it scheduled.
    client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
        _run_trial_stream(status_callback)
    )

    def _record_abort_rpc(*_args, **_kwargs):
        call_order.append("abort_rpc")
        return dse_pb2.AbortTrialResponse(state=dse_pb2.ABORT_INITIATED)

    client.abort_trial.configure_mock(side_effect=_record_abort_rpc)
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.start(trial_id)
        record = session._trials[trial_id]
        assert not record.task.done()  # still blocked on `hold`

        session.abort(trial_id)
        client.abort_trial.assert_awaited_once()

        # abort() only requests cancellation (the loop.submit call for
        # _cancel_task doesn't wait for the task to observe it); await
        # settlement explicitly here for a deterministic assertion.
        async def _await_cancelled():
            try:
                await record.task
            except asyncio.CancelledError:
                pass
            call_order.append("task_cancelled")

        session._loop.submit(_await_cancelled(), timeout=5)
        assert record.task.cancelled()
        assert call_order == ["abort_rpc", "task_cancelled"]
    finally:
        hold.set()
        session.close()


def test_abort_tolerates_start_never_having_been_called():
    """abort()'s local-task cleanup must not assume start() succeeded
    (Task 6 leaves record.task set even when start() failed acceptance) —
    here record.task is None outright (start() was never called at all)."""
    client = _fake_client(state=dse_pb2.ABORTED)
    client.abort_trial.configure_mock(
        return_value=dse_pb2.AbortTrialResponse(state=dse_pb2.ABORT_INITIATED)
    )
    session = _session_with(client)
    try:
        trial_id = session.configure(KaiDcbParams(), _topology(), _endpoints())
        session.abort(trial_id)  # must not raise: no task to cancel
        client.abort_trial.assert_awaited_once()
    finally:
        session.close()


def test_detached_wait_polls_to_terminal():
    states = iter([dse_pb2.RUN_IN_PROGRESS, dse_pb2.RUN_SUCCESSFUL])
    client = _fake_client()
    client._dse_client.GetTrialState = AsyncMock(side_effect=_resp_from(states))
    client.get_trial.configure_mock(return_value=dse_pb2.Trial(tags=["uuid:detached-id"]))
    session = _session_with(client)
    try:
        with mock.patch("fabricgym_kaidcb._session._DETACHED_POLL_INTERVAL_S", 0.01):
            session.wait("detached-id", timeout=10)
    finally:
        session.close()


def test_detached_wait_raises_when_trial_ends_aborted():
    """wait()'s default failure_states treats ABORTED as a failure even
    detached — an id another client aborted must not read as success."""
    client = _fake_client(state=dse_pb2.ABORTED)
    client.get_trial.configure_mock(return_value=dse_pb2.Trial(tags=["uuid:detached-id"]))
    session = _session_with(client)
    try:
        with mock.patch("fabricgym_kaidcb._session._DETACHED_POLL_INTERVAL_S", 0.01):
            with pytest.raises(RuntimeError, match="ABORTED"):
                session.wait("detached-id", timeout=10)
    finally:
        session.close()


def test_detached_collect_recovers_sweep_info_from_server_trial():
    client = _fake_client(state=dse_pb2.RUN_SUCCESSFUL)
    client.get_trial.configure_mock(return_value=_trial_proto_with_kccb())
    session = _session_with(client)
    try:
        result = session.collect("detached-id", measured_bandwidth_gbps=None)
        assert result.request_json is None and "summary" in result.frames
    finally:
        session.close()


def test_resp_from_repeats_last_value_once_chained():
    """The helper itself is a thin `next()` wrapper; the repeat-forever
    property comes from chaining the input, per the module docstring."""
    states = itertools.chain([dse_pb2.RUN_IN_PROGRESS], itertools.repeat(dse_pb2.RUN_SUCCESSFUL))
    reader = _resp_from(states)
    first = asyncio.run(reader())
    second = asyncio.run(reader())
    third = asyncio.run(reader())
    assert first.state == dse_pb2.RUN_IN_PROGRESS
    assert second.state == dse_pb2.RUN_SUCCESSFUL
    assert third.state == dse_pb2.RUN_SUCCESSFUL


# -- Task 10: derived fabric, validate-before-RPC, the overrides ------------


class TestConfigureUsesTheDerivedFabric:
    def test_a_clos_topology_reaches_create_binding_as_a_clos(self):
        topo = _clos_topology()
        client = _fake_client()
        session = _session_with(client)
        try:
            session.configure(KaiDcbParams(), topo, endpoints(topo))
            infra = _bound_infrastructure(client)
            assert infra.fabric.WhichOneof("type") == "clos"
            assert infra.fabric.clos.host_count == 2
            assert [t.switch_radix for t in infra.fabric.clos.tier_configs] == [32, 64]
        finally:
            session.close()

    def test_a_flat_topology_still_sends_the_blackbox(self):
        """Guards the promise that flat labs see no Ideal (%) shift."""
        topo = _topology(
            _host("h1", "192.168.3.2", "192.168.3.1", "1.1"),
            _host("h2", "192.168.3.3", "192.168.3.1", "1.2"),
        )
        client = _fake_client()
        session = _session_with(client)
        try:
            session.configure(KaiDcbParams(), topo, endpoints(topo))
            assert _bound_infrastructure(client).fabric.blackbox.name == "single switch"
        finally:
            session.close()

    def test_a_passthrough_fabric_wins_over_the_derivation(self):
        """What replaced fabric_override: the derived Clos is a seed
        build_infrastructure merges before the passthrough, so a deliberate
        blackbox comparison is an ordinary write at the vendor's own path."""
        topo = _clos_topology()
        client = _fake_client()
        session = _session_with(client)
        try:
            session.configure(
                KaiDcbParams(infrastructure={"fabric": {"blackbox": {"name": "comparison"}}}),
                topo,
                endpoints(topo),
            )
            assert _bound_infrastructure(client).fabric.blackbox.name == "comparison"
        finally:
            session.close()

    def test_an_invalid_fabric_write_is_caught_before_create_binding(self):
        """The vendor-schema check that derive_fabric's override branch used
        to do. merge_dict does it now, at the same point in the sequence: a
        typo must not reach CreateBinding."""
        topo = _clos_topology()
        client = _fake_client()
        session = _session_with(client)
        try:
            with pytest.raises(ValueError, match="nope"):
                session.configure(
                    KaiDcbParams(infrastructure={"fabric": {"nope": {}}}),
                    topo,
                    endpoints(topo),
                )
            client.create_binding.assert_not_awaited()
        finally:
            session.close()

    def test_a_deliberate_fabric_override_is_not_a_foot_gun_and_does_not_warn(self):
        """It used to log at INFO to distinguish it from addressing_override's
        WARNING. Neither flag exists now, and a passthrough write needs no
        announcement — but it must not have become a *warning* either."""
        topo = _clos_topology()
        session = _session_with(_fake_client())
        try:
            with capture_logs() as logs:
                session.configure(
                    KaiDcbParams(infrastructure={"fabric": {"blackbox": {"name": "comparison"}}}),
                    topo,
                    endpoints(topo),
                )
            assert not [log for log in logs if log.get("log_level") == "warning"]
        finally:
            session.close()

    def test_the_result_reports_the_provenance_read_off_the_assembled_trial(self):
        """The four run-level artifacts the runner stashes. They used to be
        read off KaiDcbParams, which worked only while a friendly field was
        each value's single writer; with the passthrough open the params
        object no longer knows what reached the wire, so they are read from
        slot 0 of the assembled trial instead."""
        from fabricgym_kaidcb import helpers

        topo = _clos_topology()
        session = _session_with(_fake_client())
        try:
            params = KaiDcbParams(
                trial=helpers.deep_merge(
                    helpers.collective("all_reduce_bi_ring"),
                    helpers.for_all_ranks(
                        2,
                        nic=helpers.deep_merge(
                            helpers.mtu(4500),
                            helpers.pfc([3, 4]),
                            helpers.dscp(3),
                            {
                                "congestion_control": {
                                    "dcqcn_rate_control": {"enabled": True},
                                    "ecn": {"data_ecn_bits": "ECN_ECT1"},
                                }
                            },
                        ),
                    ),
                )
            )
            trial_id = session.configure(params, topo, endpoints(topo))
            session.start(trial_id)
            session.wait(trial_id)
            result = session.collect(trial_id)
            assert result.ethernet_mtu == 4500
            assert result.pfc_priorities == "3,4"
            assert result.dcqcn_enabled is True
            assert result.collective_algorithm == "ALGO_ALL_REDUCE_BIDIRECTIONAL_RING"
        finally:
            session.close()

    def test_the_default_provenance_reports_the_defaults(self):
        topo = _clos_topology()
        session = _session_with(_fake_client())
        try:
            trial_id = session.configure(KaiDcbParams(), topo, endpoints(topo))
            session.start(trial_id)
            session.wait(trial_id)
            result = session.collect(trial_id)
            assert result.ethernet_mtu == 9000
            assert result.pfc_priorities == "3"  # PFC is on by default
            assert result.dcqcn_enabled is False
            assert result.collective_algorithm == "ALGO_ALL_TO_ALL_PARALLEL"
            # Nothing set a speed: the topology's seed is what the trial uses.
            assert result.speed_mode == "MODE_400GE_PAM4_106G_KP4_FEC"
        finally:
            session.close()

    def test_disabled_pfc_reports_the_off_sentinel(self):
        """Provenance renders a disabled PFC as "off", not as the "0" the
        legacy single-element priorities list would otherwise print. PFC is
        on by default now, so this states the off state explicitly."""
        from fabricgym_kaidcb import helpers

        topo = _clos_topology()
        session = _session_with(_fake_client())
        try:
            params = KaiDcbParams(trial=helpers.for_all_ranks(2, nic=helpers.pfc([])))
            trial_id = session.configure(params, topo, endpoints(topo))
            session.start(trial_id)
            session.wait(trial_id)
            assert session.collect(trial_id).pfc_priorities == "off"
        finally:
            session.close()

    def test_the_result_reports_which_fabric_model_was_sent(self):
        topo = _clos_topology()
        client = _fake_client()
        session = _session_with(client)
        try:
            trial_id = session.configure(KaiDcbParams(), topo, endpoints(topo))
            session.start(trial_id)
            session.wait(trial_id)
            assert session.collect(trial_id).fabric_model == "clos"
        finally:
            session.close()

    def test_a_detached_collect_recovers_fabric_model_from_the_fetched_trial(self):
        """No local record (a fresh session attaching by id): fabric_model
        comes back off the fetched trial's binding, not a local record."""
        trial = _trial_proto_with_kccb()
        infra = dse_infra_pb2.Infrastructure()
        infra.fabric.clos.host_count = 2
        trial.binding.infrastructure_profile.infrastructure.CopyFrom(infra)
        client = _fake_client(state=dse_pb2.RUN_SUCCESSFUL)
        client.get_trial.configure_mock(return_value=trial)
        session = _session_with(client)
        try:
            assert session.collect("detached-id").fabric_model == "clos"
        finally:
            session.close()

    def test_a_detached_collect_without_a_round_tripped_profile_falls_back_to_unknown(self):
        """The server did not round-trip an infrastructure profile onto the
        binding (e.g. a legacy server) — this must degrade to "unknown",
        never raise."""
        trial = _trial_proto_with_kccb()  # binding.infrastructure_profile untouched
        client = _fake_client(state=dse_pb2.RUN_SUCCESSFUL)
        client.get_trial.configure_mock(return_value=trial)
        session = _session_with(client)
        try:
            assert session.collect("detached-id").fabric_model == "unknown"
        finally:
            session.close()


class TestConfigureValidatesBeforeAnyRpc:
    def test_incoherent_params_never_reach_create_binding(self):
        topo = _topology(
            _host("h1", "192.168.3.2", "192.168.3.1", "1.1"),
            _host("h2", "192.168.3.3", "192.168.3.1", "1.2"),
        )
        client = _fake_client()
        session = _session_with(client)
        try:
            with pytest.raises(ValueError, match="pfc_priorities"):
                session.configure(KaiDcbParams(pfc_priorities=(3,), dscp=0), topo, endpoints(topo))
            client.create_binding.assert_not_awaited()
        finally:
            session.close()

    def test_validation_runs_before_the_conflict_guard(self):
        """A params typo should not depend on the server being reachable."""
        topo = _topology(
            _host("h1", "192.168.3.2", "192.168.3.1", "1.1"),
            _host("h2", "192.168.3.3", "192.168.3.1", "1.2"),
        )
        client = _fake_client()
        client._dse_client.GetTrialState = AsyncMock(side_effect=AssertionError("polled"))
        session = _session_with(client)
        try:
            with pytest.raises(ValueError, match="pfc_priorities"):
                session.configure(KaiDcbParams(pfc_priorities=(3,), dscp=0), topo, endpoints(topo))
        finally:
            session.close()


class TestConfigureValidatesTheAssembledTrial:
    def test_the_assembled_trial_is_checked_before_the_configure_rpc(self):
        """validate_params reads the params carrier; this reads what assembly
        actually produced, which is the only view that sees a computed value
        go wrong. It has to run before the trial reaches the wire, so the
        spy asserts configure_trial has not been awaited yet."""
        topo = _topology(
            _host("h1", "192.168.3.2", "192.168.3.1", "1.1"),
            _host("h2", "192.168.3.3", "192.168.3.1", "1.2"),
        )
        client = _fake_client()
        session = _session_with(client)
        seen: dict = {}

        def _spy(trial, *, svis, uuid_str, n_ranks):
            client.configure_trial.assert_not_awaited()
            seen.update(trial=trial, svis=svis, uuid_str=uuid_str, n_ranks=n_ranks)

        try:
            with mock.patch("fabricgym_kaidcb._session.validate_trial", _spy):
                trial_id = session.configure(KaiDcbParams(), topo, endpoints(topo))
        finally:
            session.close()
        assert seen["uuid_str"] == trial_id
        assert seen["n_ranks"] == 2
        assert f"uuid:{trial_id}" in seen["trial"].tags

    def test_an_incoherent_assembled_trial_never_reaches_the_wire(self):
        topo = _topology(
            _host("h1", "192.168.3.2", "192.168.3.1", "1.1"),
            _host("h2", "192.168.3.3", "192.168.3.1", "1.2"),
        )
        client = _fake_client()
        session = _session_with(client)
        try:
            with mock.patch(
                "fabricgym_kaidcb._session.validate_trial",
                side_effect=ValueError("the assembled trial is incoherent"),
            ):
                with pytest.raises(ValueError, match="incoherent"):
                    session.configure(KaiDcbParams(), topo, endpoints(topo))
            client.configure_trial.assert_not_awaited()
        finally:
            session.close()


class TestAddressingIsCheckedByValueNotExempted:
    """The addressing_override flag is gone. It existed to unlock a
    computed-last write, which is a seed now — so writing the addressing
    path IS the override, and there is nothing left to exempt. The rank-plan
    pre-flight therefore runs unconditionally, and validate_trial's
    gateway/SVI rules check the assembled value whoever wrote it."""

    def test_a_contradicting_topology_still_fails_preflight(self):
        topo = _topology_with_conflicting_addressing()
        session = _session_with(_fake_client())
        try:
            with pytest.raises(ValueError, match="pre-flight"):
                session.configure(KaiDcbParams(), topo, endpoints(topo))
        finally:
            session.close()

    def test_there_is_no_flag_left_to_skip_it(self):
        session = _session_with(_fake_client())
        try:
            with pytest.raises(ValidationError, match="addressing_override"):
                KaiDcbParams(addressing_override=True)
        finally:
            session.close()

    def test_a_passthrough_addressing_write_reaches_the_wire(self):
        """The capability the flag bought, without the flag — and per rank,
        which the one-template-fanned-to-every-rank flag could never do."""
        from fabricgym_kaidcb import helpers

        topo = _topology(
            _host("h1", "192.168.3.2", "192.168.3.1", "1.1"),
            _host("h2", "192.168.3.3", "192.168.3.1", "1.2"),
        )
        client = _fake_client()
        session = _session_with(client)
        try:
            params = KaiDcbParams(
                trial=helpers.deep_merge(
                    {
                        "binding": {
                            "custom_binding": {
                                "nic_bindings": [
                                    {"nic_settings": {"mac_address": "00:11:22:33:44:55"}},
                                    {"nic_settings": {"mac_address": "00:11:22:33:44:66"}},
                                ]
                            }
                        }
                    }
                )
            )
            trial_id = session.configure(params, topo, endpoints(topo))
            trial = session._trials[trial_id]
            assert trial  # configured without a flag and without a fence error
            configured = client.configure_trial.await_args.args[0]
            # Slots past the rank count are the server shell's surplus.
            macs = [
                b.nic_settings.mac_address
                for b in configured.binding.custom_binding.nic_bindings[:2]
            ]
            assert macs == ["00:11:22:33:44:55", "00:11:22:33:44:66"]
        finally:
            session.close()


class TestProgressBridgeOverAnExplicitSizeList:
    def test_total_sizes_follows_the_explicit_list(self):
        topo = _topology(
            _host("h1", "192.168.3.2", "192.168.3.1", "1.1"),
            _host("h2", "192.168.3.3", "192.168.3.1", "1.2"),
        )
        events: list = []
        client = _fake_client()
        with mock.patch("fabricgym_kaidcb._dse.Client", return_value=client):
            session = KaiDcbSession("localhost", 50001, "localhost", 49999, progress=events.append)
        try:
            from fabricgym_kaidcb import helpers

            session.configure(
                KaiDcbParams(trial=helpers.sizes(values=["512MB", "1GB", "2GB"])),
                topo,
                endpoints(topo),
            )
            bridge = next(iter(session._trials.values())).bridge
            assert bridge.total_sizes == 3
            assert bridge.size_bytes_order == [536870912, 1073741824, 2147483648]
        finally:
            session.close()


class TestDetachedCollectOverADatasizeList:
    def test_sweep_info_recovers_an_explicit_list_from_the_server_trial(self):
        """Detached collect() reads sizes off the fetched Trial; a
        DatasizeList trial must not fall through to the empty Datasize."""
        trial = dse_pb2.Trial(
            kccb=kccb_pb2.Config(
                benchmark=kccb_pb2.Benchmark(
                    collective_algorithm=common_pb2.Algorithm(system=1),
                    datasize_list=kccb_pb2.DatasizeList(size_bytes=[536870912, 1073741824]),
                )
            )
        )
        sizes, collective = _dse.trial_sweep_info(trial)
        assert sizes == [536870912, 1073741824]
        assert collective == "ALGO_ALL_TO_ALL_PARALLEL"

    def test_a_degenerate_server_step_does_not_hang(self):
        """Another client can configure step=0 or 1; sweep materialization
        must terminate rather than spin."""
        trial = dse_pb2.Trial(
            kccb=kccb_pb2.Config(
                benchmark=kccb_pb2.Benchmark(
                    collective_algorithm=common_pb2.Algorithm(system=1),
                    datasize=kccb_pb2.Datasize(start=1024, end=8192, step=1),
                )
            )
        )
        assert _dse.trial_sweep_info(trial)[0] == [1024]


# -- requested sizes on the sweep rows ------------------------------------------

_MB = 1024 * 1024


def _sweep_params(*sizes_bytes: int) -> KaiDcbParams:
    return KaiDcbParams.model_validate(
        {
            "trial": helpers.deep_merge(
                helpers.collective("all_to_all"), helpers.sizes(values=list(sizes_bytes))
            )
        }
    )


def _summary_rows(*reported_bytes: int) -> pd.DataFrame:
    n = len(reported_bytes)
    return pd.DataFrame(
        {
            "Data size (B)": list(reported_bytes),
            "Collective Time (ms)": [10.0] * n,
            "Busbw (GB/s)": [100.0] * n,
            "Ideal (%)": [95.0] * n,
        }
    )


def _announce(index: int, requested: int) -> str:
    return f"Data size {index} - Starting trial for data size {requested}"


def _adjust(requested: int, reported: int) -> str:
    return f"Automatically adjusting Data Size from {requested}B to {reported}B."


def _streaming_client(statuses: list[str], summary: pd.DataFrame):
    """A fake DSE whose run streams ``statuses`` through the callback it was
    handed, and whose stored summary is ``summary``."""
    client = _fake_client()
    states = itertools.chain(
        [dse_pb2.UNCONFIGURED, dse_pb2.RUN_IN_PROGRESS], itertools.repeat(dse_pb2.RUN_SUCCESSFUL)
    )
    client._dse_client.GetTrialState = AsyncMock(side_effect=_resp_from(states))

    async def _stream(status_callback=None):
        for text in statuses:
            status_callback(SimpleNamespace(log_messages=text))

    client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
        _stream(status_callback)
    )

    async def _read(result_id, ft):
        return summary if ft is StorageV2_DataFileType.SUMMARY else None

    client.results.read_dataframe.configure_mock(side_effect=_read)
    return client


def _run_and_collect(client, params, *, progress=None):
    with mock.patch("fabricgym_kaidcb._dse.Client", return_value=client):
        session = KaiDcbSession("localhost", 50001, "localhost", 49999, progress=progress)
    try:
        trial_id = session.configure(params, _topology(), _endpoints())
        session.start(trial_id)
        session.wait(trial_id, timeout=10)
        return session.collect(trial_id)
    finally:
        session.close()


class TestRequestedSizesOnRows:
    """DSE runs the sizes in the order requested and adjusts each one, while
    the rows come back ascending by the size actually sent. The rows say which
    request each answers, so a consumer never pairs by position or guesses."""

    REQUESTED = (1024 * _MB, 256 * _MB, 512 * _MB)  # deliberately not ascending
    ADJUSTED = (1024 * _MB + 8192, 256 * _MB + 8192, 512 * _MB + 16384)

    def _statuses(self, *, drop: tuple[int, ...] = ()) -> list[str]:
        out = []
        for i, (req, adj) in enumerate(zip(self.REQUESTED, self.ADJUSTED, strict=True), start=1):
            out.append(_announce(i, req))
            if req not in drop:
                out.append(_adjust(req, adj))
            out.append(f"Completed trial for data size {req}")
        return out

    def _collect(self, statuses, *, progress=None):
        client = _streaming_client(statuses, _summary_rows(*self.ADJUSTED))
        return _run_and_collect(client, _sweep_params(*self.REQUESTED), progress=progress)

    def test_each_row_carries_the_size_that_was_requested(self) -> None:
        result = self._collect(self._statuses())
        rows = result.metrics.sweep_results
        assert [round(r["message_size_mb"] * _MB) for r in rows] == sorted(self.ADJUSTED)
        assert [r["requested_size_bytes"] for r in rows] == sorted(self.REQUESTED)

    def test_a_size_whose_adjustment_line_never_arrived_is_left_unannotated(self) -> None:
        """Status delivery is sparse. A missing line means no guess."""
        result = self._collect(self._statuses(drop=(256 * _MB,)))
        by_reported = {round(r["message_size_mb"] * _MB): r for r in result.metrics.sweep_results}
        assert "requested_size_bytes" not in by_reported[256 * _MB + 8192]
        assert by_reported[512 * _MB + 16384]["requested_size_bytes"] == 512 * _MB

    def test_a_size_dse_did_not_adjust_is_its_own_request(self) -> None:
        client = _streaming_client([_announce(1, 2 * _MB)], _summary_rows(2 * _MB))
        result = _run_and_collect(client, _sweep_params(2 * _MB))
        assert result.metrics.sweep_results[0]["requested_size_bytes"] == 2 * _MB

    def test_it_works_with_a_progress_callback_and_progress_still_flows(self) -> None:
        events: list = []
        result = self._collect(self._statuses(), progress=events.append)
        assert [r["requested_size_bytes"] for r in result.metrics.sweep_results] == sorted(
            self.REQUESTED
        )
        labels = [lv.detail for e in events for lv in e.levels if lv.label == "size"]
        assert labels[0] == "1024 MB"
        assert "256 MB" in labels and labels[-1] == "512 MB"
        assert labels.index("256 MB") < labels.index("512 MB")
