"""DCQCN rate-recovery overrides across a geometric sweep, as a params module.

Pass with: fabricgym run kaidcb --params-module examples/params_dcqcn_sweep.py

A module rather than YAML because the congestion-control block below is
per-rank: it fans out to one binding slot per rank, and the slot count is
the rank count, which a static file cannot know.
"""

from typing import Any

from fabricgym_kaidcb import helpers


def params(n_ranks: int) -> dict[str, Any]:
    return {
        "trial": helpers.deep_merge(
            helpers.collective("all_to_all"),
            helpers.sizes(start="128MB", end="2GB", step=2),
            helpers.iterations(5),
            helpers.for_all_ranks(
                n_ranks,
                nic=helpers.deep_merge(
                    # 3, not 26: stock SONiC's AZURE DSCP_TO_TC_MAP reaches the
                    # lossless TC3/TC4 only from 3 and 4, so a run
                    # marked 26 pairs a lossy class with PFC below.
                    helpers.dscp(3),
                    helpers.pfc([3]),
                    {
                        "congestion_control": {
                            "dcqcn_rate_control": {
                                "enabled": True,
                                # Overriding two of the sixteen fields; the rest
                                # keep fabricgym's reference operating point,
                                # because merge_dict merges nested messages
                                # rather than replacing them.
                                "rate_increment_interval": 32,
                                "additive_rate_increment": 1000,
                            },
                            "ecn": {"data_ecn_bits": "ECN_ECT1", "cnp_dscp": 48},
                        }
                    },
                ),
            ),
            {"tags": ["dcqcn-sweep"]},
        )
    }
