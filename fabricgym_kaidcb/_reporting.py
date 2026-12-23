"""Reporting sources, roles and validity requirements this plugin publishes.

fabricgym core no longer names a traffic-generator vendor, so the three
DSE artifact tables, the per-size congestion join and the RoCEv2
protocol-overhead derivation live here, with the vendor knowledge they
encode: which DSE version dropped which column, what the chassis stamps
into a latency field it was never asked to arm, and which plugin default
an old manifest predates.

Two kinds of source, for one structural reason. The three *passthrough*
sources (``qp``, ``port``, ``interval``) each expose one artifact table
as DSE wrote it, and declare the role they fill through an adapter that
renames DSE's CSV headers into the role's schema. But a single role
resolves to a single source, and ``congestion_totals`` spans all three
tables -- retransmissions and ECN from ``qp``, PFC from ``interval`` or
``port`` depending on the DSE version -- so no passthrough table can
fill it. The two *derived* sources do that joining and reduction, and
build their frames in the role's own column names because nothing else
consumes them.

``ROLES`` and ``SOURCES`` are what the ``fabricgym.roles`` and
``fabricgym.sources`` entry points hand back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import pandas as pd
import structlog
from fabricgym.analysis import rocev2_ib_mtu, rocev2_protocol_overhead
from fabricgym.reporting import (
    Column,
    Outcome,
    Requirement,
    RoleBinding,
    RoleSpec,
    SourceSpec,
    TableSchema,
    custom,
    read_artifact,
)

if TYPE_CHECKING:
    from fabricgym.reporting import RunDataLoader

NAMESPACE = "keysight.kaidcb"
"""Publisher prefix for every role and source below.

Matches the manifest namespace ``plugin_artifacts`` keys carry, and its
second-to-last segment is the workload tag, which is what makes these
sources eligible for a run this plugin produced.
"""

DEFAULT_ETHERNET_MTU = 9000
"""This plugin's ``ethernet_mtu`` default.

Assumed for manifests that predate the plugin recording the resolved
value (pre-2026-07): every such run left the param at its default.
"""

_log = structlog.get_logger(__name__)

# AresONE latency instrumentation: the TX port stamps a 32-bit timestamp
# (2.5 ns ticks, ~10.74 s wrap) into each frame; RX subtracts it from its
# own counter at arrival. When stamping is not armed — DSE 2.2.5 exposes no
# API to arm it, and stamping RoCEv2 frames would corrupt payload/ICRC —
# RX decodes whatever payload bits occupy that field: uniform per-packet
# noise over [0, wrap), so every QP reports min~0, max~wrap, mean~wrap/2.
# (Verified per-QP on run 153: 4960/4960 QPs span the full wrap; a mere
# port clock offset would instead give tight per-QP clusters — and one
# chassis shares an oscillator anyway.) Real per-hop latency is
# microseconds, so a median far above this bound can only be that noise.
_QP_LATENCY_WRAP_NS = 2**32 * 2.5
_QP_LATENCY_PLAUSIBLE_MAX_NS = 100e6  # 100 ms


# ---------------------------------------------------------------------------
# Artifact readers
# ---------------------------------------------------------------------------


def _read(loader: RunDataLoader, kind: str) -> pd.DataFrame | None:
    """Load all trial CSVs for one artifact kind (qp, port or interval).

    Non-fatal: a missing or corrupt artifact logs a warning and is skipped.
    Returns None when no usable trials are found.
    """
    frames: list[pd.DataFrame] = []
    for trial in loader.plugin_artifact_paths(NAMESPACE):
        rel = (trial.get("files") or {}).get(kind)
        if not rel:
            continue
        try:
            frames.append(read_artifact(loader.run_path / rel))
        except Exception as exc:  # missing/corrupt artifact is non-fatal
            _log.warning("kaidcb_artifact_read_failed", kind=kind, error=str(exc))
    if not frames:
        return None
    df = pd.concat(frames, ignore_index=True)
    df["fabric"] = loader.topology_name()
    if "Data size (B)" in df.columns:
        df["message_size_mb"] = df["Data size (B)"].astype(float) / (1024 * 1024)
    return df


def build_qp(loader: RunDataLoader) -> pd.DataFrame | None:
    """Return the concatenated QP-level artifact table (all trials)."""
    return _read(loader, "qp")


def build_port(loader: RunDataLoader) -> pd.DataFrame | None:
    """Return the concatenated port-level artifact table (all trials)."""
    return _read(loader, "port")


def build_interval(loader: RunDataLoader) -> pd.DataFrame | None:
    """Return the concatenated interval artifact table (all trials).

    DSE's DATASIZE_BREAKDOWN: one row per swept data size with per-size
    congestion totals (PFC Rx, ECN CE Rx, Frames ReTx) and min/max/avg
    collective-time stats.
    """
    return _read(loader, "interval")


# ---------------------------------------------------------------------------
# Derived sources
# ---------------------------------------------------------------------------


def _per_size_sum(df: pd.DataFrame | None, col: str) -> dict[int, float]:
    """Sum ``col`` grouped by exact integer byte count from ``Data size (B)``.

    Joins on the raw integer byte count rather than the derived float
    ``message_size_mb`` to avoid float-equality fragility for non-power-of-two
    message sizes. The consumer looks up by ``message_size_bytes`` (an int),
    which is the canonical sweep-row representation of the same quantity.
    """
    if df is None or col not in df.columns or "Data size (B)" not in df.columns:
        return {}
    g = df.groupby(df["Data size (B)"].astype(int))[col].sum()
    return {int(k): float(v) for k, v in g.items()}


def build_congestion_totals(loader: RunDataLoader) -> pd.DataFrame | None:
    """Per-size congestion totals, one already-summed row per message size.

    Built in the ``congestion_totals`` role's own column names: this table
    exists only to fill that role, so there is nothing for an adapter to
    translate from.
    """
    qp = build_qp(loader)
    retx = _per_size_sum(qp, "Frames ReTx")
    ecn = _per_size_sum(qp, "ECN CE Rx")
    # PFC comes from the interval artifact (DSE's DATASIZE_BREAKDOWN, one
    # labeled row per size on every known DSE version). The port artifact
    # lost its ``Data size (B)`` column in the DSE 2.16 storage-v2 move, so
    # the port-based sum only works for pre-2.16 runs — kept as the fallback
    # for old runs that saved no interval artifact.
    pfc = _per_size_sum(build_interval(loader), "PFC Rx") or _per_size_sum(
        build_port(loader), "Pause Frames Rx"
    )
    sizes = sorted(set(retx) | set(ecn) | set(pfc))
    if not sizes:
        return None
    return pd.DataFrame(
        {
            "message_size_bytes": sizes,
            "frames_retx": [retx.get(size, float("nan")) for size in sizes],
            "ecn_ce_rx": [ecn.get(size, float("nan")) for size in sizes],
            "pfc_rx": [pfc.get(size, float("nan")) for size in sizes],
        }
    )


def _protocol_overhead_for(manifest: dict) -> float:
    """Protocol Overhead Factor H for the run, NaN when not derivable.

    H is a static RoCEv2 constant. A plugin-recorded negotiated IB MTU
    (``plugin_artifacts.keysight.kaidcb.ib_mtu``) wins when present; no DSE
    artifact exposes it today, so the usual source is the recorded
    ``ethernet_mtu``, from which the IB MTU is derived. Manifests
    predating that recording assume the plugin default of 9000 — every such
    run left the param at its default. Non-RoCEv2 workloads get NaN and the
    Summary Table renders ``—``.
    """

    def _value(slug: str) -> int | None:
        entry = (manifest.get("plugin_artifacts") or {}).get(f"{NAMESPACE}.{slug}")
        if not isinstance(entry, dict) or entry.get("value") is None:
            return None
        return int(entry["value"])

    ib_mtu = _value("ib_mtu")
    if ib_mtu is not None:
        return float(rocev2_protocol_overhead(ib_mtu))
    ethernet_mtu = _value("ethernet_mtu")
    if ethernet_mtu is None and (manifest.get("tags") or {}).get("workload") == "kaidcb":
        ethernet_mtu = DEFAULT_ETHERNET_MTU
    if ethernet_mtu is not None:
        return float(rocev2_protocol_overhead(rocev2_ib_mtu(ethernet_mtu)))
    return float("nan")


def build_protocol_overhead(loader: RunDataLoader) -> pd.DataFrame | None:
    """One row carrying the run's Protocol Overhead Factor H.

    None rather than a NaN row when H is not derivable: there is nothing
    to publish, which is how a consumer's optional need distinguishes an
    absent provider from a provider with no answer -- both leave the
    column null either way.
    """
    h = _protocol_overhead_for(loader.manifest())
    if h != h:  # NaN
        return None
    return pd.DataFrame({"protocol_overhead": [h]})


# ---------------------------------------------------------------------------
# Roles
# ---------------------------------------------------------------------------

PER_QP_LATENCY = f"{NAMESPACE}.per_qp_latency"
PER_PORT_COUNTERS = f"{NAMESPACE}.per_port_counters"
CONGESTION_TOTALS = f"{NAMESPACE}.congestion_totals"
PROTOCOL_OVERHEAD = f"{NAMESPACE}.protocol_overhead"

ROLES: list[RoleSpec] = [
    RoleSpec(
        name=PER_QP_LATENCY,
        version="1.0.0",
        description="Per-queue-pair latency, one row per rank pair.",
        schema=TableSchema(
            columns=[
                Column(name="source_rank", dtype=int),
                Column(name="destination_rank", dtype=int),
                Column(name="latency_min_ns", dtype=float, unit="ns"),
                Column(name="latency_avg_ns", dtype=float, unit="ns"),
                Column(name="latency_max_ns", dtype=float, unit="ns"),
            ]
        ),
    ),
    RoleSpec(
        name=PER_PORT_COUNTERS,
        version="1.0.0",
        description="Per-chassis-port frame counters.",
        schema=TableSchema(
            columns=[
                Column(name="port", dtype=str),
                Column(name="pause_frames_rx", dtype=float),
            ]
        ),
    ),
    RoleSpec(
        name=CONGESTION_TOTALS,
        version="1.0.0",
        description="Congestion counters totalled per message size.",
        schema=TableSchema(
            columns=[
                Column(name="message_size_bytes", dtype=int, unit="B"),
                Column(name="frames_retx", dtype=float),
                Column(name="ecn_ce_rx", dtype=float),
                Column(name="pfc_rx", dtype=float),
            ],
            row_grain=("message_size_bytes",),
        ),
    ),
    RoleSpec(
        name=PROTOCOL_OVERHEAD,
        version="1.0.0",
        description="RoCEv2 Protocol Overhead Factor H for the run.",
        schema=TableSchema(columns=[Column(name="protocol_overhead", dtype=float)]),
    ),
]


# ---------------------------------------------------------------------------
# Adapters: DSE's CSV headers into each role's schema
# ---------------------------------------------------------------------------

_QP_LATENCY_COLUMNS = {
    "Source Rank": "source_rank",
    "Destination Rank": "destination_rank",
    "Min latency (ns)": "latency_min_ns",
    "Avg latency (ns)": "latency_avg_ns",
    "Max latency (ns)": "latency_max_ns",
}

_PORT_COUNTER_COLUMNS = {
    "Chassis Port": "port",
    "Pause Frames Rx": "pause_frames_rx",
}


def _rename(columns: dict[str, str], *, role: str) -> Callable[[pd.DataFrame], pd.DataFrame]:
    """An adapter renaming ``columns`` into ``role`` and dropping everything else.

    Dropping is deliberate: a role's schema is the contract a consumer
    reads, and passing DSE's remaining headers through would let a chart
    quietly bind one of them and stop working against any other provider.

    The role's ``str`` columns are restored to strings: read back from CSV,
    a chassis port named ``11`` arrives as int64 and would fail the schema.
    Missing cells stay missing rather than becoming the string ``"nan"``.
    """
    (spec,) = (s for s in ROLES if s.name == role)
    str_columns = [c.name for c in spec.schema.columns if c.dtype is str]

    def adapt(frame: pd.DataFrame) -> pd.DataFrame:
        present = {src: dst for src, dst in columns.items() if src in frame.columns}
        out = frame[list(present)].rename(columns=present)
        for column in str_columns:
            if column in out.columns:
                out[column] = out[column].map(lambda v: v if pd.isna(v) else str(v))
        return out

    return adapt


# ---------------------------------------------------------------------------
# The per-QP latency validity requirement
# ---------------------------------------------------------------------------


def _unarmed_latency_outcome(frame: pd.DataFrame | None) -> Outcome:
    """Unmet when the latency columns hold timestamp-wrap noise.

    Scoped to the latency columns by the requirement's ``columns``, so it
    suppresses the latency charts on this source without touching the
    retransmission heatmap built from the same table.
    """
    if frame is None or "latency_avg_ns" not in frame.columns:
        return Outcome("satisfied")
    avg = pd.to_numeric(frame["latency_avg_ns"], errors="coerce").dropna()
    if avg.empty or avg.median() <= _QP_LATENCY_PLAUSIBLE_MAX_NS:
        return Outcome("satisfied")
    return Outcome(
        "unmet",
        "Per-QP latency data in this run is invalid and has been suppressed: "
        f"the median reported average latency is {avg.median() / 1e9:.2f} s — half "
        f"the 32-bit hardware timestamp wrap (2.5 ns ticks, "
        f"{_QP_LATENCY_WRAP_NS / 1e9:.2f} s), the signature of latency "
        "instrumentation that is not armed. The receiver decodes a timestamp "
        "field the transmitter never writes, yielding uniform per-packet noise; "
        "real per-hop latency is microseconds. DSE 2.2.5 exposes no API to arm "
        "latency instrumentation.",
    )


LATENCY_IS_ARMED: Requirement = custom(
    "Per-QP latency instrumentation was armed for this run",
    _unarmed_latency_outcome,
    scope="chart",
    unknown="satisfied",
    kind="source",
    columns=("latency_min_ns", "latency_avg_ns", "latency_max_ns"),
    binding=PER_QP_LATENCY,
)
"""Suppresses a latency chart whose data is timestamp-wrap noise.

``unknown="satisfied"`` because a run that produced no QP table at all
has not been shown to have bad latency data -- that absence is the
chart's own placeholder to report, not this requirement's.
"""


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------

SOURCES: list[SourceSpec] = [
    SourceSpec(
        name=f"{NAMESPACE}.qp",
        description="DSE's queue-pair metrics from every trial of the run, one row per rank pair: latency and DSE's other per-QP columns.",
        builder=build_qp,
        grain="run",
        provides=[
            RoleBinding(
                role=PER_QP_LATENCY, adapt=_rename(_QP_LATENCY_COLUMNS, role=PER_QP_LATENCY)
            )
        ],
        requirements=[LATENCY_IS_ARMED],
    ),
    SourceSpec(
        name=f"{NAMESPACE}.port",
        description="DSE's port metrics from every trial of the run, one row per chassis port: pause frames received and its other counters.",
        builder=build_port,
        grain="run",
        provides=[
            RoleBinding(
                role=PER_PORT_COUNTERS, adapt=_rename(_PORT_COUNTER_COLUMNS, role=PER_PORT_COUNTERS)
            )
        ],
    ),
    SourceSpec(
        name=f"{NAMESPACE}.interval",
        description="DSE's data-size breakdown from every trial of the run, one row per data size: PFC, ECN and retransmit totals and collective times.",
        builder=build_interval,
        grain="run",
    ),
    SourceSpec(
        name=f"{NAMESPACE}.congestion_by_size",
        description="One row per message size: PFC, ECN and retransmit counters totalled across the run's trials.",
        builder=build_congestion_totals,
        grain="run",
        provides=[RoleBinding(role=CONGESTION_TOTALS)],
    ),
    SourceSpec(
        name=f"{NAMESPACE}.rocev2_overhead",
        description="One row: the run's RoCEv2 Protocol Overhead Factor H; empty when the run's settings do not determine it.",
        builder=build_protocol_overhead,
        grain="run",
        provides=[RoleBinding(role=PROTOCOL_OVERHEAD)],
    ),
]
