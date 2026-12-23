"""A params module that overrides three DCQCN rate-recovery fields."""

from typing import Any

from fabricgym_kaidcb import helpers


def params(n_ranks: int) -> dict[str, Any]:
    return {
        "trial": helpers.for_all_ranks(
            n_ranks,
            nic={
                "congestion_control": {
                    "dcqcn_rate_control": {
                        "enabled": True,
                        "rate_increment_interval": 32,
                        "additive_rate_increment": 1000,
                        "hyper_rate_increment": 5000,
                    }
                }
            },
        )
    }
