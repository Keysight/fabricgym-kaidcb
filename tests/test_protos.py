import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from keysight_dse_models import common_pb2, dse_pb2

from fabricgym_kaidcb import _protos

pytestmark = pytest.mark.dse


class TestEnums:
    def test_enum_names_drops_the_zero_value(self):
        names = _protos.enum_names(common_pb2.AlgorithmType.DESCRIPTOR)
        assert "ALGO_UNSPECIFIED" not in names
        assert len(names) == 20
        assert "ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE" in names

    def test_resolve_enum_is_case_insensitive(self):
        assert (
            _protos.resolve_enum(common_pb2.AlgorithmType.DESCRIPTOR, "algo_all_to_all_parallel")
            == common_pb2.AlgorithmType.ALGO_ALL_TO_ALL_PARALLEL
        )

    def test_resolve_enum_lists_valid_names_on_failure(self):
        with pytest.raises(ValueError) as exc:
            _protos.resolve_enum(common_pb2.AlgorithmType.DESCRIPTOR, "ALGO_NOPE")
        assert "ALGO_NOPE" in str(exc.value)
        assert "ALGO_GATHER_PARALLEL" in str(exc.value)


class TestPaths:
    def test_dict_paths_emits_branches_and_leaves_with_terminality(self):
        d = common_pb2.NicSettings.DESCRIPTOR
        assert _protos.dict_paths({"congestion_control": {"pfc": {"enabled": True}}}, d) == [
            ("congestion_control", False),
            ("congestion_control.pfc", False),
            ("congestion_control.pfc.enabled", True),
        ]

    def test_dict_paths_does_not_descend_into_lists(self):
        # Repeated fields are replaced wholesale by ParseDict, so the field
        # path is terminal — there is nothing below it to name.
        assert _protos.dict_paths({"tags": ["x", "y"]}, dse_pb2.Trial.DESCRIPTOR) == [
            ("tags", True)
        ]

    def test_a_null_value_is_terminal(self):
        # ParseDict treats null as "clear this field" (verified), so a null
        # at a branch position must not be walked as a branch.
        assert _protos.dict_paths(
            {"congestion_control": None}, common_pb2.NicSettings.DESCRIPTOR
        ) == [("congestion_control", True)]

    def test_camelcase_keys_are_normalized_to_proto_field_names(self):
        # json_format.ParseDict accepts lowerCamelCase alongside snake_case
        # (verified), so anything reasoning about paths must see both
        # spellings as the same path.
        d = common_pb2.NicSettings.DESCRIPTOR
        assert _protos.dict_paths({"ipv4Addressing": {"ipGatewayAddress": "x"}}, d) == [
            ("ipv4_addressing", False),
            ("ipv4_addressing.ip_gateway_address", True),
        ]

    def test_an_unknown_key_is_passed_through_verbatim(self):
        # merge_dict gives the better error for these; dict_paths must not
        # crash on the way there.
        assert _protos.dict_paths({"nope": 1}, common_pb2.NicSettings.DESCRIPTOR) == [
            ("nope", True)
        ]

    def test_path_exists_walks_nested_messages(self):
        d = dse_pb2.Trial.DESCRIPTOR
        assert _protos.path_exists(d, "rocev2.qps_per_rankpair")
        assert _protos.path_exists(d, "kccb.benchmark.datasize_list.size_bytes")
        assert not _protos.path_exists(d, "rocev2.nope")
        assert not _protos.path_exists(d, "rocev2.qps_per_rankpair.deeper")


class TestMerge:
    def test_merge_overrides_scalars_and_keeps_siblings(self):
        msg = common_pb2.Rocev2Transport(rdma_message_size=131072, qps_per_rankpair=1)
        _protos.merge_dict(msg, {"qps_per_rankpair": 4}, region="trial")
        assert (msg.rdma_message_size, msg.qps_per_rankpair) == (131072, 4)

    def test_merge_resolves_enums_by_name(self):
        msg = common_pb2.Layer1()
        _protos.merge_dict(msg, {"speed_mode": "MODE_800GE_PAM4_212G_KP4_FEC"}, region="layer1")
        assert msg.speed_mode == common_pb2.SpeedMode.MODE_800GE_PAM4_212G_KP4_FEC

    def test_unknown_field_names_the_region_and_the_field(self):
        with pytest.raises(ValueError) as exc:
            _protos.merge_dict(common_pb2.Rocev2Transport(), {"nope": 1}, region="trial")
        message = str(exc.value)
        assert "keysight.kaidcb: trial" in message
        assert "nope" in message
        assert "params reference" in message
