"""First-class validation: lab safety now that the params surface is a
transparent passthrough over the vendor schema.

Four entry points, one responsibility:

- ``validate_rank_plan`` — pre-flight of the DSE rank plan against
  fabric-declared addressing. fabricgym's DeployedTopology carries
  `addressing` (DeclaredAddressing) on L2-only platforms when the fabric
  declares link IPs and/or an SVI gateway. The plan is validated BEFORE
  anything reaches DSE, so a mismatch fails with a per-port diff instead of
  dying mid-run on unanswered gateway ARP. Tiers: declared links -> exact
  per-port match (an undeclared port is an error, not a pass); only SVIs ->
  subnet/prefix/gateway consistency; nothing declared -> free (synthetic
  scheme untouched). VLAN<->SVI coherence is ``validate_trial``'s, read off
  the assembled NIC rather than off a friendly field that no longer exists.

- ``validate_params`` — the one check that must run before ``CreateBinding``
  and so cannot read an assembled proto: rank-count divisibility, whose
  divisor is the infrastructure passthrough's npu_count. Everything else it
  used to check moved down to ``validate_trial``.

- ``validate_infrastructure`` — the vendor sweep over the assembled
  Infrastructure. It needs its own entry point because Infrastructure is
  not part of the Trial: it rides the CreateBinding request, so
  ``validate_trial`` cannot reach it however thorough it gets.

- ``validate_trial`` — the same idea one layer down, on the *assembled*
  proto. The ownership fence enforced its rules by provenance: any write
  into a fabricgym-computed region was an error, whatever the value.
  Reading the assembled value instead catches a bad value from any source
  — including a topology-derived one the fence trusted — and permits an
  override that happens to be correct. That trades deny-by-default for
  allow-by-default, so this is the mitigation: a rule here is lab safety,
  not bookkeeping.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Callable, Iterable
from copy import deepcopy
from typing import TYPE_CHECKING

import structlog
from fabricgym.fabric import DeclaredAddressing, DeclaredSvi
from fabricgym.workloads import WorkloadEndpoint
from google.protobuf.message import Message
from keysight_dse_models import bind_pb2, common_pb2, dse_infra_pb2, dse_pb2
from keysight_dse_models.proto_option_validator import ProtoOptionValidator

from ._trial import RankConfig, npu_count_arms, npu_count_source

if TYPE_CHECKING:
    from ._params import KaiDcbParams

_log = structlog.get_logger(__name__)

_HINT = (
    "The fabric declares addressing; the DSE port plan must line up with it. "
    "Fix the fabric's declared IPs (addressing.links / the l2 block's svi_ip) "
    "or run against a fabric that declares none to keep plugin-assigned IPs."
)


def validate_rank_plan(
    ranks: list[RankConfig],
    eps: list[WorkloadEndpoint],
    addressing: DeclaredAddressing | None,
) -> None:
    """Raise ValueError when the rank plan contradicts the declared view.

    Addressing only. VLAN<->SVI coherence used to be checked here from the
    ``vlan_id`` friendly field; it now lives in ``validate_trial``, read off
    the assembled NIC. Threading ``vlan_id=None`` on instead would have
    false-positived "untagged" against every tagged fabric for a user who
    sets VLAN through the passthrough, which is now the only way to set it.
    """
    if addressing is None:
        return
    if addressing.links:
        _validate_exact(ranks, eps, addressing)
    elif addressing.svis:
        _validate_svi_only(ranks, eps, addressing.svis)


def _source(ep: WorkloadEndpoint) -> str:
    # Mirrors _ranks_from_endpoints: fabric_ip present -> topology-derived,
    # else the synthetic fallback assigned the address.
    return "topology" if ep.fabric_ip else "synthetic"


def _svi_containing(svis: list[DeclaredSvi], ip: str) -> DeclaredSvi | None:
    addr = ipaddress.ip_address(ip)
    for svi in svis:
        if addr in svi.subnet():
            return svi
    return None


def _validate_exact(
    ranks: list[RankConfig], eps: list[WorkloadEndpoint], addressing: DeclaredAddressing
) -> None:
    rows: list[str] = []
    mismatches = 0
    for rank, ep in zip(ranks, eps, strict=True):
        planned = f"{rank.host_ip}/{rank.prefix} ({_source(ep)})"
        declared = addressing.link_for(ep.name, ep.port_id)
        if declared is None:
            verdict, declared_str = "NOT DECLARED", "-"
            mismatches += 1
        elif (rank.host_ip, rank.prefix) != (declared.ip, declared.prefix_len):
            verdict, declared_str = "MISMATCH", f"{declared.ip}/{declared.prefix_len}"
            mismatches += 1
        else:
            verdict, declared_str = "ok", f"{declared.ip}/{declared.prefix_len}"
        rows.append(
            f"  {rank.rank_id:<4} {ep.name + ' / ' + ep.port_id:<18} "
            f"{planned:<30} {declared_str:<18} {verdict}"
        )
    gw_problems: list[str] = []
    for rank, ep in zip(ranks, eps, strict=True):
        svi = _svi_containing(addressing.svis, rank.gw_ip) if addressing.svis else None
        if addressing.svis and (svi is None or rank.gw_ip != svi.ip):
            gw_problems.append(
                f"  rank {rank.rank_id} {ep.name}/{ep.port_id}: planned gateway "
                f"{rank.gw_ip} ({_source(ep)}) is not a declared SVI address"
            )
    if mismatches or gw_problems:
        header = (
            f"keysight.kaidcb pre-flight: DSE port plan does not match the "
            f"fabric's declared addressing ({mismatches} of {len(ranks)} ports differ)\n"
            f"  rank node / port        planned (source)               declared           verdict\n"
        )
        raise ValueError(header + "\n".join(rows + gw_problems) + "\n" + _HINT)


def _validate_svi_only(
    ranks: list[RankConfig],
    eps: list[WorkloadEndpoint],
    svis: list[DeclaredSvi],
) -> None:
    problems: list[str] = []
    for rank, ep in zip(ranks, eps, strict=True):
        where = f"rank {rank.rank_id} {ep.name}/{ep.port_id}"
        svi = _svi_containing(svis, rank.host_ip)
        if svi is None:
            subnets = ", ".join(str(s.subnet()) for s in svis)
            problems.append(
                f"  {where}: host_ip {rank.host_ip} ({_source(ep)}) is outside "
                f"every declared SVI subnet ({subnets})"
            )
            continue
        if rank.prefix != svi.prefix_len:
            problems.append(f"  {where}: prefix /{rank.prefix} != SVI /{svi.prefix_len}")
        if rank.gw_ip != svi.ip:
            problems.append(f"  {where}: gateway {rank.gw_ip} != SVI address {svi.ip}")
    if problems:
        raise ValueError(
            "keysight.kaidcb pre-flight: DSE port plan is inconsistent with "
            "the fabric's declared SVI gateway\n" + "\n".join(problems) + "\n" + _HINT
        )


_COMMON_MTUS = frozenset({1500, 4500, 9000, 9216})


def validate_params(params: KaiDcbParams, *, endpoints: list[WorkloadEndpoint]) -> None:
    """The one pre-flight check that cannot wait for an assembled proto.

    Everything else this function used to do — the PFC/DSCP, VLAN-priority,
    DCQCN/ECN and MTU rules — reads better off the assembled Trial, where a
    topology-derived value gets checked too and a correct override is
    allowed, so those are ``validate_trial`` rules now. What is left is
    rank-count divisibility, which must run before ``CreateBinding``: the
    host count is a *derivation* from it, so by the time a Trial exists the
    bad division has already happened.

    The count is read from the infrastructure passthrough via
    ``npu_count_source`` — the same reader ``prepare_trial`` uses for the
    division itself, deliberately, so this cannot validate one number while
    the RPC divides by another. That is what closes the gap the old
    ``params.npu_per_host`` read left open: a user who set
    ``infrastructure.host.generic.npu_count`` directly was checked against
    the friendly field's unset default of 1 and so was never checked at all.

    Takes the endpoint list rather than a bare count so the message can name
    the offending endpoints, not just the numbers — that is the whole point
    of it living here rather than in ``prepare_trial``, which only ever sees
    counts. ``prepare_trial``'s own check stays as a library-caller backstop.
    """
    arm, npu_per_host = npu_count_source(params.infrastructure)
    if len(endpoints) % npu_per_host:
        names = ", ".join(f"{ep.name}/{ep.port_id}" for ep in endpoints)
        raise ValueError(
            "keysight.kaidcb: params are internally inconsistent\n"
            f"  - {len(endpoints)} endpoints ({names}) is not divisible by "
            f"infrastructure.host.{arm}.npu_count={npu_per_host}; each host "
            "must contribute the same number of ranks."
        )


#: RoCEv2 WRITE header bytes riding under the IB MTU: IPv4 20 + UDP 8 +
#: BTH 12 + RETH 16 + ICRC 4. An ``ethernet_mtu`` carries this much overhead
#: before any IB payload fits.
_ROCEV2_WRITE_OVERHEAD = 20 + 8 + 12 + 16 + 4

#: The smallest IBTA MTU worth running a RoCE trial at. Below this the tiers
#: (256, 512) exist in the spec but describe no fabric anyone measures.
_MIN_USABLE_IB_MTU = 1024

#: Derived rather than typed, so the floor moves if the tier above ever does.
#: This used to be a flat 1500, inherited from the pre-passthrough validation
#: and justified in the error text as "RoCE needs a jumbo-capable MTU" — which
#: 1500, the standard Ethernet MTU, is precisely not. The mismatch was not
#: cosmetic: it made IB MTU 1024 unreachable, and that is a legitimate IBTA
#: tier the RoCE sweep varies on purpose. The rule's actual job is catching a
#: nonsense MTU like the vendor's own floor of 68, and that job is done well
#: below 1500. An unusual-but-legal value still warns via _COMMON_MTUS.
_MTU_MIN = _MIN_USABLE_IB_MTU + _ROCEV2_WRITE_OVERHEAD
_MTU_MAX = 9216


def _vendor_problems(message: Message) -> list[str]:
    """The vendor's own declared constraints — min/max/regex/ipv4/ipv6/MAC —
    read off the proto field options rather than re-transcribed here, which
    would reintroduce the gap-by-transcription this change removes.

    On a COPY, and this is not optional. ProtoOptionValidator mutates what it
    validates: for any field sitting at its proto3 zero it calls
    setattr(parent, field.name, parsed_default), filling in the option's
    declared default. Handing it the real message would rewrite the wire
    content from a function named "validate" — silently, across every unset
    field. That same defaulting is why it cannot see a bad value that happens
    to BE the proto3 zero; rules that need to catch one of those (iterations,
    ethernet_mtu) read the real message below.
    """
    return [f"{err}" for err in ProtoOptionValidator().validate(deepcopy(message))]


def validate_infrastructure(infra: dse_infra_pb2.Infrastructure) -> None:
    """Vendor-declared constraints on the assembled Infrastructure.

    Separate from ``validate_trial`` because the message is: Infrastructure
    is not a field of Trial, it rides the CreateBinding request. Without this
    the whole ``infrastructure:`` passthrough — already open at npu_count,
    opening further as the surface does — reaches the server with nothing
    checking it at all, so e.g. a switch_radix past the vendor's declared
    maximum is only discovered by the run producing a wrong ideal baseline.
    """
    problems = _vendor_problems(infra)

    arm = infra.host.WhichOneof("host_type")
    if arm is None:
        # The ownership fence caught this as a *terminal ancestor* write: a
        # `null` at host reached the owned host.count below it. Value
        # validation has no provenance to reason from, so it checks the
        # assembled shape instead — and has to, because host.count is
        # written after the merge and would otherwise be the only thing left
        # on a cleared host.
        problems.append(
            "infrastructure.host selects no host_type arm. A passthrough "
            "`host: null` clears the whole message, and the derived host.count "
            "written after it does not restore one — the server gets a host "
            f"with a count and no shape. Set one of {'/'.join(npu_count_arms())}."
        )
    elif arm not in npu_count_arms():
        # zionex today: the only host_type arm with no npu_count field. The
        # rank-count division needs a number, and guessing 1 for a host that
        # declares none would silently produce a wrong host.count from a
        # legitimate arm choice. Named here rather than in npu_count_of so
        # the message can say which arms do work.
        problems.append(
            f"infrastructure.host selects the {arm!r} arm, which declares no "
            f"npu_count — but the host count is derived by dividing the rank "
            f"count by it. npu_count is only readable from the "
            f"{'/'.join(npu_count_arms())} arms."
        )

    if problems:
        raise ValueError(
            "keysight.kaidcb: the assembled infrastructure is invalid:\n"
            + "\n".join(f"  {p}" for p in problems)
        )


def _check_addressing_is_per_rank(
    nic_bindings: Iterable[bind_pb2.NicBinding], n_ranks: int, problems: list[str]
) -> None:
    """Two ranks must not share an IPv4 address or a MAC.

    The motivating shape is ``helpers.for_all_ranks``: it fans **one**
    fragment to **every** slot, which is exactly right for MTU, DSCP, PFC and
    congestion control — and exactly wrong for addressing. Writing
    ``for_all_ranks(n, nic={"ipv4_addressing": ...})`` gives every rank the
    same IP and the same MAC, and nothing else in this module would notice:
    the SVI rules check each slot in isolation, so N identical in-subnet
    addresses pass every one of them.

    Two properties worth being explicit about, because they cut in opposite
    directions.

    It is a pure **by-value** check, so it needs no declared addressing and
    still fires on a fabric that declares nothing — precisely the
    configuration where every other addressing rule here goes quiet. That is
    what makes it worth having.

    But by-value also means there is no shape that expresses "I meant this":
    per-rank slots written out longhand with identical values are rejected
    too. So this rule **removes a capability** the deleted
    ``addressing_override`` flag documented as supported — deliberately
    uniform addressing for L2-only trials, where the addresses are synthetic
    MAC seeds and sharing them is harmless. That trade is deliberate (a
    genuine L2-only trial that simply omits addressing is skipped by this
    rule and still works, and the fanned-uniform write is the likeliest way
    a ``for_all_ranks`` addressing write goes wrong silently), but it is a
    trade, and the error message must not pretend otherwise by prescribing a
    remedy that cannot apply.
    """
    for field, values in (
        ("ipv4_addressing.ip_address", _slot_values(nic_bindings, n_ranks, _ip_of)),
        ("mac_address", _slot_values(nic_bindings, n_ranks, _mac_of)),
    ):
        seen: dict[str, list[int]] = {}
        for index, value in values:
            seen.setdefault(value, []).append(index)
        for value, indices in seen.items():
            if len(indices) > 1:
                problems.append(
                    f"trial.binding.custom_binding.nic_bindings{indices} all "
                    f"carry {field}={value}. Ranks must not share an address. "
                    "The usual cause is for_all_ranks, which fans one fragment "
                    "to every slot — right for MTU, DSCP and congestion "
                    "control, but it cannot express addressing at all. Give "
                    "each slot its own value, or omit addressing entirely and "
                    "let the topology-derived seed assign one address per "
                    "rank. Note that this check is by value: if you meant "
                    "every rank to share an address, that is not expressible "
                    "here — writing the slots out longhand with the same "
                    "value is rejected too."
                )


def _slot_values(
    nic_bindings: Iterable[bind_pb2.NicBinding],
    n_ranks: int,
    read: Callable[[common_pb2.NicSettings], str],
) -> list[tuple[int, str]]:
    """(index, value) for every live slot whose ``read`` returns a value.

    Same live-slot rule as validate_trial's own loop: a shell slot past the
    rank count that nobody wrote sits at proto zeros and is not a duplicate
    of anything. Empty values are skipped rather than compared — several
    unset slots are not "sharing" an address.
    """
    out: list[tuple[int, str]] = []
    for index, binding in enumerate(nic_bindings):
        if index >= n_ranks and binding.ByteSize() == 0:
            continue
        value = read(binding.nic_settings)
        if value:
            out.append((index, value))
    return out


def _slot_path(indices: list[int]) -> str:
    """The ``nic_settings`` path a per-slot problem is reported against.

    A single index renders exactly as the per-slot path always did, so a
    one-slot problem reads unchanged; several render as one collapsed line
    naming every offending slot, matching the ``nic_bindings[0, 1]`` style
    ``_check_addressing_is_per_rank`` already uses.
    """
    return f"trial.binding.custom_binding.nic_bindings{indices}.nic_settings"


def _ip_of(nic: common_pb2.NicSettings) -> str:
    return str(nic.ipv4_addressing.ip_address) if nic.HasField("ipv4_addressing") else ""


def _mac_of(nic: common_pb2.NicSettings) -> str:
    return str(nic.mac_address)


def validate_trial(
    trial: dse_pb2.Trial,
    *,
    svis: list[DeclaredSvi],
    uuid_str: str,
    n_ranks: int,
) -> None:
    """Coherence checks on the assembled Trial, by value.

    Runs after assembly and before the configure RPC. Value-based rather
    than provenance-based: a gateway outside every declared SVI is an error
    whoever wrote it, and a correct override is permitted. That is a
    deliberate trade of deny-by-default for allow-by-default — this
    function is the mitigation, so a rule added here is lab safety, not
    bookkeeping. ``n_ranks`` is the caller's rank count; it exists for the
    slot-count rule, because a passthrough null clears a repeated field
    wholesale and a trial with fewer binding slots than ranks must not
    reach the wire.
    """
    problems: list[str] = _vendor_problems(trial)
    # Real risks fabricgym cannot adjudicate from here — emitted after the
    # raise below, so a trial that is already failing does not bury its own
    # error under advisories. Mirrors validate_params' warning section.
    divergences: list[tuple[str, str, int, int]] = []
    unusual_mtu: tuple[str, int] | None = None

    if uuid_str and not any(t == f"uuid:{uuid_str}" for t in trial.tags):
        problems.append(
            f"trial.tags no longer carries 'uuid:{uuid_str}' — by-id job "
            "control finds a trial by that tag. Tags is a repeated scalar, so "
            "a passthrough write replaces the list wholesale; append to it "
            "instead of replacing it."
        )

    # Both oneofs are read by which arm is set rather than by enumerating the
    # wrong siblings: a vendor wheel that adds an arm is covered without a
    # code change, and "no arm set at all" — which no sibling list can name —
    # becomes an error instead of surfacing later as some unrelated symptom.
    app_config = trial.WhichOneof("app_config")
    if app_config != "kccb":
        problems.append(
            f"trial's app_config oneof selects {app_config!r}, not 'kccb'. "
            "That oneof selects the trial model and therefore the results "
            "shape; the kaidcb definition parses 'kccb' only, and the other "
            "arms are future sibling definitions."
        )

    transport = trial.WhichOneof("transport")
    if transport != "rocev2":
        problems.append(
            f"trial's transport oneof selects {transport!r}, not 'rocev2'. "
            "Setting a sibling arm switches the oneof and discards the whole "
            "rocev2 block with it — rdma_message_size, qps_per_rankpair and "
            "the rest of the defaults go to their proto zeros, so a different "
            "workload runs than the one that was asked for."
        )

    custom = trial.binding.custom_binding
    for field_name, slots in (
        ("nic_bindings", custom.nic_bindings),
        ("physical_bindings", custom.physical_bindings),
    ):
        if len(slots) < n_ranks:
            problems.append(
                f"trial.binding.custom_binding.{field_name} has {len(slots)} "
                f"slot(s) for {n_ranks} ranks. A null in the passthrough "
                "clears the whole repeated field — structural identity and "
                "seeds included; write per-slot mappings (or null entries to "
                "skip slots) instead."
            )

    bench = trial.kccb.benchmark
    if bench.iterations < 1:
        # The vendor declares min=1 and cannot enforce it here: the sweep
        # above fills any field sitting at its proto3 zero with the declared
        # default before checking, so iterations=0 reads back as 1 there and
        # passes. _apply_benchmark's own `iteration < 1` raise covers this
        # today but dies with the friendly fields, so the rule lands here.
        problems.append(
            f"trial.kccb.benchmark.iterations={bench.iterations} must be >= 1; "
            "a trial that runs each size zero times produces no results."
        )
    if bench.HasField("datasize"):
        d = bench.datasize
        if d.start <= 0 or d.end < d.start or d.step < 2:
            problems.append(
                f"trial.kccb.benchmark.datasize start={d.start} step={d.step} "
                f"end={d.end} is not a valid geometric sweep (needs start > 0, "
                "end >= start, step >= 2)."
            )

    # One fan-out mistake is one mistake, not N. ``helpers.for_all_ranks``
    # writes the same fragment into every slot, so a per-slot rule that
    # reports per slot turns ``for_all_ranks(32, nic=helpers.dscp(0))`` into
    # 32 byte-identical lines — 64 when two rules trip — and the wall buries
    # any rule that fired only once. Problems are collected by message here
    # and emitted once with the slot list, the way
    # ``_check_addressing_is_per_rank`` already reports
    # ``nic_bindings[0, 1] all carry ...``. The key is the message *tail* —
    # everything after the slot path — so two slots collapse only when the
    # rule AND its interpolated values are identical; two ranks with two
    # different bad addresses still report separately, which is right,
    # because that is two mistakes. The MTU warning below was deduped to the
    # first offending NIC when it was written; the errors were not, because
    # every rule was reviewed against a two-rank fixture where the wall is
    # two lines.
    slot_problems: dict[str, list[int]] = {}
    # Arm name -> the seeded slots carrying it, for the ipv6 advisory below.
    unhandled_addressing: dict[str, list[int]] = {}

    def report(index: int, tail: str) -> None:
        slot_problems.setdefault(tail, []).append(index)

    for index, nic_binding in enumerate(custom.nic_bindings):
        # Skip the inert surplus, and discriminate on content rather than on
        # index. A server may hand back a shell with more slots than the
        # caller has ranks; _apply_bindings never writes into the surplus, so
        # it sits at proto zeros and reading it would report ethernet_mtu=0 on
        # a slot that carries no traffic. But a surplus slot is not
        # necessarily empty: merge_dict GROWS a repeated message field, so a
        # passthrough can write a slot past n_ranks — and skipping by index
        # would hand that slot a free pass through every rule below, which is
        # exactly the bypass this function exists to prevent.
        if index >= n_ranks and nic_binding.ByteSize() == 0:
            continue
        nic = nic_binding.nic_settings
        where = _slot_path([index])

        if nic.ethernet_mtu not in _COMMON_MTUS and not unusual_mtu:
            # Warning, not an error, and logged once for the first offending
            # NIC rather than per rank: the band below accepts values like
            # 3000 that no ordinary fabric carries, and an MTU the switch does
            # not also carry is the documented total blackhole. Relocated from
            # validate_params, which used to read the ethernet_mtu friendly
            # field; reading the assembled NIC catches a passthrough write too.
            unusual_mtu = (where, nic.ethernet_mtu)

        if not _MTU_MIN <= nic.ethernet_mtu <= _MTU_MAX:
            report(
                index,
                f".ethernet_mtu={nic.ethernet_mtu} is outside "
                f"{_MTU_MIN}-{_MTU_MAX}; below that it cannot carry the "
                f"smallest IB MTU worth measuring ({_MIN_USABLE_IB_MTU} plus "
                f"{_ROCEV2_WRITE_OVERHEAD} bytes of RoCEv2 WRITE headers), and "
                "above it no NIC in this lab carries. (This band is "
                "fabricgym's opinion; the vendor's own 68-14000 is enforced "
                "above.)",
            )

        cc = nic.congestion_control
        pfc = cc.pfc
        roce = nic.roce_transport_settings
        dscp = roce.data_dscp
        if pfc.enabled and dscp == 0:
            report(
                index,
                f": PFC is enabled on priorities "
                f"{list(pfc.priorities)} but data_dscp=0. DSCP 0 is the "
                "default class; a lossless priority marked 0 is the "
                "misconfiguration that presents as ACK timeouts.",
            )

        if pfc.enabled and not pfc.priorities:
            report(
                index,
                ".congestion_control.pfc is enabled with an empty "
                "priorities list, so it pauses nothing. PFC operates per "
                "802.1p priority; name the lossless priority the fabric "
                "protects.",
            )

        # The 'dscp:' friendly field wrote all three of these from one value,
        # which is what kept them coherent; the passthrough can set them
        # independently. Only checked with PFC on, because that is when the
        # marking selects a lossless queue: ACKs and NACKs marked into a
        # different class than the data they acknowledge are dropped under
        # the congestion the lossless class exists to survive, and the run
        # dies on ACK timeouts.
        for name, value in (("ack_dscp", roce.ack_dscp), ("nack_dscp", roce.nack_dscp)):
            if value == dscp:
                continue
            if pfc.enabled:
                report(
                    index,
                    f".roce_transport_settings.{name}={value} does "
                    f"not match data_dscp={dscp} while PFC is enabled. "
                    "fabricgym cannot know whether the switch maps both "
                    "markings into the same lossless queue; mark them "
                    "alike unless the fabric is known to.",
                )
            else:
                # A warning, not an error: with PFC off there is no lossless
                # queue for the marking to select, so the ACK-timeout failure
                # above cannot occur and a hard fail would be tidiness. But
                # PFC-off-with-DCQCN-on is a legitimate, common RoCEv2 mode
                # in which drops do happen, and ACKs marked into an unmanaged
                # class — no ECN marking, different buffer, different
                # scheduling weight — are a plausible cause of inflated
                # retransmits at reduced goodput. That is a soft failure, and
                # a hard one to attribute, against this project's primary
                # anomaly signal.
                divergences.append((where, name, value, dscp))

        if cc.dcqcn_rate_control.enabled and cc.ecn.data_ecn_bits == common_pb2.ECN_DISABLED:
            report(
                index,
                ".congestion_control: DCQCN is enabled but "
                "ecn.data_ecn_bits is ECN_DISABLED. DCQCN reacts to CNPs, "
                "which are only generated for ECN-capable data — use "
                "ECN_ECT0 or ECN_ECT1.",
            )

        if nic.vlan.vlan_tags and not nic.vlan.enabled:
            # Not a harmless leftover. IxNetwork creates a .vlan protocol
            # element whenever vlan_tags is non-empty, regardless of the
            # enabled flag, and that element flips its IPv4-interface-up check
            # to require successful gateway ARP — which an L2-only trial with
            # a synthetic gateway can never satisfy. _apply_nic_settings
            # guarded this by only populating tags when a VLAN id was set;
            # that guard goes away with the friendly fields.
            report(
                index,
                f".vlan carries "
                f"{len(nic.vlan.vlan_tags)} tag(s) but enabled=false. A "
                "non-empty vlan_tags creates a VLAN element on the port "
                "whatever the flag says, and that element requires gateway "
                "ARP to succeed before the interface comes up — clear the "
                "tags or enable the VLAN.",
            )

        if pfc.enabled and nic.vlan.enabled:
            for tag in nic.vlan.vlan_tags:
                if tag.priority not in set(pfc.priorities):
                    report(
                        index,
                        f".vlan.vlan_tags: vlan_priority="
                        f"{tag.priority} is not in pfc priorities "
                        f"{list(pfc.priorities)}. PFC pauses per priority, so "
                        "tagged traffic outside the lossless set is not paused.",
                    )

        # The ip_addressing oneof is the only oneof in the assembled trial
        # with no arm rule, and emptying it silences five rules at once:
        # every addressing rule below reads ``ipv4_addressing``, so if no
        # ipv4_addressing is set they all go quiet together — gateway-in-SVI,
        # address-in-SVI, both VLAN/SVI rules, and the duplicate-*address*
        # half of the duplicate-addressing check, which reads the same field.
        # (The duplicate-MAC half still fires: the MAC is a sibling field and
        # survives. There is no prefix rule here to silence — the prefix
        # check is ``validate_rank_plan``'s, reads topology-derived
        # RankConfigs rather than the assembled NIC, and is unaffected by
        # anything written to this oneof.)
        #
        # Two shapes reach it, and both are things the surface teaches.
        # ``nic={"ipv4_addressing": None}`` is the documented clear idiom
        # (``merge_dict`` and ``helpers.vlan`` both teach ``null`` as how you
        # clear a field) and leaves the oneof unset;
        # ``nic={"ipv6_addressing": {}}`` selects the sibling arm, because an
        # empty mapping calls ``SetInParent`` and on a oneof member that
        # switches the oneof. Either drops the topology-derived address,
        # prefix and gateway from every rank while the MAC survives, and the
        # trial would otherwise validate clean against a declared SVI — the
        # "blackholes like an MTU mismatch" failure this module exists to
        # catch, reached by clearing the field the rules read instead of by
        # writing a wrong value into it.
        #
        # Only for the seeded slots. ``_apply_nic_settings`` always writes
        # ipv4_addressing for a rank, so a non-ipv4 arm on one of those can
        # only be a user write — no false positives. A surplus slot past the
        # rank count was never seeded, so "cleared" would be untrue there.
        if index < n_ranks:
            addressing_arm = nic.WhichOneof("ip_addressing")
            if addressing_arm is None:
                report(
                    index,
                    " has no ip_addressing arm set. The topology-derived "
                    "ipv4_addressing seed was cleared, so this rank reaches "
                    "the wire with a MAC and no address, prefix or gateway at "
                    "all — and every addressing rule here reads "
                    "ipv4_addressing, so clearing it silences them rather "
                    "than tripping them. Write the addressing you meant, or "
                    "omit it and let the topology-derived seed stand.",
                )
            elif addressing_arm != "ipv4_addressing":
                unhandled_addressing.setdefault(addressing_arm, []).append(index)

        if svis and nic.HasField("ipv4_addressing"):
            gateway = nic.ipv4_addressing.ip_gateway_address
            if gateway and _svi_containing(svis, gateway) is None:
                report(
                    index,
                    f".ipv4_addressing.ip_gateway_address={gateway} is "
                    "not inside any declared fabric SVI. A gateway that "
                    "disagrees with the SVI blackholes the trial with the same "
                    "symptom as an MTU mismatch.",
                )
            address = nic.ipv4_addressing.ip_address
            svi = _svi_containing(svis, address) if address else None
            if address and svi is None:
                # The gateway check above never covered this: a host address
                # outside every declared subnet cannot be reached by the SVI
                # that is supposed to route it. It also un-shadows the VLAN
                # rules below — an out-of-subnet address used to make
                # _svi_containing return None, which skipped them silently, so
                # one wrong value disabled another rule.
                subnets = ", ".join(str(declared.subnet()) for declared in svis)
                report(
                    index,
                    f".ipv4_addressing.ip_address={address} is outside "
                    f"every declared fabric SVI subnet ({subnets}). The SVI "
                    "that is meant to route this rank cannot reach it, and the "
                    "trial blackholes with the same symptom as an MTU mismatch.",
                )
            if svi is not None:
                # Tier-2 VLAN coherence, relocated from the rank-plan
                # pre-flight: its old input was the vlan_id friendly field.
                if nic.vlan.enabled != svi.tagged:
                    kind = "tagged" if svi.tagged else "untagged"
                    report(
                        index,
                        f".vlan.enabled={nic.vlan.enabled} but the "
                        f"declared VLAN {svi.vlan} is {kind}.",
                    )
                elif nic.vlan.enabled and not any(
                    t.vlan_id == svi.vlan for t in nic.vlan.vlan_tags
                ):
                    report(
                        index,
                        f".vlan.vlan_tags carries no tag matching the declared VLAN {svi.vlan}.",
                    )

    problems.extend(f"{_slot_path(indices)}{tail}" for tail, indices in slot_problems.items())

    _check_addressing_is_per_rank(custom.nic_bindings, n_ranks, problems)

    if problems:
        raise ValueError(
            "keysight.kaidcb: the assembled trial is incoherent:\n"
            + "\n".join(f"  {p}" for p in problems)
        )

    if unusual_mtu is not None:
        _log.warning(
            "kaidcb_unusual_mtu",
            where=unusual_mtu[0],
            ethernet_mtu=unusual_mtu[1],
            hint=(
                "an MTU the switch does not also carry produces a total "
                "blackhole whose only symptom is 'Max retries waiting for ACK'"
            ),
        )

    for arm, indices in unhandled_addressing.items():
        # Silence about IPv6 is an accepted gap; silence about the IPv4 rules
        # disappearing is not. Selecting a sibling arm removes the
        # topology-derived IPv4 addressing AND every rule that reads it, so
        # this says which rank slots stopped being checked rather than
        # letting the trial look validated.
        _log.warning(
            "kaidcb_unvalidated_ip_addressing",
            where=_slot_path(indices),
            arm=arm,
            hint=(
                f"the ip_addressing oneof selects {arm}, which discards the "
                "topology-derived ipv4_addressing seed — no fabricgym "
                "addressing rule covers this arm, so the gateway-in-SVI, "
                "address-in-SVI, both VLAN/SVI and duplicate-address checks "
                "do not run on these ranks (the duplicate-MAC check still "
                "does; the prefix check is validate_rank_plan's and is "
                "unaffected)"
            ),
        )

    for where, name, value, data_dscp in divergences:
        _log.warning(
            "kaidcb_ack_dscp_divergence",
            where=where,
            field=name,
            value=value,
            data_dscp=data_dscp,
            hint=(
                "PFC is off, so this cannot starve a lossless queue — but "
                "under ECN-only rate control ACKs marked into an unmanaged "
                "class share a buffer and scheduling weight with best-effort "
                "traffic, which shows up as inflated Frames ReTx at reduced "
                "goodput rather than as an error"
            ),
        )
