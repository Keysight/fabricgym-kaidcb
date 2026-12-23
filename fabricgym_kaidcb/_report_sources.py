"""The collective sweep report's tables, built from a run's stored sweep.

Each builder takes a ``RunDataLoader`` and returns a long-form DataFrame (or
None when the run carries no usable data for that table). Every table
includes a ``fabric`` column so multi-run reports can concatenate per-run
tables and group or colour by fabric.

Statistics and derivations live here, in tested Python, not in the report:
the report's charts only select columns by name. Bus bandwidth is a
collective concept, so its normalisation (``busbw_factor``) lives here too
rather than in fabricgym core.

These came from fabricgym core, where they were the ``fabricgym.*`` sweep
sources, when the report moved to this plugin. They read the layer-1 sweep
core stores (``metrics.sweep_results``) and treat the stored
``effective_bandwidth_gbps`` as kaidcb's per-port value, which is why they
are this plugin's and published under its namespace.

``SOURCES`` is published through the ``kaidcb_report`` ``fabricgym.sources``
entry point.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import structlog
from fabricgym.reporting import Need, SourceSpec, format_msg_size, source_handle

from fabricgym_kaidcb._reporting import CONGESTION_TOTALS, NAMESPACE, PROTOCOL_OVERHEAD

if TYPE_CHECKING:
    from fabricgym.reporting import RunDataLoader

logger = structlog.get_logger(__name__)

_NAMESPACE = "keysight.kaidcb"

# Matches the historical stability-view default. A kaidcb run records no
# warm-up count anywhere (DSE has no warm-up setting; the trial's iteration
# count is all it records), so every run uses this.
DEFAULT_WARMUP_ITERATIONS = 10


def busbw_factor(collective: str | None, n: int | None) -> float:
    """Bus-bandwidth normalization factor by collective type.

    ``collective`` is the canonical ``ALGO_*`` name the trial records (or an
    alias): the all-reduce algorithms move each byte twice, 2*(n-1)/n; every
    other collective (all-to-all, all-gather, reduce-scatter, gather,
    broadcast) uses (n-1)/n.
    """
    if not n or n < 2:
        return float("nan")
    coll = (collective or "").lower()
    if "all_reduce" in coll or "allreduce" in coll:
        return 2.0 * (n - 1) / n
    return (n - 1) / n


TABLE_COLUMNS: dict[str, list[str]] = {
    "sweep_summary": [
        "fabric",
        "message_size_mb",
        "message_size_bytes",
        "data_size_label",
        "effective_bandwidth_gbps",
        "jct_mean",
        "jct_p50",
        "jct_min",
        "jct_max",
        "jct_ci_lower",
        "jct_ci_upper",
        "jct_cv_pct",
        "fct_min",
        "fct_avg",
        "fct_max",
        "fct_max_min_ratio",
        "bandwidth_utilization_pct",
        "iteration_count",
        "endpoint_count",
        "total_payload_gb",
        "total_data_gb",
        "avg_busbw_gbyte_s",
        "protocol_overhead",
        "pfc_rx",
        "ecn_ce_rx",
        "frames_retx",
    ],
    "iteration_samples": [
        "fabric",
        "data_size_label",
        "message_size_mb",
        "iteration",
        "jct_s",
        "start_time_ms",
        "start_time_in_size_ms",
        "effective_bandwidth_gbps",
        "bandwidth_utilization_pct",
        "aggregate_bandwidth_gbps",
        "pct_deviation_from_steady",
        "is_warmup",
    ],
    "fct_samples": [
        "fabric",
        "data_size_label",
        "message_size_mb",
        "fct_s",
        "is_largest_size",
    ],
}


def _stored_bandwidth(row: Mapping[str, Any]) -> float | None:
    """A sweep row's effective bandwidth, from the older ``throughput_gbps`` when absent.

    Core writes every field of a sweep row, ``null`` when it was not measured,
    so an unmeasured ``effective_bandwidth_gbps`` is a present key holding None:
    a ``dict.get`` default would never reach the fallback.
    """
    bandwidth = row.get("effective_bandwidth_gbps")
    return row.get("throughput_gbps") if bandwidth is None else bandwidth


def _recorded_collective(manifest: dict) -> str | None:
    """The collective algorithm the trial recorded, as its canonical ``ALGO_*`` name.

    A plugin artifact core qualifies under this plugin's namespace; the run's
    tags carry no collective for a kaidcb run.
    """
    entry = (manifest.get("plugin_artifacts") or {}).get(f"{_NAMESPACE}.collective_algorithm")
    return entry.get("value") if isinstance(entry, dict) else None


def build_sweep_summary(
    loader: RunDataLoader, /, *, needed: Mapping[str, pd.DataFrame | None] | None = None
) -> pd.DataFrame | None:
    """One row per message size; stored manifest scalars + FCT aggregates.

    The congestion columns and the protocol-overhead factor come from
    ``needed``, keyed by this plugin's ``congestion_totals`` and
    ``protocol_overhead`` role names. Both needs are optional: without a
    provider they are null, which is what the Summary Table renders as an
    em dash.
    """
    sweep = loader.sweep_results()
    if not sweep:
        logger.warning("sweep_summary: no sweep_results available")
        return None
    fabric = loader.topology_name()
    collective = _recorded_collective(loader.manifest())
    n = loader.host_count()
    factor = busbw_factor(collective, n)
    needed = needed or {}
    h = _overhead_factor(needed.get(PROTOCOL_OVERHEAD))
    rows: list[dict] = []
    for r in sweep:
        mb = r.get("message_size_mb")
        if mb is None:
            logger.warning("sweep_summary: sweep entry missing message_size_mb, skipped")
            continue
        samples = r.get("fct_samples") or r.get("jct_samples") or []

        # jct_p50 deliberately reads only jct_samples (never fct_samples):
        # FCT and JCT are distinct metrics, so an FCT-derived median must
        # not stand in for the JCT percentile.
        if r.get("jct_median") is not None:
            jct_p50 = float(r["jct_median"])
        elif r.get("jct_samples"):
            jct_p50 = float(np.median(r["jct_samples"]))
        elif r.get("jct_mean") is not None:
            jct_p50 = float(r["jct_mean"])
        else:
            jct_p50 = float("nan")

        if samples:
            fct_min = float(np.min(samples))
            fct_avg = float(np.mean(samples))
            fct_max = float(np.max(samples))
        else:
            fct_min = float(r["jct_min"]) if r.get("jct_min") is not None else float("nan")
            fct_avg = float(r["jct_mean"]) if r.get("jct_mean") is not None else float("nan")
            fct_max = float(r["jct_max"]) if r.get("jct_max") is not None else float("nan")
        ratio = fct_max / fct_min if fct_min and fct_min > 0 else float("nan")

        # Application-level bytes moved: workload-stored when present, else
        # the methodology's (N-1) * M.
        payload_gb = (
            float(r["total_data_transferred_bytes"]) / 1e9
            if r.get("total_data_transferred_bytes") is not None
            else (float(n - 1) * float(mb) * 1024 * 1024 / 1e9 if n and n >= 2 else float("nan"))
        )

        rows.append(
            {
                "fabric": fabric,
                "message_size_mb": float(mb),
                "message_size_bytes": int(float(mb) * 1024 * 1024),
                "data_size_label": format_msg_size(float(mb)),
                "effective_bandwidth_gbps": _stored_bandwidth(r),
                "jct_mean": r.get("jct_mean"),
                "jct_p50": jct_p50,
                "jct_min": r.get("jct_min"),
                "jct_max": r.get("jct_max"),
                "jct_ci_lower": r.get("ci_95_lower"),
                "jct_ci_upper": r.get("ci_95_upper"),
                "jct_cv_pct": r.get("jct_cv_pct"),
                "fct_min": fct_min,
                "fct_avg": fct_avg,
                "fct_max": fct_max,
                "fct_max_min_ratio": ratio,
                "bandwidth_utilization_pct": r.get("bandwidth_utilization_pct"),
                "iteration_count": r.get("repetitions"),
                "endpoint_count": n if n is not None else float("nan"),
                "total_payload_gb": payload_gb,
                # Total Data: wire-level Total Payload * H. When H is
                # unknown (NaN) keep the unscaled payload instead of
                # poisoning the column with NaN.
                "total_data_gb": payload_gb * (h if h == h else 1.0),
                "avg_busbw_gbyte_s": (
                    ((float(mb) * 1024 * 1024 / 1e9) / float(r["jct_mean"])) * factor
                    if r.get("jct_mean")
                    and float(r["jct_mean"]) > 0
                    and factor == factor  # factor not NaN
                    else float("nan")
                ),
                "protocol_overhead": h,
            }
        )
    if not rows:
        return None

    # Reduced once per column, not once per row: grouping the provider's
    # frame inside the loop would re-scan it for every sweep row.
    congestion = needed.get(CONGESTION_TOTALS)
    totals = {
        col: _per_size_total(congestion, col) for col in ("frames_retx", "ecn_ce_rx", "pfc_rx")
    }
    for row in rows:
        key = row["message_size_bytes"]  # exact integer byte count; avoids float-equality join
        for col, by_size in totals.items():
            row[col] = by_size.get(key, float("nan"))

    return pd.DataFrame(rows, columns=TABLE_COLUMNS["sweep_summary"])


def _per_size_total(frame: pd.DataFrame | None, col: str) -> dict[int, float]:
    """``col`` from a ``congestion_totals`` frame, keyed by integer byte count.

    Joins on ``message_size_bytes`` — the raw integer count — rather than
    the derived float ``message_size_mb``, to avoid float-equality
    fragility for non-power-of-two message sizes. ``message_size_bytes``
    is the canonical sweep-row representation of the same quantity, so
    the two sides meet on an exact integer.

    The role contract is one already-summed row per size; summing again
    here is a no-op for a conforming provider and keeps the totals right
    for one that reports per-trial rows instead.
    """
    if frame is None or col not in frame.columns or "message_size_bytes" not in frame.columns:
        return {}
    grouped = frame.groupby(frame["message_size_bytes"].astype(int))[col].sum()
    return {int(size): float(total) for size, total in grouped.items()}


def _overhead_factor(frame: pd.DataFrame | None) -> float:
    """Protocol Overhead Factor H from a ``protocol_overhead`` frame.

    H is one value for the whole run, so the first row is the answer.
    NaN when no provider filled the role, when it produced no rows, or
    when the run is a workload H does not apply to — the Summary Table
    renders all three as ``—``.
    """
    if frame is None or frame.empty or "protocol_overhead" not in frame.columns:
        return float("nan")
    return float(frame["protocol_overhead"].iloc[0])


def build_iteration_samples(loader: RunDataLoader) -> pd.DataFrame | None:
    """One row per (message size, iteration), from ordered jct_samples.

    ``start_time_ms`` is reconstructed as the cumulative sum of all
    preceding JCTs across the sweep — sizes run sequentially in
    ``sweep_results`` order and iterations run back-to-back within a size,
    so this is the iteration's elapsed start offset up to inter-iteration
    and inter-size gaps. ``start_time_in_size_ms`` restarts the clock at 0 for
    each size, for configs that overlay sizes on a shared relative axis.

    ``effective_bandwidth_gbps`` scales the stored per-size value by
    mean(jct)/jct_i so per-iteration bandwidth stays consistent with the
    producer's bandwidth semantics.

    ``aggregate_bandwidth_gbps`` multiplies the per-port value by the
    topology's host-endpoint count — the total data rate the fabric
    carried. NaN when no topology artifact records the host count.
    """
    sweep = loader.sweep_results()
    if not sweep:
        logger.warning("iteration_samples: no sweep_results available")
        return None
    fabric = loader.topology_name()
    warmup = DEFAULT_WARMUP_ITERATIONS
    hosts = loader.host_count()
    if not hosts:
        logger.warning("iteration_samples: no host count from topology artifact")
    rows: list[dict] = []
    elapsed_s = 0.0
    for r in sweep:
        mb = r.get("message_size_mb")
        samples = r.get("jct_samples")
        if mb is None or not samples or len(samples) < 3 or any(s <= 0 for s in samples):
            continue
        bw_rel = np.array([1.0 / s for s in samples], dtype=np.float64)
        steady = bw_rel[warmup:] if len(bw_rel) > warmup else bw_rel
        steady_mean = float(np.mean(steady))
        if steady_mean <= 0:
            continue
        stored_bw = _stored_bandwidth(r)
        stored_util = r.get("bandwidth_utilization_pct")
        mean_jct = float(np.mean(samples))
        label = format_msg_size(float(mb))
        size_elapsed_s = 0.0
        for k, jct in enumerate(samples, start=1):
            per_port_bw = (
                float(stored_bw) * mean_jct / float(jct) if stored_bw is not None else float("nan")
            )
            # Utilization scales with bandwidth (same link speed), so reuse the
            # mean_jct/jct ratio applied to per_port_bw above.
            util_pct = (
                float(stored_util) * mean_jct / float(jct)
                if stored_util is not None
                else float("nan")
            )
            rows.append(
                {
                    "fabric": fabric,
                    "data_size_label": label,
                    "message_size_mb": float(mb),
                    "iteration": k,
                    "jct_s": float(jct),
                    "start_time_ms": elapsed_s * 1000.0,
                    "start_time_in_size_ms": size_elapsed_s * 1000.0,
                    "effective_bandwidth_gbps": per_port_bw,
                    "bandwidth_utilization_pct": util_pct,
                    "aggregate_bandwidth_gbps": (per_port_bw * hosts if hosts else float("nan")),
                    "pct_deviation_from_steady": ((1.0 / float(jct)) / steady_mean - 1.0) * 100.0,
                    "is_warmup": k <= warmup,
                }
            )
            elapsed_s += float(jct)
            size_elapsed_s += float(jct)
    if not rows:
        logger.warning("iteration_samples: no usable jct_samples")
        return None
    df = pd.DataFrame(rows, columns=TABLE_COLUMNS["iteration_samples"])
    # Ordered categorical so groupby/legend order follows numeric size
    # (lexical order puts "1 GB" before "128 MB").
    # Deduped: labels are rounded, so two close sizes can share one.
    label_order = list(
        dict.fromkeys(format_msg_size(mb) for mb in sorted(df["message_size_mb"].unique()))
    )
    df["data_size_label"] = pd.Categorical(
        df["data_size_label"], categories=label_order, ordered=True
    )
    return df


def build_fct_samples(loader: RunDataLoader) -> pd.DataFrame | None:
    """One row per (message size, FCT sample), seconds.

    Prefers per-size fct_samples/jct_samples (enables color_by size);
    falls back to the run-level metrics.fct_samples block, labeled with
    the largest sweep size (that block is recorded for the largest size).
    """
    sweep = loader.sweep_results()
    fabric = loader.topology_name()
    rows: list[dict] = []
    sized: list[tuple[float, list]] = []
    for r in sweep:
        mb = r.get("message_size_mb")
        samples = r.get("fct_samples") or r.get("jct_samples")
        if mb is None or not samples:
            continue
        sized.append((float(mb), samples))
    if sized:
        largest_mb = max(mb for mb, _ in sized)
        for mb, samples in sized:
            label = format_msg_size(mb)
            for s in samples:
                rows.append(
                    {
                        "fabric": fabric,
                        "data_size_label": label,
                        "message_size_mb": mb,
                        "fct_s": float(s),
                        "is_largest_size": mb == largest_mb,
                    }
                )
    else:
        global_samples = loader.fct_samples()
        if not global_samples:
            logger.warning("fct_samples: no per-size or run-level FCT/JCT samples")
            return None
        sizes = [float(r["message_size_mb"]) for r in sweep if r.get("message_size_mb") is not None]
        largest_mb = max(sizes) if sizes else float("nan")
        label = format_msg_size(largest_mb) if sizes else "run"
        for s in global_samples:
            rows.append(
                {
                    "fabric": fabric,
                    "data_size_label": label,
                    "message_size_mb": largest_mb,
                    "fct_s": float(s),
                    "is_largest_size": True,
                }
            )
    if not rows:
        logger.warning("fct_samples: sized entries produced no rows")
        return None
    return pd.DataFrame(rows, columns=TABLE_COLUMNS["fct_samples"])


# Handles: what the report writes instead of a bare name. Their columns are
# the builders' own TABLE_COLUMNS lists, so a handle cannot drift from what
# its builder emits.
SWEEP = source_handle(f"{NAMESPACE}.sweep_summary", TABLE_COLUMNS["sweep_summary"])
"""Handle for the per-message-size summary source."""

ITER = source_handle(
    f"{NAMESPACE}.iteration_samples",
    TABLE_COLUMNS["iteration_samples"],
    empty="No per-iteration JCT samples available.",
)
"""Handle for the per-iteration sample source."""

FCT = source_handle(
    f"{NAMESPACE}.fct_samples", TABLE_COLUMNS["fct_samples"], empty="No FCT samples available."
)
"""Handle for the per-flow completion-time source."""

SOURCES: list[SourceSpec] = [
    SourceSpec(
        name=SWEEP,
        description=(
            "One row per message size: the sweep's stored results and flow completion time "
            "aggregates, plus congestion totals and the overhead factor when a source provides them."
        ),
        builder=build_sweep_summary,
        grain="run",
        # Both optional: a run no provider measured gets null congestion
        # columns and a null overhead factor, which the Summary Table
        # renders as an em dash, so declaring the needs costs it nothing.
        needs=[
            Need(name=CONGESTION_TOTALS, optional=True, on_missing="null_columns"),
            Need(name=PROTOCOL_OVERHEAD, optional=True, on_missing="null_columns"),
        ],
    ),
    SourceSpec(
        name=ITER,
        builder=build_iteration_samples,
        grain="run",
        description="One row per message size and iteration: job completion time, start offset and bandwidth.",
    ),
    SourceSpec(
        name=FCT,
        builder=build_fct_samples,
        grain="run",
        description="One row per flow completion time sample, in seconds, labelled with its message size.",
    ),
]
