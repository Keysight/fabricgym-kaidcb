"""The kaidcb params carrier.

Two passthrough regions over the vendor's own shape, and nothing else.
There is deliberately no hand-mirrored typed shadow of vendor fields here:
that is what produced the 8-of-21 collectives hole, and every vendor
addition would be a gap until someone transcribed it.

The friendly fields that used to sit over these regions are gone. Each one
was a computed-last write into a path the user could not otherwise reach,
so it cost a vendor path to buy a short name; now the everyday knobs are
``helpers`` fragments and the CLI flags that emit them, neither of which
closes anything off.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from fabricgym_kaidcb._trial import RankConfig, TrialSpec

_MODEL_CONFIG = ConfigDict(frozen=True, extra="forbid")


class KaiDcbParams(BaseModel):
    """The kaidcb params carrier: two passthrough regions, nothing else.

    The exposed config space is the vendor's own shape — ``trial`` is a
    ``dse.Trial``-rooted mapping, ``infrastructure`` an ``Infrastructure``
    one (split out only because it is an input to ``CreateBinding``, which
    runs before a ``Trial`` exists). Convenience is in ``helpers``, so no
    everyday knob costs a vendor path.
    """

    model_config = _MODEL_CONFIG

    trial: dict[str, Any] = Field(default_factory=dict)
    infrastructure: dict[str, Any] = Field(default_factory=dict)


def to_spec(params: KaiDcbParams, ranks: list[RankConfig], uuid_str: str) -> TrialSpec:
    """Resolve the carrier into the pure assembly input.

    A shallow copy: nested passthrough values stay aliased to the
    carrier's dicts. merge_dict reads them without mutating, so nothing
    downstream can observe or corrupt the shared structure — do not assume
    that generalizes to a future consumer that writes.
    """
    return TrialSpec(
        ranks=ranks,
        uuid_str=uuid_str,
        trial=dict(params.trial),
        infrastructure=dict(params.infrastructure),
    )
