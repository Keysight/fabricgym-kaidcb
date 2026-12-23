"""Element-wise merge into repeated message fields.

ParseDict replaces a repeated field wholesale. That is wrong for the
binding shell DSE returns: slot i already carries vendor fields fabricgym
does not model, and a wholesale replace drops them.
"""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from keysight_dse_models import bind_pb2, common_pb2

from fabricgym_kaidcb._protos import merge_dict

pytestmark = pytest.mark.dse


def _shell(n: int) -> bind_pb2.CustomBinding:
    """A binding shell like DSE returns: n slots, each carrying a field
    fabricgym never writes (qos), which must survive a merge."""
    shell = bind_pb2.CustomBinding()
    for _ in range(n):
        slot = shell.nic_bindings.add()
        slot.nic_settings.qos.SetInParent()
        slot.nic_settings.ethernet_mtu = 9000
    return shell


def test_repeated_message_merge_preserves_unmodeled_sibling_fields():
    shell = _shell(2)
    merge_dict(
        shell,
        {"nic_bindings": [{"nic_settings": {"ethernet_mtu": 4500}}] * 2},
        region="trial",
    )
    assert [s.nic_settings.ethernet_mtu for s in shell.nic_bindings] == [4500, 4500]
    # The unmodeled field survives — this is the whole point.
    assert all(s.nic_settings.HasField("qos") for s in shell.nic_bindings)


def test_repeated_message_merge_is_positional():
    shell = _shell(2)
    merge_dict(
        shell,
        {
            "nic_bindings": [
                {"nic_settings": {"ethernet_mtu": 1500}},
                {"nic_settings": {"ethernet_mtu": 4500}},
            ]
        },
        region="trial",
    )
    assert [s.nic_settings.ethernet_mtu for s in shell.nic_bindings] == [1500, 4500]


def test_null_entry_skips_that_slot():
    """A null at slot i means "leave this slot alone" — needed so a helper
    can target a subset of ranks without restating the others."""
    shell = _shell(2)
    merge_dict(
        shell,
        {"nic_bindings": [None, {"nic_settings": {"ethernet_mtu": 4500}}]},
        region="trial",
    )
    assert [s.nic_settings.ethernet_mtu for s in shell.nic_bindings] == [9000, 4500]


def test_merge_grows_the_list_when_data_is_longer():
    shell = _shell(1)
    merge_dict(
        shell,
        {"nic_bindings": [{"nic_settings": {"ethernet_mtu": 4500}}] * 3},
        region="trial",
    )
    assert len(shell.nic_bindings) == 3


def test_repeated_scalar_still_replaces_wholesale():
    """Proto semantics for repeated scalars are unchanged — only repeated
    *message* fields become element-wise."""
    from keysight_dse_models import dse_pb2

    trial = dse_pb2.Trial(tags=["a", "b"])
    merge_dict(trial, {"tags": ["c"]}, region="trial")
    assert list(trial.tags) == ["c"]


def test_empty_list_on_a_repeated_message_field_is_a_noop():
    """[] never clears a repeated MESSAGE field here — the element-wise loop
    has nothing to merge. Clearing is expressed with null (ParseDict clears
    on null). deep_merge in _helpers REPLACES on [], so the two disagree
    only for a fragment that is already a no-op at assembly; pinned here and
    in test_helpers.py so the divergence stays visible and deliberate."""
    nic = common_pb2.NicSettings()
    tag = nic.vlan.vlan_tags.add()
    tag.vlan_id = 5
    merge_dict(nic, {"vlan": {"vlan_tags": []}}, region="trial")
    assert len(nic.vlan.vlan_tags) == 1


def test_empty_dict_on_a_singular_message_field_still_marks_presence():
    """ParseDict calls SetInParent() on a singular message field before
    recursing into it, so ``{}`` still marks the field present even though
    there is nothing scalar underneath to trigger a leaf write. The
    element-wise recursion must mirror that, or a proto3-optional field
    like ``qos`` — the exact field this module exists to protect — silently
    loses the "enable with defaults" spelling."""
    nic = common_pb2.NicSettings()
    merge_dict(nic, {"qos": {}}, region="trial")
    assert nic.HasField("qos")


def test_enum_by_name_still_resolves_through_nested_merge():
    layer1 = common_pb2.Layer1()
    merge_dict(layer1, {"speed_mode": "MODE_400GE_PAM4_106G_KP4_FEC"}, region="trial")
    assert layer1.speed_mode == common_pb2.MODE_400GE_PAM4_106G_KP4_FEC


def test_unknown_field_still_raises_a_named_region_error():
    layer1 = common_pb2.Layer1()
    with pytest.raises(ValueError, match="trial passthrough rejected"):
        merge_dict(layer1, {"nope": 1}, region="trial")


def test_camelcase_key_reaches_the_same_repeated_field():
    shell = _shell(1)
    merge_dict(
        shell,
        {"nicBindings": [{"nicSettings": {"ethernetMtu": 4500}}]},
        region="trial",
    )
    assert shell.nic_bindings[0].nic_settings.ethernet_mtu == 4500
