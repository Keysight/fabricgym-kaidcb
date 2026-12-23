"""``keysight.kaidcb.collective_sweep``: the collective message-size sweep report.

One page per run set: bandwidth, FCT fairness, per-QP latency, fabric
health and buffer occupancy across a message-size sweep, judged against
the sweep's acceptance criteria.

The report came from fabricgym core (``fabricgym.collective_sweep``) with
its title, sections, charts, criteria and requirements. Its summary,
iteration and FCT tables are this plugin's sources (``_report_sources``),
its latency charts read this plugin's ``per_qp_latency`` role, and its
fabric health and buffer occupancy sections read core's public telemetry
tables. It applies to a run by its data, never by its workload tag.

``REPORT`` is published through ``fabricgym.reports``.
"""

from __future__ import annotations

import dataclasses
from typing import Literal

from fabricgym.reporting import (
    CURRENT_OCCUPANCY_COUNTER,
    INTERFACE_RATES,
    PFC_TOTALS,
    QUEUE_OCCUPANCY,
    QUEUE_TOTAL_WATERMARKS,
    QUEUE_WATERMARKS,
    SHARED_WATERMARK_COUNTER,
    WATERMARK_COUNTER,
    BarSpec,
    CdfSpec,
    Chart,
    Criterion,
    ExpandableTableSpec,
    HeatmapSpec,
    LineSpec,
    Report,
    Section,
    TableSpec,
    any_run,
    buffer_counter_status,
    column,
    finding,
    has_diagnostic_telemetry,
    has_queue_buffer_telemetry,
    refuse,
    requirement,
    requires_tiers,
    role,
    source_available,
)

from fabricgym_kaidcb._report_sources import FCT, ITER, SWEEP
from fabricgym_kaidcb._reporting import NAMESPACE, PER_QP_LATENCY

RATES, PFC, WATERMARKS = INTERFACE_RATES, PFC_TOTALS, QUEUE_WATERMARKS

# A role, not a source: any provider that fills it renders these charts.
PER_QP = role(PER_QP_LATENCY, empty="No per-QP latency data available.")


# --- Does this report apply to these runs? ----------------------------------

# By its data, never by a workload tag (spec D6): the summary is this
# plugin's source, eligible only for runs this plugin produced, so another
# producer's sweep -- or a sweep run predating the workload tag -- yields no
# summary and is refused here with a reason naming the source.
has_kaidcb_sweep = source_available(SWEEP, scope="report", unknown="unmet")


@requirement("the run's manifest carries a metrics block")
def has_metrics(run):
    if not run.manifest.get("metrics"):
        return refuse("manifest carries no metrics block; there is nothing to report on")


# For the next two, an *absent* field predates the schema and is fine;
# a field that is present and wrong is a positive statement and refuses.


@requirement("the run's metrics.type is 'sweep'")
def is_sweep(run):
    if not run.manifest.has("metrics.type"):
        return None
    kind = run.manifest.get("metrics.type")
    if kind != "sweep":
        return refuse(
            f"metrics.type is {kind!r}: this run is not a message-size sweep, "
            "which is the only thing this report describes"
        )


@requirement("the run declares the dimension it swept")
def declares_sweep_dimension(run):
    if run.manifest.has("metrics.sweep_dimension") and not run.manifest.get(
        "metrics.sweep_dimension"
    ):
        return refuse(
            "manifest declares metrics.sweep_dimension empty: this run swept no dimension"
        )


@requirement("a lossless run carries diagnostic telemetry")
def lossless_has_diagnostics(run):
    # Lossless means the trial ran with PFC on: the run records its PFC
    # priorities as a plugin artifact ("off" when PFC was disabled). It once
    # read ``workload.kind == "nccl"`` and ``topology.transport_type``, which
    # core no longer writes: workload parameters are the CLI's own and the
    # topology block names no transport.
    pfc = run.manifest.get(("plugin_artifacts", f"{NAMESPACE}.pfc_priorities", "value"))
    lossless = bool(pfc) and pfc != "off"
    # Reads the run's recorded switch telemetry. It once read a manifest
    # ``diagnostics`` block that nothing ever wrote, so it fired on every
    # lossless run whatever had been collected.
    if lossless and not has_diagnostic_telemetry(run.loader):
        return finding(
            "Lossless workload detected without diagnostic telemetry. "
            "Consider collecting PFC counters and buffer occupancy data."
        )


# --- Acceptance criteria: a shortfall labels the run, never refuses it ------

ACCEPTANCE = [
    Criterion(
        "min_message_sizes",
        "the sweep covers at least 3 message sizes",
        SWEEP.message_size_mb.count() >= 3,
    ),
    Criterion(
        "min_repetitions",
        "every message size was repeated at least 5 times",
        SWEEP.iteration_count.min() >= 5,
    ),
    Criterion(
        "jct_positive",
        "every message size completed with a positive job completion time",
        SWEEP.jct_mean.min() > 0.0,
    ),
    Criterion(
        "cv_within_bound",
        "job completion time varies by under 10% across iterations",
        SWEEP.jct_cv_pct.max() < 10.0,
    ),
    Criterion(
        "bandwidth_measurable",
        "every message size reports a measurable effective bandwidth",
        SWEEP.effective_bandwidth_gbps.min() > 0.0,
    ),
]


# --- Sections ----------------------------------------------------------------

PERFORMANCE_TRENDS = Section(
    "performance_trends",
    "Primary Performance Trends",
    per_fabric=False,
    charts=[
        Chart(
            "summary_table",
            TableSpec(
                title="Summary Table",
                source=SWEEP,
                columns=[
                    column(SWEEP.endpoint_count, "Endpoints", ".0f"),
                    column(SWEEP.data_size_label, "Message Size"),
                    column(SWEEP.total_payload_gb, "Total Payload (GB)", ".2f"),
                    column(SWEEP.protocol_overhead, "Protocol Overhead (H)", ".4f"),
                    column(SWEEP.total_data_gb, "Total Data (GB)", ".2f"),
                    column(SWEEP.jct_mean, "Avg JCT (s)", ".4f"),
                    column(SWEEP.avg_busbw_gbyte_s, "Avg Bus BW (GB/s)", ".2f"),
                    column(SWEEP.pfc_rx, "PFC Rx", ".0f"),
                    column(SWEEP.ecn_ce_rx, "ECN CE Rx", ".0f"),
                    column(SWEEP.frames_retx, "Frames ReTx", ".0f"),
                    column(SWEEP.iteration_count, "Iterations", ".0f"),
                ],
            ),
            what="Per-message-size summary of throughput, congestion signals, and reliability.",
            why="The primary at-a-glance comparison of fabric behavior across the size sweep.",
        ),
        Chart(
            "bandwidth_trend",
            LineSpec(
                title="Effective Bandwidth",
                source=ITER,
                x=ITER.start_time_in_size_ms,
                y=ITER.aggregate_bandwidth_gbps,
                color_by=ITER.data_size_label,
                x_axis="Elapsed Time (ms)",
                y_axis="Effective Bandwidth (Gbps)",
            ),
            what=(
                "Aggregate Effective Bandwidth — the total data rate the fabric carried, "
                "summed across all host endpoints — over elapsed run time, one line per "
                "message size. The primary comparison metric; each size's line "
                "shares a common time axis starting at zero."
            ),
            why=(
                "Unlike raw link speeds, Effective Bandwidth accounts for all real-world "
                "factors: protocol overhead, congestion, load balancing efficiency, and "
                "synchronization delays — comparable against the fabric's aggregate "
                "link capacity."
            ),
        ),
        Chart(
            "utilization_trend",
            LineSpec(
                title="Bandwidth Utilization",
                source=ITER,
                x=ITER.start_time_in_size_ms,
                y=ITER.bandwidth_utilization_pct,
                color_by=ITER.data_size_label,
                x_axis="Elapsed Time (ms)",
                y_axis="Utilization (%)",
            ),
            what=(
                "Effective Bandwidth as a percentage of the fabric's theoretical "
                "maximum, over elapsed run time — one line per message size, each "
                "sharing a common time axis starting at zero."
            ),
            why=(
                "Normalizes throughput against link speed so fabrics of different "
                "capacities compare directly; above 80% is a well-utilized run, "
                "below 50% a troubled one."
            ),
        ),
        Chart(
            "fct_max_min_ratio",
            LineSpec(
                title="Flow Completion Time Max / Min Ratio",
                source=SWEEP,
                x=SWEEP.message_size_mb,
                y=SWEEP.fct_max_min_ratio,
                color_by=SWEEP.fabric,
                markers=True,
                x_format="msg_size",
                hline=1.0,
                y_floor=1.0,
                y_ceil_step=1.0,
                x_axis="Message Size",
                y_axis="max(FCT) / min(FCT)",
            ),
            what=(
                "The ratio of the slowest to the fastest flow completion time within "
                "each message size — a direct diagnostic of flow-level fairness."
            ),
            why=(
                "A collective operation completes at the speed of its slowest flow, so "
                "this disparity bounds collective efficiency regardless of aggregate "
                "throughput."
            ),
        ),
        Chart(
            "fct_consistency_table",
            ExpandableTableSpec(
                title="FCT Min / Avg / Max per Message Size",
                source=SWEEP,
                row_key_column=SWEEP.message_size_mb,
                detail_filter_column=SWEEP.message_size_mb,
                columns=[
                    column(SWEEP.data_size_label, "Message Size"),
                    column(SWEEP.fct_min, "Min FCT (s)", ".6f"),
                    column(SWEEP.fct_avg, "Avg FCT (s)", ".6f"),
                    column(SWEEP.fct_max, "Max FCT (s)", ".6f"),
                    column(SWEEP.fct_max_min_ratio, "Max/Min", ".4f"),
                ],
                detail=CdfSpec(
                    title="FCT Distribution",
                    source=FCT,
                    columns=[FCT.fct_s],
                    x_axis="FCT (seconds)",
                    percentiles=[50.0, 99.0, 99.9],
                    stat_markers=True,
                ),
            ),
            placeholder="No FCT samples available.",
            what=(
                "Min, average, and max FCT per message size; expand a row to see "
                "that size's full FCT distribution."
            ),
            why=(
                "Values near 1.0 indicate no stragglers; the per-size distribution "
                "shows the shape behind the summary statistics."
            ),
        ),
    ],
)

BANDWIDTH_DIAGNOSTICS = Section(
    "bandwidth_diagnostics",
    "Effective Bandwidth Diagnostics",
    collapsible=True,
    charts=[
        Chart(
            "eff_bw_per_size",
            BarSpec(
                title="Effective Bandwidth per Message Size",
                source=ITER,
                x=ITER.iteration,
                y=ITER.aggregate_bandwidth_gbps,
                color_by=ITER.data_size_label,
                barmode="group",
                rangeslider=True,
                default_single_series=True,
                x_axis="Iteration",
                y_axis="Effective Bandwidth (Gbps)",
            ),
            what=(
                "Per-iteration Effective Bandwidth, one bar per iteration, over the whole "
                "run. Opens on one message size — single-click a legend entry to switch "
                "sizes, Ctrl/Cmd-click to add another. Use the range slider to zoom into "
                "the warm-up or steady-state region."
            ),
            why="Direct comparison of throughput across all tested sizes in a single view.",
        ),
    ],
)

# One list: the heatmaps' shared colour range is what makes Min/Avg/Max comparable.
LATENCY_COLUMNS = ["latency_min_ns", "latency_avg_ns", "latency_max_ns"]


def latency_heatmap(
    stat: str, agg: Literal["sum", "mean", "max", "min"], what: str, why: str
) -> Chart:
    label = stat.capitalize()  # "min" -> "Min"
    return Chart(
        f"packet_latency_heatmap_{stat}",
        HeatmapSpec(
            title=f"Packet Latency Heatmap — {label}",
            role=PER_QP,
            row="source_rank",
            col="destination_rank",
            value=f"latency_{stat}_ns",
            agg=agg,
            colorscale="Viridis",
            value_range_columns=LATENCY_COLUMNS,
            value_format="duration_ns",
            value_label=f"{label} latency",
        ),
        what=what,
        why=why,
    )


LATENCY_DIAGNOSTICS = Section(
    "latency_diagnostics",
    "Packet Latency & Flow Diagnostics",
    collapsible=True,
    charts=[
        Chart(
            "packet_latency_cdf",
            CdfSpec(
                title="Packet Latency CDF (Per QP)",
                role=PER_QP,
                columns=LATENCY_COLUMNS,
                x_axis="Latency",
                x_scale="log",
                x_format="duration_ns",
            ),
            what="ECDF of per-QP minimum, average, and maximum latency across all QPs.",
            why=(
                "Multi-modal distributions reveal distinct path classes (intra-leaf vs "
                "cross-spine) and the latency cost of topology locality."
            ),
        ),
        latency_heatmap(
            "min",
            "min",
            what="Minimum packet latency keyed by (source rank, destination rank).",
            why="Best-case path latency; shared color scale makes Min/Avg/Max directly comparable.",
        ),
        latency_heatmap(
            "avg",
            "mean",
            what="Average packet latency keyed by (source rank, destination rank).",
            why="Localizes high-latency endpoint pairs to specific links or paths.",
        ),
        latency_heatmap(
            "max",
            "max",
            what="Worst-case packet latency keyed by (source rank, destination rank).",
            why="Tail latency per pair; shared color scale makes Min/Avg/Max directly comparable.",
        ),
    ],
)

FABRIC_HEALTH = Section(
    "fabric_health",
    "Fabric Health Diagnostics",
    collapsible=True,
    # Shown if any run has tiers to compare; each chart then degrades per run.
    requires=[
        any_run(
            requires_tiers(
                2,
                "N/A for single-tier fabrics — these diagnostics compare behavior across "
                "fabric tiers, and a single-tier fabric has only one.",
            )
        )
    ],
    charts=[
        Chart(
            "uplink_utilization",
            LineSpec(
                title="Aggregate Fabric Uplink Utilization",
                source=RATES,
                where={RATES.role: "uplink"},
                x=RATES.timestamp_dt,
                y=RATES.rate_gbps,
                fill_zero=True,
                rangeslider=True,
                x_axis="Time",
                y_axis="Aggregate Uplink Rate (Gbps)",
            ),
            placeholder="No uplink telemetry data available.",
            requires=[
                requires_tiers(
                    2,
                    "N/A for single-tier fabrics — there are no leaf-to-spine uplinks to aggregate.",
                )
            ],
            what=(
                "Bytes Transmitted across all Ingress Switch Uplink ports to higher tiers "
                "in the fabric."
            ),
            why=(
                "Shows the load actually spreading across the fabric's uplinks, "
                "corroborating endpoint-reported bandwidth with switch-side counters."
            ),
        ),
        Chart(
            "pfc_statistics",
            BarSpec(
                title="PFC Pause Frames by Tier",
                source=PFC,
                x=PFC.tier,
                y=PFC.pause_frames,
                color_by=PFC.priority,
                barmode="stack",
                x_axis="Tier",
                y_axis="Pause Frames",
            ),
            requires=[
                requires_tiers(
                    2,
                    "N/A for single-tier fabrics — PFC pause frames are compared across "
                    "tiers, and a single-tier fabric has only one.",
                )
            ],
            what="Total PFC Pause Frames triggered at the ingress tier vs. the higher tier(s).",
            why=(
                "Pause frames are the fabric's backpressure signal: zero pause activity at "
                "full load demonstrates congestion-free operation, while pauses concentrated "
                "at one tier localize the bottleneck."
            ),
        ),
    ],
)

BUFFER_OCCUPANCY = Section(
    "buffer_occupancy",
    "Buffer Occupancy Analysis",
    collapsible=True,
    requires=[dataclasses.replace(has_queue_buffer_telemetry, scope="per_run")],
    charts=[
        Chart(
            "buffer_watermarks",
            LineSpec(
                title="Buffer Occupancy (Shared Watermark)",
                source=WATERMARKS,
                x=WATERMARKS.timestamp_dt,
                y=WATERMARKS.watermark_bytes,
                color_by=WATERMARKS.queue,
                rangeslider=True,
                x_axis="Time",
                y_axis="Shared Watermark (bytes)",
            ),
            requires=[buffer_counter_status(SHARED_WATERMARK_COUNTER)],
            what="Per-queue peak shared-buffer occupancy over time at each fabric tier.",
            why=(
                "Queue watermarks quantify the headroom that remained — how close the "
                "fabric came to packet loss or PFC backpressure at peak load."
            ),
        ),
        Chart(
            "buffer_total_watermarks",
            LineSpec(
                title="Buffer Occupancy (Queue Watermark)",
                source=QUEUE_TOTAL_WATERMARKS,
                x=QUEUE_TOTAL_WATERMARKS.timestamp_dt,
                y=QUEUE_TOTAL_WATERMARKS.watermark_bytes,
                color_by=QUEUE_TOTAL_WATERMARKS.queue,
                rangeslider=True,
                x_axis="Time",
                y_axis="Queue Watermark (bytes)",
            ),
            requires=[buffer_counter_status(WATERMARK_COUNTER)],
            what=(
                "Per-queue peak occupancy over time at each fabric tier, counting the "
                "queue's reserved buffer as well as its shared buffer."
            ),
            why=(
                "On a switch that has no shared-buffer watermark, this is the peak that "
                "shows how close a queue came to dropping or pausing."
            ),
        ),
        Chart(
            "buffer_current_occupancy",
            LineSpec(
                title="Buffer Occupancy (Current)",
                source=QUEUE_OCCUPANCY,
                x=QUEUE_OCCUPANCY.timestamp_dt,
                y=QUEUE_OCCUPANCY.occupancy_bytes,
                color_by=QUEUE_OCCUPANCY.queue,
                rangeslider=True,
                x_axis="Time",
                y_axis="Current Occupancy (bytes)",
            ),
            requires=[buffer_counter_status(CURRENT_OCCUPANCY_COUNTER)],
            what=(
                "Per-queue buffer occupancy at each poll, at each fabric tier. Each point "
                "is a snapshot, so a burst between polls does not show."
            ),
            why=(
                "Shows whether queues stayed occupied across the run rather than only "
                "at their worst moment, which is all a watermark records."
            ),
        ),
    ],
)

REPORT = Report(
    "keysight.kaidcb.collective_sweep",
    "Collective Communication Message-Size Sweep",
    requires=[
        has_kaidcb_sweep,
        has_metrics,
        is_sweep,
        declares_sweep_dimension,
        lossless_has_diagnostics,
    ],
    criteria=ACCEPTANCE,
    sections=[
        PERFORMANCE_TRENDS,
        BANDWIDTH_DIAGNOSTICS,
        LATENCY_DIAGNOSTICS,
        FABRIC_HEALTH,
        BUFFER_OCCUPANCY,
    ],
)
