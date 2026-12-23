"""The passthrough's descriptor machinery, on protobuf's own messages.

``_protos`` reads descriptors and never the DSE models, so these run without
the Keysight wheels: the messages are ``google.protobuf.descriptor_pb2``'s.
``test_protos`` and ``test_merge`` hold the same machinery to the vendor's
messages.
"""

from __future__ import annotations

import pytest
from google.protobuf.descriptor_pb2 import (
    DescriptorProto,
    FieldDescriptorProto,
    FieldOptions,
    FileDescriptorProto,
)

from fabricgym_kaidcb import _protos

CTYPE = FieldOptions.CType.DESCRIPTOR


class TestEnums:
    def test_enum_names_drops_the_zero_value_unless_asked(self):
        assert _protos.enum_names(CTYPE) == ["CORD", "STRING_PIECE"]
        assert _protos.enum_names(CTYPE, drop_zero=False) == ["STRING", "CORD", "STRING_PIECE"]

    def test_resolve_enum_is_case_and_space_insensitive(self):
        assert _protos.resolve_enum(CTYPE, " cord ") == FieldOptions.CORD

    def test_resolve_enum_lists_valid_names_on_failure(self):
        with pytest.raises(ValueError) as exc:
            _protos.resolve_enum(CTYPE, "nope")
        assert str(exc.value) == "Unknown CType 'nope'; expected one of: CORD, STRING_PIECE"


class TestPaths:
    def test_branches_and_leaves_carry_terminality(self):
        paths = _protos.dict_paths({"options": {"ctype": "CORD"}}, FieldDescriptorProto.DESCRIPTOR)
        assert paths == [("options", False), ("options.ctype", True)]

    def test_lists_and_nulls_are_terminal(self):
        assert _protos.dict_paths(
            {"reserved_name": ["a"], "options": None}, DescriptorProto.DESCRIPTOR
        ) == [("reserved_name", True), ("options", True)]

    def test_camelcase_keys_become_field_names_at_every_level(self):
        paths = _protos.dict_paths(
            {"jsonName": "x", "options": {"javaPackage": "p"}},
            FieldDescriptorProto.DESCRIPTOR,
        )
        assert paths[0] == ("json_name", True)
        paths = _protos.dict_paths(
            {"options": {"javaPackage": "p"}}, FileDescriptorProto.DESCRIPTOR
        )
        assert paths == [("options", False), ("options.java_package", True)]

    def test_unknown_keys_pass_through_and_are_walked_without_a_descriptor(self):
        paths = _protos.dict_paths({"nope": {"deeper": 1}}, FieldDescriptorProto.DESCRIPTOR)
        assert paths == [("nope", False), ("nope.deeper", True)]
        assert _protos.dict_paths({"a": {"b": 1}}, None) == [("a", False), ("a.b", True)]

    def test_a_branch_into_a_scalar_field_is_walked_without_a_descriptor(self):
        paths = _protos.dict_paths({"name": {"x": 1}}, FieldDescriptorProto.DESCRIPTOR)
        assert paths == [("name", False), ("name.x", True)]

    def test_path_exists_walks_nested_and_repeated_messages(self):
        d = DescriptorProto.DESCRIPTOR
        assert _protos.path_exists(d, "options.deprecated")
        assert _protos.path_exists(d, "field.options.ctype")
        assert not _protos.path_exists(d, "options.nope")
        assert not _protos.path_exists(d, "name.deeper")


class TestMerge:
    def test_scalars_override_and_siblings_survive(self):
        msg = FieldDescriptorProto(name="x", number=1)
        _protos.merge_dict(msg, {"number": 2, "jsonName": "j"}, region="trial")
        assert (msg.name, msg.number, msg.json_name) == ("x", 2, "j")

    def test_enums_resolve_by_name(self):
        msg = FieldOptions()
        _protos.merge_dict(msg, {"ctype": "CORD"}, region="nic")
        assert msg.ctype == FieldOptions.CORD

    def test_empty_data_changes_nothing(self):
        msg = FieldDescriptorProto()
        _protos.merge_dict(msg, {}, region="trial")
        assert msg == FieldDescriptorProto()

    def test_an_empty_mapping_marks_a_message_field_present(self):
        msg = FieldDescriptorProto()
        _protos.merge_dict(msg, {"options": {}}, region="trial")
        assert msg.HasField("options")

    def test_null_clears_a_message_field(self):
        msg = FieldDescriptorProto(options=FieldOptions(packed=True))
        _protos.merge_dict(msg, {"options": None}, region="trial")
        assert not msg.HasField("options")

    def test_repeated_messages_merge_slot_by_slot(self):
        msg = DescriptorProto(
            field=[
                FieldDescriptorProto(name="a", number=1),
                FieldDescriptorProto(name="b", number=2),
            ]
        )
        _protos.merge_dict(msg, {"field": [None, {"number": 5}, {"name": "c"}]}, region="trial")
        assert [(f.name, f.number) for f in msg.field] == [("a", 1), ("b", 5), ("c", 0)]

    def test_repeated_messages_are_reached_below_a_singular_message(self):
        msg = FileDescriptorProto(message_type=[DescriptorProto(name="M")])
        _protos.merge_dict(
            msg, {"message_type": [{"field": [{"name": "f"}]}]}, region="infrastructure"
        )
        assert msg.message_type[0].name == "M"
        assert msg.message_type[0].field[0].name == "f"

    def test_a_non_mapping_slot_names_the_field_and_index(self):
        with pytest.raises(ValueError) as exc:
            _protos.merge_dict(DescriptorProto(), {"field": [{}, 3]}, region="trial")
        message = str(exc.value)
        assert "keysight.kaidcb: trial passthrough" in message
        assert "field[1] must be a mapping, got int" in message

    def test_unknown_field_names_the_region_and_the_field(self):
        with pytest.raises(ValueError) as exc:
            _protos.merge_dict(FieldDescriptorProto(), {"nope": 1}, region="trial")
        message = str(exc.value)
        assert "keysight.kaidcb: trial passthrough rejected" in message
        assert "nope" in message
        assert "params reference" in message
