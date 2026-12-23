"""Validation: the rank-plan pre-flight and the cross-field coherence checks."""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

import asyncio

from fabricgym.fabric import DeclaredAddressing, DeclaredLinkAddress, DeclaredSvi
from fabricgym.workloads import WorkloadEndpoint
from structlog.testing import capture_logs

from fabricgym_kaidcb._aliases import l1_speed_mode_to_proto
from fabricgym_kaidcb._params import KaiDcbParams
from fabricgym_kaidcb._trial import RankConfig
from fabricgym_kaidcb._validation import validate_params, validate_rank_plan

pytestmark = pytest.mark.dse


def _ep(name, port, fabric_ip=None):
    return WorkloadEndpoint(
        name=name,
        kind="ixos",
        control_address="chassis.example.com",
        fabric_ip=fabric_ip,
        peer_ip=None,
        port_id=port,
        l1_speed_mode=None,
    )


def _eps(count: int) -> list[WorkloadEndpoint]:
    return [_ep(f"host{i}", f"1.{i}") for i in range(count)]


def _rank(i, port, host_ip, gw_ip="192.168.3.1", prefix=24):
    return RankConfig(
        rank_id=i,
        chassis_ip="chassis.example.com",
        port_id=port,
        host_ip=host_ip,
        gw_ip=gw_ip,
        speed_mode=l1_speed_mode_to_proto(None),
        prefix=prefix,
    )


def _npu(count: int) -> KaiDcbParams:
    """A carrier declaring npu_count through the infrastructure passthrough —
    the only way to declare it now that npu_per_host is gone."""
    return KaiDcbParams(infrastructure={"host": {"generic": {"npu_count": count}}})


def _links(*entries):
    return DeclaredAddressing(
        links=[
            DeclaredLinkAddress(node=n, interface=p, ip=ip, prefix_len=24) for n, p, ip in entries
        ],
        svis=[DeclaredSvi(node="switch1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False)],
    )


def _svi_only(vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False):
    return DeclaredAddressing(
        svis=[DeclaredSvi(node="switch1", vlan=vlan, ip=ip, prefix_len=prefix_len, tagged=tagged)]
    )


def test_no_addressing_is_free():
    validate_rank_plan([_rank(0, "1.1", "192.168.3.2")], [_ep("host1", "1.1")], None)


def test_tier1_exact_match_passes():
    validate_rank_plan(
        [_rank(0, "1.1", "192.168.3.2")],
        [_ep("host1", "1.1")],
        _links(("host1", "1.1", "192.168.3.2")),
    )


def test_tier1_mismatch_raises_with_diff():
    with pytest.raises(ValueError, match="MISMATCH"):
        validate_rank_plan(
            [_rank(0, "1.1", "192.168.3.3")],
            [_ep("host1", "1.1")],
            _links(("host1", "1.1", "192.168.3.9")),
        )


def test_tier1_undeclared_port_is_an_error_not_a_pass():
    with pytest.raises(ValueError, match="NOT DECLARED"):
        validate_rank_plan(
            [_rank(0, "1.1", "192.168.3.2"), _rank(1, "3.4", "192.168.3.3")],
            [_ep("host1", "1.1"), _ep("host2", "3.4")],
            _links(("host1", "1.1", "192.168.3.2")),
        )


def test_tier1_gateway_must_be_declared_svi():
    with pytest.raises(ValueError, match="gateway"):
        validate_rank_plan(
            [_rank(0, "1.1", "192.168.3.2", gw_ip="192.168.3.254")],
            [_ep("host1", "1.1")],
            _links(("host1", "1.1", "192.168.3.2")),
        )


def test_tier2_in_subnet_passes():
    validate_rank_plan([_rank(0, "1.1", "192.168.3.7")], [_ep("host1", "1.1")], _svi_only())


def test_tier2_off_subnet_raises():
    with pytest.raises(ValueError, match="outside"):
        validate_rank_plan([_rank(0, "1.1", "10.9.9.9")], [_ep("host1", "1.1")], _svi_only())


def test_tier2_gateway_mismatch_raises():
    with pytest.raises(ValueError, match="gateway"):
        validate_rank_plan(
            [_rank(0, "1.1", "192.168.3.7", gw_ip="192.168.3.254")],
            [_ep("host1", "1.1")],
            _svi_only(),
        )


class TestNpuCountReadsEveryArmThatDeclaresIt:
    """rackplane and trayrack both declare npu_count. Reading only `generic`
    was safe while the fence rejected the sibling arms; now that they reach
    the wire, a legitimate arm choice would silently divide by 1."""

    @pytest.mark.parametrize("arm", ["generic", "rackplane", "trayrack"])
    def test_the_count_is_read_from_each_arm(self, arm):
        from fabricgym_kaidcb._trial import npu_count_of

        assert npu_count_of({"host": {arm: {"npu_count": 4}}}) == 4

    @pytest.mark.parametrize("arm", ["generic", "rackplane", "trayrack"])
    def test_the_divisibility_check_sees_each_arm(self, arm):
        params = KaiDcbParams(infrastructure={"host": {arm: {"npu_count": 4}}})
        with pytest.raises(ValueError, match="npu_count=4"):
            validate_params(params, endpoints=_eps(6))

    def test_the_arm_list_is_descriptor_derived_not_transcribed(self):
        """A vendor wheel that adds an arm carrying npu_count is covered with
        no code change — the same property the CLI's choices= lists have."""
        from keysight_dse_models import dse_infra_pb2

        from fabricgym_kaidcb._trial import npu_count_arms

        expected = tuple(
            f.name
            for f in dse_infra_pb2.Host.DESCRIPTOR.oneofs_by_name["host_type"].fields
            # Same guard as the source: a future scalar oneof arm has no
            # message_type, and without this the test would AttributeError
            # instead of reporting the mismatch it exists to report.
            if f.message_type is not None and "npu_count" in f.message_type.fields_by_name
        )
        assert npu_count_arms() == expected

    def test_zionex_declares_no_count_and_is_named_not_guessed(self):
        """The one arm with no npu_count field. Guessing 1 would produce a
        wrong host.count from a legitimate arm choice."""
        from fabricgym_kaidcb._trial import build_infrastructure
        from fabricgym_kaidcb._validation import validate_infrastructure
        from tests.test_golden_request import golden_spec

        spec = golden_spec(infrastructure={"host": {"zionex": {"name": "lab-host"}}})
        infra = build_infrastructure(spec, num_host=2, fabric=None)
        with pytest.raises(ValueError, match="declares no npu_count"):
            validate_infrastructure(infra)

    def test_a_cleared_host_selects_no_arm_and_is_named(self):
        """`host: null` clears the whole message. The fence caught this as a
        terminal ancestor of the owned `host.count`; value validation has to
        catch it as "no arm selected", because the derived count written
        afterwards does not restore a shape — the server would get a host
        with a count and nothing else."""
        from fabricgym_kaidcb._trial import build_infrastructure
        from fabricgym_kaidcb._validation import validate_infrastructure
        from tests.test_golden_request import golden_spec

        spec = golden_spec(infrastructure={"host": None})
        infra = build_infrastructure(spec, num_host=2, fabric=None)
        assert infra.host.count == 2  # the derived write still lands...
        with pytest.raises(ValueError, match="selects no host_type arm"):
            validate_infrastructure(infra)  # ...but the shape is gone

    def test_the_zionex_message_names_the_arms_that_do_work(self):
        from fabricgym_kaidcb._trial import build_infrastructure
        from fabricgym_kaidcb._validation import validate_infrastructure
        from tests.test_golden_request import golden_spec

        spec = golden_spec(infrastructure={"host": {"zionex": {"name": "lab-host"}}})
        with pytest.raises(ValueError, match="generic/rackplane/trayrack"):
            validate_infrastructure(build_infrastructure(spec, num_host=2, fabric=None))

    def test_the_error_arrives_before_create_binding(self):
        """prepare_trial validates the infrastructure before the RPC, so a
        zionex host must not reach the server."""
        from fabricgym_kaidcb._dse import prepare_trial
        from tests.dse_fakes import dse_client_fake
        from tests.test_golden_request import golden_spec

        client = dse_client_fake()
        spec = golden_spec(infrastructure={"host": {"zionex": {"name": "lab-host"}}})
        with pytest.raises(ValueError, match="declares no npu_count"):
            asyncio.run(prepare_trial(client, spec))
        client.create_binding.assert_not_awaited()


class TestValidateParamsIsJustTheDivisibilityCheck:
    """Everything else validate_params used to check is a validate_trial rule
    now, read off the assembled proto rather than off a friendly field — see
    the assembled-Trial section below for the PFC/DSCP, VLAN-priority,
    DCQCN/ECN and MTU rules. What stays here is the one check whose result is
    a *divisor*: the host count is derived from it, so it must run before
    CreateBinding, when no Trial exists yet."""

    def test_endpoints_not_divisible_by_the_npu_count_names_the_numbers(self):
        endpoints = _eps(6)
        with pytest.raises(ValueError) as exc:
            validate_params(_npu(4), endpoints=endpoints)
        message = str(exc.value)
        assert "6" in message and "npu_count=4" in message
        assert all(f"{ep.name}/{ep.port_id}" in message for ep in endpoints)

    def test_divisible_passes(self):
        validate_params(_npu(2), endpoints=_eps(6))

    def test_the_check_reads_the_passthrough_not_a_friendly_field(self):
        """The gap this closes: the old check read params.npu_per_host, which
        was 1 whenever the user set infrastructure.host.generic.npu_count
        directly — so that user got no pre-flight at all, while prepare_trial
        went on to divide by the real value. Both read npu_count_of now."""
        with pytest.raises(ValueError, match="npu_count=4"):
            validate_params(_npu(4), endpoints=_eps(6))

    def test_the_lowercamelcase_spelling_is_read_too(self):
        """ParseDict accepts npuCount, so a reader that only knew snake_case
        would let it bypass the check silently."""
        params = KaiDcbParams(infrastructure={"host": {"generic": {"npuCount": 4}}})
        with pytest.raises(ValueError, match="npu_count=4"):
            validate_params(params, endpoints=_eps(6))

    def test_a_default_carrier_divides_by_one_and_passes(self):
        validate_params(KaiDcbParams(), endpoints=_eps(3))


# -- value-based validation on the assembled Trial --------------------------
#
# The fence enforced these by provenance (any write to an owned path is an
# error). These check the assembled value instead, which catches a bad value
# from any source — including a topology bug the fence trusted — and permits
# an override that is actually correct.


def _assembled(**overrides):
    """An all-defaults assembled Trial, with targeted mutations applied.

    Reuses the golden test's two-rank fixture so validation is exercised
    against the same shape the byte-identical test freezes.
    """
    from tests.test_golden_request import build_golden_trial

    trial = build_golden_trial()
    for path, value in overrides.items():
        _set_path(trial, path, value)
    return trial


def _set_path(message, dotted, value):
    parts = dotted.split(".")
    for part in parts[:-1]:
        if "[" in part:
            name, index = part[:-1].split("[")
            message = getattr(message, name)[int(index)]
        else:
            message = getattr(message, part)
    setattr(message, parts[-1], value)


GOLDEN_UUID = "00000000-0000-4000-8000-000000000001"


def test_missing_uuid_tag_is_an_error():
    """The uuid tag is how by-id job control finds the trial. Tags is a
    repeated scalar, so a user write replaces the list wholesale — this is
    the check that a replace did not drop the uuid."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    del trial.tags[:]
    trial.tags.append("mine")
    with pytest.raises(ValueError, match="uuid"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_user_tags_alongside_the_uuid_are_permitted():
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    trial.tags.append("my-label")
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


@pytest.mark.parametrize("arm", ["mix_of_collectives", "workload_replay"])
def test_wrong_app_config_arm_is_an_error(arm):
    """The app_config oneof selects the trial model, which selects a
    different results shape — the kaidcb definition parses kccb only.

    Both sibling arms are exercised because the rule reads the oneof
    generically rather than enumerating siblings: the parametrization is
    what proves a second arm is covered without a second rule.
    """
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    getattr(trial, arm).SetInParent()
    with pytest.raises(ValueError, match=arm):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_platform_is_forced_to_the_chassis_hardware_platform():
    """Structural: the platform is not a parameter, and build_trial writes
    it last. This asserts the write wins rather than erroring on the input.
    PLATFORM_EXTERNAL is a real PlatformType value — ParseDict must accept
    the write for the test to prove the LAST write wins."""
    from fabricgym_kaidcb._trial import PLATFORM, build_trial
    from tests.test_golden_request import golden_binding, golden_spec

    spec = golden_spec(trial={"platform": "PLATFORM_EXTERNAL"})
    assert build_trial(golden_binding(2), spec).platform == PLATFORM


def test_host_count_is_derived_not_declared():
    from fabricgym_kaidcb._trial import build_infrastructure
    from tests.test_golden_request import golden_spec

    infra = build_infrastructure(
        golden_spec(infrastructure={"host": {"count": 99}}), num_host=2, fabric=None
    )
    assert infra.host.count == 2


def test_mtu_outside_the_roce_range_is_an_error():
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    trial.binding.custom_binding.nic_bindings[0].nic_settings.ethernet_mtu = 300
    with pytest.raises(ValueError, match="ethernet_mtu"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_pfc_enabled_with_dscp_zero_is_an_error():
    """DSCP 0 is the default-class marking; PFC on a lossless priority with
    it is the misconfiguration that shows up as ACK timeouts."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.congestion_control.pfc.enabled = True
    del nic.congestion_control.pfc.priorities[:]
    nic.congestion_control.pfc.priorities.append(3)
    nic.roce_transport_settings.data_dscp = 0
    with pytest.raises(ValueError, match="dscp"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_vlan_priority_outside_pfc_priorities_is_an_error():
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.congestion_control.pfc.enabled = True
    del nic.congestion_control.pfc.priorities[:]
    nic.congestion_control.pfc.priorities.append(3)
    nic.vlan.enabled = True
    tag = nic.vlan.vlan_tags.add()
    tag.vlan_id = 100
    tag.priority = 5
    with pytest.raises(ValueError, match="vlan_priority"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_gateway_outside_every_declared_svi_is_an_error():
    """The motivating failure mode: a gateway disagreeing with the fabric
    SVI blackholes with an MTU-mismatch-looking symptom."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False)]
    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.ipv4_addressing.ip_gateway_address = "10.0.0.1"
    with pytest.raises(ValueError, match="ip_gateway_address"):
        validate_trial(trial, svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def test_gateway_inside_a_declared_svi_is_permitted_even_when_user_written():
    """The fence rejected any write here regardless of value. Value checks
    permit a correct override — that is the point of the change."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False)]
    validate_trial(_assembled(), svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def test_a_topology_derived_bad_gateway_is_also_caught():
    """The fence trusted computed writes blindly, so a topology bug reached
    the wire. Value checks do not care who wrote it."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.9.1", prefix_len=24, tagged=False)]
    with pytest.raises(ValueError, match="ip_gateway_address"):
        validate_trial(_assembled(), svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def test_validation_does_not_mutate_the_trial():
    """ProtoOptionValidator fills declared defaults into any field at its
    proto3 zero. Validating the real message would rewrite the wire content
    from inside a function named 'validate'."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    before = trial.SerializeToString(deterministic=True)
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
    assert trial.SerializeToString(deterministic=True) == before


def test_a_write_that_cleared_the_binding_slots_is_an_error():
    """A null at nic_bindings (or physical_bindings) clears the whole
    repeated field — ParseDict semantics — taking structural identity and
    every seed with it. The fence named this by fencing 'binding'; the
    slot-count rule replaces it by value."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    del trial.binding.custom_binding.nic_bindings[:]
    with pytest.raises(ValueError, match="nic_bindings"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_an_inverted_datasize_range_is_an_error():
    """_apply_benchmark's sweep_sizes raise dies with the friendly fields
    (Task 7); the range check lives here so a hand-written datasize dict
    cannot reach the wire malformed."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    trial.kccb.benchmark.datasize.start = 2048
    trial.kccb.benchmark.datasize.end = 256
    with pytest.raises(ValueError, match="datasize"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_zero_iterations_is_an_error():
    """The fence owned kccb.benchmark.iterations by alias, and the raise that
    guards it today (_apply_benchmark) dies with the friendly fields. The
    vendor's own min=1 cannot replace it: ProtoOptionValidator fills a field
    at its proto3 zero with the declared default before checking it."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    trial.kccb.benchmark.iterations = 0
    with pytest.raises(ValueError, match="iterations"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_dcqcn_without_ecn_capable_data_is_an_error():
    """Relocated from validate_params (which read the params dict): DCQCN
    reacts to CNPs, which are only generated for ECN-capable data."""
    from keysight_dse_models import common_pb2

    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    cc = trial.binding.custom_binding.nic_bindings[0].nic_settings.congestion_control
    cc.dcqcn_rate_control.enabled = True
    cc.ecn.data_ecn_bits = common_pb2.ECN_DISABLED
    with pytest.raises(ValueError, match="data_ecn_bits"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_vlan_disagreeing_with_a_tagged_svi_is_an_error():
    """Tier-2 VLAN coherence, relocated from validate_rank_plan: its old
    input was the vlan_id friendly field, which Task 7 deletes. Read off
    the assembled NIC instead — the all-defaults NIC is untagged, so a
    declared tagged SVI must be an error."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=True)]
    with pytest.raises(ValueError, match="vlan"):
        validate_trial(_assembled(), svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def test_pfc_with_a_lossless_dscp_passes():
    """The positive counterpart to test_pfc_enabled_with_dscp_zero_is_an_error.
    Without it nothing guards against that rule going false-positive and
    rejecting every correctly-marked lossless config."""
    from fabricgym_kaidcb import helpers
    from fabricgym_kaidcb._trial import build_trial
    from fabricgym_kaidcb._validation import validate_trial
    from tests.test_golden_request import golden_binding, golden_spec

    trial = build_trial(
        golden_binding(2),
        golden_spec(
            trial=helpers.for_all_ranks(
                2, nic=helpers.deep_merge(helpers.pfc([3]), helpers.dscp(3))
            )
        ),
    )
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_no_pfc_with_dscp_zero_is_fine():
    """DSCP 0 is only a problem when PFC is on: with no lossless queue for
    the marking to select, the ACK-timeout failure cannot occur. PFC is on
    by default, so the off state is stated explicitly."""
    from fabricgym_kaidcb import helpers
    from fabricgym_kaidcb._trial import build_trial
    from fabricgym_kaidcb._validation import validate_trial
    from tests.test_golden_request import golden_binding, golden_spec

    trial = build_trial(
        golden_binding(2),
        golden_spec(
            trial=helpers.for_all_ranks(2, nic=helpers.deep_merge(helpers.pfc([]), helpers.dscp(0)))
        ),
    )
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_a_vlan_priority_inside_the_paused_set_passes():
    """Positive counterpart to test_vlan_priority_outside_pfc_priorities."""
    from fabricgym_kaidcb import helpers
    from fabricgym_kaidcb._trial import build_trial
    from fabricgym_kaidcb._validation import validate_trial
    from tests.test_golden_request import golden_binding, golden_spec

    trial = build_trial(
        golden_binding(2),
        golden_spec(
            trial=helpers.for_all_ranks(
                2,
                nic=helpers.deep_merge(
                    helpers.pfc([3, 4]), helpers.dscp(3), helpers.vlan(100, priority=3)
                ),
            )
        ),
    )
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_a_vlan_id_disagreeing_with_the_declared_svi_is_an_error():
    """The *id* branch, distinct from the tagging branch above: a NIC tagged
    on the right side but with the wrong VLAN number. Untested since Task 4
    added the code — the tagging test does not reach this line."""
    from fabricgym_kaidcb import helpers
    from fabricgym_kaidcb._trial import build_trial
    from fabricgym_kaidcb._validation import validate_trial
    from tests.test_golden_request import golden_binding, golden_spec

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=True)]
    # Priority 3 for the same reason as the sibling test below: priority 0
    # sits outside the default paused set, so it would add a second,
    # unrelated coherence error to the one this test is about.
    trial = build_trial(
        golden_binding(2),
        golden_spec(trial=helpers.for_all_ranks(2, nic=helpers.vlan(99, priority=3))),
    )
    with pytest.raises(ValueError, match="no tag matching the declared VLAN 3"):
        validate_trial(trial, svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def test_a_vlan_id_matching_the_declared_svi_passes():
    # The VLAN priority has to sit inside the paused set, which is [3] by
    # default; priority 0 would fail the separate PFC-coherence rule and
    # stop this test from reaching the VLAN-id check it exists for.
    from fabricgym_kaidcb import helpers
    from fabricgym_kaidcb._trial import build_trial
    from fabricgym_kaidcb._validation import validate_trial
    from tests.test_golden_request import golden_binding, golden_spec

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=True)]
    trial = build_trial(
        golden_binding(2),
        golden_spec(trial=helpers.for_all_ranks(2, nic=helpers.vlan(3, priority=3))),
    )
    validate_trial(trial, svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def test_a_host_address_outside_every_declared_svi_is_an_error():
    """validate_trial checked the gateway for SVI containment but never the
    host address, though the spec names addressing-vs-declared-SVIs as
    validation's job. The SVI meant to route this rank cannot reach it."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False)]
    trial = _assembled()
    trial.binding.custom_binding.nic_bindings[
        0
    ].nic_settings.ipv4_addressing.ip_address = "10.9.9.9"
    with pytest.raises(ValueError, match="outside every declared fabric SVI subnet"):
        validate_trial(trial, svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def _all_ranks_out_of_subnet():
    """Every rank out of subnet, so no rank is left to supply another rank's
    message. Mutating only slot 0 (as an earlier version of this test did)
    lets rank 1 produce the VLAN message, which makes the pair below pass
    while pinning nothing at all about rank 0."""
    trial = _assembled()  # untagged NIC, which a tagged SVI contradicts
    for index, binding in enumerate(trial.binding.custom_binding.nic_bindings):
        binding.nic_settings.ipv4_addressing.ip_address = f"10.9.9.{index + 1}"
    return trial


def test_an_out_of_subnet_address_is_rejected_rather_than_silently_passing():
    """The substantive change. Before this rule, an address outside every
    declared SVI made _svi_containing return None, which skipped the VLAN
    coherence block — so this exact trial (untagged NIC, tagged SVI, every
    address out of subnet) passed validation completely clean. Now it is
    rejected. This is the regression guard."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=True)]
    with pytest.raises(ValueError, match="outside every declared fabric SVI subnet"):
        validate_trial(_all_ranks_out_of_subnet(), svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


def test_the_vlan_check_is_replaced_not_run_for_an_out_of_subnet_rank():
    """Pins the behaviour honestly, against an earlier report claim that both
    rules fire for the offending rank. They do not: the VLAN block is still
    gated on a containing SVI, and with none there is nothing to check
    coherence against. The address error stands in for the skipped check
    rather than joining it. The trial is rejected either way, but the
    distinction has to be pinned or the next reader believes the stronger
    guarantee."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=True)]
    with pytest.raises(ValueError) as exc:
        validate_trial(_all_ranks_out_of_subnet(), svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)
    message = str(exc.value)
    assert message.count("outside every declared fabric SVI subnet") == 2  # one per rank
    assert "vlan.enabled" not in message  # replaced, not additionally reported


def test_an_in_subnet_rank_still_gets_the_vlan_check():
    """The other side of the same line: containment is what enables the VLAN
    rules, so a rank inside a declared SVI must still be checked against it."""
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=True)]
    with pytest.raises(ValueError) as exc:
        validate_trial(_assembled(), svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)
    assert "vlan.enabled" in str(exc.value)


def test_a_host_address_inside_a_declared_svi_passes():
    from fabricgym_kaidcb._validation import validate_trial

    svis = [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False)]
    validate_trial(_assembled(), svis=svis, uuid_str=GOLDEN_UUID, n_ranks=2)


class TestAddressingMustBePerRank:
    """for_all_ranks fans ONE fragment to EVERY slot — right for MTU/DSCP/PFC,
    silently wrong for addressing. This replaces the warning that lived in the
    deleted addressing_override flag's help text."""

    def _fanned(self, **nic):
        from fabricgym_kaidcb import helpers
        from fabricgym_kaidcb._trial import build_trial
        from tests.test_golden_request import golden_binding, golden_spec

        return build_trial(golden_binding(2), golden_spec(trial=helpers.for_all_ranks(2, nic=nic)))

    def test_one_ip_fanned_to_every_rank_is_an_error(self):
        from fabricgym_kaidcb._validation import validate_trial

        trial = self._fanned(ipv4_addressing={"ip_address": "192.168.3.50"})
        with pytest.raises(ValueError, match=r"nic_bindings\[0, 1\] all carry"):
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)

    def test_one_mac_fanned_to_every_rank_is_an_error(self):
        from fabricgym_kaidcb._validation import validate_trial

        trial = self._fanned(mac_address="00:11:22:33:44:55")
        with pytest.raises(ValueError, match="mac_address=00:11:22:33:44:55"):
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)

    def test_it_fires_with_no_declared_addressing_at_all(self):
        """The point of a pure by-value check: on a fabric that declares
        nothing, every other addressing rule here goes quiet, and this is the
        configuration where the foot-gun is most likely to be reached."""
        from fabricgym_kaidcb._validation import validate_trial

        trial = self._fanned(ipv4_addressing={"ip_address": "192.168.3.50"})
        with pytest.raises(ValueError, match="Ranks must not share an address"):
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)

    def test_the_topology_derived_seed_passes(self):
        """The seed assigns one address and one MAC per rank, so the default
        path must stay clean — this rule must not fire on it."""
        from fabricgym_kaidcb._validation import validate_trial

        validate_trial(_assembled(), svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)

    def test_per_rank_slots_with_distinct_values_pass(self):
        """The remedy the message names has to actually work — and it is
        distinct *values* that make it work, not the longhand shape."""
        from fabricgym_kaidcb._trial import build_trial
        from fabricgym_kaidcb._validation import validate_trial
        from tests.test_golden_request import golden_binding, golden_spec

        trial = build_trial(
            golden_binding(2),
            golden_spec(
                trial={
                    "binding": {
                        "custom_binding": {
                            "nic_bindings": [
                                {"nic_settings": {"mac_address": "00:11:22:33:44:55"}},
                                {"nic_settings": {"mac_address": "00:11:22:33:44:66"}},
                            ]
                        }
                    }
                }
            ),
        )
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)

    def test_identical_values_written_longhand_are_rejected_too(self):
        """The by-value consequence, pinned rather than left to be discovered:
        there is no shape that expresses "I meant this". This is a real
        capability removal — the deleted addressing_override flag documented
        uniform addressing as usable for L2-only trials — so the message says
        so plainly instead of prescribing a longhand rewrite that changes
        nothing."""
        from fabricgym_kaidcb._trial import build_trial
        from fabricgym_kaidcb._validation import validate_trial
        from tests.test_golden_request import golden_binding, golden_spec

        same = {"nic_settings": {"mac_address": "00:11:22:33:44:55"}}
        trial = build_trial(
            golden_binding(2),
            golden_spec(trial={"binding": {"custom_binding": {"nic_bindings": [same, same]}}}),
        )
        with pytest.raises(ValueError) as exc:
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
        assert "not expressible here" in str(exc.value)

    def test_the_message_does_not_prescribe_the_inert_remedy(self):
        """Guards the wording itself: "write the per-rank slots directly" is
        inert advice when the values are already identical, which is exactly
        the situation a user reading this error is in."""
        from fabricgym_kaidcb._validation import validate_trial

        trial = self._fanned(mac_address="00:11:22:33:44:55")
        with pytest.raises(ValueError) as exc:
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
        message = str(exc.value)
        assert "Give each slot its own value" in message
        assert "not expressible here" in message

    def test_an_unwritten_surplus_shell_slot_is_not_a_duplicate(self):
        """Several slots at proto zeros are not "sharing" an address."""
        from fabricgym_kaidcb._trial import build_trial
        from fabricgym_kaidcb._validation import validate_trial
        from tests.test_golden_request import golden_binding, golden_spec

        trial = build_trial(golden_binding(5), golden_spec())
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_all_defaults_assembled_trial_passes_clean():
    """Guard against a rule that rejects the reference operating point."""
    from fabricgym_kaidcb._validation import validate_trial

    validate_trial(_assembled(), svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def _assembled_with_slots(n_slots):
    """An assembled Trial over a binding shell with more slots than ranks —
    the shape a server returns when it hands back a generous shell."""
    from fabricgym_kaidcb._trial import build_trial
    from tests.test_golden_request import golden_binding, golden_spec

    return build_trial(golden_binding(n_slots), golden_spec())


def test_an_inert_surplus_shell_slot_is_not_validated():
    """_apply_bindings never writes into slots past the rank count, so they
    sit at proto zeros. Reporting ethernet_mtu=0 on a slot that carries no
    traffic would be reporting the server's shell back at the operator."""
    from fabricgym_kaidcb._validation import validate_trial

    validate_trial(_assembled_with_slots(8), svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_a_user_written_surplus_slot_is_still_validated():
    """The surplus is skipped on content, not on index. merge_dict GROWS a
    repeated message field, so a passthrough can write a slot past n_ranks —
    skipping by index would give that slot a free pass through every rule."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled_with_slots(8)
    grown = trial.binding.custom_binding.nic_bindings[4].nic_settings
    grown.ethernet_mtu = 300
    with pytest.raises(ValueError, match="nic_bindings\\[4\\]"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_switching_the_transport_arm_is_an_error():
    """The transport oneof is the same failure class as app_config: setting a
    sibling discards the whole rocev2 defaults block with it, so a different
    workload runs than the one that was asked for."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    trial.tcp.SetInParent()
    assert trial.rocev2.rdma_message_size == 0  # the defaults went with it
    with pytest.raises(ValueError, match="transport"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_no_app_config_arm_at_all_is_an_error():
    """Reading the oneof by which arm is set, rather than enumerating the
    wrong siblings, is what names this case — no sibling list can."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    trial.ClearField("kccb")
    with pytest.raises(ValueError, match="app_config"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_vlan_tags_left_populated_while_disabled_is_an_error():
    """IxNetwork creates a .vlan element whenever vlan_tags is non-empty,
    whatever the enabled flag says, and that element requires gateway ARP to
    succeed — which an L2-only trial with a synthetic gateway never does.
    _apply_nic_settings guarded this; the guard dies with the friendly fields."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    tag = nic.vlan.vlan_tags.add()
    tag.vlan_id = 100
    tag.priority = 3
    assert not nic.vlan.enabled
    with pytest.raises(ValueError, match="vlan_tags"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_pfc_enabled_with_no_priorities_is_an_error():
    """PFC that pauses nothing. The friendly field derived enabled from the
    priorities list, so the pair could not disagree; after the passthrough
    opens, nothing keeps them together."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.congestion_control.pfc.enabled = True
    del nic.congestion_control.pfc.priorities[:]
    with pytest.raises(ValueError, match="priorities"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_ack_dscp_diverging_from_data_dscp_is_an_error():
    """The 'dscp:' field wrote all three markings from one value. ACKs marked
    into a different class than the data they acknowledge are dropped under
    the congestion the lossless class exists to survive."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.congestion_control.pfc.enabled = True
    nic.roce_transport_settings.ack_dscp = 0
    with pytest.raises(ValueError, match="ack_dscp"):
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_diverging_ack_dscp_without_pfc_is_permitted():
    """No PFC, no lossless queue for the marking to select — the failure the
    hard rule describes cannot occur, so it warns instead (below). PFC is on
    by default, so the off state is stated explicitly."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.congestion_control.pfc.enabled = False
    nic.roce_transport_settings.ack_dscp = 0
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


def test_diverging_ack_dscp_without_pfc_warns():
    """PFC-off-with-DCQCN-on is a legitimate RoCEv2 mode in which drops do
    happen, and ACKs in an unmanaged class inflate Frames ReTx at reduced
    goodput — a soft failure, and a hard one to attribute."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.congestion_control.pfc.enabled = False
    nic.roce_transport_settings.ack_dscp = 0
    with capture_logs() as logs:
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
    warnings = [log for log in logs if log["event"] == "kaidcb_ack_dscp_divergence"]
    assert len(warnings) == 1
    assert warnings[0]["log_level"] == "warning"
    assert warnings[0]["field"] == "ack_dscp"
    assert (warnings[0]["value"], warnings[0]["data_dscp"]) == (0, 3)


def test_an_unusual_but_legal_mtu_warns_and_does_not_raise():
    """Relocated from validate_params, which read the ethernet_mtu friendly
    field. The band validate_trial enforces accepts values like 8000 that no
    ordinary fabric carries, and an MTU the switch does not also carry is the
    documented total blackhole — so the warning has to survive the move, and
    reading the assembled NIC means a passthrough write is warned about too."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled(**{"binding.custom_binding.nic_bindings[0].nic_settings.ethernet_mtu": 8000})
    with capture_logs() as logs:
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
    assert "kaidcb_unusual_mtu" in [log["event"] for log in logs]


@pytest.mark.parametrize("ib_mtu, ethernet_mtu", [(1024, 1148), (2048, 2172), (4096, 4220)])
def test_the_swept_ib_mtu_tiers_are_reachable(ib_mtu, ethernet_mtu):
    """Each IB MTU the RoCE sweep varies has to be configurable.

    The tiers are reached indirectly: the vendor proto has no IB MTU field,
    so a tier is selected by setting an ``ethernet_mtu`` with enough room
    above it for the RoCEv2 WRITE headers and letting the NIC derive the
    largest IBTA MTU that fits. The 1024 tier lands at 1148, which a flat
    1500 floor rejected outright -- so the sweep could configure two of its
    three MTU tiers and failed a third of its matrix at configure() with a
    validation error rather than a result. Warnings are fine here (these are
    deliberately not common fabric MTUs); raising is not.
    """
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled(
        **{"binding.custom_binding.nic_bindings[0].nic_settings.ethernet_mtu": ethernet_mtu}
    )
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


@pytest.mark.parametrize("mtu", [1500, 4500, 9000, 9216])
def test_common_fabric_mtus_are_silent(mtu):
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled(**{"binding.custom_binding.nic_bindings[0].nic_settings.ethernet_mtu": mtu})
    with capture_logs() as logs:
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
    assert logs == []


def test_the_unusual_mtu_warning_is_logged_once_not_once_per_rank():
    """Two ranks with the same odd MTU is one misconfiguration, not two.
    A per-NIC log would bury the rest of the run's output at 32 ranks."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    for binding in trial.binding.custom_binding.nic_bindings:
        binding.nic_settings.ethernet_mtu = 8000
    with capture_logs() as logs:
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
    assert [log["event"] for log in logs].count("kaidcb_unusual_mtu") == 1


def test_matching_ack_dscp_does_not_warn():
    """Guard against a warning that fires on the reference operating point."""
    from fabricgym_kaidcb._validation import validate_trial

    with capture_logs() as logs:
        validate_trial(_assembled(), svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
    assert not [log for log in logs if log["event"] == "kaidcb_ack_dscp_divergence"]


def test_an_incoherent_trial_does_not_bury_its_error_under_warnings():
    """Warnings are emitted after the raise, mirroring validate_params: a
    trial that is already failing should not advertise advisories instead."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    nic.roce_transport_settings.ack_dscp = 0
    nic.ethernet_mtu = 300
    with capture_logs() as logs:
        with pytest.raises(ValueError, match="ethernet_mtu"):
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
    assert not [log for log in logs if log["event"] == "kaidcb_ack_dscp_divergence"]


# -- the Infrastructure half of the vendor sweep ----------------------------
#
# Infrastructure is not a field of Trial — it rides the CreateBinding request
# — so validate_trial cannot reach it however thorough it gets.


def _infrastructure(**fabric):
    from fabricgym_kaidcb._trial import build_infrastructure
    from tests.test_golden_request import golden_spec

    return build_infrastructure(golden_spec(), num_host=2, fabric=fabric or None)


def test_the_all_defaults_infrastructure_passes_clean():
    from fabricgym_kaidcb._validation import validate_infrastructure

    validate_infrastructure(_infrastructure())


def test_a_switch_radix_past_the_vendor_maximum_is_an_error():
    """A vendor-declared max, read off the proto field options rather than
    re-transcribed. Nothing checked the infrastructure passthrough at all
    before this entry point existed."""
    from fabricgym_kaidcb._validation import validate_infrastructure

    infra = _infrastructure(clos={"tier_configs": [{"switch_radix": 3000}]})
    with pytest.raises(ValueError, match="switch_radix"):
        validate_infrastructure(infra)


# -- the default operating point --------------------------------------------
#
# PFC and the DSCP markings have to agree with each other, and the pair has
# to agree with the fabric. These pin the defaults that make that true.


def test_default_pfc_matches_the_vendor_declared_default():
    """The proto declares pfc.enabled=True, priorities=[3]. fabricgym used
    to override both to an off state; it no longer does."""
    from fabricgym_kaidcb._defaults import NIC_DEFAULTS

    pfc = NIC_DEFAULTS["congestion_control"]["pfc"]
    assert pfc == {"enabled": True, "priorities": [3]}


def test_default_dscp_lands_in_a_lossless_traffic_class():
    """DSCP 3, not the vendor's 26. 26 is AF31 — class 3 under the
    class-selector convention, which would pair correctly with PFC
    priority 3. Stock SONiC's AZURE DSCP_TO_TC_MAP does not use that
    convention: only 3 and 4 reach the lossless TC3/TC4. This default is a
    property of the fabric, not of RoCE."""
    from fabricgym_kaidcb._defaults import NIC_DEFAULTS

    roce = NIC_DEFAULTS["roce_transport_settings"]
    assert roce == {"data_dscp": 3, "ack_dscp": 3, "nack_dscp": 3}


def test_all_defaults_trial_is_pfc_coherent():
    """The pairing, asserted end to end: an all-defaults run must not ship
    the zero-PFC-counter failure mode."""
    from fabricgym_kaidcb._validation import validate_trial

    trial = _assembled()
    nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
    assert nic.congestion_control.pfc.enabled is True
    assert list(nic.congestion_control.pfc.priorities) == [3]
    assert nic.roce_transport_settings.data_dscp == 3
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


class TestTheAddressingOneofHasAnArmRule:
    """``ip_addressing`` was the only oneof in the assembled trial with no arm
    rule, and emptying it silenced five rules at once. Every addressing rule
    in ``validate_trial`` reads ``ipv4_addressing``, so clearing the arm made
    gateway-in-SVI, address-in-SVI, both VLAN/SVI rules and the duplicate-
    *address* check all go quiet together — the trial validated clean against
    a declared SVI while reaching the wire with no addressing at all. (The
    duplicate-MAC check still fires, since the MAC survives; there is no
    prefix rule here to silence — that one is ``validate_rank_plan``'s and
    reads topology-derived RankConfigs.) That is the "blackholes like an MTU mismatch" symptom this module
    exists to catch, reached by clearing the field the rules read rather than
    by writing a wrong value into it.

    Both shapes below are things the surface teaches: ``null`` is the
    documented clear idiom, and an empty mapping on a sibling arm switches the
    oneof because it calls ``SetInParent``.
    """

    def _svis(self):
        return [DeclaredSvi(node="leaf1", vlan=3, ip="192.168.3.1", prefix_len=24, tagged=False)]

    def _with_nic(self, fragment):
        from fabricgym_kaidcb import helpers
        from fabricgym_kaidcb._trial import build_trial
        from tests.test_golden_request import golden_binding, golden_spec

        return build_trial(
            golden_binding(2), golden_spec(trial=helpers.for_all_ranks(2, nic=fragment))
        )

    def test_clearing_ipv4_addressing_loses_the_seed_but_keeps_the_mac(self):
        """The shape the rule is about, pinned before the rule is asserted:
        the address, prefix and gateway are gone while the MAC survives, so
        nothing about the assembled NIC looks empty."""
        trial = self._with_nic({"ipv4_addressing": None})
        nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
        assert nic.WhichOneof("ip_addressing") is None
        assert nic.mac_address  # survives, so the slot is not obviously blank

    def test_a_cleared_addressing_arm_is_an_error(self):
        from fabricgym_kaidcb._validation import validate_trial

        with pytest.raises(ValueError, match="no ip_addressing arm set"):
            validate_trial(
                self._with_nic({"ipv4_addressing": None}),
                svis=self._svis(),
                uuid_str=GOLDEN_UUID,
                n_ranks=2,
            )

    def test_switching_the_oneof_to_ipv6_is_also_a_cleared_ipv4(self):
        """An empty mapping is not a no-op on a oneof member: it calls
        SetInParent, which switches the oneof and discards ipv4_addressing.
        This shape is new to the passthrough surface."""
        trial = self._with_nic({"ipv6_addressing": {}})
        nic = trial.binding.custom_binding.nic_bindings[0].nic_settings
        assert nic.WhichOneof("ip_addressing") == "ipv6_addressing"

    def test_an_ipv6_arm_warns_that_no_fabricgym_rule_covers_it(self):
        """Silence about IPv6 is an accepted gap; silence about the IPv4 rules
        having disappeared is not. The trial is permitted — fabricgym has no
        IPv6 rules to apply — but it says which slots stopped being checked."""
        from fabricgym_kaidcb._validation import validate_trial

        trial = self._with_nic({"ipv6_addressing": {}})
        with capture_logs() as logs:
            validate_trial(trial, svis=self._svis(), uuid_str=GOLDEN_UUID, n_ranks=2)
        events = [entry for entry in logs if entry["event"] == "kaidcb_unvalidated_ip_addressing"]
        assert len(events) == 1
        assert events[0]["arm"] == "ipv6_addressing"
        assert "nic_bindings[0, 1]" in events[0]["where"]

    def test_the_default_assembly_is_not_a_false_positive(self):
        """_apply_nic_settings always seeds ipv4_addressing for a rank, which
        is what makes this rule safe: a non-ipv4 arm can only be a user
        write."""
        from fabricgym_kaidcb._validation import validate_trial

        validate_trial(_assembled(), svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)

    def test_a_surplus_slot_past_the_rank_count_is_not_a_cleared_seed(self):
        """A slot the caller has no rank for was never seeded, so "cleared"
        would be untrue there. It still gets every other per-slot rule."""
        from fabricgym_kaidcb._validation import validate_trial

        trial = _assembled()
        surplus = trial.binding.custom_binding.nic_bindings.add()
        surplus.nic_settings.ethernet_mtu = 4500
        validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)


class TestOneFanOutMistakeIsOneErrorLine:
    """``for_all_ranks`` writes one fragment into every slot, so a per-slot
    rule that reports per slot turns one mistake into N identical lines — 32
    at the lab's proven rank count, 64 when two rules trip. The MTU warning
    was deduped to the first offending NIC when it was written and the
    duplicate-addressing rule already collapses to an index list; the per-slot
    errors got neither, because every rule was reviewed against a two-rank
    fixture where the wall is two lines."""

    def _fanned(self, n_ranks, fragment):
        from fabricgym_kaidcb import helpers
        from fabricgym_kaidcb._aliases import l1_speed_mode_to_proto
        from fabricgym_kaidcb._trial import RankConfig, build_trial
        from tests.test_golden_request import golden_binding, golden_spec

        ranks = [
            RankConfig(
                rank_id=i,
                chassis_ip="198.51.100.10",
                port_id=f"1.{i + 1}",
                host_ip=f"192.168.3.{i + 2}",
                gw_ip="192.168.3.1",
                speed_mode=l1_speed_mode_to_proto(None),
            )
            for i in range(n_ranks)
        ]
        return build_trial(
            golden_binding(n_ranks),
            golden_spec(ranks=ranks, trial=helpers.for_all_ranks(n_ranks, nic=fragment)),
        )

    def test_eight_ranks_produce_one_line_naming_all_eight(self):
        from fabricgym_kaidcb import helpers
        from fabricgym_kaidcb._validation import validate_trial

        with pytest.raises(ValueError) as exc:
            validate_trial(
                self._fanned(8, helpers.dscp(0)), svis=[], uuid_str=GOLDEN_UUID, n_ranks=8
            )
        message = str(exc.value)
        assert message.count("DSCP 0 is the default class") == 1
        assert "nic_bindings[0, 1, 2, 3, 4, 5, 6, 7].nic_settings" in message

    def test_a_single_offending_slot_reads_exactly_as_it_always_did(self):
        """Collapsing must not change the common case: one slot renders as the
        indexed path it has always rendered as."""
        from fabricgym_kaidcb._validation import validate_trial

        trial = _assembled()
        trial.binding.custom_binding.nic_bindings[0].nic_settings.ethernet_mtu = 100
        with pytest.raises(ValueError) as exc:
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
        assert "trial.binding.custom_binding.nic_bindings[0].nic_settings.ethernet_mtu=100" in str(
            exc.value
        )

    def test_two_slots_with_different_bad_values_still_report_separately(self):
        """The collapse key is the message tail, values included, so two
        distinct mistakes stay two lines. Collapsing on the rule alone would
        hide one of the two bad values."""
        from fabricgym_kaidcb._validation import validate_trial

        trial = _assembled()
        slots = trial.binding.custom_binding.nic_bindings
        slots[0].nic_settings.ethernet_mtu = 100
        slots[1].nic_settings.ethernet_mtu = 200
        with pytest.raises(ValueError) as exc:
            validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
        message = str(exc.value)
        assert "nic_bindings[0].nic_settings.ethernet_mtu=100" in message
        assert "nic_bindings[1].nic_settings.ethernet_mtu=200" in message


class TestOnlyOneHostTypeArmMayBeNamed:
    """``npu_count_of`` walks the passthrough in *descriptor* order;
    ``merge_dict`` resolves the oneof in *dict insertion* order, because
    assigning an arm switches the oneof and the last assignment wins. Naming
    two arms therefore let fabricgym divide the rank count by 8 while sending
    the server a rackplane host declaring 4 — and ``validate_infrastructure``
    saw nothing wrong, because rackplane is a legal arm. That is the same
    "validate one number while the RPC divides by another" failure
    ``validate_params``' docstring says it exists to close."""

    def test_two_arms_are_rejected_and_both_are_named(self):
        from fabricgym_kaidcb._trial import npu_count_of

        with pytest.raises(ValueError, match="names 2 host_type arms"):
            npu_count_of({"host": {"generic": {"npu_count": 8}, "rackplane": {"npu_count": 4}}})

    def test_an_arm_with_no_npu_count_still_counts_as_an_arm(self):
        """Ambiguity is about which arm survives, not about which one carries
        a count: `zionex` declares none, and pairing it with `generic` still
        leaves the winner decided by key order."""
        from fabricgym_kaidcb._trial import npu_count_of

        with pytest.raises(ValueError, match="names 2 host_type arms"):
            npu_count_of({"host": {"zionex": {}, "generic": {"npu_count": 8}}})

    def test_an_empty_arm_mapping_still_counts(self):
        """An empty mapping selects the arm — it calls SetInParent — so it is
        as ambiguous as a populated one, and it is the shape where the
        disagreement is least visible."""
        from fabricgym_kaidcb._trial import npu_count_of

        with pytest.raises(ValueError, match="names 2 host_type arms"):
            npu_count_of({"host": {"generic": {}, "rackplane": {"npu_count": 4}}})

    def test_an_arm_set_to_null_is_not_a_second_arm(self):
        """`null` clears the field rather than selecting it, so there is
        nothing ambiguous about it and the surviving arm is read."""
        from fabricgym_kaidcb._trial import npu_count_of

        assert npu_count_of({"host": {"generic": None, "rackplane": {"npu_count": 4}}}) == 4

    def test_one_arm_is_read_as_before(self):
        from fabricgym_kaidcb._trial import npu_count_of

        assert npu_count_of({"host": {"rackplane": {"npu_count": 4}}}) == 4

    def test_the_reader_and_the_assembly_now_agree(self):
        """The property the rule buys, asserted rather than argued: for every
        passthrough this accepts, the divisor comes from the arm the server is
        actually sent."""
        from fabricgym_kaidcb._trial import (
            TrialSpec,
            build_infrastructure,
            npu_count_source,
        )

        passthrough = {"host": {"rackplane": {"npu_count": 4}}}
        arm, count = npu_count_source(passthrough)
        infra = build_infrastructure(
            TrialSpec(ranks=[], uuid_str=GOLDEN_UUID, infrastructure=passthrough),
            num_host=1,
            fabric=None,
        )
        assert infra.host.WhichOneof("host_type") == arm
        assert getattr(infra.host, arm).npu_count == count


def test_the_divisibility_error_names_the_arm_the_user_wrote():
    """The message hardcoded `generic` from when only `generic` was read. Once
    `npu_count_of` was generalized to every arm declaring the field, a user on
    `rackplane` was told to fix a field they never wrote."""
    params = KaiDcbParams(infrastructure={"host": {"rackplane": {"npu_count": 4}}})
    with pytest.raises(ValueError) as exc:
        validate_params(params, endpoints=_eps(6))
    assert "infrastructure.host.rackplane.npu_count=4" in str(exc.value)
    assert "generic" not in str(exc.value)
