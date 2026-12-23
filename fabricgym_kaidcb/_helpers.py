"""Convenience over the passthrough, as fragments — never a second schema.

Each helper returns a plain dict rooted at the vendor message it
configures: knob helpers at ``NicSettings`` / ``Layer1`` / ``Trial``, and
``for_all_ranks`` — the only helper that knows the binding path — lifting
the per-rank ones to ``Trial``. ``for_all_ranks`` also lifts a
``PacketCapture`` fragment, but no helper produces one: packet capture has
no everyday knob to expand, so it is written by hand at its own path and
fanned out like any other per-rank fragment.

This is where the everyday-knob expansions live now: DSCP's triplication
across data/ack/nack, PFC's derived enabled flag, VLAN's conditional
vlan_tags (the IxNetwork workaround), and the sweep-vs-list choice. They
are expansions, not a data model, so nothing here closes off a vendor path.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, TypeGuard

import structlog

from fabricgym_kaidcb._aliases import collective_to_proto, l1_speed_mode_to_proto
from fabricgym_kaidcb._trial import parse_data_size

_log = structlog.get_logger(__name__)

__all__ = [
    "collective",
    "deep_merge",
    "dscp",
    "for_all_ranks",
    "iterations",
    "mtu",
    "pfc",
    "sizes",
    "speed_mode",
    "vlan",
]


def deep_merge(*fragments: Mapping[str, Any]) -> dict[str, Any]:
    """Merge fragments left to right; later values win. Inputs never mutated.

    List handling mirrors ``merge_dict`` exactly, and must keep mirroring it:

    * A list of **mappings and/or ``None``** merges element-wise. These are
      repeated message fields — ``nic_bindings``, ``physical_bindings`` —
      where entry *i* is rank *i*'s slot. Two config modules that each call
      ``for_all_ranks`` must compose, not clobber: replacing the list
      wholesale would silently drop the earlier module's whole per-rank
      config with no error. A ``None`` entry means "leave this slot exactly
      as it is", mirroring ``merge_dict``'s subset-targeting idiom — it is
      how a caller narrows a fragment to a subset of ranks without
      restating the rest. Merging entry *i*: ``later[i] is None`` keeps
      ``earlier[i]`` untouched (including when that is itself ``None``);
      two mappings recurse through ``deep_merge``; a mapping over a missing
      or ``None`` ``earlier[i]`` is taken as-is. The result is
      ``max(len(earlier), len(later))`` long, and ``earlier`` entries past
      ``later``'s end survive unchanged. An all-``None`` list still takes
      this path — it means "touch nothing", so wholesale replace there
      would wipe the earlier fragment.
    * A list mixing ``None`` with a genuine **scalar** is not the above —
      it is a repeated scalar field in disguise and replaces wholesale, the
      same as any other scalar list.
    * A list of **scalars** replaces wholesale. These are repeated scalar
      fields — ``tags``, ``pfc.priorities`` — where proto semantics are
      replace, so ``pfc([3])`` then ``pfc([4])`` yields ``[4]``.
    * An **empty** list replaces here but is a no-op in ``merge_dict``
      (nothing to merge element-wise; ``null`` is the assembly-time clear
      idiom). The one deliberate divergence, and only for a fragment that
      assembles as a no-op anyway — pinned by tests in both suites.

    If these two functions ever disagree about non-empty list semantics, a
    fragment will mean one thing composed and another thing assembled. They
    are the same rule stated twice; change them together.
    """
    out: dict[str, Any] = {}
    for key, value in ((k, v) for f in fragments for k, v in f.items()):
        prior = out.get(key)
        if isinstance(value, Mapping):
            out[key] = deep_merge(prior, value) if isinstance(prior, Mapping) else deep_merge(value)
        elif _is_repeated_message_list(value) and _is_repeated_message_list(prior):
            merged: list[Any] = [deep_merge(e) if isinstance(e, Mapping) else e for e in prior]
            for index, entry in enumerate(value):
                if index < len(merged):
                    if entry is None:
                        continue
                    merged[index] = (
                        deep_merge(entry)
                        if merged[index] is None
                        else deep_merge(merged[index], entry)
                    )
                else:
                    merged.append(deep_merge(entry) if entry is not None else None)
            out[key] = merged
        elif _is_repeated_message_list(value):
            out[key] = [deep_merge(entry) if entry is not None else None for entry in value]
        else:
            out[key] = value
    return out


def _is_repeated_message_list(value: Any) -> TypeGuard[Sequence[Mapping[str, Any] | None]]:
    """A non-empty list (or tuple) whose entries are all either mappings or
    ``None`` — the fragment shape of a repeated *message* field, where a
    mapping is a slot to merge and ``None`` means "leave this slot as it
    is" (mirroring ``merge_dict``'s ``None`` idiom for targeting a subset
    of ranks). A list mixing ``None`` with a genuine scalar is not this: it
    is a repeated *scalar* field, and replaces wholesale like any other
    list."""
    return (
        isinstance(value, (list, tuple))
        and len(value) > 0
        and all(entry is None or isinstance(entry, Mapping) for entry in value)
    )


def mtu(value: int) -> dict[str, Any]:
    """NicSettings-rooted Ethernet MTU."""
    return {"ethernet_mtu": int(value)}


def dscp(value: int) -> dict[str, Any]:
    """NicSettings-rooted DSCP marking, applied to data, ack and nack.

    One knob, three proto paths: the vendor models them separately, and
    marking them differently is a misconfiguration rather than a feature.
    """
    # No range check: the proto declares min 0 / max 63 on all three paths
    # and ProtoOptionValidator enforces it at validate_trial with the
    # vendor's own message. Re-checking here would be a transcription that
    # goes stale the day the vendor widens it.
    return {
        "roce_transport_settings": {
            "data_dscp": int(value),
            "ack_dscp": int(value),
            "nack_dscp": int(value),
        }
    }


def pfc(priorities: Sequence[int]) -> dict[str, Any]:
    """NicSettings-rooted PFC, with ``enabled`` derived from the list.

    The off state writes ``[0]`` rather than an empty list, matching the
    single-element default the assembly has always produced.
    """
    # Dedupe preserving order; range is the vendor's (min 0 / max 7 declared
    # on congestion_control.pfc.priorities) and is enforced by
    # ProtoOptionValidator, not restated here.
    ordered: list[int] = []
    for priority in priorities:
        if priority not in ordered:
            ordered.append(int(priority))
    return {"congestion_control": {"pfc": {"enabled": bool(ordered), "priorities": ordered or [0]}}}


def vlan(vlan_id: int | None, priority: int = 0) -> dict[str, Any]:
    """NicSettings-rooted VLAN tagging.

    ``vlan_tags`` stays empty unless an id is given. IxNetwork creates a
    ``.vlan`` protocol element whenever ``vlan_tags`` is non-empty
    regardless of the enabled flag, and that element flips its
    IPv4-interface-up check to require successful gateway ARP — which
    breaks L2-only trials where the gateway is synthetic.

    The empty ``vlan_tags`` here is a no-op at assembly (merge_dict skips
    an empty list) — correct on the default path, where nothing seeds
    tags; clearing an explicitly-set tag list needs ``"vlan_tags": None``.

    ``priority`` defaults to 0, which under the defaults is a hard error
    rather than a neutral choice: PFC is on at priority 3, and
    ``validate_trial`` rejects a tag priority outside the paused set,
    because PFC pauses per priority and tagged traffic outside that set is
    never paused. Pass the lossless priority the fabric protects —
    ``vlan(100, priority=3)`` against the default PFC set. The 0 is kept as
    the signature default because it is the proto's, and a helper that
    silently substituted 3 would be a second opinion about the fabric
    hiding inside a convenience.
    """
    if vlan_id is None:
        return {"vlan": {"enabled": False, "vlan_tags": []}}
    # Ranges (vlan_id 1-4094, priority 0-7) are declared on the vendor's
    # VlanTag fields and enforced by ProtoOptionValidator.
    return {
        "vlan": {
            "enabled": True,
            "vlan_tags": [{"vlan_id": int(vlan_id), "priority": int(priority)}],
        }
    }


def speed_mode(name: str) -> dict[str, Any]:
    """Layer1-rooted port speed, from a short alias or a canonical name."""
    return {"speed_mode": l1_speed_mode_to_proto(name)}


def collective(name: str) -> dict[str, Any]:
    """Trial-rooted collective algorithm.

    Assigns the ``system`` arm of the ``algo_type`` oneof and nothing else,
    so a ``flow_control_config`` written alongside it survives.
    """
    return {"kccb": {"benchmark": {"collective_algorithm": {"system": collective_to_proto(name)}}}}


def iterations(count: int, delay: int | None = None) -> dict[str, Any]:
    """Trial-rooted iteration count and optional inter-iteration delay, in milliseconds."""
    if count < 1:
        raise ValueError(f"iterations={count} must be >= 1")
    benchmark: dict[str, Any] = {"iterations": int(count)}
    if delay is not None:
        if delay < 0:
            raise ValueError(f"iteration delay={delay} must be >= 0")
        benchmark["iteration_append_delay"] = int(delay)
    return {"kccb": {"benchmark": benchmark}}


def sizes(
    start: str | int | None = None,
    end: str | int | None = None,
    step: int | None = None,
    values: Sequence[str | int] | None = None,
) -> dict[str, Any]:
    """Trial-rooted data-size sweep: geometric, or an explicit list.

    One input, two mutually exclusive proto paths — ``datasize`` for the
    sweep and the vendor ``DatasizeList`` for an explicit set. This is the
    one expansion no passthrough write can express, because the choice of
    path depends on the shape of the input.
    """
    if values is not None:
        given = [name for name, value in (("start", start), ("end", end)) if value is not None] + (
            ["step"] if step is not None else []
        )
        if given:
            # 'step' defaults to None rather than 2 so that "not passed" is
            # distinguishable from "passed at the default": an explicit
            # step=2 alongside 'values' is still a silent precedence puzzle,
            # because the list path discards it either way. This is what
            # KaiDcbSizes used model_fields_set for — and None keeps the
            # parameter precisely typed for callers, which a sentinel object
            # typed Any would not.
            raise ValueError(
                f"sizes: 'values' (an explicit list) and {sorted(given)} (the "
                "geometric sweep) were both given — keep one and drop the other."
            )
        if not values:
            raise ValueError("sizes: an explicit list must not be empty")
        resolved = [parse_data_size(str(v)) for v in values]
        if resolved != sorted(resolved):
            # A warning, not an error: DSE runs the list in the order given,
            # and a descending sweep is legal — just almost always a typo,
            # because the per-size results are read as a progression. This is
            # the one place the explicit list is materialized, which is why
            # the warning lives here rather than in a validator over a carrier
            # shape that no longer exists.
            _log.warning("kaidcb_sizes_not_ascending", sizes=list(values))
        return {"kccb": {"benchmark": {"datasize_list": {"size_bytes": resolved}}}}
    if start is None or end is None:
        raise ValueError("sizes: give both 'start' and 'end', or 'values'")
    step = 2 if step is None else step
    if step < 2:
        raise ValueError(f"sizes: step={step} must be >= 2")
    low, high = parse_data_size(str(start)), parse_data_size(str(end))
    if high < low:
        raise ValueError(f"sizes: end={end} must be >= start={start}")
    return {"kccb": {"benchmark": {"datasize": {"start": low, "step": int(step), "end": high}}}}


def for_all_ranks(
    n_ranks: int,
    *,
    nic: Mapping[str, Any] | None = None,
    layer1: Mapping[str, Any] | None = None,
    capture: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Trial-rooted fan-out of per-rank fragments to every rank.

    This is the only helper that knows the binding path. The rank count is
    the caller's — it comes from the topology and the endpoints the
    testcase selected, and is known before ``CreateBinding``, so the
    fan-out can expand eagerly rather than being deferred.

    Regions not given are omitted entirely rather than written empty:
    ``PacketCapture`` in particular distinguishes unset from present-and-
    empty, and an empty ``physical_bindings`` list would clear the shell.
    """
    if n_ranks < 1:
        raise ValueError(f"for_all_ranks: n_ranks={n_ranks} must be >= 1")
    custom: dict[str, Any] = {}
    if nic:
        custom["nic_bindings"] = [{"nic_settings": deep_merge(nic)} for _ in range(n_ranks)]
    physical: list[dict[str, Any]] = []
    if layer1 or capture:
        for _ in range(n_ranks):
            slot: dict[str, Any] = {}
            if layer1:
                slot["layer1"] = deep_merge(layer1)
            if capture:
                slot["capture"] = deep_merge(capture)
            physical.append(slot)
        custom["physical_bindings"] = physical
    return {"binding": {"custom_binding": custom}}
