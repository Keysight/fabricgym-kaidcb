"""The reporting sources, roles and latency requirement this plugin publishes."""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fabricgym import testing
from fabricgym.reporting import RoleSpec, RunDataLoader, SourceSpec, StoredRun
from fabricgym.workloads import ArtifactSpec, WorkloadMetrics, WorkloadResult

from fabricgym_kaidcb import _reporting, workload_definition
from fabricgym_kaidcb._reporting import (
    CONGESTION_TOTALS,
    LATENCY_IS_ARMED,
    NAMESPACE,
    PER_PORT_COUNTERS,
    PER_QP_LATENCY,
    PROTOCOL_OVERHEAD,
    ROLES,
    SOURCES,
    build_congestion_totals,
    build_interval,
    build_port,
    build_protocol_overhead,
    build_qp,
)

pytestmark = pytest.mark.unit

MB = 1024 * 1024
SIZE_128 = 128 * MB
SIZE_256 = 256 * MB
SIZE_1G = 1024 * MB


def _manifest(
    files: dict[str, str],
    *,
    trials: list[dict] | None = None,
    artifacts: dict[str, str] | None = None,
    tags: dict | None = None,
    declare: tuple[str, ...] = (),
) -> dict:
    """A stored run's manifest as core writes it, declaring one trial's artifact files.

    The plugin block is the runner's shape and ``artifacts`` are what the trial
    recorded on its metrics, by local slug; core qualifies them against the
    workload's declared specs. ``declare`` adds specs the workload does not
    declare, for a slug a test records.
    """
    block = {
        "plugins": {
            NAMESPACE: {
                "schema_version": "1.0.0",
                "trials": trials if trials is not None else [{"tag": "t0", "files": files}],
            }
        }
    }
    result = WorkloadResult(
        metrics=WorkloadMetrics(jct_seconds=1.0, artifacts=artifacts or {}),
        manifest_artifacts=block,
    )
    workload = dataclasses.replace(
        workload_definition,
        artifacts=[
            *workload_definition.artifacts,
            *(ArtifactSpec(slug=slug, name=slug) for slug in declare),
        ],
    )
    with tempfile.TemporaryDirectory() as base:
        run = testing.finished_run(
            Path(base), "r", tags={} if tags is None else tags, result=result, workload=workload
        )
        return StoredRun.from_dir(run).loader.manifest()


def _loader(tmp_path, files: dict[str, str], **extra) -> RunDataLoader:
    return RunDataLoader.from_manifest(_manifest(files, **extra), run_path=tmp_path)


def _write(tmp_path, name: str, frame: pd.DataFrame) -> str:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    frame.to_csv(artifacts / name, index=False)
    return f"artifacts/{name}"


def _qp_frame(sizes: list[int], retx: list[float], ecn: list[float]) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "Source Rank": list(range(len(sizes))),
            "Destination Rank": [i + 1 for i in range(len(sizes))],
            "Data size (B)": sizes,
            "Frames ReTx": retx,
            "ECN CE Rx": ecn,
            "Min latency (ns)": [400.0] * len(sizes),
            "Avg latency (ns)": [500.0] * len(sizes),
            "Max latency (ns)": [600.0] * len(sizes),
        }
    )


def _role(name: str) -> RoleSpec:
    return next(spec for spec in ROLES if spec.name == name)


def _filled(source: str, role: str, loader: RunDataLoader) -> pd.DataFrame:
    """What ``source`` fills ``role`` with: its frame, through the binding's adapter.

    The path a report takes before it judges the frame against the role.
    """
    spec = next(spec for spec in SOURCES if spec.name == source)
    binding = next(b for b in spec.provides if b.role == role)
    frame = spec.builder(loader)
    assert frame is not None
    return binding.adapt(frame) if binding.adapt is not None else frame


# --- passthrough sources -----------------------------------------------


def test_the_qp_source_concatenates_every_trials_rows(tmp_path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    for tag in ("t0", "t1"):
        _qp_frame([SIZE_128], [1.0], [2.0]).to_csv(artifacts / f"{tag}_qp.csv", index=False)
    manifest = _manifest(
        {},
        trials=[
            {"tag": "t0", "files": {"qp": "artifacts/t0_qp.csv"}},
            {"tag": "t1", "files": {"qp": "artifacts/t1_qp.csv"}},
        ],
    )

    frame = build_qp(RunDataLoader.from_manifest(manifest, run_path=tmp_path))

    assert frame is not None
    assert len(frame) == 2


def test_a_passthrough_source_derives_the_message_size_in_mb(tmp_path):
    rel = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128], [1.0], [2.0]))

    frame = build_qp(_loader(tmp_path, {"qp": rel}))

    assert frame is not None
    assert frame["message_size_mb"].tolist() == [128.0]


def test_a_missing_artifact_yields_no_frame_rather_than_raising(tmp_path):
    assert build_qp(_loader(tmp_path, {})) is None
    assert build_port(_loader(tmp_path, {})) is None
    assert build_interval(_loader(tmp_path, {})) is None


def test_a_declared_artifact_missing_from_disk_is_skipped_without_raising(tmp_path):
    # A manifest can outlive its artifacts (a pruned results directory, a
    # partially copied run). Reading one is non-fatal: the source yields no
    # frame and the charts bound to it degrade.
    assert build_qp(_loader(tmp_path, {"qp": "artifacts/gone_qp.csv"})) is None


# --- roles and adapters ------------------------------------------------


def test_every_role_binding_names_a_role_this_plugin_registers():
    declared = {spec.name for spec in ROLES}
    bound = {binding.role for spec in SOURCES for binding in spec.provides}

    assert bound <= declared


def test_the_four_roles_and_five_sources_are_published_under_the_namespace():
    assert [spec.name for spec in ROLES] == [
        f"{NAMESPACE}.per_qp_latency",
        f"{NAMESPACE}.per_port_counters",
        f"{NAMESPACE}.congestion_totals",
        f"{NAMESPACE}.protocol_overhead",
    ]
    assert [spec.name for spec in SOURCES] == [
        f"{NAMESPACE}.qp",
        f"{NAMESPACE}.port",
        f"{NAMESPACE}.interval",
        f"{NAMESPACE}.congestion_by_size",
        f"{NAMESPACE}.rocev2_overhead",
    ]


def test_the_latency_adapter_renames_dse_headers_into_the_role_schema(tmp_path):
    rel = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128], [1.0], [2.0]))

    frame = _filled(f"{NAMESPACE}.qp", PER_QP_LATENCY, _loader(tmp_path, {"qp": rel}))

    assert testing.role_violations(frame, _role(PER_QP_LATENCY)) == []
    assert frame["latency_avg_ns"].tolist() == [500.0]


def test_numeric_chassis_ports_still_fill_the_per_port_role(tmp_path):
    # An AresONE names its ports 11, 13, 14 in DSE's port CSV; read back,
    # pandas infers int64 and the role's `port: str` column fails its schema,
    # refusing every chart bound to the role. Found on the OTG plugin's live
    # gate, whose sources read the same way.
    rel = _write(
        tmp_path,
        "t0_port.csv",
        pd.DataFrame(
            {
                "Chassis Address": ["chassis.example"] * 3,
                "Chassis Port": [11, 13, 14],
                "Pause Frames Rx": [0.0, 1.0, 2.0],
            }
        ),
    )

    frame = _filled(f"{NAMESPACE}.port", PER_PORT_COUNTERS, _loader(tmp_path, {"port": rel}))

    assert testing.role_violations(frame, _role(PER_PORT_COUNTERS)) == []
    assert frame["port"].tolist() == ["11", "13", "14"]


def test_the_adapter_drops_columns_the_role_does_not_declare(tmp_path):
    # A chart binding a DSE header that survived the adapter would work
    # against this provider and no other, which is what the role prevents.
    rel = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128], [1.0], [2.0]))
    frame = build_qp(_loader(tmp_path, {"qp": rel}))
    binding = next(b for b in SOURCES[0].provides if b.role == PER_QP_LATENCY)
    assert binding.adapt is not None

    adapted = binding.adapt(frame)

    assert "Avg latency (ns)" not in adapted.columns
    assert "Frames ReTx" not in adapted.columns


# --- congestion_totals -------------------------------------------------


def test_congestion_totals_sums_each_size_separately(tmp_path):
    qp = _write(
        tmp_path,
        "t0_qp.csv",
        _qp_frame([SIZE_128, SIZE_128, SIZE_256], [2.0, 4.0, 1.0], [7.0, 3.0, 5.0]),
    )

    frame = build_congestion_totals(_loader(tmp_path, {"qp": qp}))

    assert frame is not None
    by_size = frame.set_index("message_size_bytes")
    assert by_size.loc[SIZE_128, "frames_retx"] == 6.0
    assert by_size.loc[SIZE_256, "frames_retx"] == 1.0
    assert by_size.loc[SIZE_128, "ecn_ce_rx"] == 10.0


def test_congestion_totals_conforms_to_its_own_role_schema(tmp_path):
    qp = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128], [2.0], [7.0]))
    interval = _write(
        tmp_path,
        "t0_interval.csv",
        pd.DataFrame({"Data size (B)": [SIZE_128], "PFC Rx": [11.0]}),
    )

    frame = build_congestion_totals(_loader(tmp_path, {"qp": qp, "interval": interval}))

    assert frame is not None
    assert testing.role_violations(frame, _role(CONGESTION_TOTALS)) == []


def test_pfc_comes_from_the_interval_artifact_when_the_port_csv_lacks_the_size(tmp_path):
    """DSE >= 2.16 port CSVs have no ``Data size (B)`` column; pfc_rx must
    come from the interval artifact (DSE's DATASIZE_BREAKDOWN), which keeps
    one labeled row per size on every known DSE version."""
    qp = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128, SIZE_256], [2.0, 4.0], [7.0, 3.0]))
    # 2.16+ shape: per-(port, size) rows survive but carry no size label.
    port = _write(
        tmp_path,
        "t0_port.csv",
        pd.DataFrame({"Chassis Port": ["1/1", "1/2"], "Pause Frames Rx": [3.0, 7.0]}),
    )
    interval = _write(
        tmp_path,
        "t0_interval.csv",
        pd.DataFrame({"Data size (B)": [SIZE_128, SIZE_256], "PFC Rx": [11.0, 22.0]}),
    )

    frame = build_congestion_totals(
        _loader(tmp_path, {"qp": qp, "port": port, "interval": interval})
    )

    assert frame is not None
    by_size = frame.set_index("message_size_bytes")["pfc_rx"]
    assert by_size[SIZE_128] == 11.0
    assert by_size[SIZE_256] == 22.0


def test_pfc_falls_back_to_the_port_artifact_for_a_pre_2_16_run(tmp_path):
    """Old runs saved no interval artifact, but their port CSV still
    carried the size column, so the port-based sum is the only source."""
    qp = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128], [2.0], [7.0]))
    port = _write(
        tmp_path,
        "t0_port.csv",
        pd.DataFrame(
            {
                "Chassis Port": ["1/1", "1/2"],
                "Data size (B)": [SIZE_128, SIZE_128],
                "Pause Frames Rx": [4.0, 6.0],
            }
        ),
    )

    frame = build_congestion_totals(_loader(tmp_path, {"qp": qp, "port": port}))

    assert frame is not None
    assert frame.set_index("message_size_bytes").loc[SIZE_128, "pfc_rx"] == 10.0


def test_the_interval_artifact_wins_over_the_port_artifact(tmp_path):
    qp = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128], [2.0], [7.0]))
    port = _write(
        tmp_path,
        "t0_port.csv",
        pd.DataFrame(
            {
                "Chassis Port": ["1/1", "1/2"],
                "Data size (B)": [SIZE_128, SIZE_128],
                "Pause Frames Rx": [4.0, 6.0],
            }
        ),
    )
    interval = _write(
        tmp_path,
        "t0_interval.csv",
        pd.DataFrame({"Data size (B)": [SIZE_128], "PFC Rx": [12.0]}),
    )

    frame = build_congestion_totals(
        _loader(tmp_path, {"qp": qp, "port": port, "interval": interval})
    )

    assert frame is not None
    # 12 from the interval artifact, not the 4 + 6 port sum.
    assert frame.set_index("message_size_bytes").loc[SIZE_128, "pfc_rx"] == 12.0


def test_a_size_no_artifact_reported_is_null_not_a_neighbours_total(tmp_path):
    qp = _write(tmp_path, "t0_qp.csv", _qp_frame([SIZE_128], [2.0], [7.0]))
    interval = _write(
        tmp_path,
        "t0_interval.csv",
        pd.DataFrame({"Data size (B)": [SIZE_128, SIZE_1G], "PFC Rx": [11.0, 5.0]}),
    )

    frame = build_congestion_totals(_loader(tmp_path, {"qp": qp, "interval": interval}))

    assert frame is not None
    by_size = frame.set_index("message_size_bytes")
    # 1 GB appears in the interval artifact but has no QP rows.
    assert by_size.loc[SIZE_1G, "pfc_rx"] == 5.0
    assert np.isnan(by_size.loc[SIZE_1G, "frames_retx"])


def test_congestion_totals_yields_no_frame_without_any_artifact(tmp_path):
    assert build_congestion_totals(_loader(tmp_path, {})) is None


# --- protocol_overhead -------------------------------------------------


def _mtu(mtu: int, slug: str = "ethernet_mtu") -> dict[str, str]:
    """The trial's recorded MTU, as the runner stamps it on the metrics: a string."""
    return {slug: str(mtu)}


def test_a_recorded_ib_mtu_wins_over_the_ethernet_mtu_derivation(tmp_path):
    # When the plugin one day records the negotiated IB MTU directly
    # (it declares no such artifact today, so the workload gains one here), it
    # must win over the ethernet_mtu-derived value.
    artifacts = {**_mtu(9000), **_mtu(2048, slug="ib_mtu")}
    loader = _loader(tmp_path, {}, artifacts=artifacts, declare=("ib_mtu",))

    frame = build_protocol_overhead(loader)

    assert frame is not None
    assert frame["protocol_overhead"].iloc[0] == pytest.approx(2110 / 2048)


def test_the_overhead_is_derived_from_a_recorded_ethernet_mtu(tmp_path):
    loader = _loader(tmp_path, {}, artifacts=_mtu(9000))

    frame = build_protocol_overhead(loader)

    assert frame is not None
    assert frame["protocol_overhead"].iloc[0] == pytest.approx(4158 / 4096)


def test_a_manifest_predating_the_mtu_recording_assumes_the_plugin_default(tmp_path):
    # Every such run used the plugin default of 9000, so assume it.
    loader = _loader(tmp_path, {}, tags={"workload": "kaidcb"})

    frame = build_protocol_overhead(loader)

    assert frame is not None
    assert frame["protocol_overhead"].iloc[0] == pytest.approx(4158 / 4096)


def test_a_recorded_mtu_wins_over_the_plugin_default(tmp_path):
    loader = _loader(tmp_path, {}, tags={"workload": "kaidcb"}, artifacts=_mtu(1500))

    frame = build_protocol_overhead(loader)

    assert frame is not None
    assert frame["protocol_overhead"].iloc[0] == pytest.approx(1086 / 1024)


def test_no_overhead_frame_when_the_run_is_not_identifiable_as_rocev2(tmp_path):
    # No workload tag and no recorded MTU: H is not derivable, so there is
    # nothing to publish and the consumer's column stays null.
    assert build_protocol_overhead(_loader(tmp_path, {})) is None


def test_the_overhead_frame_conforms_to_its_own_role_schema(tmp_path):
    frame = build_protocol_overhead(_loader(tmp_path, {}, artifacts=_mtu(9000)))

    assert frame is not None
    assert testing.role_violations(frame, _role(PROTOCOL_OVERHEAD)) == []


# --- the per-QP latency validity requirement ---------------------------


def _latency_frame(avg_ns: float) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "latency_min_ns": [avg_ns * 0.9],
            "latency_avg_ns": [avg_ns],
            "latency_max_ns": [avg_ns * 1.1],
        }
    )


def test_unarmed_latency_instrumentation_is_unmet():
    # Half the 32-bit wrap: the signature of a timestamp the transmitter
    # never wrote.
    outcome = LATENCY_IS_ARMED.check(_latency_frame(_reporting._QP_LATENCY_WRAP_NS / 2))

    assert outcome.status == "unmet"
    # The rendered median, not just the explanation: this number is shown to
    # an operator as a measurement, so a units or precision slip has to fail
    # here. 2**32 * 2.5 / 2 ns = 5.368... s.
    assert "latency is 5.37 s" in outcome.message


def test_plausible_per_hop_latency_is_satisfied():
    outcome = LATENCY_IS_ARMED.check(_latency_frame(50_000.0))  # 50 us

    assert outcome.status == "satisfied"


def test_a_run_with_no_qp_table_is_not_accused_of_bad_latency():
    assert LATENCY_IS_ARMED.check(None).status == "satisfied"


def test_the_requirement_is_scoped_to_the_latency_columns_only():
    """Column scoping is what keeps the suppression off this plugin's
    retransmission heatmap, which is built from the same table."""
    assert LATENCY_IS_ARMED.columns == (
        "latency_min_ns",
        "latency_avg_ns",
        "latency_max_ns",
    )
    assert "frames_retx" not in LATENCY_IS_ARMED.columns
    assert LATENCY_IS_ARMED.binding == PER_QP_LATENCY


def test_only_the_qp_source_carries_the_latency_requirement():
    carrying = [spec.name for spec in SOURCES if spec.requirements]

    assert carrying == [f"{NAMESPACE}.qp"]


def test_the_entry_point_objects_are_role_and_source_specs():
    """`ROLES` and `SOURCES` are what the entry points resolve to, so a
    wrong type there is a broken install rather than a bad chart."""
    assert all(isinstance(spec, RoleSpec) for spec in ROLES)
    assert all(isinstance(spec, SourceSpec) for spec in SOURCES)
