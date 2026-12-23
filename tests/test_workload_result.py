"""workload_result(): one collected trial as the results a run stores.

The persistence step the CLI runner always did after collect(), public so
an embedder driving KaiDcbSession itself (a run_trials() callable, say)
stores exactly what the CLI stores.
"""

import pandas as pd
import pytest
from fabricgym.workloads import WorkloadMetrics

from fabricgym_kaidcb import KaiDcbTrialResult, workload_result

pytestmark = pytest.mark.unit


def _collected() -> KaiDcbTrialResult:
    return KaiDcbTrialResult(
        trial_id="uuid-7",
        metrics=WorkloadMetrics(
            jct_seconds=1.0,
            sweep_results=[{"message_size_mb": 64.0, "jct_mean": 1.0}],
            artifacts={},
        ),
        frames={
            "summary": pd.DataFrame({"a": [1]}),
            "qp_metrics": pd.DataFrame({"b": [2]}),
            "datasize_breakdown": pd.DataFrame({"c": [3]}),
        },
        request_json="{}",
        fabric_model="blackbox",
        ethernet_mtu=4500,
        pfc_priorities="3",
        dcqcn_enabled=True,
        collective_algorithm="ALGO_ALL_TO_ALL_PARALLEL",
    )


def test_each_frame_is_written_under_the_label_with_its_artifact_kind(tmp_path):
    workload_result(_collected(), tmp_path, label="a2a")

    assert pd.read_csv(tmp_path / "a2a_summary.csv")["a"].tolist() == [1]
    assert pd.read_csv(tmp_path / "a2a_qp.csv")["b"].tolist() == [2]
    assert pd.read_csv(tmp_path / "a2a_interval.csv")["c"].tolist() == [3]


def test_the_plugin_block_names_the_files_relative_to_the_run_dir(tmp_path):
    result = workload_result(_collected(), tmp_path, label="a2a")

    assert result.manifest_artifacts == {
        "plugins": {
            "keysight.kaidcb": {
                "schema_version": "1.0.0",
                "trials": [
                    {
                        "tag": "a2a",
                        "files": {
                            "summary": "artifacts/a2a_summary.csv",
                            "qp": "artifacts/a2a_qp.csv",
                            "interval": "artifacts/a2a_interval.csv",
                        },
                    }
                ],
            }
        }
    }


def test_the_metrics_keep_the_sweep_and_gain_what_reached_the_wire(tmp_path):
    metrics = workload_result(_collected(), tmp_path, label="a2a").metrics

    assert metrics.sweep_results == [{"message_size_mb": 64.0, "jct_mean": 1.0}]
    assert metrics.artifacts["kaidcb_uuid"] == "uuid-7"
    assert metrics.artifacts["ethernet_mtu"] == "4500"
    assert metrics.artifacts["dcqcn_enabled"] == "true"
    assert metrics.artifacts["fabric_model"] == "blackbox"
