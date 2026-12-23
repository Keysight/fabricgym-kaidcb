"""Stored runs and registries for the collective sweep report's tests.

The runs are built by core's own writer (``tests.runs``), tagged ``kaidcb`` as
this plugin's runs are: kaidcb's sources are eligible for a run by that tag.

Registries come from ``report_registries``: see why there.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
import pandas as pd
import pytest
from fabricgym.reporting import RoleBinding, SourceSpec, StoredRun

from fabricgym_kaidcb._reporting import CONGESTION_TOTALS
from tests._skip_gate import pytest_sessionfinish  # noqa: F401
from tests.dse import DSE_REASON, wheels_present
from tests.report_registries import registries
from tests.runs import kaidcb_run, stored_run


@pytest.fixture(autouse=True)
def _dse_wheels(request: pytest.FixtureRequest) -> None:
    """Skip a ``@dse`` test when the DSE wheels are absent."""
    if request.node.get_closest_marker("dse") and not wheels_present():
        pytest.skip(DSE_REASON)


@pytest.fixture(autouse=True)
def _close_figures():
    """Close all matplotlib figures after each test to prevent memory leaks."""
    yield
    plt.close("all")


def _topology_artifact(tiers: int) -> dict:
    """A topology artifact with ``tiers`` distinct switch tiers."""
    nodes: list[dict] = [
        {"name": "host1", "role": "host"},
        {"name": "host2", "role": "host"},
        {"name": "leaf1", "role": "leaf", "tier": 1},
    ]
    if tiers > 1:
        nodes.append({"name": "spine1", "role": "spine", "tier": 2})
    return {"nodes": nodes, "links": []}


def _quiet_watermark_timeseries() -> pd.DataFrame:
    """Queue-watermark telemetry whose peak (1024 B) stays under the noise floor."""
    return pd.DataFrame(
        {
            "metric": ["fabricgym_queue_shared_watermark_bytes"] * 3,
            "timestamp": [1000, 2000, 3000],
            "value": [512.0, 1024.0, 256.0],
            "node": ["leaf1", "leaf1", "leaf1"],
            "interface": ["Ethernet0"] * 3,
            "queue": ["3", "3", "3"],
        }
    )


def _fabric_telemetry() -> pd.DataFrame:
    """Switch-side telemetry every fabric-health and buffer chart can read."""
    rows: list[dict] = []
    for timestamp, octets in ((1000, 0.0), (2000, 1.25e9), (3000, 2.5e9)):
        rows.append(
            {
                "metric": "fabricgym_iface_out_octets",
                "timestamp": timestamp,
                "value": octets,
                "node": "leaf1",
                "interface": "Ethernet1",
                "queue": "",
                "qdisc": "",
            }
        )
    for metric, scale in (
        ("fabricgym_queue_shared_watermark_bytes", 1.0),
        ("fabricgym_queue_watermark_bytes", 1.5),
        ("fabricgym_queue_current_occupancy_bytes", 0.75),
    ):
        for timestamp, watermark in ((1000, 8192.0), (2000, 16384.0), (3000, 4096.0)):
            rows.append(
                {
                    "metric": metric,
                    "timestamp": timestamp,
                    "value": watermark * scale,
                    "node": "leaf1",
                    "interface": "Ethernet1",
                    "queue": "3",
                    "qdisc": "",
                }
            )
    for node, pause_frames in (("leaf1", 120.0), ("spine1", 45.0)):
        rows.append(
            {
                "metric": "fabricgym_pfc_in_priority_pkts",
                "timestamp": 1000,
                "value": pause_frames,
                "node": node,
                "interface": "Ethernet1",
                "queue": "3",
                "qdisc": "3",
            }
        )
    return pd.DataFrame(rows)


@pytest.fixture
def write_run(tmp_path: Path):
    """Write a kaidcb run (and optional siblings) into its own run directory."""

    def _write(
        *,
        name: str = "run",
        topology_name: str = "clos-8h",
        topology_artifact: dict | None = None,
        timeseries: pd.DataFrame | None = None,
        artifacts: dict[str, pd.DataFrame] | None = None,
        **run: Any,
    ) -> StoredRun:
        run_dir = kaidcb_run(tmp_path, name, timeseries=timeseries, artifacts=artifacts, **run)
        return stored_run(run_dir, topology_name=topology_name, topology_artifact=topology_artifact)

    return _write


@pytest.fixture
def sample_run(write_run):
    """The plain stored run: three swept sizes, no topology artifact, no telemetry."""
    return write_run()


@pytest.fixture
def single_tier_run(write_run):
    """A run whose topology artifact records one switch tier."""
    return write_run(
        name="single-tier", topology_name="flat-4h", topology_artifact=_topology_artifact(1)
    )


@pytest.fixture
def multi_tier_run(write_run):
    """A run whose topology artifact records leaf and spine tiers."""
    return write_run(name="multi-tier", topology_artifact=_topology_artifact(2))


@pytest.fixture
def telemetry_run(write_run):
    """A multi-tier run carrying real switch-side telemetry."""
    return write_run(
        name="telemetry",
        topology_artifact=_topology_artifact(2),
        timeseries=_fabric_telemetry(),
    )


@pytest.fixture
def quiet_buffer_run(write_run):
    """A run with queue telemetry that never crossed the noise floor."""
    return write_run(
        name="quiet-buffers",
        topology_artifact=_topology_artifact(2),
        timeseries=_quiet_watermark_timeseries(),
    )


CONGESTION_ARTIFACT = "congestion"
"""Stem ``write_run`` writes the stand-in provider's table under."""


def _congestion_artifact(frames_retx: float) -> pd.DataFrame:
    """A ``congestion_totals``-shaped table for the sample sweep's three sizes."""
    sizes = [256, 1024, 4096]
    return pd.DataFrame(
        {
            "message_size_bytes": [int(mb * 1024 * 1024) for mb in sizes],
            "frames_retx": [frames_retx] * len(sizes),
            "ecn_ce_rx": [0.0] * len(sizes),
            "pfc_rx": [0.0] * len(sizes),
        }
    )


@pytest.fixture
def retx_run(write_run):
    """A run carrying a congestion table no registered provider reads by default."""
    return write_run(
        name="retx",
        artifacts={CONGESTION_ARTIFACT: _congestion_artifact(frames_retx=41.0)},
    )


@pytest.fixture
def congestion_provider():
    """``generate()``/``check()`` kwargs adding a stand-in congestion provider.

    Fills kaidcb's own ``congestion_totals`` role from the table ``retx_run``
    writes, in the role's column names, so the test needs no DSE artifact.
    Passed as an extra source, which is eligible for any run.
    """

    def build(loader):
        path = loader.run_path / "artifacts" / f"{CONGESTION_ARTIFACT}.csv"
        return pd.read_csv(path) if path.exists() else None

    return {
        **registries(),
        "extra_sources": [
            SourceSpec(
                name="test.standin.congestion",
                builder=build,
                provides=[RoleBinding(role=CONGESTION_TOTALS)],
            )
        ],
    }
