"""Defaults are opinions expressed in proto shape, and _trial assembly."""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from keysight_dse_models import bind_pb2, common_pb2, dse_infra_pb2, dse_pb2

from fabricgym_kaidcb import _defaults, _protos, _trial
from fabricgym_kaidcb._trial import build_trial
from tests.test_golden_request import golden_binding, golden_spec

pytestmark = pytest.mark.dse


class TestDefaultsAreValidProtoShape:
    def test_every_default_path_exists_in_the_installed_protos(self):
        """Referential integrity: our opinions may only name real fields."""
        for region, data, descriptor in [
            ("trial", _defaults.TRIAL_DEFAULTS, dse_pb2.Trial.DESCRIPTOR),
            ("nic", _defaults.NIC_DEFAULTS, common_pb2.NicSettings.DESCRIPTOR),
            ("layer1", _defaults.LAYER1_DEFAULTS, common_pb2.Layer1.DESCRIPTOR),
            (
                "infrastructure",
                _defaults.INFRASTRUCTURE_DEFAULTS,
                dse_infra_pb2.Infrastructure.DESCRIPTOR,
            ),
        ]:
            for path, _terminal in _protos.dict_paths(data, descriptor):
                assert _protos.path_exists(descriptor, path), f"{region}.{path}"

    def test_defaults_parse_onto_their_target_messages(self):
        _protos.merge_dict(dse_pb2.Trial(), _defaults.TRIAL_DEFAULTS, region="trial")
        _protos.merge_dict(common_pb2.NicSettings(), _defaults.NIC_DEFAULTS, region="nic")
        _protos.merge_dict(common_pb2.Layer1(), _defaults.LAYER1_DEFAULTS, region="layer1")
        _protos.merge_dict(
            dse_infra_pb2.Infrastructure(),
            _defaults.INFRASTRUCTURE_DEFAULTS,
            region="infrastructure",
        )


class TestReferenceOperatingPoint:
    def test_dcqcn_reference_point_is_preserved_exactly(self):
        """The recorded reference operating point. Changing any of these is
        a default operating-point change, which Plan C lists as a non-goal."""
        assert _defaults.DCQCN_REFERENCE == {
            "enabled": False,
            "alpha_factor": 1019,
            "alpha_interval": 21,
            "initial_alpha": 1023,
            "rate_after_first_cnp": 10000,
            "rate_decrement_factor": 50.0,
            "min_rate_limit": 1,
            "rate_decrement_coefficient": 11,
            "rate_decrement_interval": 21,
            "clamp_target_rate": False,
            "rate_increment_interval": 300,
            "rate_increment_byte_counter": 32767,
            "rate_increment_threshold": 1,
            "additive_rate_increment": 5,
            "hyper_rate_increment": 50,
            "time_between_cnps": 4,
        }

    def test_nic_defaults_carry_the_values_the_friendly_fields_used_to_write(self):
        """The inverse of what this asserted before the friendly fields were
        deleted. ethernet_mtu and the DSCP triplet were computed-last writes
        driven by a field; they are ordinary seeded opinions now, so a
        default here is what keeps the assembled request unchanged."""
        assert _defaults.NIC_DEFAULTS["ethernet_mtu"] == 9000
        # The DSCP triplet is still one seeded opinion written to three
        # paths; only its value moved, to pair with the now-default PFC
        # priority 3. See test_default_dscp_lands_in_a_lossless_traffic_class.
        assert _defaults.NIC_DEFAULTS["roce_transport_settings"] == {
            "data_dscp": 3,
            "ack_dscp": 3,
            "nack_dscp": 3,
        }

    def test_trial_defaults_carry_the_benchmark_shape_and_the_default_tag(self):
        bench = _defaults.TRIAL_DEFAULTS["kccb"]["benchmark"]
        assert bench["collective_algorithm"] == {"system": "ALGO_ALL_TO_ALL_PARALLEL"}
        assert bench["datasize"] == {"start": 2 * 1024**3, "step": 2, "end": 2 * 1024**3}
        assert bench["iterations"] == 1
        assert bench["iteration_append_delay"] == 10
        assert _defaults.TRIAL_DEFAULTS["tags"] == ["single"]

    def test_rocev2_defaults_match_the_pre_plan_c_builder(self):
        assert _defaults.TRIAL_DEFAULTS["rocev2"] == {
            "rdma_message_size": 131072,
            "qps_per_rankpair": 1,
            "qp_negotiation": "METHOD_AUTOMATIC",
            "verb": "VERB_WRITE",
            "retx_retry_interval_ms": 1,
            "ack_request_interval": 32,
            "support_rx_reordering": False,
        }


# --- appended to tests/test_trial.py ---
def _binding(slots: int = 2) -> bind_pb2.Binding:
    b = bind_pb2.Binding()
    for _ in range(slots):
        b.custom_binding.physical_bindings.add()
        b.custom_binding.nic_bindings.add()
    return b


def _ranks(n: int = 2) -> list[_trial.RankConfig]:
    return [
        _trial.RankConfig(
            rank_id=i,
            chassis_ip="198.51.100.10",
            port_id=f"1.{i + 1}",
            host_ip=f"192.168.3.{i + 2}",
            gw_ip="192.168.3.1",
            speed_mode=common_pb2.SpeedMode.MODE_100GE_PAM4_106G_KP4_FEC,
        )
        for i in range(n)
    ]


def _spec(**kwargs) -> _trial.TrialSpec:
    base = {
        "ranks": _ranks(),
        "uuid_str": "00000000-0000-4000-8000-000000000001",
    }
    base.update(kwargs)
    return _trial.TrialSpec(**base)


def _nic_fragment(n: int = 2, **nic: object) -> dict:
    """A trial-rooted fragment fanning ``nic`` out to every rank — what the
    deleted ``nic:`` region used to do implicitly."""
    from fabricgym_kaidcb import helpers

    return helpers.for_all_ranks(n, nic=nic)


def _layer1_fragment(n: int = 2, **layer1: object) -> dict:
    from fabricgym_kaidcb import helpers

    return helpers.for_all_ranks(n, layer1=layer1)


class TestSizes:
    def test_geometric_sweep_materializes_powers_of_step(self):
        assert _trial.sweep_sizes(_trial.SizeSweep(256, 2048, 2)) == [256, 512, 1024, 2048]

    def test_explicit_list_is_used_verbatim(self):
        assert _trial.sweep_sizes(_trial.SizeList((512, 1024))) == [512, 1024]

    def test_sweep_writes_datasize_and_list_writes_datasize_list(self):
        """The sweep-vs-list choice moved from the ``sizes:`` field to
        ``helpers.sizes``, but it still resolves to the two oneof arms."""
        from fabricgym_kaidcb import helpers

        sweep = _trial.build_trial(_binding(), _spec())
        assert sweep.kccb.benchmark.WhichOneof("datasizes") == "datasize"
        listed = _trial.build_trial(
            _binding(), _spec(trial=helpers.sizes(values=[512, 1024, 2048]))
        )
        assert listed.kccb.benchmark.WhichOneof("datasizes") == "datasize_list"
        assert list(listed.kccb.benchmark.datasize_list.size_bytes) == [512, 1024, 2048]


class TestSizesValidation:
    """Ported from the deleted build_kccb_config's end/step guards — the new
    entry point is sweep_sizes itself, the one place a TrialSpec's geometric
    range or a server-fetched Trial's raw datasize fields get materialized.

    A malformed range must raise here rather than silently yielding an empty
    sweep, and must raise before it reaches the wire at all, so build_trial
    is covered too."""

    def test_rejects_end_less_than_start(self):
        with pytest.raises(ValueError, match="must be >= start"):
            _trial.sweep_sizes(_trial.SizeSweep(start=2048, end=256, step=2))

    def test_rejects_step_below_two(self):
        with pytest.raises(ValueError, match="step=1 must be >= 2"):
            _trial.sweep_sizes(_trial.SizeSweep(start=256, end=2048, step=1))

    def test_rejects_non_positive_start_instead_of_hanging(self):
        """start=0 never advances under multiplication (0 * step == 0
        forever); this used to hang rather than raise."""
        with pytest.raises(ValueError, match="start=0 must be > 0"):
            _trial.sweep_sizes(_trial.SizeSweep(start=0, end=2048, step=2))

    def test_a_malformed_range_is_rejected_before_the_rpc_by_validate_trial(self):
        """Assembly no longer materializes the sweep — the range is a plain
        passthrough write now — so the pre-RPC guard is validate_trial's,
        which reads it off the assembled proto. Same failure, one layer down."""
        from fabricgym_kaidcb._validation import validate_trial

        trial = _trial.build_trial(
            _binding(),
            _spec(trial={"kccb": {"benchmark": {"datasize": {"start": 2048, "end": 256}}}}),
        )
        with pytest.raises(ValueError, match="not a valid geometric sweep"):
            validate_trial(trial, svis=[], uuid_str="", n_ranks=2)

    def test_iteration_below_one_is_rejected_before_the_rpc_by_validate_trial(self):
        from fabricgym_kaidcb._validation import validate_trial

        trial = _trial.build_trial(
            _binding(), _spec(trial={"kccb": {"benchmark": {"iterations": 0}}})
        )
        with pytest.raises(ValueError, match="iterations=0 must be >= 1"):
            validate_trial(trial, svis=[], uuid_str="", n_ranks=2)


class TestMergeOrder:
    def test_user_values_beat_defaults(self):
        t = _trial.build_trial(_binding(), _spec(trial={"rocev2": {"qps_per_rankpair": 8}}))
        assert t.rocev2.qps_per_rankpair == 8
        # untouched sibling defaults survive the merge
        assert t.rocev2.rdma_message_size == 131072
        assert t.rocev2.verb == common_pb2.RDMAVerb.VERB_WRITE

    def test_nic_template_fans_out_to_every_rank(self):
        t = _trial.build_trial(
            _binding(),
            _spec(
                trial=_nic_fragment(
                    congestion_control={"dcqcn_rate_control": {"alpha_factor": 900}}
                )
            ),
        )
        nics = t.binding.custom_binding.nic_bindings
        assert len(nics) == 2
        for nic in nics:
            assert nic.nic_settings.congestion_control.dcqcn_rate_control.alpha_factor == 900
            # the rest of the reference operating point survives
            assert nic.nic_settings.congestion_control.dcqcn_rate_control.hyper_rate_increment == 50

    def test_layer1_template_fans_out_but_speed_mode_stays_per_rank(self):
        ranks = _ranks()
        t = _trial.build_trial(
            _binding(), _spec(ranks=ranks, trial=_layer1_fragment(auto_negotiate=True))
        )
        for i, phy in enumerate(t.binding.custom_binding.physical_bindings):
            assert phy.layer1.auto_negotiate is True
            assert phy.layer1.speed_mode == ranks[i].speed_mode

    def test_the_structural_tags_survive_a_user_tag_write(self):
        """tags is a repeated scalar, so a user write replaces the whole list
        — including the fabricgym provenance and the uuid by-id handle. The
        rebuild in build_trial is what puts them back around the user's own
        label."""
        t = _trial.build_trial(_binding(), _spec(trial={"tags": ["mine"]}))
        assert "fabricgym" in t.tags
        assert "mine" in t.tags
        assert "single" not in t.tags  # replaced wholesale, as the old tag: did
        assert "uuid:00000000-0000-4000-8000-000000000001" in t.tags

    def test_flow_control_config_survives_the_default_collective_write(self):
        """collective_algorithm carries flow_control_config alongside the
        algo_type oneof (system/custom). The default in TRIAL_DEFAULTS names
        only the ``system`` leaf, so merge_dict merges rather than replaces
        and a passthrough-set flow_control_config survives — the same
        property the computed write had to be careful to preserve."""
        t = _trial.build_trial(
            _binding(),
            _spec(
                trial={
                    "kccb": {
                        "benchmark": {
                            "collective_algorithm": {
                                "flow_control_config": {"enable_flow_control": True}
                            }
                        }
                    }
                }
            ),
        )
        bench = t.kccb.benchmark
        assert bench.collective_algorithm.flow_control_config.enable_flow_control is True
        assert (
            bench.collective_algorithm.system == common_pb2.AlgorithmType.ALGO_ALL_TO_ALL_PARALLEL
        )


class TestBindingShellFieldsSurviveAssembly:
    """golden_client() and _binding() both build slots with bare .add(), i.e.
    empty — no test built on those fixtures can see whether assembly
    preserves a field on a non-empty shell. These pre-populate a slot
    directly.

    ``qos`` is used as the untouched field: it sits in its own
    presence-tracking oneof, independent of everything our template does
    set. ``ipv4_addressing``/``ipv6_addressing`` would look like an
    "untouched field" too but are a real mutually-exclusive oneof — setting
    one always clears the other by design, so that pair cannot demonstrate
    shell preservation.
    """

    def test_a_nic_field_the_template_never_touches_survives(self):
        b = _binding(slots=1)
        shell_qos = common_pb2.Qos(priority_trust_mode=common_pb2.TRUST_DSCP)
        b.custom_binding.nic_bindings[0].nic_settings.qos.CopyFrom(shell_qos)
        t = _trial.build_trial(b, _spec(ranks=_ranks(1)))
        nic = t.binding.custom_binding.nic_bindings[0].nic_settings
        assert nic.qos == shell_qos
        # and the fields our template does compute still landed correctly
        assert nic.ethernet_mtu == 9000
        assert nic.ipv4_addressing.ip_address == "192.168.3.2"

    def test_a_passthrough_nic_field_reaches_a_pre_populated_shell_too(self):
        """A field neither the shell nor our defaults/computed overrides
        touch, but the user's own nic: passthrough does, must still reach
        the wire alongside whatever the shell brought."""
        b = _binding(slots=1)
        shell_qos = common_pb2.Qos(priority_trust_mode=common_pb2.TRUST_DSCP)
        b.custom_binding.nic_bindings[0].nic_settings.qos.CopyFrom(shell_qos)
        t = _trial.build_trial(
            b,
            _spec(
                ranks=_ranks(1),
                trial=_nic_fragment(1, congestion_control={"ecn": {"cnp_dscp": 48}}),
            ),
        )
        nic = t.binding.custom_binding.nic_bindings[0].nic_settings
        assert nic.qos == shell_qos
        assert nic.congestion_control.ecn.cnp_dscp == 48


class TestAssemblyRejectsNothingByProvenance:
    """Assembly no longer refuses a write for *where* it lands. The paths
    the ownership fence used to reject are either reachable now (the
    benchmark paths the CLI sugar itself writes, and the addressing the
    deleted override flag used to unlock) or judged by value afterwards by
    validate_trial — see test_validation.py's app_config arm test, which
    covers the sibling trial models this class used to guard here."""

    def test_the_benchmark_paths_the_flags_now_write_are_no_longer_fenced(self):
        """--collective/--sizes/--iteration emit fragments at exactly these
        paths; a surviving fence row would reject every one of them."""
        t = _trial.build_trial(
            _binding(),
            _spec(
                trial={
                    "kccb": {
                        "benchmark": {
                            "collective_algorithm": {"system": 2},
                            "iterations": 3,
                            "iteration_append_delay": 5,
                        }
                    }
                }
            ),
        )
        assert t.kccb.benchmark.collective_algorithm.system == 2
        assert t.kccb.benchmark.iterations == 3
        assert t.kccb.benchmark.iteration_append_delay == 5

    def test_addressing_is_writable_without_a_flag_now(self):
        """The addressing_override flag is gone: the computed write it
        unlocked is a seed, so writing the path IS the override."""
        t = _trial.build_trial(
            _binding(),
            _spec(
                trial=_nic_fragment(
                    ipv4_addressing={"ip_gateway_address": "203.0.113.1"},
                )
            ),
        )
        gw = t.binding.custom_binding.nic_bindings[0].nic_settings.ipv4_addressing
        assert gw.ip_gateway_address == "203.0.113.1"
        # The seed's untouched siblings survive the narrow override.
        assert gw.ip_address == "192.168.3.2"


class TestBindingShellGuards:
    def test_too_few_physical_slots_is_a_hard_error(self):
        with pytest.raises(RuntimeError, match="physical slots"):
            _trial.build_trial(_binding(slots=1), _spec(ranks=_ranks(2)))

    def test_too_few_nic_slots_is_a_hard_error(self):
        b = _binding(slots=1)
        b.custom_binding.physical_bindings.add()  # 2 phy, 1 nic
        with pytest.raises(RuntimeError, match="NIC slots"):
            _trial.build_trial(b, _spec(ranks=_ranks(2)))


class TestPfcAndDscp:
    def test_pfc_priorities_populate_the_per_rank_congestion_control(self):
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(), _spec(trial=helpers.for_all_ranks(2, nic=helpers.pfc([3, 4])))
        )
        pfc = t.binding.custom_binding.nic_bindings[0].nic_settings.congestion_control.pfc
        assert pfc.enabled is True
        assert list(pfc.priorities) == [3, 4]

    def test_empty_pfc_priorities_means_disabled_with_the_legacy_zero_list(self):
        """The off state is stated explicitly now that the default is on."""
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(), _spec(trial=helpers.for_all_ranks(2, nic=helpers.pfc([])))
        )
        pfc = t.binding.custom_binding.nic_bindings[0].nic_settings.congestion_control.pfc
        assert pfc.enabled is False
        assert list(pfc.priorities) == [0]

    def test_the_default_pfc_is_enabled_on_priority_three(self):
        t = _trial.build_trial(_binding(), _spec())
        pfc = t.binding.custom_binding.nic_bindings[0].nic_settings.congestion_control.pfc
        assert pfc.enabled is True
        assert list(pfc.priorities) == [3]

    def test_the_pfc_priority_tag_records_every_priority_not_just_the_first(self):
        """Multi-priority PFC is a new capability of this plan; provenance
        must not silently drop everything past priorities[0]."""
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(), _spec(trial=helpers.for_all_ranks(2, nic=helpers.pfc([3, 4])))
        )
        assert "pfc_priority:3,4" in list(t.tags)

    def test_the_pfc_priority_tag_at_defaults_renders_a_single_priority(self):
        """The all-defaults golden pins this exact string — a single-element
        priorities list must still render without a trailing separator."""
        t = _trial.build_trial(_binding(), _spec())
        assert "pfc_priority:3" in list(t.tags)

    def test_dscp_lands_on_data_ack_and_nack(self):
        """One knob, three proto paths. The triplication moved from the
        'dscp:' field to helpers.dscp, but the wire shape is the same."""
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(), _spec(trial=helpers.for_all_ranks(2, nic=helpers.dscp(3)))
        )
        rts = t.binding.custom_binding.nic_bindings[0].nic_settings.roce_transport_settings
        assert (rts.data_dscp, rts.ack_dscp, rts.nack_dscp) == (3, 3, 3)

    def test_the_default_dscp_still_lands_on_all_three(self):
        t = _trial.build_trial(_binding(), _spec())
        rts = t.binding.custom_binding.nic_bindings[0].nic_settings.roce_transport_settings
        assert (rts.data_dscp, rts.ack_dscp, rts.nack_dscp) == (3, 3, 3)

    def test_a_non_default_ethernet_mtu_reaches_every_rank(self):
        """A default-value assertion alone (as in
        TestBindingShellFieldsSurviveAssembly) can't distinguish 'the
        friendly field reached the wire' from 'the field was never touched
        and happened to already be 0/default'."""
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(), _spec(trial=helpers.for_all_ranks(2, nic=helpers.mtu(1500)))
        )
        for nic in t.binding.custom_binding.nic_bindings:
            assert nic.nic_settings.ethernet_mtu == 1500


class TestVlan:
    def test_vlan_tags_are_only_emitted_when_a_vlan_id_is_set(self):
        from fabricgym_kaidcb import helpers

        off = _trial.build_trial(_binding(), _spec())
        vlan_off = off.binding.custom_binding.nic_bindings[0].nic_settings.vlan
        assert vlan_off.enabled is False
        assert list(vlan_off.vlan_tags) == []

        on = _trial.build_trial(
            _binding(), _spec(trial=helpers.for_all_ranks(2, nic=helpers.vlan(100, 3)))
        )
        vlan_on = on.binding.custom_binding.nic_bindings[0].nic_settings.vlan
        assert vlan_on.enabled is True
        assert [(t.vlan_id, t.priority) for t in vlan_on.vlan_tags] == [(100, 3)]

    def test_vlan_id_zero_is_enabled_not_off(self):
        """The off-sentinel is absence (None), not falsiness. helpers.vlan
        keeps that rule — `bool(vlan_id)` would treat 0 as off; that's the
        bug. The vendor rejects VID 0 at validate_trial, but the helper must
        not pre-empt that by silently turning it into "untagged"."""
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(), _spec(trial=helpers.for_all_ranks(2, nic=helpers.vlan(0)))
        )
        vlan = t.binding.custom_binding.nic_bindings[0].nic_settings.vlan
        assert vlan.enabled is True
        assert [t.vlan_id for t in vlan.vlan_tags] == [0]


class TestCapture:
    """Capture keeps its "absent means untouched" semantics for free now: it
    has no default and no seed, so assembly never names the field and a
    pre-populated shell survives. It reaches the wire only when the
    passthrough writes it, per rank, via helpers.for_all_ranks(capture=...).
    PacketCapture distinguishes unset from present-and-empty, which is why
    the helper omits the region entirely rather than writing it empty."""

    def test_absent_capture_leaves_a_pre_populated_shell_untouched(self):
        b = _binding(slots=1)
        shell_capture = common_pb2.PacketCapture(enabled=True, packet_slice_size=64)
        b.custom_binding.physical_bindings[0].capture.CopyFrom(shell_capture)
        t = _trial.build_trial(b, _spec(ranks=_ranks(1)))
        assert t.binding.custom_binding.physical_bindings[0].capture == shell_capture

    def test_present_capture_is_carried_verbatim(self):
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(),
            _spec(
                trial=helpers.for_all_ranks(2, capture={"enabled": True, "packet_slice_size": 128})
            ),
        )
        for phy in t.binding.custom_binding.physical_bindings:
            assert phy.capture.enabled is True
            assert phy.capture.packet_slice_size == 128


class TestInfrastructure:
    """Ported from tests/test_dse.py's test_build_infrastructure_two_hosts,
    which called the now-deleted _dse.build_infrastructure directly."""

    def test_two_hosts_use_derived_count_and_default_generic_host(self):
        infra = _trial.build_infrastructure(_spec(), num_host=2, fabric=None)
        assert infra.host.count == 2
        assert infra.host.generic.npu_count == 1
        assert infra.host.use_npu_interconnect is False
        assert infra.fabric.blackbox.name == "single switch"

    @pytest.mark.parametrize("arm", ["zionex", "rackplane", "trayrack"])
    def test_a_non_generic_host_arm_now_reaches_the_wire_intact(self, arm):
        """``host.host_type`` is a oneof, and these three arms used to be
        fenced: npu_per_host wrote ``.generic`` computed-last, so naming a
        sibling arm reached the wire only to be cleared a moment later. The
        npu count is an ordinary passthrough value now and the defaults merge
        *before* the user, so switching the oneof is a supported choice
        rather than a silent clobber — which is why the fence rows went.
        """
        spec = _spec(infrastructure={"host": {arm: {"name": "lab-host"}}})
        infra = _trial.build_infrastructure(spec, num_host=2, fabric=None)
        assert infra.host.WhichOneof("host_type") == arm
        assert getattr(infra.host, arm).name == "lab-host"
        assert infra.host.count == 2  # still derived, still computed last

    def test_the_generic_defaults_are_present_on_the_default_path(self):
        infra = _trial.build_infrastructure(_spec(), num_host=2, fabric=None)
        assert infra.host.WhichOneof("host_type") == "generic"
        assert infra.host.generic.name
        assert infra.host.generic.custom_bandwidth_gbps
        assert infra.host.generic.npu_count == 1

    def test_a_passthrough_fabric_overrides_the_derived_seed(self):
        """What replaced the fabric_override field: the derived fabric is a
        seed merged before the user passthrough, so a deliberate blackbox
        comparison is an ordinary write. Assigning a oneof arm switches the
        oneof, so the user's blackbox wins over a derived clos outright."""
        spec = _spec(infrastructure={"fabric": {"blackbox": {"name": "single switch"}}})
        infra = _trial.build_infrastructure(
            spec,
            num_host=2,
            fabric={"clos": {"host_count": 2, "tier_configs": [{"switch_radix": 32}]}},
        )
        assert infra.fabric.WhichOneof("type") == "blackbox"
        assert infra.fabric.blackbox.name == "single switch"

    def test_the_derived_fabric_still_applies_when_the_passthrough_is_silent(self):
        infra = _trial.build_infrastructure(_spec(), num_host=2, fabric={"clos": {"host_count": 2}})
        assert infra.fabric.WhichOneof("type") == "clos"
        assert infra.fabric.clos.host_count == 2


class TestBenchmarkDatasizeRange:
    """Ported from test_dse.py's test_build_kccb_config_uses_datasize_range.
    The same datasize wire shape now comes from TRIAL_DEFAULTS plus a
    helpers.sizes fragment through the passthrough."""

    def test_sweep_writes_start_end_step_onto_datasize(self):
        from fabricgym_kaidcb import helpers

        t = _trial.build_trial(
            _binding(),
            _spec(trial=helpers.sizes(start="128MB", end="1GB", step=2)),
        )
        assert t.kccb.benchmark.datasize.start == 128 * 1024**2
        assert t.kccb.benchmark.datasize.end == 1024**3
        assert t.kccb.benchmark.datasize.step == 2


class TestDcqcnRateRecoveryOverrides:
    """Ported from test_dse.py's build_congestion_control dcqcn rate-recovery
    tests — that builder is gone, the same fields now come through the nic
    passthrough region and fan out via the nic template."""

    def test_no_override_keeps_the_reference_operating_point(self):
        t = _trial.build_trial(_binding(), _spec())
        rc = t.binding.custom_binding.nic_bindings[
            0
        ].nic_settings.congestion_control.dcqcn_rate_control
        assert rc.rate_increment_interval == 300
        assert rc.additive_rate_increment == 5
        assert rc.hyper_rate_increment == 50

    def test_overrides_reach_the_proto_and_siblings_survive(self):
        t = _trial.build_trial(
            _binding(),
            _spec(
                trial=_nic_fragment(
                    congestion_control={
                        "dcqcn_rate_control": {
                            "rate_increment_interval": 32,
                            "additive_rate_increment": 1000,
                            "hyper_rate_increment": 5000,
                        }
                    }
                )
            ),
        )
        rc = t.binding.custom_binding.nic_bindings[
            0
        ].nic_settings.congestion_control.dcqcn_rate_control
        assert rc.rate_increment_interval == 32
        assert rc.additive_rate_increment == 1000
        assert rc.hyper_rate_increment == 5000
        # Untouched fields keep the reference operating point.
        assert rc.rate_after_first_cnp == 10000
        assert rc.time_between_cnps == 4


class TestSingleRootPassthrough:
    """The whole Trial root is reachable, at the real vendor paths — the
    per-rank binding subtrees included."""

    def test_trial_passthrough_reaches_a_per_rank_nic_binding(self):
        """The real vendor path, not the flattened trial-uniform view."""
        spec = golden_spec(
            trial={
                "binding": {
                    "custom_binding": {
                        "nic_bindings": [
                            {"nic_settings": {"ethernet_mtu": 4500}},
                            {"nic_settings": {"ethernet_mtu": 1500}},
                        ]
                    }
                }
            }
        )
        trial = build_trial(golden_binding(2), spec)
        mtus = [b.nic_settings.ethernet_mtu for b in trial.binding.custom_binding.nic_bindings]
        assert mtus == [4500, 1500]

    def test_trial_passthrough_reaches_rank_bindings(self):
        """rank_bindings was unreachable under the fence — collateral from
        fencing its parent, not a deliberate closure."""
        spec = golden_spec(trial={"binding": {"custom_binding": {"rank_bindings": [{}, {}]}}})
        trial = build_trial(golden_binding(2), spec)
        assert len(trial.binding.custom_binding.rank_bindings) == 2

    def test_trial_passthrough_reaches_process_groups(self):
        spec = golden_spec(trial={"binding": {"custom_binding": {"process_groups": [{}]}}})
        trial = build_trial(golden_binding(2), spec)
        assert len(trial.binding.custom_binding.process_groups) == 1

    def test_provenance_tags_follow_a_per_rank_write_through_the_single_root(self):
        """The tags describe what is actually being sent. Congestion control
        written per rank only ever lands on the binding slots, so provenance
        read off the scratch nic template would report the default instead
        of what the user asked for."""
        spec = golden_spec(
            trial={
                "binding": {
                    "custom_binding": {
                        "nic_bindings": [
                            {
                                "nic_settings": {
                                    "congestion_control": {
                                        "dcqcn_rate_control": {
                                            "enabled": True,
                                            "hyper_rate_increment": 5000,
                                        }
                                    }
                                }
                            }
                        ]
                        * 2
                    }
                }
            }
        )
        trial = build_trial(golden_binding(2), spec)
        assert "dcqcn:True" in trial.tags
        assert "dcqcn_hyper_increase:5000" in trial.tags

    def test_provenance_reports_proto_zeros_when_there_are_no_ranks(self):
        """With no ranks no slot is seeded, so there is no congestion control
        to describe. The scratch template that used to stand in here is gone
        with the friendly fields that computed it — an empty binding reports
        proto zeros, which is what an empty binding means. Assembly must not
        die reaching for a slot that was never filled."""
        trial = build_trial(golden_binding(2), golden_spec(ranks=[]))
        assert "pfc:False" in trial.tags
        # Empty, not "0": the [0] off-state list is a NIC_DEFAULTS seed, and
        # with no ranks nothing was seeded. An honest report of an empty
        # binding, which is the only way to reach this.
        assert "pfc_priority:" in trial.tags
        assert "dcqcn:False" in trial.tags

    def test_provenance_reads_the_slot_a_passthrough_wrote_even_with_no_ranks(self):
        """The slots are read, not the rank list: a passthrough write reaches
        binding.custom_binding.nic_bindings whether or not fabricgym seeded
        the slot, and provenance must describe what is actually being sent."""
        from fabricgym_kaidcb import helpers

        trial = build_trial(
            golden_binding(2),
            golden_spec(ranks=[], trial=helpers.for_all_ranks(2, nic=helpers.pfc([3]))),
        )
        assert "pfc:True" in trial.tags
        assert "pfc_priority:3" in trial.tags

    def test_a_passthrough_write_cannot_win_the_chassis_location(self):
        """Slot identity is structural: the chassis address and port say
        which physical port a rank runs on, come from the deployed topology,
        and have no user-expressible alternative. A trial silently aimed at
        the wrong port is a lab-hardware error, and nothing downstream
        checks it — so the computed value must land after the user merge."""
        spec = golden_spec(
            trial={
                "binding": {
                    "custom_binding": {
                        "physical_bindings": [
                            {
                                "chassis_location": {
                                    "address": "198.51.100.99",
                                    "port": "9.9",
                                }
                            }
                        ]
                    }
                }
            }
        )
        trial = build_trial(golden_binding(2), spec)
        phy = trial.binding.custom_binding.physical_bindings[0]
        assert phy.chassis_location.address == "198.51.100.10"
        assert phy.chassis_location.port == "1.1"

    def test_a_seed_alongside_it_still_loses_to_the_user(self):
        """The structural re-assert must not turn its neighbours structural:
        speed is a seed and the passthrough still beats it.

        ``speed_mode`` is asserted alongside ``auto_negotiate`` deliberately.
        With only ``auto_negotiate`` pinned, widening ``_apply_structural`` to
        re-assert just ``slots[i].layer1.speed_mode`` passed this test — the
        seed nobody was watching. It is the one this task makes a seed, so it
        is the one to pin.
        """
        spec = golden_spec(
            trial={
                "binding": {
                    "custom_binding": {
                        "physical_bindings": [{"layer1": {"auto_negotiate": True, "speed_mode": 3}}]
                        * 2
                    }
                }
            }
        )
        trial = build_trial(golden_binding(2), spec)
        phy = trial.binding.custom_binding.physical_bindings[0]
        assert phy.layer1.auto_negotiate is True
        assert phy.layer1.speed_mode == 3  # not the rank fixture's 6
        assert phy.chassis_location.address == "198.51.100.10"

    @pytest.mark.parametrize("field", ["nic_bindings", "physical_bindings"])
    def test_a_null_that_clears_the_slots_reaches_validation_not_a_traceback(self, field):
        """A null clears the whole repeated field after the slots were
        filled. _validation has a message written for exactly this input, so
        assembly must survive long enough for it to be reached — an
        IndexError out of assembly pre-empts the message with a traceback."""
        from fabricgym_kaidcb._validation import validate_trial

        spec = golden_spec(trial={"binding": {"custom_binding": {field: None}}})
        trial = build_trial(golden_binding(2), spec)  # must not raise
        assert not getattr(trial.binding.custom_binding, field)
        with pytest.raises(ValueError, match=f"custom_binding.{field} has 0 slot"):
            validate_trial(
                trial,
                svis=[],
                uuid_str="00000000-0000-4000-8000-000000000001",
                n_ranks=2,
            )

    def test_per_rank_write_does_not_disturb_structural_slot_identity(self):
        """Chassis address and port are structural — they must survive a
        user write into the same slot."""
        spec = golden_spec(
            trial={
                "binding": {
                    "custom_binding": {"nic_bindings": [{"nic_settings": {"ethernet_mtu": 4500}}]}
                }
            }
        )
        trial = build_trial(golden_binding(2), spec)
        phy = trial.binding.custom_binding.physical_bindings[0]
        assert phy.chassis_location.address == "198.51.100.10"
        assert phy.chassis_location.port == "1.1"


# --- Task 7: topology writes become overridable seeds ---


def test_speed_mode_seeds_from_topology_when_the_passthrough_is_silent():
    spec = golden_spec()
    trial = build_trial(golden_binding(2), spec)
    speeds = [p.layer1.speed_mode for p in trial.binding.custom_binding.physical_bindings]
    assert speeds == [6, 6]  # MODE_100GE_PAM4_106G_KP4_FEC, from the rank fixture


def test_passthrough_speed_mode_overrides_the_topology_seed():
    """Precedence change: topology is a default, not an unconditional
    write. A wrong speed drops the link — loud, so seeding is safe."""
    from fabricgym_kaidcb import helpers

    spec = golden_spec(
        trial=helpers.for_all_ranks(2, layer1=helpers.speed_mode("400g_pam4_106g_kp4_fec"))
    )
    trial = build_trial(golden_binding(2), spec)
    speeds = {p.layer1.speed_mode for p in trial.binding.custom_binding.physical_bindings}
    assert speeds == {common_pb2.MODE_400GE_PAM4_106G_KP4_FEC}


def test_addressing_seeds_from_topology_when_the_passthrough_is_silent():
    spec = golden_spec()
    trial = build_trial(golden_binding(2), spec)
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    assert nic.ipv4_addressing.ip_address == "192.168.3.2"
    assert nic.ipv4_addressing.ip_gateway_address == "192.168.3.1"
    assert nic.mac_address  # derived from the host IP


def test_passthrough_addressing_overrides_the_seed_without_a_flag():
    """addressing_override existed only because the computed write was
    unconditional. Writing the path IS the override now."""
    spec = golden_spec(
        trial={
            "binding": {
                "custom_binding": {
                    "nic_bindings": [
                        {"nic_settings": {"ipv4_addressing": {"ip_address": "192.168.3.9"}}}
                    ]
                }
            }
        }
    )
    trial = build_trial(golden_binding(2), spec)
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    assert nic.ipv4_addressing.ip_address == "192.168.3.9"
    # Untouched siblings still carry the seed.
    assert nic.ipv4_addressing.ip_gateway_address == "192.168.3.1"


def test_chassis_identity_still_wins_over_a_passthrough_write():
    """Structural, not a seed: there is no user-expressible alternative to
    the slot's chassis address and port."""
    spec = golden_spec(
        trial={
            "binding": {
                "custom_binding": {
                    "physical_bindings": [
                        {"chassis_location": {"address": "198.51.100.99", "port": "9.9"}}
                    ]
                }
            }
        }
    )
    trial = build_trial(golden_binding(2), spec)
    phy = trial.binding.custom_binding.physical_bindings[0]
    assert phy.chassis_location.address == "198.51.100.10"
    assert phy.chassis_location.port == "1.1"


def test_every_structural_path_exists_in_the_installed_protos():
    """A structural path that no longer resolves is a silent no-op.

    An upgrade of the DSE packages runs this: a rename on the vendor side would otherwise turn an entry in
    STRUCTURAL_PATHS into a line that guards nothing, and the assembly would
    keep writing a path the proto no longer has — the failure mode is
    silence, not an error, which is why it needs a test rather than review.
    The ``[]`` markers are the repeated-slot notation the reference renders;
    they are not part of the proto path.
    """
    descriptors = {
        "trial": dse_pb2.Trial.DESCRIPTOR,
        "infrastructure": dse_infra_pb2.Infrastructure.DESCRIPTOR,
    }
    for path in _trial.STRUCTURAL_PATHS:
        region, _, rest = path.partition(".")
        assert _protos.path_exists(descriptors[region], rest.replace("[]", "")), path


def test_every_structural_path_declares_a_reason():
    """The generated reference renders STRUCTURAL_REASONS per path; a path
    added without one would render a blank cell rather than fail."""
    assert set(_trial.STRUCTURAL_REASONS) == set(_trial.STRUCTURAL_PATHS)
