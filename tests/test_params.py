# tests/test_params.py
"""The params carrier: two passthrough regions, and nothing else.

The friendly fields it used to carry are gone; their expansions live in
``helpers`` (covered by tests/test_helpers.py) and their defaults in
``_defaults`` (covered by tests/test_trial.py and the goldens). What is
left to test here is the carrier itself and the example params modules."""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from pathlib import Path

from fabricgym.fabric import DeployedTopology
from fabricgym.workloads import WorkloadEndpoint
from keysight_dse_models import common_pb2
from pydantic import ValidationError

from fabricgym_kaidcb._params import KaiDcbParams, to_spec
from fabricgym_kaidcb._trial import RankConfig

pytestmark = pytest.mark.dse

_EXAMPLES_DIR = Path(__file__).parent.parent / "examples"


def _ranks(n=2):
    return [
        RankConfig(
            rank_id=i,
            chassis_ip="198.51.100.10",
            port_id=f"1.{i + 1}",
            host_ip=f"192.168.3.{i + 2}",
            gw_ip="192.168.3.1",
            speed_mode=common_pb2.SpeedMode.MODE_100GE_PAM4_106G_KP4_FEC,
        )
        for i in range(n)
    ]


def _eps(n=2):
    return [
        WorkloadEndpoint(
            name=f"host{i}",
            kind="ixos",
            control_address="198.51.100.10",
            fabric_ip=None,
            peer_ip=None,
            port_id=f"1.{i + 1}",
            l1_speed_mode=None,
        )
        for i in range(n)
    ]


def _minimal_topology(tmp_path) -> DeployedTopology:
    """A one-host DeployedTopology. It has no switch tier, so derive_fabric
    returns the blackbox — which is exactly what makes it useful below: the
    derived seed and the example's own override are then distinguishable
    only by which one build_infrastructure lets win."""
    import yaml

    path = tmp_path / "t.yaml"
    path.write_text(
        yaml.dump(
            {
                "file_kind": "deployed_topology",
                "name": "t",
                "state": "deployed",
                "platform": "physical",
                "nodes": [
                    {
                        "name": "h1",
                        "role": "host",
                        "tier": 0,
                        "profile": "p",
                        "kind": "k",
                        "nos_version": "v",
                        "control_address": "203.0.113.9",
                        "executor": {"type": "none"},
                        "interfaces": [
                            {"name": "eth1", "peer": "x", "peer_port": "y", "l1_speed_mode": None}
                        ],
                    }
                ],
                "links": [],
            }
        )
    )
    return DeployedTopology.load_yaml(path)


class TestTheCarrier:
    def test_the_two_regions_default_empty(self):
        p = KaiDcbParams()
        assert (p.trial, p.infrastructure) == ({}, {})

    def test_unknown_top_level_field_is_rejected(self):
        """extra='forbid'. A params file naming anything but the two regions
        is a typo or a stale friendly field, and both must be named."""
        with pytest.raises(ValidationError):
            KaiDcbParams.model_validate({"collectiv": "all_to_all"})

    def test_the_regions_reach_the_spec_unchanged(self):
        p = KaiDcbParams(
            trial={"rocev2": {"qps_per_rankpair": 8}},
            infrastructure={"host": {"use_npu_interconnect": True}},
        )
        spec = to_spec(p, _ranks(), "u")
        assert spec.trial == {"rocev2": {"qps_per_rankpair": 8}}
        assert spec.infrastructure == {"host": {"use_npu_interconnect": True}}

    def test_to_spec_adds_nothing_of_its_own(self):
        """to_spec is a shallow copy and a rename, not a second defaults
        layer — the defaults belong to _defaults, where the goldens see them."""
        spec = to_spec(KaiDcbParams(), _ranks(), "u")
        assert spec.trial == {}
        assert spec.infrastructure == {}
        assert spec.uuid_str == "u"

    def test_a_direct_trialspec_caller_cannot_pass_a_deleted_region(self):
        """The nic/layer1/capture regions used to be silently overwritten by
        the computed-last writes for a direct TrialSpec caller. They stop
        existing here, so that caller gets a TypeError naming the argument
        instead of a trial that quietly ignored it."""
        from fabricgym_kaidcb._trial import TrialSpec

        with pytest.raises(TypeError, match="nic"):
            TrialSpec(ranks=_ranks(), uuid_str="u", nic={"ethernet_mtu": 4500})


class TestExampleParamsModules:
    """An example that does not build a trial is worse than no example."""

    @pytest.mark.parametrize("name", ["params_dcqcn_sweep.py", "params_multi_priority_pfc.py"])
    def test_every_example_loads_and_assembles(self, name):
        from keysight_dse_models import bind_pb2

        from fabricgym_kaidcb._runner import load_and_merge
        from fabricgym_kaidcb._trial import build_trial
        from fabricgym_kaidcb._validation import validate_params

        loaded = load_and_merge([_EXAMPLES_DIR / name], n_ranks=2)
        params = KaiDcbParams.model_validate(loaded)
        validate_params(params, endpoints=_eps(2))

        binding = bind_pb2.Binding()
        for _ in range(2):
            binding.custom_binding.physical_bindings.add()
            binding.custom_binding.nic_bindings.add()
        trial = build_trial(binding, to_spec(params, _ranks(), "u"))
        assert trial.binding.custom_binding.nic_bindings

    def test_the_examples_fan_out_to_the_rank_count_they_are_given(self):
        """The fan-out width check exists because a hardcoded width merges
        cleanly into a wider run and leaves the extra ranks unconfigured.
        The examples must pass n_ranks through, so they must widen."""
        from fabricgym_kaidcb._runner import load_and_merge

        loaded = load_and_merge([_EXAMPLES_DIR / "params_dcqcn_sweep.py"], n_ranks=4)
        slots = loaded["trial"]["binding"]["custom_binding"]["nic_bindings"]
        assert len(slots) == 4


class TestExampleFabricOverrideStillWorksAsAPassthroughWrite:
    """fabric_override is gone; a deliberate blackbox comparison is an
    ordinary ``infrastructure.fabric`` write, because build_infrastructure
    merges the derived fabric as a seed *before* the user passthrough. The
    round-trip test above never reaches build_infrastructure, so call it
    directly — a typo in the example's block must fail here, not at a live
    lab run."""

    def test_the_examples_override_wins_over_the_derived_seed(self, tmp_path):
        from fabricgym_kaidcb import _topology, _trial
        from fabricgym_kaidcb._runner import load_and_merge

        loaded = load_and_merge([_EXAMPLES_DIR / "params_multi_priority_pfc.py"], n_ranks=2)
        params = KaiDcbParams.model_validate(loaded)
        assert params.infrastructure["fabric"]["blackbox"], (
            "example no longer demonstrates a deliberate fabric override"
        )

        topo = _minimal_topology(tmp_path)
        derived = _topology.derive_fabric(topo)
        infra = _trial.build_infrastructure(
            to_spec(params, _ranks(), "u"), num_host=2, fabric=derived
        )
        # Validated against the vendor schema by merge_dict on the way in.
        assert infra.fabric.WhichOneof("type") == "blackbox"
        assert infra.fabric.blackbox.name == "single switch"


def test_params_carries_only_the_two_passthrough_regions():
    assert set(KaiDcbParams.model_fields) == {"trial", "infrastructure"}


def test_params_rejects_a_deleted_friendly_field():
    """extra='forbid' turns a stale params file into a named error rather
    than a silently ignored key."""
    with pytest.raises(ValueError, match="ethernet_mtu"):
        KaiDcbParams.model_validate({"ethernet_mtu": 4500})
