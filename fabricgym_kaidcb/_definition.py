"""The kaidcb workload definition: what core registers, wheel-free.

The ``fabricgym.workloads`` entry point loads this without the Keysight DSE
packages, so users discover kaidcb on a base install. The runner itself
(``_runner``) needs them: ``preflight`` raises the install hint
(``_dse_available.require_dse``) before ``fabricgym run`` deploys anything,
and ``runner_factory`` raises it again for API callers that build the runner
themselves.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fabricgym.workloads import (
    ArtifactSpec,
    CdfSpec,
    ChartSpec,
    DiffSpec,
    Drive,
    GroupedBarSpec,
    HeatmapSpec,
    ParamOverride,
    ScatterSpec,
    SiteSettings,
    WorkloadCapability,
    WorkloadCategory,
    WorkloadDefinition,
    WorkloadParam,
)

from fabricgym_kaidcb._dse_available import dse_available, require_dse
from fabricgym_kaidcb._site import KaidcbSiteSettings

if TYPE_CHECKING:
    from fabricgym.workloads import RuntimeContext, WorkloadRunner


def _vendor_choices() -> tuple[list[str] | None, list[str] | None]:
    """The collective and speed-mode choices the installed DSE models define.

    Without the DSE packages there is no vendor schema to list: both are None,
    so the flags take any value and the capability claims every collective
    subtype -- a run then stops at ``preflight`` with the install hint,
    rather than at a choices error that hides the real cause.
    """
    if not dse_available():
        return None, None
    from fabricgym_kaidcb._aliases import collective_choices, speed_mode_choices

    return collective_choices(), speed_mode_choices()


_COLLECTIVES, _SPEED_MODES = _vendor_choices()


def _runner_factory(ctx: RuntimeContext) -> WorkloadRunner:
    require_dse()
    from fabricgym_kaidcb._runner import KaiDcbRunner

    return KaiDcbRunner(
        artifacts_dir=ctx.artifacts_dir,
        plugin_dir=ctx.plugin_dir,
        progress_emit=ctx.progress,
    )


_KAIDCB_CHARTS: list[ChartSpec] = [
    CdfSpec(
        title="Per-QP latency CDF",
        source_key="qp",
        columns=["Min latency (ns)", "Avg latency (ns)", "Max latency (ns)"],
        x_axis="Latency (ns)",
        x_scale="log",
    ),
    HeatmapSpec(
        title="Per-QP-pair retransmissions",
        source_key="qp",
        row="Source Rank",
        col="Destination Rank",
        value="Frames ReTx",
        agg="sum",
        colorscale="Reds",
    ),
    ScatterSpec(
        title="CNP Tx vs NACK Rx (marker size = ECN-CE Rx)",
        source_key="qp",
        x="CNP Tx",
        y="NACK Rx",
        size="ECN CE Rx",
        label_template="rank {Source Rank} → {Destination Rank}",
    ),
    GroupedBarSpec(
        title="Per-chassis-port frame counts",
        source_key="port",
        x="Chassis Port",
        ys=["Frames Tx", "Frames Rx"],
    ),
]


_KAIDCB_EXTRA_GROUPINGS = {
    "data-size": "Data size (B)",
    "collective": "Collective",
}

_KAIDCB_DIFFS = [
    DiffSpec(
        source_key="qp",
        group_by=["Source Rank", "Destination Rank"],
        metrics=["Frames ReTx", "CNP Tx", "NACK Rx", "ECN CE Rx"],
        label_template="rank {Source Rank} → {Destination Rank}",
        extra_groupings=_KAIDCB_EXTRA_GROUPINGS,
    ),
    DiffSpec(
        source_key="port",
        group_by=["Chassis Port"],
        metrics=["Frames Tx", "Frames Rx", "Pause Frames Rx", "CRC Errors"],
        label_template="{Chassis Port}",
        extra_groupings=_KAIDCB_EXTRA_GROUPINGS,
    ),
]


workload_definition = WorkloadDefinition(
    vendor="keysight",
    name="kaidcb",
    description="Keysight DSE collective benchmark via direct gRPC (KAI DCBuilder)",
    # Sizes come from --sizes (or a params module), which DSE expands; the
    # shared --message-sizes would be accepted and silently ignored. Hiding it
    # also tells core this workload owns its sizes, so the run is named from
    # the sizes the trial actually swept.
    shared_overrides={"message_sizes": ParamOverride(hidden=True)},
    provides=[
        WorkloadCapability(
            category=WorkloadCategory.COLLECTIVE,
            subtypes=frozenset(_COLLECTIVES) if _COLLECTIVES is not None else None,
        )
    ],
    params=[
        # Every everyday flag below defaults to None, not the value that
        # actually applies — an unpassed flag must be distinguishable from
        # one passed at its default, or it would emit a fragment and
        # silently beat a --params-module value (see _coerce_params). The
        # default lives in _defaults.py and is stated in the help text.
        #
        # These are sugar over the passthrough, not a schema: each one emits
        # a helpers fragment. The choices= lists are descriptor-derived, so a
        # vendor wheel that adds an algorithm or a speed mode grows the CLI
        # with no code change here.
        WorkloadParam(
            name="collective",
            type=str,
            default=None,
            help="Collective type to benchmark. Default all_to_all.",
            choices=_COLLECTIVES,
        ),
        WorkloadParam(
            name="sizes",
            type=str,
            default=None,
            help=(
                "Data size: one size (e.g. '512MB'), a comma-separated list "
                "('512MB,1GB'), or a geometric sweep 'START..END[:STEP]' "
                "(e.g. '128MB..2GB:2', step defaults to 2). Default 2GB."
            ),
        ),
        WorkloadParam(
            name="iteration",
            type=int,
            default=None,
            help="Trials per data point (>=1). Default 1.",
        ),
        WorkloadParam(
            name="iteration_delay",
            type=int,
            default=None,
            help=(
                "Delay between iterations, in milliseconds (DSE's iteration_append_delay, "
                "0-10000). Default 10."
            ),
        ),
        WorkloadParam(
            name="ethernet_mtu",
            type=int,
            default=None,
            help=(
                "Ethernet MTU (bytes) on the NIC binding. Default: the site's "
                "plugins.kaidcb.ethernet_mtu, else 9000 (jumbo); RoCE typically "
                "requires jumbo frames."
            ),
        ),
        WorkloadParam(
            name="dscp",
            type=int,
            default=None,
            help=(
                "DSCP marking value. Default 3; under stock SONiC's AZURE "
                "DSCP_TO_TC_MAP only 3 and 4 reach the lossless traffic "
                "classes that PFC pauses."
            ),
        ),
        WorkloadParam(
            name="pfc_priorities",
            type=str,
            default=None,
            help=(
                "PFC priorities, comma-separated (0-7), e.g. '3,4'. Absent "
                "means the default, which is PFC ON at priority 3; an empty "
                "string is what turns PFC off. Unlike --vlan-id, 0 can't be "
                "the off sentinel because priority 0 is itself valid; pass "
                "'0' explicitly for PFC at priority 0."
            ),
        ),
        WorkloadParam(
            name="vlan_id",
            type=int,
            default=None,
            help=(
                "VLAN ID (1-4094) to tag NIC egress with 802.1Q. Omit the "
                "flag for untagged — unlike --pfc-priorities, absence (not "
                "a sentinel value) means off, because 0 is not a valid VID. "
                "Pass --vlan-priority too: this flag alone tags at priority "
                "0, which validation rejects while PFC pauses priority 3."
            ),
        ),
        WorkloadParam(
            name="vlan_priority",
            type=int,
            default=None,
            help=(
                "802.1p priority (0-7) on the VLAN tag. Only meaningful "
                "with --vlan-id. Must be inside the PFC paused set "
                "(priority 3 by default): PFC pauses per priority, so "
                "tagged traffic outside that set is never paused."
            ),
        ),
        WorkloadParam(
            name="speed_mode",
            type=str,
            default=None,
            help=(
                "L1 speed/FEC mode override applied to every rank in the trial. "
                "Default: the site's plugins.kaidcb.speed_mode, else the topology's."
            ),
            choices=_SPEED_MODES,
        ),
        WorkloadParam(
            name="npu_per_host",
            type=int,
            default=None,
            help="NPUs (ranks) per host. Default 1.",
        ),
        WorkloadParam(
            name="params_module",
            type=str,
            default=None,
            help=(
                "Python params module(s) exposing params(n_ranks) -> "
                "{'trial': ..., 'infrastructure': ...}, applied under any "
                "individual flags above (a flag always wins). Give several "
                "comma-separated to compose them — later modules win over "
                "earlier ones, so a fabric contract, an operating point and "
                "a workload shape can stay three separate files. This is how "
                "the full vendor surface — e.g. per-rank "
                "congestion_control.dcqcn_rate_control — reaches the trial. "
                "A module, not YAML: every real config sets per-rank values, "
                "whose list length is the rank count, which a static file "
                "cannot know."
            ),
        ),
        WorkloadParam(name="tag", type=str, default=None, help="Test tag label. Default 'single'."),
        WorkloadParam(
            name="controller",
            type=str,
            default=None,
            help=(
                "DSE controller address as ip:port. Default: the site's "
                "plugins.kaidcb.controller, else localhost:50001 — the DSE "
                "container's published port. Override when the runner runs "
                "on a different host than the DSE controller."
            ),
        ),
        WorkloadParam(
            name="storage",
            type=str,
            default=None,
            help=(
                "DSE storage address as ip:port. Default: the site's plugins.kaidcb.storage, "
                "else controller host + :49999."
            ),
        ),
    ],
    runner_factory=_runner_factory,
    # Refuses a run without the DSE packages before the topology deploys.
    preflight=require_dse,
    requires_topology=True,
    min_endpoints=2,  # collectives require >=2 ranks; 1-rank trials are degenerate
    is_lossless=True,
    requires_l3_addressing=False,
    artifacts=[
        # DSE persists the trial UUID as a tag on the report, so the
        # same string is how an operator finds that trial later in the
        # KAI DCBuilder UI. fabricgym qualifies the slug to
        # `keysight.kaidcb.kaidcb_uuid` in the manifest.
        ArtifactSpec(
            slug="kaidcb_uuid",
            name="KAI DCBuilder UUID",
            show_in_results_show=True,
        ),
        # Resolved NIC Ethernet MTU for the trial. fabricgym reporting
        # derives the Protocol Overhead Factor (H) from it (RoCEv2 IB MTU
        # negotiation), so it must be recorded even when left at default.
        ArtifactSpec(
            slug="ethernet_mtu",
            name="Ethernet MTU",
            show_in_results_show=False,
        ),
        # Run-level config scalars the trial reached but sweep_results (a
        # per-size table) has nowhere to put. Task 12: the trial can now
        # reach congestion configs it couldn't before, so what the config
        # actually did belongs somewhere the results render it.
        # Where the run's lab settings came from (flag or site block): the
        # effective values, so a reader of the run sees what was used.
        ArtifactSpec(slug="controller", name="DSE Controller", show_in_results_show=True),
        ArtifactSpec(slug="storage", name="DSE Storage", show_in_results_show=False),
        ArtifactSpec(slug="speed_mode", name="L1 Speed Mode", show_in_results_show=False),
        ArtifactSpec(
            slug="pfc_priorities",
            name="PFC Priorities",
            show_in_results_show=True,
        ),
        ArtifactSpec(
            slug="dcqcn_enabled",
            name="DCQCN Enabled",
            show_in_results_show=True,
        ),
        ArtifactSpec(
            slug="collective_algorithm",
            name="Collective Algorithm",
            show_in_results_show=True,
        ),
        ArtifactSpec(
            slug="fabric_model",
            name="Fabric Model",
            show_in_results_show=True,
        ),
    ],
    chart_specs=_KAIDCB_CHARTS,
    diff_specs=_KAIDCB_DIFFS,
    drives=(Drive("keysight-aresone"),),
    smoke={"sizes": "512MB", "iteration": 2},
    site_settings=SiteSettings("kaidcb", KaidcbSiteSettings),
)
