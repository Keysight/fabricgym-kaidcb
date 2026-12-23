"""Helpers emit passthrough fragments — they are not a second data model.

Every helper returns a plain dict at a documented root. Convenience lives
here so the exposed config space stays true to DSE.
"""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from keysight_dse_models import common_pb2

from fabricgym_kaidcb import _helpers as h

pytestmark = pytest.mark.dse


def test_deep_merge_later_fragment_wins():
    assert h.deep_merge({"a": {"b": 1, "c": 2}}, {"a": {"b": 9}}) == {"a": {"b": 9, "c": 2}}


def test_deep_merge_replaces_scalar_lists_wholesale():
    """Repeated scalar fields replace, matching proto/ParseDict semantics."""
    assert h.deep_merge({"a": [1, 2]}, {"a": [3]}) == {"a": [3]}
    assert h.pfc([3])["congestion_control"]["pfc"]["priorities"] == [3]
    later = h.deep_merge(h.pfc([3]), h.pfc([4]))
    assert later["congestion_control"]["pfc"]["priorities"] == [4]


def test_deep_merge_composes_mapping_lists_element_wise():
    """Repeated MESSAGE fields merge per slot — the rule merge_dict uses."""
    assert h.deep_merge({"a": [{"x": 1}]}, {"a": [{"y": 2}]}) == {"a": [{"x": 1, "y": 2}]}


def test_deep_merge_empty_list_replaces_in_fragments():
    """In fragment space [] replaces (there is nothing to merge onto); at
    assembly time merge_dict treats [] on a repeated message field as a
    no-op and null is the clear idiom. Divergent only for a fragment that
    assembles as a no-op anyway — pinned in both suites (see
    test_empty_list_on_a_repeated_message_field_is_a_noop in test_merge.py)
    so a change to either side trips a test."""
    assert h.deep_merge({"a": [{"x": 1}]}, {"a": []}) == {"a": []}


def test_two_fan_outs_compose_instead_of_clobbering():
    """The composition contract for multi-module configs. Wholesale list
    replacement here would silently drop the first module's entire per-rank
    config — no error, just a run with the wrong DSCP."""
    fabric = h.for_all_ranks(2, nic=h.deep_merge(h.dscp(3), h.pfc([3])))
    tuned = h.for_all_ranks(
        2, nic={"congestion_control": {"dcqcn_rate_control": {"enabled": True}}}
    )
    nic = h.deep_merge(fabric, tuned)["binding"]["custom_binding"]["nic_bindings"][0][
        "nic_settings"
    ]
    assert nic["roce_transport_settings"]["data_dscp"] == 3
    assert nic["congestion_control"]["pfc"]["priorities"] == [3]
    assert nic["congestion_control"]["dcqcn_rate_control"]["enabled"] is True


def test_deep_merge_and_merge_dict_agree_on_list_semantics():
    """These two must not diverge: a fragment that composes one way and
    assembles another is the worst kind of bug to chase."""
    from keysight_dse_models import bind_pb2

    from fabricgym_kaidcb._protos import merge_dict

    composed = h.deep_merge(h.for_all_ranks(2, nic=h.dscp(3)), h.for_all_ranks(2, nic=h.mtu(4500)))
    shell = bind_pb2.Binding()
    for _ in range(2):
        shell.custom_binding.nic_bindings.add()
    merge_dict(shell, composed["binding"], region="trial")

    staged = bind_pb2.Binding()
    for _ in range(2):
        staged.custom_binding.nic_bindings.add()
    merge_dict(staged, h.for_all_ranks(2, nic=h.dscp(3))["binding"], region="trial")
    merge_dict(staged, h.for_all_ranks(2, nic=h.mtu(4500))["binding"], region="trial")

    assert shell == staged


def test_deep_merge_and_merge_dict_agree_on_none_targeted_subset():
    """A ``None`` entry targets a subset of ranks without restating the
    rest — merge_dict's documented idiom (``_protos.py``). A fragment that
    only names rank 1 must not clobber ranks 0 and 2's fabric-wide DSCP;
    losing it silently reproduces the zero-PFC-counter ACK-timeout failure
    this project has already hit once."""
    from keysight_dse_models import bind_pb2

    from fabricgym_kaidcb._protos import merge_dict

    fabric = h.for_all_ranks(3, nic=h.dscp(3))
    rank1_only = {
        "binding": {"custom_binding": {"nic_bindings": [None, {"nic_settings": h.mtu(4500)}, None]}}
    }
    composed = h.deep_merge(fabric, rank1_only)

    shell = bind_pb2.Binding()
    for _ in range(3):
        shell.custom_binding.nic_bindings.add()
    merge_dict(shell, composed["binding"], region="trial")

    staged = bind_pb2.Binding()
    for _ in range(3):
        staged.custom_binding.nic_bindings.add()
    merge_dict(staged, fabric["binding"], region="trial")
    merge_dict(staged, rank1_only["binding"], region="trial")

    assert shell == staged
    dscp = [
        nb.nic_settings.roce_transport_settings.data_dscp
        for nb in staged.custom_binding.nic_bindings
    ]
    assert dscp == [3, 3, 3]
    mtu_values = [nb.nic_settings.ethernet_mtu for nb in staged.custom_binding.nic_bindings]
    assert mtu_values == [0, 4500, 0]


def test_deep_merge_preserves_a_nested_repeated_field_through_a_none_entry():
    """A ``None``-targeted slot must not just preserve its scalar fields —
    a nested repeated message field (``vlan.vlan_tags``, itself a repeated
    message field inside the per-rank ``nic_settings``) must survive
    untouched too."""
    from keysight_dse_models import bind_pb2

    from fabricgym_kaidcb._protos import merge_dict

    tagged = h.for_all_ranks(2, nic=h.vlan(100, priority=3))
    rank1_only = {
        "binding": {"custom_binding": {"nic_bindings": [None, {"nic_settings": h.mtu(4500)}]}}
    }
    composed = h.deep_merge(tagged, rank1_only)

    shell = bind_pb2.Binding()
    for _ in range(2):
        shell.custom_binding.nic_bindings.add()
    merge_dict(shell, composed["binding"], region="trial")

    staged = bind_pb2.Binding()
    for _ in range(2):
        staged.custom_binding.nic_bindings.add()
    merge_dict(staged, tagged["binding"], region="trial")
    merge_dict(staged, rank1_only["binding"], region="trial")

    assert shell == staged
    rank0_tags = staged.custom_binding.nic_bindings[0].nic_settings.vlan.vlan_tags
    assert [(t.vlan_id, t.priority) for t in rank0_tags] == [(100, 3)]


def test_deep_merge_does_not_mutate_its_inputs():
    first = {"a": {"b": 1}}
    h.deep_merge(first, {"a": {"c": 2}})
    assert first == {"a": {"b": 1}}


def test_dscp_triplicates_across_data_ack_and_nack():
    """One knob, three proto paths — the expansion that made dscp a
    friendly field, now explicit."""
    assert h.dscp(3) == {
        "roce_transport_settings": {
            "data_dscp": 3,
            "ack_dscp": 3,
            "nack_dscp": 3,
        }
    }


def test_dscp_does_not_re_transcribe_the_vendor_range():
    """Range lives in the proto field options (min 0 / max 63) and is
    enforced by ProtoOptionValidator at validate_trial. A helper-side check
    would be a transcription that goes stale if the vendor widens it."""
    assert h.dscp(64)["roce_transport_settings"]["data_dscp"] == 64


def test_pfc_derives_the_enabled_flag_from_a_non_empty_list():
    assert h.pfc([3]) == {"congestion_control": {"pfc": {"enabled": True, "priorities": [3]}}}


def test_pfc_empty_list_disables_and_writes_the_off_state_default():
    assert h.pfc([]) == {"congestion_control": {"pfc": {"enabled": False, "priorities": [0]}}}


def test_pfc_dedupes_preserving_order():
    assert h.pfc([3, 4, 3])["congestion_control"]["pfc"]["priorities"] == [3, 4]


def test_pfc_does_not_re_transcribe_the_vendor_priority_range():
    """min 0 / max 7 is declared on congestion_control.pfc.priorities."""
    assert h.pfc([8])["congestion_control"]["pfc"]["priorities"] == [8]


def test_vendor_validator_catches_what_the_helpers_no_longer_check():
    """The contract that makes dropping the helper-side checks safe."""
    from keysight_dse_models import common_pb2
    from keysight_dse_models.proto_option_validator import ProtoOptionValidator

    from fabricgym_kaidcb._protos import merge_dict

    nic = common_pb2.NicSettings()
    merge_dict(nic, h.deep_merge(h.dscp(64), h.pfc([8])), region="trial")
    errors = ProtoOptionValidator().validate(nic)
    assert any("data_dscp" in str(e) for e in errors)
    assert any("priorities" in str(e) for e in errors)


def test_vlan_none_leaves_vlan_tags_empty():
    """IxNetwork creates a .vlan protocol element whenever vlan_tags is
    non-empty regardless of the enabled flag, and that element requires
    successful gateway ARP — which breaks L2-only trials."""
    assert h.vlan(None) == {"vlan": {"enabled": False, "vlan_tags": []}}


def test_vlan_id_populates_a_single_tag():
    assert h.vlan(100, priority=3) == {
        "vlan": {
            "enabled": True,
            "vlan_tags": [{"vlan_id": 100, "priority": 3}],
        }
    }


def test_sizes_geometric_sweep():
    """parse_data_size is BINARY: 1GB == 1024**3, matching the existing
    KaiDcbSizes/golden behavior (the default sweep is 2*1024**3)."""
    assert h.sizes(start="1GB", end="2GB", step=2) == {
        "kccb": {
            "benchmark": {"datasize": {"start": 1_073_741_824, "step": 2, "end": 2_147_483_648}}
        }
    }


def test_sizes_explicit_list_uses_the_vendor_datasize_list():
    assert h.sizes(values=["1GB", "2GB"]) == {
        "kccb": {"benchmark": {"datasize_list": {"size_bytes": [1_073_741_824, 2_147_483_648]}}}
    }


def test_sizes_rejects_both_forms_at_once():
    with pytest.raises(ValueError, match="keep one"):
        h.sizes(start="1GB", end="2GB", values=["1GB"])


def test_sizes_rejects_an_explicit_step_alongside_values():
    """`values` discards the geometric arguments, so passing both is a silent
    precedence puzzle. The old KaiDcbSizes caught step via model_fields_set;
    the helper checks whether it was passed at all, so an explicit step=2 —
    equal to the default — is still rejected."""
    with pytest.raises(ValueError, match="step"):
        h.sizes(values=["1GB"], step=4)


def test_sizes_rejects_an_explicit_default_step_alongside_values():
    with pytest.raises(ValueError, match="step"):
        h.sizes(values=["1GB"], step=2)


def test_sizes_still_defaults_step_to_two_when_it_is_not_passed():
    assert h.sizes(start="1GB", end="2GB")["kccb"]["benchmark"]["datasize"]["step"] == 2


def test_sizes_rejects_an_inverted_range():
    with pytest.raises(ValueError, match=">="):
        h.sizes(start="2GB", end="1GB")


def test_sizes_rejects_a_step_below_two():
    """A non-multiplicative step never converges. This used to be a pydantic
    ge=2 on KaiDcbSizes.step; the helper is where it lives now."""
    with pytest.raises(ValueError, match="step=1 must be >= 2"):
        h.sizes(start="1GB", end="2GB", step=1)


def test_iterations_rejects_a_count_below_one():
    """A trial that runs each size zero times produces no results. This used
    to be a pydantic ge=1 on KaiDcbParams.iteration. validate_trial catches
    it on the assembled proto too, but the helper must not build the
    fragment in the first place."""
    with pytest.raises(ValueError, match="iterations=0 must be >= 1"):
        h.iterations(0)


def test_iterations_rejects_a_negative_delay():
    with pytest.raises(ValueError, match="delay=-1 must be >= 0"):
        h.iterations(1, -1)


def test_collective_resolves_a_short_alias():
    frag = h.collective("all_to_all")
    assert frag["kccb"]["benchmark"]["collective_algorithm"]["system"] == (
        common_pb2.ALGO_ALL_TO_ALL_PARALLEL
    )


def test_collective_resolves_a_canonical_proto_name():
    """Descriptor fall-through is why algorithm 22 needs no code change."""
    frag = h.collective("ALGO_ALL_GATHER_RING")
    assert frag["kccb"]["benchmark"]["collective_algorithm"]["system"] == (
        common_pb2.ALGO_ALL_GATHER_RING
    )


def test_speed_mode_resolves_to_a_layer1_rooted_fragment():
    assert h.speed_mode("400g_pam4_106g_kp4_fec") == {
        "speed_mode": common_pb2.MODE_400GE_PAM4_106G_KP4_FEC
    }


def test_for_all_ranks_lifts_nic_and_layer1_to_the_binding_path():
    frag = h.for_all_ranks(2, nic=h.mtu(4500), layer1=h.speed_mode("400g_pam4_106g_kp4_fec"))
    custom = frag["binding"]["custom_binding"]
    assert [b["nic_settings"]["ethernet_mtu"] for b in custom["nic_bindings"]] == [
        4500,
        4500,
    ]
    assert len(custom["physical_bindings"]) == 2
    assert all(
        p["layer1"]["speed_mode"] == common_pb2.MODE_400GE_PAM4_106G_KP4_FEC
        for p in custom["physical_bindings"]
    )


def test_for_all_ranks_omits_regions_it_was_not_given():
    frag = h.for_all_ranks(2, nic=h.mtu(4500))
    assert "physical_bindings" not in frag["binding"]["custom_binding"]


def test_for_all_ranks_rejects_a_non_positive_count():
    with pytest.raises(ValueError, match="n_ranks"):
        h.for_all_ranks(0, nic=h.mtu(4500))


def test_helpers_compose_into_one_trial_dict():
    """The shape a testcase actually writes."""
    trial = h.deep_merge(
        h.collective("all_to_all"),
        h.sizes(start="2GB", end="2GB"),
        h.for_all_ranks(2, nic=h.deep_merge(h.mtu(4500), h.dscp(3), h.pfc([3]))),
    )
    nic = trial["binding"]["custom_binding"]["nic_bindings"][0]["nic_settings"]
    assert nic["ethernet_mtu"] == 4500
    assert nic["roce_transport_settings"]["data_dscp"] == 3
    assert nic["congestion_control"]["pfc"]["priorities"] == [3]


def test_sizes_warns_when_an_explicit_list_is_not_ascending():
    """Relocated from validate_params, which read the KaiDcbSizes carrier.
    helpers.sizes is the one place an explicit list is materialized now, so
    it is where the warning belongs — and it is a warning, not an error,
    because DSE runs the list in the order given."""
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        h.sizes(values=["4GB", "1GB", "2GB"])
    assert "kaidcb_sizes_not_ascending" in [log["event"] for log in logs]


def test_sizes_is_silent_for_an_ascending_list():
    from structlog.testing import capture_logs

    with capture_logs() as logs:
        h.sizes(values=["1GB", "2GB", "4GB"])
    assert logs == []


def test_the_vlan_helpers_default_priority_is_documented_as_an_error():
    """`vlan(vlan_id)` at its default priority produces a tag at priority 0,
    which validate_trial rejects under the default PFC set [3]. The CLI flag's
    help was fixed for exactly this; the helper docstring is the params-module
    surface and had to say it too, since a reader taking the default gets a
    hard error rather than a neutral tag."""
    from fabricgym_kaidcb import helpers

    assert helpers.vlan(100)["vlan"]["vlan_tags"][0]["priority"] == 0
    doc = helpers.vlan.__doc__ or ""
    assert "priority=3" in doc
    assert "paused set" in doc


def test_the_documented_vlan_priority_actually_validates():
    """The remedy the docstring gives has to pass the rule it is a remedy
    for."""
    from fabricgym_kaidcb import helpers
    from fabricgym_kaidcb._trial import build_trial
    from fabricgym_kaidcb._validation import validate_trial
    from tests.test_golden_request import GOLDEN_UUID, golden_binding, golden_spec

    trial = build_trial(
        golden_binding(2),
        golden_spec(trial=helpers.for_all_ranks(2, nic=helpers.vlan(100, priority=3))),
    )
    validate_trial(trial, svis=[], uuid_str=GOLDEN_UUID, n_ranks=2)
