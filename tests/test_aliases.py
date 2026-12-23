"""Unit tests for the alias layer over the vendor's proto enums."""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


from keysight_dse_models import common_pb2

from fabricgym_kaidcb import _aliases
from fabricgym_kaidcb._aliases import l1_speed_mode_to_proto, speed_gbps

pytestmark = pytest.mark.dse


def test_canonical_proto_names():
    """The canonical MODE_* names round-trip into the matching enum value."""
    assert (
        l1_speed_mode_to_proto("MODE_100GE_NRZ_NO_FEC")
        == common_pb2.SpeedMode.MODE_100GE_NRZ_NO_FEC
    )
    assert (
        l1_speed_mode_to_proto("mode_100ge_pam4_106g_rs_fec")
        == common_pb2.SpeedMode.MODE_100GE_PAM4_106G_RS_FEC
    )
    assert (
        l1_speed_mode_to_proto("MODE_800GE_PAM4_106G_KP4_FEC")
        == common_pb2.SpeedMode.MODE_800GE_PAM4_106G_KP4_FEC
    )


def test_compact_aliases():
    """Compact aliases (no MODE_ prefix, no GE in rate) map to the same proto enum."""
    assert (
        l1_speed_mode_to_proto("100g_pam4_rs_fec")
        == common_pb2.SpeedMode.MODE_100GE_PAM4_106G_RS_FEC
    )
    assert (
        l1_speed_mode_to_proto("100g_pam4_kp4_fec")
        == common_pb2.SpeedMode.MODE_100GE_PAM4_106G_KP4_FEC
    )
    assert (
        l1_speed_mode_to_proto("400g_pam4_106g_kp4_fec")
        == common_pb2.SpeedMode.MODE_400GE_PAM4_106G_KP4_FEC
    )


def test_case_insensitive():
    assert (
        l1_speed_mode_to_proto("100G_PAM4_RS_FEC")
        == common_pb2.SpeedMode.MODE_100GE_PAM4_106G_RS_FEC
    )


def test_empty_or_none_yields_unspecified():
    """Empty / None → MODE_100GE_NRZ_NO_FEC (the harness's prior default).

    Callers must guard against passing an all-empty endpoint list to the
    DSE if no speed mode has been chosen; the runner already does so by
    omitting per-port speed configuration when every endpoint has no L1.
    """
    assert l1_speed_mode_to_proto(None) == common_pb2.SpeedMode.MODE_100GE_NRZ_NO_FEC
    assert l1_speed_mode_to_proto("") == common_pb2.SpeedMode.MODE_100GE_NRZ_NO_FEC


def test_unknown_raises():
    with pytest.raises(ValueError, match="Unknown SpeedMode") as exc:
        l1_speed_mode_to_proto("garbage_mode")
    assert "MODE_800GE_PAM4_212G_KP4_FEC" in str(exc.value)


class TestCollectives:
    def test_every_algorithm_is_reachable_by_proto_name(self):
        names = [v.name for v in common_pb2.AlgorithmType.DESCRIPTOR.values if v.number != 0]
        assert len(names) == 20
        for name in names:
            assert _aliases.collective_to_proto(name) == getattr(common_pb2.AlgorithmType, name)

    def test_the_twelve_previously_unreachable_algorithms(self):
        for name in [
            "ALGO_ALL_TO_ALL_PXN",
            "ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE",
            "ALGO_ALL_TO_ALL_PARALLEL_PP",
            "ALGO_ALL_TO_ALL_PXN_PP",
            "ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING_PP",
            "ALGO_ALL_REDUCE_BIDIRECTIONAL_RING_PP",
            "ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING_PP",
            "ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE_PP",
            "ALGO_ALL_GATHER_RING_PP",
            "ALGO_REDUCE_SCATTER_RING_PP",
            "ALGO_BROADCAST_PARALLEL_PP",
            "ALGO_GATHER_PARALLEL_PP",
        ]:
            assert _aliases.collective_to_proto(name) > 0

    @pytest.mark.parametrize(
        "alias,expected",
        [
            ("all_to_all", common_pb2.AlgorithmType.ALGO_ALL_TO_ALL_PARALLEL),
            ("all_reduce_uni_ring", common_pb2.AlgorithmType.ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING),
            ("all_reduce_bi_ring", common_pb2.AlgorithmType.ALGO_ALL_REDUCE_BIDIRECTIONAL_RING),
            ("all_reduce_hd", common_pb2.AlgorithmType.ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING),
            ("all_gather_ring", common_pb2.AlgorithmType.ALGO_ALL_GATHER_RING),
            ("reduce_scatter_ring", common_pb2.AlgorithmType.ALGO_REDUCE_SCATTER_RING),
            ("gather", common_pb2.AlgorithmType.ALGO_GATHER_PARALLEL),
            ("broadcast", common_pb2.AlgorithmType.ALGO_BROADCAST_PARALLEL),
        ],
    )
    def test_the_eight_legacy_short_aliases_still_resolve(self, alias, expected):
        """Every alias the pre-Plan-C hand table carried keeps working —
        these are the names in existing lab configs."""
        assert _aliases.collective_to_proto(alias) == expected

    def test_round_trip_returns_the_canonical_proto_name(self):
        value = _aliases.collective_to_proto("all_to_all")
        assert _aliases.collective_from_proto(value) == "ALGO_ALL_TO_ALL_PARALLEL"

    def test_choices_cover_proto_names_and_aliases(self):
        choices = _aliases.collective_choices()
        assert "ALGO_ALL_TO_ALL_PXN" in choices
        assert "all_to_all" in choices
        assert "ALGO_UNSPECIFIED" not in choices

    def test_unknown_collective_lists_the_options(self):
        with pytest.raises(ValueError) as exc:
            _aliases.collective_to_proto("all_to_some")
        assert "all_to_some" in str(exc.value)
        assert "ALGO_ALL_GATHER_RING" in str(exc.value)


class TestSpeedModes:
    def test_the_212g_lane_modes_are_reachable(self):
        assert (
            _aliases.l1_speed_mode_to_proto("MODE_400GE_PAM4_212G_KP4_FEC")
            == common_pb2.SpeedMode.MODE_400GE_PAM4_212G_KP4_FEC
        )
        assert (
            _aliases.l1_speed_mode_to_proto("400g_pam4_212g_kp4_fec")
            == common_pb2.SpeedMode.MODE_400GE_PAM4_212G_KP4_FEC
        )
        assert (
            _aliases.l1_speed_mode_to_proto("800g_pam4_212g_kp4_fec")
            == common_pb2.SpeedMode.MODE_800GE_PAM4_212G_KP4_FEC
        )

    def test_every_canonical_name_resolves_without_a_hand_table(self):
        for v in common_pb2.SpeedMode.DESCRIPTOR.values:
            if v.number == 0:
                continue
            assert _aliases.l1_speed_mode_to_proto(v.name) == v.number

    def test_empty_still_falls_through_to_100g_nrz_no_fec(self):
        assert _aliases.l1_speed_mode_to_proto(None) == common_pb2.SpeedMode.MODE_100GE_NRZ_NO_FEC
        assert _aliases.l1_speed_mode_to_proto("") == common_pb2.SpeedMode.MODE_100GE_NRZ_NO_FEC

    def test_choices_cover_proto_names_and_aliases(self):
        choices = _aliases.speed_mode_choices()
        for v in common_pb2.SpeedMode.DESCRIPTOR.values:
            if v.number == 0:
                continue
            assert v.name in choices
        zero_name = next(v.name for v in common_pb2.SpeedMode.DESCRIPTOR.values if v.number == 0)
        assert zero_name not in choices
        assert "400g_pam4_212g_kp4_fec" in choices
        assert "MODE_400GE_PAM4_212G_KP4_FEC" in choices
        assert "MODE_800GE_PAM4_212G_KP4_FEC" in choices


class TestSpeedGbps:
    @pytest.mark.parametrize(
        "mode,expected",
        [
            ("MODE_100GE_NRZ_NO_FEC", 100),
            ("MODE_400GE_PAM4_212G_KP4_FEC", 400),
            ("800g_pam4_212g_kp4_fec", 800),
            (None, None),
            ("nonsense", None),
        ],
    )
    def test_speed_gbps(self, mode, expected):
        assert speed_gbps(mode) == expected
