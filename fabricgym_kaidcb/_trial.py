"""Pure assembly of the DSE Trial proto. No RPCs, no fabricgym, no I/O.

Assembly order, and the whole point of the module:

  1. opinionated defaults   (_defaults, our documented opinions)
  2. topology seeds         (ranks, addressing, speed, congestion control)
  3. user passthrough       (the params file, the whole Trial root)
  4. structural writes      (slot identity, platform, tags)

Stages 2 and 3 are the contract that matters: a seed is fabricgym-computed
but OVERRIDABLE, so a passthrough value beats it. Only stage 4 wins
unconditionally, and only for the few paths where no user-expressible
alternative exists — the chassis address/port a rank runs on
(`_apply_structural`), the hardware platform, and the provenance and uuid
tags. Everything else the user writes reaches the wire as written.

Nothing rejects a write by *where* it lands any more. The stage-4 paths are
declared in ``STRUCTURAL_PATHS`` and win by writing last; everything else
the user sends reaches the wire, and ``_validation`` judges the assembled
result by value. That is the whole trade: a wrong value is caught whoever
computed it, including fabricgym itself, and a correct override is allowed
instead of refused for its provenance.

Per-rank uniform settings are merged directly onto each binding slot's own
message, not built as a scratch object and `CopyFrom`-ed wholesale onto it
— the server's binding shell may carry fields our defaults, the
passthrough and the structural writes never name, and those must survive
assembly, not get reset to zero.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from keysight_dse_models import (
    bind_pb2,
    common_pb2,
    dse_infra_pb2,
    dse_pb2,
    profiles_pb2,
)

from fabricgym_kaidcb import _defaults
from fabricgym_kaidcb._protos import merge_dict

PLATFORM = common_pb2.PLATFORM_KEYS_HW

# Paths a passthrough write cannot win, because there is no user-expressible
# alternative: slot identity comes from the topology and DSE's returned
# shell, host.count is derived from the rank count, and the uuid tag is how
# by-id job control finds the trial. trial.tags is listed for its FORCED
# entries — the user's own labels survive the rebuild (see "tag survival"),
# but "fabricgym", the provenance strings and the uuid entry are always
# (re)written. infrastructure.fabric is deliberately NOT here: it is a seed,
# overridable like speed and addressing, and it is what a deliberate
# blackbox comparison writes. Declared once so the generated reference
# cannot drift from the assembly — everything NOT listed here is
# overridable.
#
# One condition attached to chassis_location, because it is the reason
# ``_validation`` has no rule for it: slot identity is unreachable to a user
# only for as long as it is written last. IF ANY FUTURE CHANGE MAKES SLOT
# IDENTITY USER-WRITABLE, IT NEEDS A VALIDATION RULE IN THE SAME CHANGE.
# Nothing downstream checks which physical port a rank ran on, so without
# one the failure mode is a trial silently aimed at the wrong hardware —
# which is what this entry exists to prevent, not merely to document.
STRUCTURAL_PATHS: tuple[str, ...] = (
    "trial.platform",
    "trial.tags",
    "trial.binding.custom_binding.physical_bindings[].chassis_location",
    "infrastructure.host.count",
)

# Why each structural path cannot be a parameter, for the generated
# reference. Keyed by STRUCTURAL_PATHS so a path added without a reason
# fails the reference's own coverage test rather than rendering blank.
STRUCTURAL_REASONS: dict[str, str] = {
    "trial.platform": (
        "The platform is fixed to the chassis hardware platform. It is not a "
        "parameter of the trial; `build_trial` writes it after your values merge."
    ),
    "trial.tags": (
        "Your own labels survive — write `tags` and they are kept. fabricgym "
        "rebuilds the list around them to re-add the `fabricgym` marker, the "
        "provenance strings read off the assembled trial, and the `uuid:` entry "
        "that by-id job control finds the trial by."
    ),
    "trial.binding.custom_binding.physical_bindings[].chassis_location": (
        "The chassis address and port say which physical port of which chassis a "
        "rank runs on. They come from the deployed topology, and a trial silently "
        "aimed at the wrong port is a lab-hardware error rather than a wrong "
        "parameter — nothing downstream checks it. Re-asserted after the merge."
    ),
    "infrastructure.host.count": (
        "Derived from the endpoint list divided by "
        "`infrastructure.host.<arm>.npu_count`. Set the npu_count — that is the "
        "input; the count is the result."
    ),
}

# The host_type oneof arms that declare an npu_count field, read off the
# installed descriptor rather than transcribed — a vendor wheel that adds an
# arm with a count is covered without a code change here, and one that drops
# the field stops being read instead of raising at ParseDict time.
_NPU_COUNT_ARMS: tuple[str, ...] = tuple(
    field.name
    for field in dse_infra_pb2.Host.DESCRIPTOR.oneofs_by_name["host_type"].fields
    if field.message_type is not None and "npu_count" in field.message_type.fields_by_name
)


# Every host_type arm, npu_count-declaring or not. Read off the same
# descriptor for the same reason: a passthrough naming two of them is
# rejected, and the rejection must cover an arm a newer wheel adds.
#
# One caveat if you are adding an arm with a wheel upgrade: these are proto
# field names, so they are snake_case, and the passthrough is matched
# against them literally — while ParseDict also accepts lowerCamelCase.
# Inert today, because all four arms are single words and the two spellings
# coincide. A multi-word arm would not be: `superPod` alongside `generic`
# would slip past the two-arm rule while still switching the oneof. Normalize
# the key here if that day comes.
_HOST_TYPE_ARMS: tuple[str, ...] = tuple(
    field.name for field in dse_infra_pb2.Host.DESCRIPTOR.oneofs_by_name["host_type"].fields
)


@dataclass(frozen=True)
class RankConfig:
    """One rank's port assignment and addressing.

    Only per-rank identity and the topology-derived values seeded from it.
    Anything uniform across ranks is either a default in ``_defaults`` or a
    passthrough fragment the caller fans out with ``helpers.for_all_ranks``.
    """

    rank_id: int
    chassis_ip: str
    port_id: str
    host_ip: str
    gw_ip: str
    speed_mode: int
    prefix: int = 24


@dataclass(frozen=True)
class SizeSweep:
    """Geometric sweep: start, multiplied by step, up to end."""

    start: int
    end: int
    step: int


@dataclass(frozen=True)
class SizeList:
    """An explicit list of data sizes (the vendor DatasizeList)."""

    sizes: tuple[int, ...]


Sizes = SizeSweep | SizeList


@dataclass(frozen=True)
class TrialSpec:
    """Everything assembly needs, already resolved. Fabricgym-free by design.

    Two passthrough regions and the topology-derived rank list, nothing
    else. The twelve friendly scalars that used to sit here were each a
    computed-last write into a path the user could not otherwise reach;
    every one of them is now either a default in ``_defaults`` or a
    fragment a caller composes with ``helpers``.
    """

    ranks: list[RankConfig]
    uuid_str: str
    trial: dict[str, Any] = field(default_factory=dict)
    infrastructure: dict[str, Any] = field(default_factory=dict)


def parse_data_size(value: str) -> int:
    """Translate '128MB' / '2GB' / '1024' style strings into a byte count."""
    s = value.strip().upper()
    for suffix, factor in (
        ("KB", 1024),
        ("MB", 1024**2),
        ("GB", 1024**3),
        ("TB", 1024**4),
        ("K", 1024),
        ("M", 1024**2),
        ("G", 1024**3),
        ("T", 1024**4),
        ("B", 1),
    ):
        if s.endswith(suffix):
            return int(s.removesuffix(suffix)) * factor
    return int(s)


def sweep_sizes(sizes: Sizes) -> list[int]:
    """Materialize the byte sizes a trial will run, in sweep order.

    Rejects a malformed geometric range outright, rather than returning an
    empty sweep or spinning forever: a non-multiplicative step never
    converges, a non-positive start never advances under multiplication
    (0 multiplied by anything is still 0), and end < start can never
    produce a sweep at all. Its one caller now is ``trial_sweep_info``,
    which reads the range off an assembled or server-fetched Trial; that
    caller catches the raise and degrades, since the range came from a
    trial that is already configured and it has no way to fix it up before
    the fact — see its docstring. The equivalent check on a range
    fabricgym is about to construct lives in ``validate_trial``, which
    runs before the configure RPC.
    """
    if isinstance(sizes, SizeList):
        return list(sizes.sizes)
    if sizes.step < 2:
        raise ValueError(f"step={sizes.step} must be >= 2")
    if sizes.start <= 0:
        raise ValueError(f"start={sizes.start} must be > 0")
    if sizes.end < sizes.start:
        raise ValueError(f"end={sizes.end} must be >= start={sizes.start}")
    out: list[int] = []
    current = sizes.start
    while current <= sizes.end:
        out.append(current)
        current *= sizes.step
    return out


def _mac_from_ip(ipv4: str) -> str:
    """Derive a deterministic MAC from an IPv4 (00:xx:xx:xx:xx:00 scheme)."""
    try:
        parsed = ipaddress.IPv4Address(ipv4)
    except (ipaddress.AddressValueError, ValueError) as exc:
        raise ValueError(
            f"_mac_from_ip requires an IPv4 dotted-decimal; got {ipv4!r}. "
            "The fabric_ip on this endpoint is not a parseable IPv4 — DSE "
            "uses host_ip as a MAC seed and cannot accept hostnames."
        ) from exc
    hex_octets = "".join(f"{int(o):02x}" for o in str(parsed).split("."))
    mac = ("00" + hex_octets + "00")[:12]
    return ":".join(mac[i : i + 2] for i in range(0, 12, 2))


def npu_count_arms() -> tuple[str, ...]:
    """The host_type arms an npu_count can be read from, for error messages."""
    return _NPU_COUNT_ARMS


def npu_count_of(infrastructure: Mapping[str, Any]) -> int:
    """The NPUs-per-host declared in the infrastructure passthrough."""
    return npu_count_source(infrastructure)[1]


def npu_count_source(infrastructure: Mapping[str, Any]) -> tuple[str, int]:
    """The host_type arm the divisor comes from, and the divisor.

    The arm name is carried out so an error about the divisor can name the
    field the user actually wrote. ``validate_params`` used to hardcode
    ``generic`` in its divisibility message, from when only ``generic`` was
    read; a user on ``rackplane`` was told to fix a field they never wrote.

    fabricgym needs this before ``CreateBinding`` — it divides the rank
    count to get the host count — so it is read back out of the
    passthrough rather than carried as a separate friendly field. Accepts
    both spellings for the same reason ``dict_paths`` normalizes keys:
    ParseDict takes lowerCamelCase, so a reader that only knew snake_case
    would let ``npuCount`` silently bypass it.

    Every host_type arm that *declares* npu_count is read, not just
    ``generic``. Reading only ``generic`` was safe while the ownership
    fence rejected the sibling arms outright; now that they reach the wire,
    a user who picks ``rackplane`` and sets its npu_count would otherwise
    have the count silently divided by 1 — a legitimate arm choice
    producing a wrong host count with no deliberate conflicting write.
    ``zionex`` is the one arm with no npu_count field at all, and a cleared
    ``host`` selects no arm whatsoever; ``validate_infrastructure`` names
    both cases rather than this reader guessing 1 for them.

    A passthrough naming **two** arms is rejected outright, because this
    reader and the assembly would otherwise disagree about which one is
    live. This walks the arms in *descriptor* order; ``merge_dict``
    resolves the oneof in *dict insertion* order, since assigning an arm
    switches the oneof and the last assignment wins. So
    ``{"generic": {"npu_count": 8}, "rackplane": {"npu_count": 4}}`` reads
    as 8 here while the server is sent a rackplane host declaring 4 —
    fabricgym divides the rank count by a number the wire never carries,
    and ``validate_infrastructure`` sees nothing wrong because ``rackplane``
    is a perfectly legal arm. Rejecting the two-arm write is what makes the
    two orders agree: with one arm named, they cannot differ. An arm set to
    ``null`` does not count — that clears the field rather than selecting
    it, so it is not ambiguous.
    """
    host = infrastructure.get("host")
    if not isinstance(host, Mapping):
        return _NPU_COUNT_ARMS[0], 1
    named = [arm for arm in _HOST_TYPE_ARMS if isinstance(host.get(arm), Mapping)]
    if len(named) > 1:
        raise ValueError(
            f"infrastructure.host names {len(named)} host_type arms "
            f"({', '.join(named)}), but host_type is a oneof and only one "
            "survives assembly — the one written last in your mapping. The "
            "rank-count divisor is read in schema order instead, so the two "
            "can disagree and fabricgym would divide by an npu_count the "
            "server is never sent. Name one arm."
        )
    for arm in _NPU_COUNT_ARMS:
        block = host.get(arm)
        if not isinstance(block, Mapping):
            continue
        value = block.get("npu_count", block.get("npuCount", 1))
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(
                f"infrastructure.host.{arm}.npu_count must be an integer, got {value!r}"
            )
        if value < 1:
            raise ValueError(f"infrastructure.host.{arm}.npu_count must be >= 1, got {value}")
        return arm, value
    # Nothing declared: the divisor is 1, so every rank count divides evenly
    # and the arm name is only ever rendered by a message that cannot fire.
    return _NPU_COUNT_ARMS[0], 1


def build_infrastructure(
    spec: TrialSpec, *, num_host: int, fabric: dict[str, Any] | None
) -> dse_infra_pb2.Infrastructure:
    """Logical infrastructure for the CreateBinding request.

    ``fabric`` is the fabricgym-derived Fabric mapping (see _topology); None
    falls back to the historical single-switch blackbox. It is a *seed*: it
    merges before the user passthrough, so ``infrastructure.fabric`` is
    overridable — a deliberate blackbox comparison is now a passthrough
    write, which is what replaced the fabric_override friendly field. A
    user arm choice wins because assigning a oneof arm switches the oneof.
    """
    infra = dse_infra_pb2.Infrastructure()
    merge_dict(infra, _defaults.INFRASTRUCTURE_DEFAULTS, region="infrastructure")
    merge_dict(
        infra.fabric,
        fabric or {"blackbox": {"name": "single switch"}},
        region="infrastructure",
    )
    merge_dict(infra, spec.infrastructure, region="infrastructure")
    # Computed last: host count is derived, never declared.
    infra.host.count = num_host
    return infra


def build_trial(binding: bind_pb2.Binding, spec: TrialSpec) -> dse_pb2.Trial:
    """Assemble the Trial. ``binding`` is the shell CreateBinding returned."""
    trial = dse_pb2.Trial()
    merge_dict(trial, _defaults.TRIAL_DEFAULTS, region="trial")
    trial.binding.CopyFrom(binding)
    _apply_bindings(trial.binding, spec)  # seeds, all overridable
    merge_dict(trial, spec.trial, region="trial")  # user values win
    _apply_structural(trial, spec)  # ...except over slot identity
    user_tags = list(trial.tags)  # capture BEFORE the rebuild — see "tag survival"
    del trial.tags[:]
    trial.tags.extend(_tags(trial, spec, user_tags))
    trial.platform = PLATFORM
    return trial


def _apply_nic_settings(
    nic_settings: common_pb2.NicSettings, rank: RankConfig | None = None
) -> None:
    """Seed the nic defaults and the topology-derived addressing.

    Merging onto the destination rather than CopyFrom-ing a scratch message
    is what lets a field on the server's binding shell that fabricgym never
    names (``qos``, ``ipv6_addressing``, ``packet_capture``) survive
    assembly.

    Everything written here is a seed: it runs before the trial-root user
    merge, so a passthrough write to the same per-rank path overrides it.
    That is what the deleted ``addressing_override`` flag existed to allow,
    and why no guard is needed around the addressing write — writing the
    path IS the override. ``validate_trial``'s gateway/SVI rules are the
    safety that replaces the flag's preflight skip.
    """
    merge_dict(nic_settings, _defaults.NIC_DEFAULTS, region="trial")
    if rank is not None:
        nic_settings.mac_address = _mac_from_ip(rank.host_ip)
        nic_settings.ipv4_addressing.CopyFrom(
            common_pb2.Ipv4Addressing(
                ip_address=rank.host_ip,
                ip_prefix=rank.prefix,
                ip_gateway_address=rank.gw_ip,
            )
        )


def _apply_layer1(layer1: common_pb2.Layer1, rank: RankConfig) -> None:
    """Seed the layer1 defaults and the topology-derived speed.

    The speed is a *seed*, not a computed write: a passthrough value at
    this path overrides it. Safe because a wrong speed drops the link —
    loud — unlike an addressing disagreement, which blackholes silently and
    is caught by validate_trial instead.
    """
    merge_dict(layer1, _defaults.LAYER1_DEFAULTS, region="trial")
    layer1.speed_mode = rank.speed_mode


def _apply_bindings(binding: bind_pb2.Binding, spec: TrialSpec) -> None:
    """Seed the binding shell in place: per-rank addressing, speed, defaults.

    Everything written here is a *seed*: it runs before the user merge and a
    passthrough value overrides it. The chassis location is not — it is
    re-asserted after the merge by ``_apply_structural``.
    """
    ranks = spec.ranks
    n_phy = len(binding.custom_binding.physical_bindings)
    n_nic = len(binding.custom_binding.nic_bindings)
    if n_phy < len(ranks):
        raise RuntimeError(
            f"DSE returned a binding with {n_phy} physical slots but caller "
            f"supplied {len(ranks)} ranks; binding cannot be applied"
        )
    if n_nic < len(ranks):
        raise RuntimeError(
            f"DSE returned a binding with {n_nic} NIC slots but caller "
            f"supplied {len(ranks)} ranks; binding cannot be applied"
        )
    for i, rank in enumerate(ranks):
        _apply_layer1(binding.custom_binding.physical_bindings[i].layer1, rank)
        _apply_nic_settings(binding.custom_binding.nic_bindings[i].nic_settings, rank)


def _apply_structural(trial: dse_pb2.Trial, spec: TrialSpec) -> None:
    """Re-assert the writes a passthrough value must not win, after the merge.

    Only slot identity is here. The chassis address and port say which
    physical port of which chassis a rank runs on: they come from the
    deployed topology, there is no user-expressible alternative, and a trial
    silently aimed at the wrong port is a lab-hardware error rather than a
    wrong parameter — nothing downstream checks it. The seeds
    ``_apply_bindings`` writes (speed, addressing, congestion control) are
    deliberately NOT re-asserted: those are overridable by design.

    A slot can be missing here even though ``_apply_bindings`` found it: a
    passthrough ``null`` clears the whole repeated field. That is
    ``validate_trial``'s to report — it has a message written for exactly
    that input — so this skips the missing slots rather than raising an
    IndexError over them and pre-empting it.
    """
    slots = trial.binding.custom_binding.physical_bindings
    for i, rank in enumerate(spec.ranks):
        if i >= len(slots):
            break
        slots[i].chassis_location.CopyFrom(
            common_pb2.ChassisInfo(address=rank.chassis_ip, port=rank.port_id)
        )


def _tags(trial: dse_pb2.Trial, spec: TrialSpec, user_tags: list[str]) -> list[str]:
    """Provenance tags rebuilt around the user's own labels.

    ``user_tags`` is the merged tag list captured before the rebuild (see
    "Design decision: tag survival through assembly"): TRIAL_DEFAULTS seeds
    ["single"], and a passthrough or --tag write replaces that wholesale —
    repeated-scalar semantics, exactly how the old ``tag:`` field behaved.
    Provenance is read off the assembled proto after the user merge, so the
    tags describe what is actually being sent; a zero-rank trial reports
    proto-zero congestion control, which is what an empty binding means.
    The uuid tag is appended here so no passthrough write can drop it.
    """
    bindings = trial.binding.custom_binding.nic_bindings
    cc = (
        bindings[0].nic_settings.congestion_control
        if bindings
        else common_pb2.NicSettings().congestion_control
    )
    tags = [
        "fabricgym",
        *user_tags,
        f"rdma_message_size:{trial.rocev2.rdma_message_size}",
        f"qps_per_rankpair:{trial.rocev2.qps_per_rankpair}",
        f"pfc:{cc.pfc.enabled}",
        # Multi-priority PFC is a capability of this plan; joining the whole
        # list instead of just priorities[0] keeps provenance from silently
        # dropping every priority past the first. At the all-defaults
        # operating point priorities is the single-element [3] NIC_DEFAULTS
        # writes, so this renders exactly "pfc_priority:3" — no trailing
        # separator.
        f"pfc_priority:{','.join(str(p) for p in cc.pfc.priorities)}",
        f"dcqcn:{cc.dcqcn_rate_control.enabled}",
    ]
    if cc.dcqcn_rate_control.enabled:
        rc = cc.dcqcn_rate_control
        tags.append(f"dcqcn_rate_increment_interval:{rc.rate_increment_interval}")
        tags.append(f"dcqcn_additive_increase:{rc.additive_rate_increment}")
        tags.append(f"dcqcn_hyper_increase:{rc.hyper_rate_increment}")
    if spec.uuid_str:
        tags.append(f"uuid:{spec.uuid_str}")
    return tags


def build_infrastructure_profile(
    infra: dse_infra_pb2.Infrastructure,
) -> profiles_pb2.InfraProfile:
    return profiles_pb2.InfraProfile(infrastructure=infra)
