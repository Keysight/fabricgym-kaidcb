"""Describe the deployed fabric to DSE.

Pre-Plan-C every trial claimed BlackboxFabric("single switch") regardless
of the real topology, which is what DSE's ideal-bandwidth model was fed.
fabricgym knows the tier structure, so it describes it. The description is
a seed, not a computed write, so a deliberate blackbox comparison is an
ordinary ``infrastructure.fabric`` passthrough write.

Derivation rules, mapping ``DeployedTopology`` onto ``dse_infra.ClosFabric``:

| ClosFabric field                    | Source                                   |
|--------------------------------------|-------------------------------------------|
| ``host_count``                       | count of ``NodeRole.HOST`` nodes          |
| ``tier_configs``                     | one per distinct switch tier, ordered     |
|                                       | leaf-first (ascending ``tier``), where a  |
|                                       | switch tier is any tier containing LEAF,  |
|                                       | SPINE, SUPER_SPINE or RAIL nodes          |
| ``tier_configs[].switch_radix``      | max interface count across the tier's     |
|                                       | nodes                                     |
| ``tier_configs[].port_speed.custom_gbps`` | max ``speed_gbps(iface.l1_speed_mode)`` across the tier's interfaces |
| ``host_nic_speed.custom_gbps``       | max ``speed_gbps`` across host interfaces |
| ``host_wiring_schema``               | ``FAIR_DISTRIBUTION`` (fabricgym does not model rail affinity) |
| ``spine_wiring_schema``              | ``FULLY_CONNECTED`` when a spine tier exists, omitted otherwise |

A topology with no switch tier keeps the blackbox: a one-tier "Clos" is not
a Clos, and misdescribing it would move DSE's ideal model for no gain. That
covers both the chassis-only lab (no switch nodes at all) and, importantly,
the ordinary flat single-leaf lab — the most common testbed shape.

A Clos with no spine tier (a RAIL+LEAF fabric, or two LEAF tiers) omits
``spine_wiring_schema`` rather than asserting ``FULLY_CONNECTED``: that
value is a factual claim about how spines are wired, and asserting it about
a tier that does not exist would tell DSE something false.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from fabricgym.fabric import DeployedInterface, DeployedTopology, NodeRole

from fabricgym_kaidcb._aliases import speed_gbps

_SWITCH_ROLES = frozenset({NodeRole.LEAF, NodeRole.SPINE, NodeRole.SUPER_SPINE, NodeRole.RAIL})
_BLACKBOX: dict[str, Any] = {"blackbox": {"name": "single switch"}}


def derive_fabric(topology: DeployedTopology) -> dict[str, Any]:
    """A dse_infra.Fabric-shaped mapping describing ``topology``.

    There is no override parameter: the derivation is a *seed*
    ``build_infrastructure`` merges before the user passthrough, so a
    deliberate blackbox comparison is written as
    ``infrastructure: {fabric: {blackbox: {name: ...}}}`` and validated
    against the vendor schema by ``merge_dict`` at assembly, the same as
    every other passthrough write.
    """
    hosts = [n for n in topology.nodes if n.role == NodeRole.HOST]
    switches = [n for n in topology.nodes if n.role in _SWITCH_ROLES]

    tiers: dict[int, list[Any]] = {}
    for node in switches:
        tiers.setdefault(node.tier, []).append(node)

    tier_configs: list[dict[str, Any]] = []
    for tier in sorted(tiers):
        nodes = tiers[tier]
        config: dict[str, Any] = {
            "switch_radix": max(len(n.interfaces) for n in nodes),
        }
        speed = _max_speed(iface for n in nodes for iface in n.interfaces)
        if speed is not None:
            config["port_speed"] = {"custom_gbps": speed}
        tier_configs.append(config)

    if len(tier_configs) < 2:
        # Not a Clos: no switch nodes at all, or a single flat tier. Saying
        # "Clos" here would change DSE's ideal-bandwidth model on the most
        # common lab shape for no gain in fidelity.
        return dict(_BLACKBOX)

    clos: dict[str, Any] = {
        "host_count": len(hosts),
        "tier_configs": tier_configs,
        # fabricgym does not model rail affinity, so it must not claim it.
        "host_wiring_schema": "FAIR_DISTRIBUTION",
    }
    host_speed = _max_speed(iface for n in hosts for iface in n.interfaces)
    if host_speed is not None:
        clos["host_nic_speed"] = {"custom_gbps": host_speed}
    if any(n.role == NodeRole.SPINE for n in switches):
        clos["spine_wiring_schema"] = "FULLY_CONNECTED"
    return {"clos": clos}


def _max_speed(interfaces: Iterable[DeployedInterface]) -> int | None:
    speeds = [s for s in (speed_gbps(i.l1_speed_mode) for i in interfaces) if s is not None]
    return max(speeds) if speeds else None
