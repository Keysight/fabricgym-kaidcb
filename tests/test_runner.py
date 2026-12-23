"""Unit tests for the kaidcb plugin runner (thin adapter over KaiDcbSession)."""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pandas as pd
from fabricgym.fabric import (
    DeployedInterface,
    DeployedNode,
    DeployedTopology,
    DeploymentState,
    ExecutorConfig,
    NodeRole,
)
from fabricgym.workloads import RuntimeContext, Workload, WorkloadMetrics, WorkloadResult

from fabricgym_kaidcb import KaiDcbTrialResult, workload_definition
from fabricgym_kaidcb._aliases import collective_choices, collective_to_proto
from fabricgym_kaidcb._runner import (
    KaiDcbRunner,
    _coerce_params,
    load_and_merge,
)

pytestmark = pytest.mark.dse


def _host(name, fabric_ip, peer_ip, port_id, l1=None, control="192.0.2.10"):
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
                peer_port="eth1",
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


def _fake_metrics() -> WorkloadMetrics:
    return WorkloadMetrics(jct_seconds=1.0, artifacts={})


@pytest.fixture(autouse=True)
def _stub_dse_ensure():
    """Every run() test here uses a local or compose-DNS controller but must
    not touch real docker. Stub the DSE ensure preflight; the real preflight
    is exercised in test_dse_ensure.py."""
    with patch("fabricgym_kaidcb._runner._ensure_dse_running") as m:
        yield m


@pytest.fixture
def session_cls():
    """Patch the KaiDcbSession seam. The mock instance's configure() returns
    a fixed trial id and collect() returns a fixed KaiDcbTrialResult with a
    summary + one extra frame — enough for the CSV/manifest assertions."""
    with patch("fabricgym_kaidcb._runner.KaiDcbSession") as MockSession:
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


# -- definition / registration -----------------------------------------------


def test_definition_registered():
    assert workload_definition.qualified_name == "keysight.kaidcb"
    assert workload_definition.is_lossless is True
    assert workload_definition.min_endpoints == 2


def test_capability_subtypes_are_descriptor_derived():
    """The last hand-written vendor-name table. It read
    ``frozenset({"all_to_all"})`` — one of the 28 collectives the descriptor
    path actually reaches — so capability matching advertised a sliver of
    what the workload supports, and would rot on the next wheel upgrade
    exactly as the 8-of-21 alias hole did. Derived, it cannot drift.
    """
    (capability,) = workload_definition.provides
    assert capability.subtypes == frozenset(collective_choices())
    # Guards the regression shape specifically: a single hard-coded entry.
    assert len(capability.subtypes) > 1
    assert "all_to_all" in capability.subtypes


def test_definition_declares_kaidcb_uuid_artifact_spec():
    slugs = {spec.slug: spec for spec in workload_definition.artifacts}
    assert "kaidcb_uuid" in slugs
    spec = slugs["kaidcb_uuid"]
    assert spec.name == "KAI DCBuilder UUID"
    assert spec.show_in_results_show is True


def test_definition_declares_ethernet_mtu_artifact_spec():
    slugs = {spec.slug: spec for spec in workload_definition.artifacts}
    assert "ethernet_mtu" in slugs
    assert slugs["ethernet_mtu"].name == "Ethernet MTU"


def test_definition_has_15_params_and_no_save_artifacts():
    """One fewer than before: addressing_override is gone, because writing
    the addressing path IS the override now. --params-file became
    --params-module, so the count moved by one, not two."""
    names = [p.name for p in workload_definition.params]
    assert "save_artifacts" not in names
    assert "addressing_override" not in names
    assert "params_file" not in names
    assert "params_module" in names
    assert len(names) == 15


def test_runner_factory_builds_kaidcb_runner():
    runner = workload_definition.runner_factory(RuntimeContext())
    assert isinstance(runner, KaiDcbRunner)


def test_workload_param_ethernet_mtu_default_is_none():
    """The CLI flag default is None (Decision 9); 9000 is KaiDcbParams' default,
    stated in the flag's help text instead."""
    mtu = next(p for p in workload_definition.params if p.name == "ethernet_mtu")
    assert mtu.default is None
    assert "9000" in mtu.help


def test_every_flag_that_overlaps_a_params_module_defaults_to_none():
    """Every everyday flag must declare default=None on its WorkloadParam —
    see Decision 9. A flag passed at its own default would emit a helper
    fragment and silently beat a --params-module value. controller/storage
    are connection settings, not trial config, and are exempt."""
    overlapping = {
        "collective",
        "sizes",
        "iteration",
        "iteration_delay",
        "ethernet_mtu",
        "dscp",
        "pfc_priorities",
        "vlan_id",
        "vlan_priority",
        "speed_mode",
        "npu_per_host",
        "tag",
    }
    by_name = {p.name: p for p in workload_definition.params}
    for name in overlapping:
        assert by_name[name].default is None, name


def test_definition_declares_four_chart_specs():
    specs = workload_definition.chart_specs
    assert len(specs) == 4
    kinds = {s.kind for s in specs}
    assert kinds == {"cdf", "heatmap", "scatter", "grouped_bar"}
    assert all(s.source_key in {"qp", "port", "iteration"} for s in specs)


def test_definition_declares_diff_specs():
    specs = workload_definition.diff_specs
    assert len(specs) == 2
    source_keys = {s.source_key for s in specs}
    assert source_keys == {"qp", "port"}

    qp_spec = next(s for s in specs if s.source_key == "qp")
    assert qp_spec.group_by == ["Source Rank", "Destination Rank"]
    assert qp_spec.label_template == "rank {Source Rank} → {Destination Rank}"


# -- descriptor-derived choices (collective, speed_mode) ---------------------


class TestDescriptorDerivedChoices:
    def test_the_collective_choices_cover_every_algorithm_in_the_wheel(self):
        from keysight_dse_models import common_pb2

        param = next(p for p in workload_definition.params if p.name == "collective")
        for v in common_pb2.AlgorithmType.DESCRIPTOR.values:
            if v.number:
                assert v.name in param.choices

    def test_the_speed_mode_choices_include_the_212g_modes(self):
        param = next(p for p in workload_definition.params if p.name == "speed_mode")
        assert "MODE_800GE_PAM4_212G_KP4_FEC" in param.choices


# -- collapsed paired flags ---------------------------------------------------


def _nic_of(params, index=0):
    """Rank ``index``'s nic_settings fragment out of the assembled trial dict."""
    return params.trial["binding"]["custom_binding"]["nic_bindings"][index]["nic_settings"]


def _layer1_of(params, index=0):
    return params.trial["binding"]["custom_binding"]["physical_bindings"][index]["layer1"]


def _module(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(body)
    return path


class TestCollapsedFlags:
    """The flags survive by name, help text and descriptor-derived choices.
    What changed is what they produce: a helpers fragment in the single
    ``trial`` root instead of a typed field on the carrier."""

    def test_the_paired_flags_are_gone(self):
        names = {p.name for p in workload_definition.params}
        assert names.isdisjoint({"pfc", "pfc_priority", "vlan", "dcqcn", "start", "end", "step"})

    def test_pfc_priorities_parses_a_comma_list(self):
        params = _coerce_params({"pfc_priorities": "3,4"}, n_ranks=2)
        assert _nic_of(params)["congestion_control"]["pfc"] == {
            "enabled": True,
            "priorities": [3, 4],
        }

    def test_absent_pfc_priorities_emits_nothing(self):
        """An unpassed flag must emit no fragment at all — NIC_DEFAULTS'
        on-at-priority-3 state is what applies, and a fragment here would
        beat a module."""
        assert _coerce_params({}, n_ranks=2).trial == {}

    def test_an_empty_string_still_means_off_explicitly(self):
        params = _coerce_params({"pfc_priorities": ""}, n_ranks=2)
        assert _nic_of(params)["congestion_control"]["pfc"] == {
            "enabled": False,
            "priorities": [0],
        }

    def test_pfc_on_priority_zero_is_expressible(self):
        """The pre-collapse CLI supported 'PFC enabled at priority 0' via an
        explicit --pfc; the collapsed flag keeps it reachable as an explicit
        single-element list. bool([0]) is the trap this guards."""
        params = _coerce_params({"pfc_priorities": "0"}, n_ranks=2)
        assert _nic_of(params)["congestion_control"]["pfc"] == {
            "enabled": True,
            "priorities": [0],
        }

    def test_vlan_id_alone_enables_tagging(self):
        params = _coerce_params({"vlan_id": 100}, n_ranks=2)
        assert _nic_of(params)["vlan"] == {
            "enabled": True,
            "vlan_tags": [{"vlan_id": 100, "priority": 0}],
        }

    def test_vlan_priority_without_vlan_id_is_named_not_ignored(self):
        """The old carrier accepted it and quietly emitted no tag at all. A
        flag the user typed that reaches nothing is exactly the silent no-op
        this package exists to prevent, so it is named instead."""
        with pytest.raises(ValueError, match="only takes effect alongside"):
            _coerce_params({"vlan_priority": 3}, n_ranks=2)

    def test_the_vlan_priority_message_does_not_lie_about_a_module_vlan(self, tmp_path):
        """A params module may well have written a VLAN this flag does not
        compose with. Claiming the priority "reaches nothing" would be
        factually false there, so the message points at the module instead."""
        module = _module(
            tmp_path,
            "vlan.py",
            "from fabricgym_kaidcb import helpers\n"
            "def params(n_ranks):\n"
            "    return {'trial': helpers.for_all_ranks(n_ranks, nic=helpers.vlan(100))}\n",
        )
        with pytest.raises(ValueError) as exc:
            _coerce_params({"params_module": [module], "vlan_priority": 3}, n_ranks=2)
        message = str(exc.value)
        assert "reaches nothing" not in message
        assert "set the priority in that module" in message

    def test_the_flags_fan_out_to_every_rank(self):
        params = _coerce_params({"dscp": 3, "speed_mode": "400g_pam4_106g_kp4_fec"}, n_ranks=4)
        custom = params.trial["binding"]["custom_binding"]
        assert len(custom["nic_bindings"]) == 4
        assert len(custom["physical_bindings"]) == 4
        assert _nic_of(params, 3)["roce_transport_settings"]["data_dscp"] == 3
        assert _layer1_of(params, 3)["speed_mode"] == 2

    def test_the_npu_count_flag_writes_the_infrastructure_passthrough(self):
        params = _coerce_params({"npu_per_host": 4}, n_ranks=8)
        assert params.infrastructure == {"host": {"generic": {"npu_count": 4}}}

    def test_a_misspelled_flag_is_named_rather_than_silently_ignored(self):
        """The old path got this from model_validate + extra='forbid'."""
        with pytest.raises(ValueError, match="dscpp"):
            _coerce_params({"dscpp": 40}, n_ranks=2)


# -- --sizes flag parsing ------------------------------------------------------


class TestSizesFlag:
    """The three CLI spellings resolve through helpers.sizes onto the two
    datasize oneof arms."""

    def _bench(self, params):
        return params.trial["kccb"]["benchmark"]

    def test_a_single_size(self):
        bench = self._bench(_coerce_params({"sizes": "512MB"}, n_ranks=2))
        assert bench["datasize"] == {"start": 536870912, "step": 2, "end": 536870912}

    def test_a_comma_list(self):
        bench = self._bench(_coerce_params({"sizes": "512MB,1GB"}, n_ranks=2))
        assert bench["datasize_list"] == {"size_bytes": [536870912, 1073741824]}

    def test_a_range_with_a_step(self):
        bench = self._bench(_coerce_params({"sizes": "128MB..2GB:4"}, n_ranks=2))
        assert bench["datasize"] == {"start": 134217728, "step": 4, "end": 2147483648}

    def test_a_range_without_a_step_defaults_to_two(self):
        bench = self._bench(_coerce_params({"sizes": "128MB..2GB"}, n_ranks=2))
        assert bench["datasize"]["step"] == 2


# -- --params-module precedence ------------------------------------------------


_DSCP_MODULE = (
    "from fabricgym_kaidcb import helpers\n"
    "def params(n_ranks):\n"
    "    return {'trial': helpers.for_all_ranks(n_ranks, nic=helpers.dscp(40))}\n"
)


class TestParamsModulePrecedence:
    def test_the_module_supplies_values(self, tmp_path):
        module = _module(tmp_path, "cfg.py", _DSCP_MODULE)
        params = _coerce_params({"params_module": [module]}, n_ranks=2)
        assert _nic_of(params)["roce_transport_settings"]["data_dscp"] == 40

    def test_an_individual_flag_overrides_the_module(self, tmp_path):
        module = _module(tmp_path, "cfg.py", _DSCP_MODULE)
        params = _coerce_params({"params_module": [module], "dscp": 26}, n_ranks=2)
        assert _nic_of(params)["roce_transport_settings"]["data_dscp"] == 26

    def test_an_unpassed_flag_does_not_override_the_module(self, tmp_path):
        """The reason every overlapping flag defaults to None."""
        module = _module(tmp_path, "cfg.py", _DSCP_MODULE)
        params = _coerce_params({"params_module": [module], "dscp": None}, n_ranks=2)
        assert _nic_of(params)["roce_transport_settings"]["data_dscp"] == 40

    def test_later_modules_win_and_earlier_per_rank_config_survives(self, tmp_path):
        """Composition is the point of allowing several: a congestion-control
        module must not wipe the fabric module's whole per-rank block."""
        first = _module(
            tmp_path,
            "fabric.py",
            "from fabricgym_kaidcb import helpers\n"
            "def params(n_ranks):\n"
            "    return {'trial': helpers.for_all_ranks(\n"
            "        n_ranks, nic=helpers.deep_merge(helpers.dscp(3), helpers.pfc([3])))}\n",
        )
        second = _module(
            tmp_path,
            "point.py",
            "from fabricgym_kaidcb import helpers\n"
            "def params(n_ranks):\n"
            "    return {'trial': helpers.for_all_ranks(n_ranks, nic=helpers.dscp(4))}\n",
        )
        params = _coerce_params({"params_module": [first, second]}, n_ranks=2)
        nic = _nic_of(params)
        assert nic["roce_transport_settings"]["data_dscp"] == 4  # later module wins
        assert nic["congestion_control"]["pfc"]["priorities"] == [3]  # earlier survives

    def test_a_comma_separated_string_is_the_cli_spelling_of_the_same_chain(self, tmp_path):
        first = _module(
            tmp_path,
            "a.py",
            "def params(n_ranks):\n    return {'trial': {'rocev2': {'qps_per_rankpair': 2}}}\n",
        )
        second = _module(
            tmp_path,
            "b.py",
            "def params(n_ranks):\n    return {'trial': {'rocev2': {'qps_per_rankpair': 4}}}\n",
        )
        params = _coerce_params({"params_module": f"{first},{second}"}, n_ranks=2)
        assert params.trial["rocev2"]["qps_per_rankpair"] == 4

    def test_a_module_top_level_key_the_carrier_does_not_know_is_rejected(self, tmp_path):
        """The successor to the params-file typo check: a stale friendly
        field at the top level is named, not silently ignored."""
        module = _module(tmp_path, "cfg.py", "def params(n_ranks):\n    return {'dscpp': 40}\n")
        with pytest.raises(ValueError, match="unknown top-level keys"):
            _coerce_params({"params_module": [module]}, n_ranks=2)

    def test_a_missing_module_is_named_not_a_bare_filenotfound(self, tmp_path):
        """--params-file got existence checking free from click.Path(exists=True);
        --params-module is a plain string, so a typo would otherwise surface as
        a bare FileNotFoundError naming neither the plugin nor the flag."""
        with pytest.raises(ValueError, match="--params-module") as exc:
            _coerce_params({"params_module": [tmp_path / "nope.py"]}, n_ranks=2)
        assert "keysight.kaidcb:" in str(exc.value)

    def test_a_directory_is_rejected_the_same_way(self, tmp_path):
        with pytest.raises(ValueError, match="is not a file"):
            load_and_merge([tmp_path], n_ranks=2)

    def test_a_module_with_no_params_function_is_rejected(self, tmp_path):
        module = _module(tmp_path, "cfg.py", "VALUE = 1\n")
        with pytest.raises(ValueError, match="defines no params"):
            _coerce_params({"params_module": [module]}, n_ranks=2)

    def test_a_module_returning_a_non_mapping_is_rejected(self, tmp_path):
        module = _module(tmp_path, "cfg.py", "def params(n_ranks):\n    return [1, 2]\n")
        with pytest.raises(ValueError, match="expected a mapping"):
            _coerce_params({"params_module": [module]}, n_ranks=2)

    def test_a_params_module_with_a_hardcoded_fan_out_width_is_rejected(self, tmp_path):
        """A module fanning out to the wrong width would merge cleanly and
        leave the remaining ranks unconfigured — no error, just a run with
        partially-default NICs. Reject it by name instead."""
        module = tmp_path / "two_wide.py"
        module.write_text(
            "from fabricgym_kaidcb import helpers\n"
            "def params(n_ranks):\n"
            "    return {'trial': helpers.for_all_ranks(2, nic=helpers.dscp(3))}\n"
        )
        with pytest.raises(ValueError, match=r"2 slot\(s\) but this run has 3"):
            load_and_merge([module], n_ranks=3)

    def test_the_width_check_reads_the_lowercamelcase_spelling_too(self, tmp_path):
        """ParseDict accepts nicBindings, so a check that only knew
        snake_case would let a hardcoded width bypass it silently."""
        module = _module(
            tmp_path,
            "camel.py",
            "def params(n_ranks):\n"
            "    return {'trial': {'binding': {'customBinding': {'nicBindings': [{}, {}]}}}}\n",
        )
        with pytest.raises(ValueError, match=r"2 slot\(s\) but this run has 3"):
            load_and_merge([module], n_ranks=3)

    def test_the_rejection_names_the_subset_write_idiom(self, tmp_path):
        """The remedy used to be "pass n_ranks through", which is the fix for
        a hardcoded width and not for the other thing a short list can be: a
        module deliberately configuring some ranks. deep_merge and merge_dict
        both document a None entry as how you leave a slot alone, so the
        message has to name padding to full width or it prescribes a remedy
        that does not apply."""
        module = _module(
            tmp_path,
            "subset.py",
            "def params(n_ranks):\n"
            "    return {'trial': {'binding': {'custom_binding': "
            "{'nic_bindings': [{'nic_settings': {'ethernet_mtu': 4500}}]}}}}\n",
        )
        with pytest.raises(ValueError) as exc:
            load_and_merge([module], n_ranks=4)
        assert "pad the list to 4 with None entries" in str(exc.value)

    def test_a_subset_write_padded_to_full_width_is_accepted(self, tmp_path):
        """The other half of the same line: the idiom the message points at
        has to actually work."""
        module = _module(
            tmp_path,
            "padded.py",
            "def params(n_ranks):\n"
            "    return {'trial': {'binding': {'custom_binding': {'nic_bindings': "
            "[None, {'nic_settings': {'ethernet_mtu': 4500}}, None, None]}}}}\n",
        )
        merged = load_and_merge([module], n_ranks=4)
        slots = merged["trial"]["binding"]["custom_binding"]["nic_bindings"]
        assert slots[0] is None and slots[1]["nic_settings"]["ethernet_mtu"] == 4500

    def test_connection_settings_are_not_accepted_from_a_params_module(self, tmp_path):
        module = _module(
            tmp_path,
            "cfg.py",
            "def params(n_ranks):\n    return {'controller': 'somewhere:50001'}\n",
        )
        with pytest.raises(ValueError, match="unknown top-level keys"):
            _coerce_params({"params_module": [module]}, n_ranks=2)


# -- run(): session construction ---------------------------------------------


def test_run_constructs_session_with_split_hostport_and_progress(tmp_path, session_cls):
    MockSession, _ = session_cls
    progress_sentinel = MagicMock()
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"controller": "dse.lab:50001", "storage": "storage.lab:60000"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1", l1="100g_pam4_rs_fec"))

    KaiDcbRunner(artifacts_dir=tmp_path, progress_emit=progress_sentinel).run(workload, topo)

    MockSession.assert_called_once_with(
        "dse.lab", 50001, "storage.lab", 60000, progress=progress_sentinel
    )


def test_run_defaults_storage_host_to_controller_host(tmp_path, session_cls):
    MockSession, _ = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"controller": "dse:50001"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    MockSession.assert_called_once_with("dse", 50001, "dse", 49999, progress=None)


def test_run_defaults_controller_to_localhost_50001(tmp_path, session_cls):
    MockSession, _ = session_cls
    workload = Workload(kind="kaidcb", message_sizes_mb=[1.0], extra={"keysight.kaidcb": {}})
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    MockSession.assert_called_once_with("localhost", 50001, "localhost", 49999, progress=None)


def test_run_invokes_dse_ensure_with_parsed_controller_host(
    tmp_path, session_cls, _stub_dse_ensure
):
    """run() must preflight the DSE controller container before opening the
    session, passing the parsed controller host so a dead local DSE is
    brought up (or fails fast) instead of hanging the connect, and so a
    remote controller is never docker-managed from here."""
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"controller": "localhost:50001"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1", l1="100g_pam4_rs_fec"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    _stub_dse_ensure.assert_called_once()
    assert _stub_dse_ensure.call_args.args[0] == "localhost"


def test_run_dumps_request_to_plugin_dir_trial_request_json(tmp_path, session_cls):
    _, session = session_cls
    plugin_dir = tmp_path / "plugins" / "keysight.kaidcb"
    plugin_dir.mkdir(parents=True)
    workload = Workload(kind="kaidcb", message_sizes_mb=[1.0], extra={"keysight.kaidcb": {}})
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path, plugin_dir=plugin_dir).run(workload, topo)

    assert (
        session.configure.call_args.kwargs["request_dump_path"] == plugin_dir / "trial_request.json"
    )


def test_run_passes_none_request_dump_path_when_no_plugin_dir(tmp_path, session_cls):
    _, session = session_cls
    workload = Workload(kind="kaidcb", message_sizes_mb=[1.0], extra={"keysight.kaidcb": {}})
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    assert session.configure.call_args.kwargs["request_dump_path"] is None


# -- run(): param coercion into KaiDcbParams, passed to session.configure ---


def test_run_wires_endpoints_and_topology_into_configure(tmp_path, session_cls):
    _, session = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={
            "keysight.kaidcb": {
                "collective": "all_to_all",
                "dscp": 26,
                "tag": "smoke",
            }
        },
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1", l1="100g_pam4_rs_fec"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    params, passed_topo, passed_eps = session.configure.call_args.args
    assert params.trial["tags"] == ["smoke"]
    assert _nic_of(params)["roce_transport_settings"]["data_dscp"] == 26
    assert params.trial["kccb"]["benchmark"]["collective_algorithm"] == {"system": 1}
    assert passed_topo is topo
    assert len(passed_eps) == 1


def test_run_wires_the_pfc_flag_and_a_dcqcn_module_into_one_per_rank_block(tmp_path, session_cls):
    """--pfc-priorities is sugar; DCQCN tuning reaches the trial through a
    params module. Both target the same per-rank NicSettings, so the flag
    fragment and the module fragment must merge rather than clobber."""
    _, session = session_cls
    module = tmp_path / "dcqcn.py"
    module.write_text(
        "from fabricgym_kaidcb import helpers\n"
        "def params(n_ranks):\n"
        "    return {'trial': helpers.for_all_ranks(n_ranks, nic={'congestion_control': "
        "{'dcqcn_rate_control': {'enabled': True, 'rate_increment_interval': 32, "
        "'additive_rate_increment': 1000, 'hyper_rate_increment': 5000}}})}\n"
    )
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={
            "keysight.kaidcb": {
                "collective": "all_to_all",
                "pfc_priorities": "3",
                "params_module": [module],
            }
        },
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1", l1="100g_pam4_rs_fec"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    params = session.configure.call_args.args[0]
    cc = _nic_of(params)["congestion_control"]
    assert cc["pfc"] == {"enabled": True, "priorities": [3]}
    dcqcn = cc["dcqcn_rate_control"]
    assert dcqcn["enabled"] is True
    assert dcqcn["rate_increment_interval"] == 32
    assert dcqcn["additive_rate_increment"] == 1000
    assert dcqcn["hyper_rate_increment"] == 5000


def test_run_forwards_sizes_flag_to_benchmark_params(tmp_path, session_cls):
    _, session = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={
            "keysight.kaidcb": {
                "collective": "all_reduce_bi_ring",
                "sizes": "128MB..1GB:4",
                "iteration": 3,
            }
        },
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    params = session.configure.call_args.args[0]
    bench = params.trial["kccb"]["benchmark"]
    assert bench["collective_algorithm"]["system"] == collective_to_proto("all_reduce_bi_ring")
    assert bench["datasize"] == {"start": 134217728, "step": 4, "end": 1073741824}
    assert bench["iterations"] == 3


def test_run_emits_no_sweep_fragment_when_extras_are_absent(tmp_path, session_cls):
    """The default sweep is TRIAL_DEFAULTS' now, applied at assembly. The
    runner must emit nothing for an unpassed flag — a fragment carrying the
    default would silently beat a params module that set the sweep."""
    _, session = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    bench = session.configure.call_args.args[0].trial["kccb"]["benchmark"]
    assert "datasize" not in bench
    assert "datasize_list" not in bench
    assert "iterations" not in bench


def test_run_labels_artifacts_single_when_no_tag_is_given(tmp_path, session_cls):
    """A present-but-None tag must fall back to 'single', not become the
    string 'None' — matches the pre-adapter runner's `or` fallback. The
    label is the first trial tag now, and an unpassed --tag writes none,
    so the fallback is the runner's own."""
    _, session = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all", "tag": None}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    result = KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    assert session.configure.call_args.args[0].trial.get("tags") is None
    trials = result.manifest_artifacts["plugins"]["keysight.kaidcb"]["trials"]
    assert trials[0]["tag"] == "single"
    assert (tmp_path / "single_summary.csv").exists()


# -- run(): start/wait/collect/close orchestration ---------------------------


def test_run_calls_configure_start_wait_collect_close_in_order(tmp_path, session_cls):
    _, session = session_cls
    manager = MagicMock()
    manager.attach_mock(session.configure, "configure")
    manager.attach_mock(session.start, "start")
    manager.attach_mock(session.wait, "wait")
    manager.attach_mock(session.collect, "collect")
    manager.attach_mock(session.close, "close")

    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    assert [c[0] for c in manager.mock_calls] == ["configure", "start", "wait", "collect", "close"]
    session.start.assert_called_once_with("uuid-1")
    session.wait.assert_called_once_with("uuid-1")


def test_run_collect_receives_measured_bandwidth(tmp_path, session_cls):
    _, session = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))
    topo = topo.model_copy(update={"measured_bandwidth_gbps": 1000.0})

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    session.collect.assert_called_once_with("uuid-1", measured_bandwidth_gbps=1000.0)


def test_run_closes_session_even_when_wait_raises(tmp_path, session_cls):
    _, session = session_cls
    session.wait.side_effect = RuntimeError("trial failed")
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    with pytest.raises(RuntimeError, match="trial failed"):
        KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    session.close.assert_called_once()
    session.collect.assert_not_called()


def test_run_keyboard_interrupt_from_wait_aborts_and_reraises(tmp_path, session_cls):
    _, session = session_cls
    session.wait.side_effect = KeyboardInterrupt()
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    with pytest.raises(KeyboardInterrupt):
        KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    session.abort.assert_called_once_with("uuid-1")
    session.close.assert_called_once()
    session.collect.assert_not_called()


# -- run(): artifacts_dir gate (always required now) -------------------------


def test_run_raises_when_artifacts_dir_is_none(session_cls):
    MockSession, _ = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    with pytest.raises(RuntimeError, match="artifacts"):
        KaiDcbRunner().run(workload, topo)  # no artifacts_dir

    MockSession.assert_not_called()  # fail fast, before constructing a session


# -- run(): CSVs + manifest ---------------------------------------------------


def test_run_saves_csvs_with_legacy_kind_names_and_builds_manifest(tmp_path, session_cls):
    _, session = session_cls
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    result = KaiDcbRunner(artifacts_dir=out_dir).run(workload, topo)

    assert (out_dir / "single_summary.csv").exists()
    assert (out_dir / "single_qp.csv").exists()

    assert isinstance(result, WorkloadResult)
    assert result.manifest_artifacts == {
        "plugins": {
            "keysight.kaidcb": {
                "schema_version": "1.0.0",
                "trials": [
                    {
                        "tag": "single",
                        "files": {
                            "summary": "artifacts/single_summary.csv",
                            "qp": "artifacts/single_qp.csv",
                        },
                    }
                ],
            }
        }
    }


def test_run_maps_all_legacy_csv_kinds_and_passes_unknown_frames_through(tmp_path, session_cls):
    _, session = session_cls
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    frames = {
        "summary": _fake_summary_df(),
        "qp_metrics": pd.DataFrame({"a": [1]}),
        "port_metrics": pd.DataFrame({"a": [1]}),
        "iteration_metrics": pd.DataFrame({"a": [1]}),
        "flow_metrics": pd.DataFrame({"a": [1]}),
        "data_chunk": pd.DataFrame({"a": [1]}),
        "datasize_breakdown": pd.DataFrame({"a": [1]}),
        "fabric_metrics": pd.DataFrame({"a": [1]}),  # unknown -> passes through as-is
    }
    session.collect.return_value = KaiDcbTrialResult(
        trial_id="uuid-1",
        metrics=_fake_metrics(),
        frames=frames,
        request_json="{}",
        fabric_model="blackbox",
        ethernet_mtu=9000,
        pfc_priorities="off",
        dcqcn_enabled=False,
        collective_algorithm="ALGO_ALL_TO_ALL_PARALLEL",
    )
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all", "tag": "smoke"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    result = KaiDcbRunner(artifacts_dir=out_dir).run(workload, topo)

    block = result.manifest_artifacts["plugins"]["keysight.kaidcb"]
    expected_files = {
        "summary": "artifacts/smoke_summary.csv",
        "qp": "artifacts/smoke_qp.csv",
        "port": "artifacts/smoke_port.csv",
        "iteration": "artifacts/smoke_iteration.csv",
        "flow": "artifacts/smoke_flow.csv",
        "flow_data_chunks": "artifacts/smoke_flow_data_chunks.csv",
        "interval": "artifacts/smoke_interval.csv",
        "fabric_metrics": "artifacts/smoke_fabric_metrics.csv",
    }
    assert block["trials"][0]["files"] == expected_files
    for filename in expected_files.values():
        assert (out_dir / Path(filename).name).exists()


# -- run(): metrics.artifacts stash (kaidcb_uuid, ethernet_mtu) --------------


def test_run_stashes_kaidcb_uuid_and_resolved_ethernet_mtu_on_metrics_artifacts(
    tmp_path, session_cls
):
    _, session = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    result = KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    assert result.metrics.artifacts["kaidcb_uuid"] == "uuid-1"
    assert result.metrics.artifacts["ethernet_mtu"] == "9000"


def test_run_stashes_the_mtu_the_session_resolved_not_the_flag(tmp_path, session_cls):
    """The provenance moved off the params object and onto the result: with
    the passthrough open, a per-rank write or a params module can set the
    MTU, and only the assembled trial knows what reached the wire. The
    runner's job is to pass that through unchanged — the reading itself is
    covered in tests/test_session.py against a real assembled trial."""
    _, session = session_cls
    session.collect.return_value = replace(session.collect.return_value, ethernet_mtu=1500)
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all", "ethernet_mtu": 1500}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    result = KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    assert result.metrics.artifacts["ethernet_mtu"] == "1500"


# -- run(): metrics.artifacts stash (Task 12 run-level scalars) --------------


def test_run_stashes_pfc_off_and_dcqcn_disabled_by_default(tmp_path, session_cls):
    """No pfc_priorities and no nic.congestion_control passthrough: the
    plugin's own off/disabled sentinels, not an absent key."""
    _, session = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    result = KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    assert result.metrics.artifacts["pfc_priorities"] == "off"
    assert result.metrics.artifacts["dcqcn_enabled"] == "false"
    assert result.metrics.artifacts["collective_algorithm"] == "ALGO_ALL_TO_ALL_PARALLEL"
    # session_cls's fixed KaiDcbTrialResult carries fabric_model="blackbox".
    assert result.metrics.artifacts["fabric_model"] == "blackbox"


def test_run_stashes_the_congestion_provenance_the_session_resolved(tmp_path, session_cls):
    _, session = session_cls
    session.collect.return_value = replace(
        session.collect.return_value, pfc_priorities="3,4", dcqcn_enabled=True
    )
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={"keysight.kaidcb": {"collective": "all_to_all", "pfc_priorities": "3,4"}},
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    result = KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    assert result.metrics.artifacts["pfc_priorities"] == "3,4"
    assert result.metrics.artifacts["dcqcn_enabled"] == "true"


def test_definition_declares_the_four_task_12_artifact_specs():
    slugs = {spec.slug: spec for spec in workload_definition.artifacts}
    for slug, name in [
        ("pfc_priorities", "PFC Priorities"),
        ("dcqcn_enabled", "DCQCN Enabled"),
        ("collective_algorithm", "Collective Algorithm"),
        ("fabric_model", "Fabric Model"),
    ]:
        assert slug in slugs
        assert slugs[slug].name == name
        assert slugs[slug].show_in_results_show is True


def test_run_uses_explicit_storage_extra_over_controller_derived_default(tmp_path, session_cls):
    MockSession, _ = session_cls
    workload = Workload(
        kind="kaidcb",
        message_sizes_mb=[1.0],
        extra={
            "keysight.kaidcb": {
                "controller": "dse.lab:50001",
                "storage": "storage.lab:60000",
            }
        },
    )
    topo = _topology(_host("h1", "192.0.2.20", "192.0.2.21", "1.1"))

    KaiDcbRunner(artifacts_dir=tmp_path).run(workload, topo)

    MockSession.assert_called_once_with("dse.lab", 50001, "storage.lab", 60000, progress=None)


def test_the_shared_message_sizes_option_is_hidden():
    """kaidcb takes its sizes from --sizes or a params module; the shared
    --message-sizes would be accepted and ignored, and hiding it is also how
    core knows to name the run from the sizes the trial swept."""

    assert workload_definition.shared_overrides["message_sizes"].hidden is True
