"""DeployedTopology -> dse_infra.Fabric derivation."""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from fabricgym.fabric import DeployedTopology
from keysight_dse_models import dse_infra_pb2

from fabricgym_kaidcb import _protos, _topology

pytestmark = pytest.mark.dse


def _topology_yaml(tmp_path, nodes):
    import yaml

    path = tmp_path / "t.yaml"
    path.write_text(
        yaml.dump(
            {
                "file_kind": "deployed_topology",
                "name": "t",
                "state": "deployed",
                "platform": "physical",
                "nodes": nodes,
                "links": [],
            }
        )
    )
    return DeployedTopology.load_yaml(path)


def _node(name, role, tier, ifaces):
    return {
        "name": name,
        "role": role,
        "tier": tier,
        "profile": "p",
        "kind": "k",
        "nos_version": "v",
        "control_address": "203.0.113.9",
        "executor": {"type": "none"},
        "interfaces": [
            {"name": n, "peer": "x", "peer_port": "y", "l1_speed_mode": s} for n, s in ifaces
        ],
    }


class TestSingleSwitch:
    def test_no_switch_tier_keeps_the_blackbox(self, tmp_path):
        topo = _topology_yaml(
            tmp_path,
            [
                _node("h1", "host", 0, [("eth1", "400g_pam4_106g_kp4_fec")]),
                _node("h2", "host", 0, [("eth1", "400g_pam4_106g_kp4_fec")]),
            ],
        )
        assert _topology.derive_fabric(topo) == {"blackbox": {"name": "single switch"}}

    def test_one_flat_leaf_tier_also_keeps_the_blackbox(self, tmp_path):
        """The ordinary flat lab. A one-tier 'Clos' is not a Clos, and calling
        it one would move DSE's ideal-bandwidth model on the most common
        testbed shape — exactly what this plan promises not to do."""
        topo = _topology_yaml(
            tmp_path,
            [
                _node("h1", "host", 0, [("eth1", "400g_pam4_106g_kp4_fec")]),
                _node("h2", "host", 0, [("eth1", "400g_pam4_106g_kp4_fec")]),
                _node("l1", "leaf", 1, [(f"E{i}", "400g_pam4_106g_kp4_fec") for i in range(8)]),
            ],
        )
        assert _topology.derive_fabric(topo) == {"blackbox": {"name": "single switch"}}


class TestClos:
    def _two_tier(self, tmp_path):
        return _topology_yaml(
            tmp_path,
            [
                _node("h1", "host", 0, [("eth1", "400g_pam4_106g_kp4_fec")]),
                _node("h2", "host", 0, [("eth1", "400g_pam4_106g_kp4_fec")]),
                _node("l1", "leaf", 1, [(f"E{i}", "800g_pam4_212g_kp4_fec") for i in range(32)]),
                _node("l2", "leaf", 1, [(f"E{i}", "800g_pam4_212g_kp4_fec") for i in range(32)]),
                _node("s1", "spine", 2, [(f"E{i}", "800g_pam4_212g_kp4_fec") for i in range(64)]),
            ],
        )

    def test_derives_host_count_and_two_tiers_leaf_first(self, tmp_path):
        fabric = _topology.derive_fabric(self._two_tier(tmp_path))
        clos = fabric["clos"]
        assert clos["host_count"] == 2
        assert [t["switch_radix"] for t in clos["tier_configs"]] == [32, 64]

    def test_derives_speeds_from_the_l1_speed_modes(self, tmp_path):
        clos = _topology.derive_fabric(self._two_tier(tmp_path))["clos"]
        assert clos["host_nic_speed"] == {"custom_gbps": 400}
        assert clos["tier_configs"][0]["port_speed"] == {"custom_gbps": 800}

    def test_wiring_schemas(self, tmp_path):
        clos = _topology.derive_fabric(self._two_tier(tmp_path))["clos"]
        assert clos["host_wiring_schema"] == "FAIR_DISTRIBUTION"
        assert clos["spine_wiring_schema"] == "FULLY_CONNECTED"

    def test_the_derived_mapping_parses_onto_the_vendor_fabric(self, tmp_path):
        """Referential integrity: derivation must produce real proto shape."""
        fabric = _topology.derive_fabric(self._two_tier(tmp_path))
        msg = dse_infra_pb2.Fabric()
        _protos.merge_dict(msg, fabric, region="infrastructure")
        assert msg.WhichOneof("type") == "clos"
        assert msg.clos.host_count == 2

    def test_a_tier_with_no_readable_speed_omits_port_speed(self, tmp_path):
        # Two switch tiers (leaf + spine) so this is a genuine Clos, per the
        # tier-threshold rule. All speeds stay unreadable (None) so the test
        # actually exercises the omission, rather than passing for the
        # wrong reason (blackbox, or a readable speed slipping through).
        topo = _topology_yaml(
            tmp_path,
            [
                _node("h1", "host", 0, [("eth1", None)]),
                _node("l1", "leaf", 1, [("E0", None)]),
                _node("s1", "spine", 2, [("E0", None)]),
            ],
        )
        clos = _topology.derive_fabric(topo)["clos"]
        assert "port_speed" not in clos["tier_configs"][0]
        assert "host_nic_speed" not in clos

    def test_a_fabric_with_no_spine_tier_omits_spine_wiring_schema(self, tmp_path):
        """RAIL + LEAF is a genuine two-tier switch fabric — the threshold is
        met — but with no SPINE node anywhere. Asserting FULLY_CONNECTED
        about a spine tier that does not exist would be a false claim, so
        the key must be absent rather than fabricated."""
        topo = _topology_yaml(
            tmp_path,
            [
                _node("h1", "host", 0, [("eth1", "400g_pam4_106g_kp4_fec")]),
                _node("r1", "rail", 1, [(f"E{i}", "400g_pam4_106g_kp4_fec") for i in range(4)]),
                _node("l1", "leaf", 2, [(f"E{i}", "400g_pam4_106g_kp4_fec") for i in range(8)]),
            ],
        )
        clos = _topology.derive_fabric(topo)["clos"]
        assert len(clos["tier_configs"]) == 2
        assert "spine_wiring_schema" not in clos


class TestTheDerivationIsASeed:
    """The ``override`` parameter is gone: the derived fabric merges before
    the user passthrough in build_infrastructure, so a deliberate blackbox
    comparison is an ordinary ``infrastructure.fabric`` write, validated by
    merge_dict against the vendor schema like any other. See
    tests/test_trial.py::TestInfrastructure for the precedence itself."""

    def test_derive_fabric_takes_only_the_topology(self, tmp_path):
        import inspect

        topo = _topology_yaml(tmp_path, [_node("h1", "host", 0, [("eth1", None)])])
        assert list(inspect.signature(_topology.derive_fabric).parameters) == ["topology"]
        assert _topology.derive_fabric(topo) == {"blackbox": {"name": "single switch"}}
