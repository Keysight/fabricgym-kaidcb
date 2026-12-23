"""Multi-priority lossless PFC with 802.1Q tagging, as a params module.

Pass with: fabricgym run kaidcb --params-module examples/params_multi_priority_pfc.py

A module rather than YAML because the per-rank values below fan out to one
binding slot per rank, and the slot count is the rank count — which a static
file cannot know. ``params`` takes it as an argument and hands it straight
to ``for_all_ranks``; hardcoding a width there is rejected by name.
"""

from typing import Any

from fabricgym_kaidcb import helpers


def params(n_ranks: int) -> dict[str, Any]:
    return {
        "trial": helpers.deep_merge(
            # ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE was unreachable before Plan C:
            # the old curated list knew 13 of the vendor's 21 algorithms. The
            # name is resolved against this wheel's own descriptors, so a
            # vendor addition is usable with no code change here.
            helpers.collective("ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE"),
            helpers.sizes(values=["512MB", "1GB", "2GB"]),  # an explicit DatasizeList
            helpers.for_all_ranks(
                n_ranks,
                nic=helpers.deep_merge(
                    # 3, not 26: stock SONiC's AZURE DSCP_TO_TC_MAP reaches the
                    # lossless TC3/TC4 only from 3 and 4, so a run
                    # marked 26 pairs a lossy class with PFC below.
                    helpers.dscp(3),
                    helpers.pfc([3, 4]),  # multi-priority lossless
                    helpers.vlan(100, priority=3),
                ),
            ),
            {"tags": ["multi-priority"]},
            {"rocev2": {"qps_per_rankpair": 4, "retx_retry_count": 7}},
        ),
        # infrastructure.fabric is derived from the deployed topology, but the
        # derivation is a *seed*: build_infrastructure merges it before this
        # passthrough, so writing the path is how a deliberate blackbox
        # comparison against that derived Clos is expressed. It is validated
        # against the vendor schema at assembly like any other write.
        "infrastructure": {"fabric": {"blackbox": {"name": "single switch"}}},
    }
