"""The collective sweep report's definition, pinned.

`test_report_parity.py` pins the figures the report draws; this pins what
the definition *says*: every chart's spec parameters, heading and
What/Why, every requirement's statement and scope, every
criterion's bound text, and what the four manifest checks conclude over
hand-built manifests.

The snapshot is fabricgym core's snapshot of the report before it moved
here, with the ids renamed to ``keysight.kaidcb.*``, the dropped
``comparable_bandwidth`` requirement removed (D11) and the summary-presence
requirement added first (``has_kaidcb_sweep``, D6); nothing else differs.
"""

import json
from pathlib import Path

import pytest
from fabricgym.reporting import Section

from fabricgym_kaidcb._report import REPORT

pytestmark = pytest.mark.unit

SNAPSHOT = Path(__file__).parent / "data" / "report_definition.json"


def definition(report) -> dict:
    return {
        "id": report.id,
        "title": report.title,
        "prose": report.prose,
        "requirements": [
            {
                "statement": r.statement,
                "scope": r.scope,
                "quantifier": r.quantifier,
                "kind": r.kind,
                "binding": r.binding,
                "columns": list(r.columns),
            }
            for r in report.requirements()
        ],
        "criteria": [
            {
                "id": c.id,
                "statement": c.statement,
                "value": {
                    "type": type(c.value).__name__,
                    "binding": c.value.binding,
                    "column": c.value.column,
                    "agg": c.value.agg,
                },
                "bound": c.bound.statement(),
                "per_run": c.per_run,
            }
            for c in report.criteria
        ],
        "sections": [
            {
                "key": s.key,
                "title": s.title,
                "per_fabric": s.per_fabric,
                "collapsible": s.collapsible,
                "charts": [
                    {
                        "id": e.id,
                        "heading": e.heading,
                        "what": e.what,
                        "why": e.why,
                        "spec": e.chart.model_dump(mode="json"),
                    }
                    for e in s.charts
                ],
            }
            for s in report.sections
            if isinstance(s, Section)
        ],
    }


def test_the_definition_matches_the_snapshot():
    expected = json.loads(SNAPSHOT.read_text())
    assert definition(REPORT) == expected


def test_the_report_and_its_role_are_under_the_kaidcb_namespace():
    from fabricgym_kaidcb._report import PER_QP_LATENCY

    assert REPORT.id == "keysight.kaidcb.collective_sweep"
    assert PER_QP_LATENCY == "keysight.kaidcb.per_qp_latency"


def test_no_requirement_reads_the_workload_tag():
    """D6/D11: the report applies by its data; the NCCL tag check is gone."""
    statements = [r.statement for r in REPORT.requires]
    assert "every run's workload reports comparable bandwidth semantics" not in statements


class _ManifestOnly:
    """The loader methods the manifest checks call: a run recorded without telemetry."""

    def __init__(self, manifest: dict) -> None:
        self._manifest = manifest

    def manifest(self) -> dict:
        return self._manifest

    def timeseries(self) -> None:
        return None


LOSSLESS_FINDING = (
    "Lossless workload detected without diagnostic telemetry. "
    "Consider collecting PFC counters and buffer occupancy data."
)
NOT_A_SWEEP = (
    "metrics.type is {!r}: this run is not a message-size sweep, "
    "which is the only thing this report describes"
)

HAS_METRICS = "the run's manifest carries a metrics block"
IS_SWEEP = "the run's metrics.type is 'sweep'"
DECLARES_DIMENSION = "the run declares the dimension it swept"
LOSSLESS = "a lossless run carries diagnostic telemetry"


def _pfc(priorities: str) -> dict:
    """A manifest whose trial recorded these PFC priorities, as a run records them."""
    entry = {"value": priorities, "name": "PFC Priorities", "show_in_results_show": True}
    return {"plugin_artifacts": {"keysight.kaidcb.pfc_priorities": entry}}


# (statement, manifest, expected status, expected message or None when satisfied)
CASES = [
    (HAS_METRICS, {}, "unmet", "manifest carries no metrics block; there is nothing to report on"),
    (
        HAS_METRICS,
        {"metrics": {}},
        "unmet",
        "manifest carries no metrics block; there is nothing to report on",
    ),
    (HAS_METRICS, {"metrics": {"type": "sweep"}}, "satisfied", None),
    (IS_SWEEP, {"metrics": {}}, "satisfied", None),
    (IS_SWEEP, {"metrics": {"type": "sweep"}}, "satisfied", None),
    (IS_SWEEP, {"metrics": {"type": "single"}}, "unmet", NOT_A_SWEEP.format("single")),
    (IS_SWEEP, {"metrics": {"type": None}}, "unmet", NOT_A_SWEEP.format(None)),
    (DECLARES_DIMENSION, {}, "satisfied", None),
    (DECLARES_DIMENSION, {"metrics": {}}, "satisfied", None),
    (DECLARES_DIMENSION, {"metrics": {"sweep_dimension": "message_size"}}, "satisfied", None),
    (
        DECLARES_DIMENSION,
        {"metrics": {"sweep_dimension": None}},
        "unmet",
        "manifest declares metrics.sweep_dimension empty: this run swept no dimension",
    ),
    (
        DECLARES_DIMENSION,
        {"metrics": {"sweep_dimension": ""}},
        "unmet",
        "manifest declares metrics.sweep_dimension empty: this run swept no dimension",
    ),
    (LOSSLESS, {}, "satisfied", None),
    (LOSSLESS, _pfc("3"), "finding", LOSSLESS_FINDING),
    (LOSSLESS, _pfc("0,3"), "finding", LOSSLESS_FINDING),
    (LOSSLESS, {**_pfc("3"), "diagnostics": {}}, "finding", LOSSLESS_FINDING),
    (LOSSLESS, _pfc("off"), "satisfied", None),
    (LOSSLESS, _pfc(""), "satisfied", None),
    # Fields core no longer writes say nothing about the run: they are not read.
    (LOSSLESS, {"workload": {"kind": "nccl"}}, "satisfied", None),
    (LOSSLESS, {"topology": {"transport_type": "rdma"}}, "satisfied", None),
]


@pytest.mark.parametrize(("statement", "manifest", "status", "message"), CASES)
def test_manifest_checks_conclude_the_same(statement, manifest, status, message):
    requirement = next(r for r in REPORT.requires if r.statement == statement)
    outcome = requirement.check(_ManifestOnly(manifest))
    assert outcome.status == status
    if message is not None:
        assert outcome.message == message
