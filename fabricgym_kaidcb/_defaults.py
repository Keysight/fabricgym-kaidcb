"""Opinionated defaults, expressed in proto shape.

These are the values fabricgym holds an opinion about — every one of them
was a hardwired literal in the pre-Plan-C proto builders. They are dicts
rather than constructor calls so that defaults and user passthrough go
through exactly the same ParseDict merge, in that order.

Explicit zero values matter: fields declared ``optional`` in proto3 carry
explicit presence, so setting ``enabled: false`` here is NOT the same wire
message as omitting it. The pre-Plan-C builders always set these, and
tests/golden/all_defaults_trial.json holds them to it.

Anything absent from this module is deliberately not our opinion: it takes
the vendor's own proto default unless a params file says otherwise.
"""

from __future__ import annotations

from typing import Any

# The recorded DCQCN reference operating point (0 ReTx at ~95 Gbps on the
# reference RoCEv2 lab run). Changing any value here is a default
# operating-point change — a Plan C non-goal.
DCQCN_REFERENCE: dict[str, Any] = {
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

TRIAL_DEFAULTS: dict[str, Any] = {
    "workspace": {"name": "collective"},
    "rocev2": {
        "rdma_message_size": 131072,  # 128KB
        "qps_per_rankpair": 1,
        "qp_negotiation": "METHOD_AUTOMATIC",
        "verb": "VERB_WRITE",
        "retx_retry_interval_ms": 1,
        "ack_request_interval": 32,
        "support_rx_reordering": False,
    },
    # Replaced wholesale by a user tags write, exactly as the deleted 'tag:'
    # field behaved — repeated-scalar semantics. See "tag survival through
    # assembly": _trial captures the merged list and rebuilds provenance
    # around it.
    "tags": ["single"],
    # The benchmark shape the deleted collective/sizes/iteration/
    # iteration_delay fields used to write computed-last. They are ordinary
    # opinions now, so they live here and the passthrough overrides them.
    "kccb": {
        "benchmark": {
            "collective_algorithm": {"system": "ALGO_ALL_TO_ALL_PARALLEL"},
            "datasize": {"start": 2147483648, "step": 2, "end": 2147483648},  # 2GB, binary
            "iterations": 1,
            "iteration_append_delay": 10,
        }
    },
}

# Seeded onto every rank's own nic_settings before the user passthrough
# merges, so any of these is overridable at its real per-rank path.
NIC_DEFAULTS: dict[str, Any] = {
    "ethernet_mtu": 9000,  # jumbo; RoCE needs an MTU the fabric also carries
    # DSCP 3, NOT the vendor's declared default of 26. 26 is AF31 — class 3
    # under the class-selector convention (top three bits of 011010), which
    # pairs correctly with PFC priority 3 on a switch that maps DSCP to TC
    # that way. Stock SONiC's AZURE DSCP_TO_TC_MAP does not: only DSCP 3 and
    # 4 reach the lossless TC3/TC4, and traffic marked 26 lands in a lossy
    # class. Enabling PFC on priority 3 while marking 26 produces ACK-timeout
    # failures with every PFC counter reading zero — which looks like a
    # buffer or MTU problem and is not one.
    #
    # So this value is a property of the fabric, not of RoCE. Against a
    # class-selector switch the vendor's 26 would be the right default.
    "roce_transport_settings": {"data_dscp": 3, "ack_dscp": 3, "nack_dscp": 3},
    "congestion_control": {
        # The vendor's own declared proto defaults (options: enabled=True,
        # priorities=[3]). fabricgym previously forced an off state; there
        # is no fabricgym opinion here worth carrying, so it defers.
        "pfc": {"enabled": True, "priorities": [3]},
        "dcqcn_rate_control": DCQCN_REFERENCE,
    },
    "vlan": {"enabled": False},
}

LAYER1_DEFAULTS: dict[str, Any] = {
    "auto_negotiate": False,
    "ieee_defaults": False,
    "link_training": False,
}

INFRASTRUCTURE_DEFAULTS: dict[str, Any] = {
    "host": {
        "generic": {"name": "generic", "npu_count": 1, "custom_bandwidth_gbps": 900},
        "use_npu_interconnect": False,
    },
    # No fabric here: it is derived from the deployed topology, and a
    # derivation belongs in the seed layer (build_infrastructure), not the
    # opinions layer. It is still overridable — the seed merges before the
    # user passthrough.
}
