"""The kaidcb lab settings a site file's ``plugins.kaidcb`` block carries."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class KaidcbSiteSettings(BaseModel):
    """Lab facts of the DSE controller and its ports; a flag given on the command line wins."""

    model_config = ConfigDict(extra="forbid")

    controller: str = Field(
        description=(
            "DSE controller address as ip:port. Without a block or flag the run "
            "uses localhost:50001, the DSE container's published port."
        ),
    )
    storage: str = Field(
        description=(
            "DSE storage address as ip:port. Without a block or flag the run uses "
            "the controller's host with port 49999."
        ),
    )
    speed_mode: str | None = Field(
        default=None,
        description=(
            "L1 speed/FEC mode applied to every rank in the trial, e.g. "
            "'100g_nrz_rs_fec'. Default: leave the ports as the topology has them."
        ),
    )
    ethernet_mtu: int | None = Field(
        default=None,
        description="Ethernet MTU (bytes) on the NIC binding. Default 9000 (jumbo).",
    )


def effective_settings(flags: Mapping[str, Any], block: Mapping[str, Any]) -> dict[str, Any]:
    """Merge a run's flags over the site block, field by field.

    A flag counts only when it is not ``None`` (the user gave it), so a falsy
    flag such as ``ethernet_mtu=0`` still wins. Otherwise the block's value
    applies, otherwise ``None``: the runner applies the defaults afterwards.
    The block is not validated here: a run with no block works from flags alone.
    """
    merged: dict[str, Any] = {}
    for name in KaidcbSiteSettings.model_fields:
        if flags.get(name) is not None:
            merged[name] = flags[name]
        else:
            merged[name] = block.get(name)
    return merged
