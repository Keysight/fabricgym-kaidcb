"""Unit tests for the DSE client proto builders and phase coroutines."""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


import asyncio
import json
import threading
from unittest.mock import AsyncMock, MagicMock

import grpc
import pandas as pd
from keysight_dse_models import bind_pb2, common_pb2, dse_pb2
from keysight_dse_models.dse_models import StorageV2_DataFileType

from fabricgym_kaidcb._dse import (
    DseLoop,
    DseStateUnavailable,
    abort_current_trial,
    collect_frames,
    get_current_trial,
    parse_data_size,
    prepare_trial,
    start_run,
    trial_state,
    trial_sweep_info,
    uuid_from_tags,
)
from fabricgym_kaidcb._trial import RankConfig, TrialSpec
from tests.dse_fakes import dse_client_fake

pytestmark = pytest.mark.dse


def test_parse_data_size_handles_units():
    assert parse_data_size("1024") == 1024
    assert parse_data_size("1KB") == 1024
    assert parse_data_size("2GB") == 2 * 1024**3
    assert parse_data_size("128MB") == 128 * 1024**2


def test_parse_data_size_extra_units():
    """Verify TB and bare-B branches and that suffix dispatch is exact."""
    assert parse_data_size("1TB") == 1024**4
    assert parse_data_size("1T") == 1024**4
    assert parse_data_size("1B") == 1
    assert parse_data_size("1G") == 1024**3
    # MB-then-M dispatch ordering — endswith("MB") must win.
    assert parse_data_size("1MB") == 1024**2


def test_mac_from_ip_rejects_hostname():
    from fabricgym_kaidcb._trial import _mac_from_ip

    with pytest.raises(ValueError, match="requires an IPv4 dotted-decimal"):
        _mac_from_ip("not-an-ip.example.com")


def test_mac_from_ip_rejects_out_of_range_octet():
    from fabricgym_kaidcb._trial import _mac_from_ip

    with pytest.raises(ValueError, match="requires an IPv4 dotted-decimal"):
        _mac_from_ip("192.168.1.999")


def test_mac_from_ip_produces_valid_six_byte_mac():
    from fabricgym_kaidcb._trial import _mac_from_ip

    mac = _mac_from_ip("192.168.3.5")
    parts = mac.split(":")
    assert len(parts) == 6
    assert all(len(p) == 2 for p in parts)
    assert mac == "00:c0:a8:03:05:00"


def _single_rank_params(**kwargs) -> TrialSpec:
    """Minimal TrialSpec for a single-rank trial.

    The collective/sizes/tag it used to declare are TRIAL_DEFAULTS now, so
    the spec carries only the rank and whatever the caller overrides."""
    return TrialSpec(
        ranks=[
            RankConfig(
                rank_id=0,
                chassis_ip="192.0.2.10",
                port_id="1.1",
                host_ip="192.168.3.2",
                gw_ip="192.168.3.1",
                speed_mode=common_pb2.SpeedMode.MODE_100GE_PAM4_106G_RS_FEC,
            ),
        ],
        **kwargs,
    )


def _fake_binding() -> "bind_pb2.Binding":
    fake_binding = bind_pb2.Binding()
    fake_binding.custom_binding.physical_bindings.add()
    fake_binding.custom_binding.nic_bindings.add()
    return fake_binding


class TestRestorePortSizeLabels:
    """DSE >= 2.16 PORT_METRICS drops the per-size label columns while
    keeping per-(port, size) rows in size-major blocks. The client
    reconstructs the labels from the sweep order when the shape matches."""

    @staticmethod
    def _unlabeled_port(ports: list[str], n_sizes: int):
        import pandas as pd

        return pd.DataFrame(
            {
                "Chassis Port": ports * n_sizes,
                "Pause Frames Rx": list(range(len(ports) * n_sizes)),
            }
        )

    def test_relabels_size_major_blocks(self):
        from fabricgym_kaidcb._dse import _restore_port_size_labels

        df = self._unlabeled_port(["1.1", "1.2"], n_sizes=3)
        out = _restore_port_size_labels(df, [256, 512, 1024], "all_to_all")
        assert out["Data size (B)"].tolist() == [256, 256, 512, 512, 1024, 1024]
        assert out["Collective"].unique().tolist() == ["all_to_all"]
        # Existing columns and row order are untouched.
        assert out["Pause Frames Rx"].tolist() == list(range(6))

    def test_labeled_frame_passes_through(self):
        import pandas as pd

        from fabricgym_kaidcb._dse import _restore_port_size_labels

        df = pd.DataFrame(
            {
                "Data size (B)": [256, 256],
                "Collective": ["all_to_all", "all_to_all"],
                "Chassis Port": ["1.1", "1.2"],
                "Pause Frames Rx": [1, 2],
            }
        )
        out = _restore_port_size_labels(df, [256], "all_to_all")
        assert out is df

    def test_shape_mismatch_left_unlabeled(self):
        from fabricgym_kaidcb._dse import _restore_port_size_labels

        # 4 rows over 2 ports but a 3-size sweep: 2*3 != 4 → don't guess.
        df = self._unlabeled_port(["1.1", "1.2"], n_sizes=2)
        out = _restore_port_size_labels(df, [256, 512, 1024], "all_to_all")
        assert "Data size (B)" not in out.columns

    def test_block_with_repeated_port_left_unlabeled(self):
        import pandas as pd

        from fabricgym_kaidcb._dse import _restore_port_size_labels

        # Row count matches 2 ports x 2 sizes, but the first block lists
        # port 1.1 twice — not size-major blocks, so don't guess.
        df = pd.DataFrame(
            {
                "Chassis Port": ["1.1", "1.1", "1.2", "1.2"],
                "Pause Frames Rx": [1, 2, 3, 4],
            }
        )
        out = _restore_port_size_labels(df, [256, 512], "all_to_all")
        assert "Data size (B)" not in out.columns


def _fake_summary_df() -> "pd.DataFrame":
    return pd.DataFrame({"instantaneous_throughput_gbps": [42.0]})


class TestPhaseCoroutines:
    async def test_prepare_trial_returns_proto_and_json(self):
        client = dse_client_fake()
        client.create_binding.configure_mock(
            return_value=dse_pb2.CreateBindingResponse(binding=_fake_binding())
        )
        params = _single_rank_params(uuid_str="uuid-1")
        trial, request_json = await prepare_trial(client, params)
        assert "uuid:uuid-1" in list(trial.tags)
        assert json.loads(request_json)  # valid JSON, defaults included

    async def test_an_invalid_infrastructure_never_reaches_create_binding(self):
        """Infrastructure is not part of the Trial — it rides this RPC — so
        this is the only place the vendor's declared constraints can be read
        over it. TierConfig.switch_radix declares max 512."""
        client = dse_client_fake()
        client.create_binding.configure_mock(
            return_value=dse_pb2.CreateBindingResponse(binding=_fake_binding())
        )
        params = _single_rank_params(uuid_str="uuid-1")
        fabric = {"clos": {"tier_configs": [{"switch_radix": 3000}]}}
        with pytest.raises(ValueError, match="switch_radix"):
            await prepare_trial(client, params, fabric=fabric)
        client.create_binding.assert_not_awaited()

    async def test_start_run_returns_unawaited_task(self):
        client = dse_client_fake()
        started = asyncio.Event()

        async def _run_trial_stream(status_callback=None):
            started.set()
            await asyncio.sleep(60)

        # The real Client.run_trial is sync and returns the Task it scheduled.
        client.run_trial.side_effect = lambda status_callback=None: asyncio.create_task(
            _run_trial_stream(status_callback)
        )
        task = await start_run(client, None)
        await asyncio.wait_for(started.wait(), timeout=5)
        assert isinstance(task, asyncio.Task) and not task.done()
        task.cancel()

    async def test_trial_state_reads_raw_stub(self):
        client = dse_client_fake()
        client._dse_client.GetTrialState = AsyncMock(
            return_value=dse_pb2.GetTrialStateResponse(state=dse_pb2.RUN_IN_PROGRESS)
        )
        assert await trial_state(client) == "RUN_IN_PROGRESS"

    async def test_trial_state_unimplemented_raises_marker(self):
        client = dse_client_fake()
        err = grpc.aio.AioRpcError(grpc.StatusCode.UNIMPLEMENTED, MagicMock(), MagicMock())
        client._dse_client.GetTrialState = AsyncMock(side_effect=err)
        with pytest.raises(DseStateUnavailable):
            await trial_state(client)

    async def test_get_current_trial_fetches_via_client(self):
        client = dse_client_fake()
        trial = dse_pb2.Trial(tags=["fabricgym", "single", "uuid:abc-123"])
        client.get_trial.configure_mock(return_value=trial)
        assert await get_current_trial(client) is trial

    def test_uuid_from_tags_parses_tag(self):
        assert uuid_from_tags(["fabricgym", "single", "uuid:abc-123"]) == "abc-123"
        assert uuid_from_tags(["fabricgym"]) is None

    async def test_abort_error_state_raises(self):
        client = dse_client_fake()
        client.abort_trial.configure_mock(
            return_value=dse_pb2.AbortTrialResponse(state=dse_pb2.ABORT_ERROR)
        )
        with pytest.raises(RuntimeError):
            await abort_current_trial(client)


class TestCollectFrames:
    def _client(self, frames_by_type):
        client = dse_client_fake()
        client.get_trial_report_details.configure_mock(return_value=MagicMock(result_id="rid-1"))

        async def _read(result_id, file_type):
            return frames_by_type.get(file_type)

        client.results.read_dataframe.configure_mock(side_effect=_read)
        return client

    async def test_fetches_every_enum_member_and_keys_by_name(self):
        frames = {
            StorageV2_DataFileType.SUMMARY: _fake_summary_df(),
            StorageV2_DataFileType.ITERATION_METRICS: pd.DataFrame({"x": [1]}),
            StorageV2_DataFileType.FABRIC_METRICS: pd.DataFrame({"y": [2]}),
        }
        client = self._client(frames)
        out = await collect_frames(client, sweep_sizes=[2 * 1024**3], collective="all_to_all")
        assert set(out) == {"summary", "iteration_metrics", "fabric_metrics"}
        attempted = {c.args[1] for c in client.results.read_dataframe.call_args_list}
        assert StorageV2_DataFileType.CUSTOM_BINARY_FILE not in attempted
        assert StorageV2_DataFileType.FLOW_METRICS in attempted  # absent -> skipped, still tried

    async def test_per_type_failure_degrades_to_warning(self):
        client = self._client({StorageV2_DataFileType.SUMMARY: _fake_summary_df()})
        original = client.results.read_dataframe.side_effect

        async def _read(result_id, file_type):
            if file_type is StorageV2_DataFileType.QP_METRICS:
                raise RuntimeError("storage hiccup")
            return await original(result_id, file_type)

        client.results.read_dataframe.configure_mock(side_effect=_read)
        out = await collect_frames(client, sweep_sizes=[1], collective="all_to_all")
        assert "summary" in out and "qp_metrics" not in out

    async def test_missing_summary_is_fatal(self):
        client = self._client({})
        with pytest.raises(RuntimeError, match="summary"):
            await collect_frames(client, sweep_sizes=[1], collective="all_to_all")

    async def test_summary_failure_is_fatal_with_chained_cause_and_no_wasted_rpcs(self):
        """A gRPC failure fetching SUMMARY must not be masked as an absent
        artifact: the real cause must be chained onto the fatal RuntimeError,
        and no other DataFileType should be attempted once SUMMARY is known
        to have failed."""
        client = self._client({})
        storage_error = RuntimeError("storage hiccup")

        async def _read(result_id, file_type):
            if file_type is StorageV2_DataFileType.SUMMARY:
                raise storage_error
            raise AssertionError(f"should not have attempted {file_type.name} after SUMMARY failed")

        client.results.read_dataframe.configure_mock(side_effect=_read)
        with pytest.raises(RuntimeError, match="summary") as excinfo:
            await collect_frames(client, sweep_sizes=[1], collective="all_to_all")
        assert excinfo.value.__cause__ is storage_error
        client.results.read_dataframe.assert_awaited_once()


class TestDseLoop:
    def test_submit_runs_coroutine_and_close_joins(self):
        loop = DseLoop()
        try:

            async def _add(a, b):
                return a + b

            assert loop.submit(_add(2, 3)) == 5
        finally:
            loop.close()

    def test_close_closes_the_event_loop(self):
        loop = DseLoop()

        async def _noop():
            return None

        loop.submit(_noop())
        underlying = loop._loop
        loop.close()
        assert underlying.is_closed()

    def test_close_is_idempotent(self):
        """A second close() must not raise (KaiDcbSession.close() guards its
        own _closed flag, but a caller that closes the loop directly twice —
        or a bug that does — must not blow up on the already-closed loop)."""
        loop = DseLoop()
        loop.close()
        loop.close()

    def test_submit_after_close_raises(self):
        loop = DseLoop()
        loop.close()

        async def _noop():
            return None

        with pytest.raises(RuntimeError, match="loop is not running"):
            loop.submit(_noop())

    def test_submit_timeout_cancels_the_future(self):
        loop = DseLoop()
        cancelled = threading.Event()

        async def _slow():
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        try:
            with pytest.raises(TimeoutError):
                loop.submit(_slow(), timeout=0.05)
            assert cancelled.wait(timeout=2)
        finally:
            loop.close()


def _binding_shell(slots: int = 1) -> "bind_pb2.Binding":
    b = bind_pb2.Binding()
    for _ in range(slots):
        b.custom_binding.physical_bindings.add()
        b.custom_binding.nic_bindings.add()
    return b


def test_trial_sweep_info_round_trips_through_build_trial_datasize():
    """trial_sweep_info must recover the same sizes+collective a
    _trial.build_trial-assembled Trial wrote via the datasize sweep oneof."""
    from fabricgym_kaidcb import _trial, helpers

    spec = _trial.TrialSpec(
        ranks=[
            RankConfig(
                rank_id=0,
                chassis_ip="192.0.2.10",
                port_id="1.1",
                host_ip="192.168.3.2",
                gw_ip="192.168.3.1",
                speed_mode=common_pb2.SpeedMode.MODE_100GE_PAM4_106G_RS_FEC,
            )
        ],
        uuid_str="",
        trial=helpers.deep_merge(
            helpers.collective("ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING"),
            helpers.sizes(start="128MB", end="1GB", step=2),
            helpers.iterations(3),
        ),
    )
    trial = _trial.build_trial(_binding_shell(), spec)
    sizes, collective = trial_sweep_info(trial)
    assert sizes == [128 * 1024**2, 256 * 1024**2, 512 * 1024**2, 1024**3]
    assert collective == "ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING"


def test_trial_sweep_info_round_trips_through_build_trial_datasize_list():
    """DatasizeList-aware: recovers the explicit list, not a geometric sweep."""
    from fabricgym_kaidcb import _trial, helpers

    spec = _trial.TrialSpec(
        ranks=[
            RankConfig(
                rank_id=0,
                chassis_ip="192.0.2.10",
                port_id="1.1",
                host_ip="192.168.3.2",
                gw_ip="192.168.3.1",
                speed_mode=common_pb2.SpeedMode.MODE_100GE_PAM4_106G_RS_FEC,
            )
        ],
        uuid_str="",
        trial=helpers.sizes(values=[512, 1024, 2048]),
    )
    trial = _trial.build_trial(_binding_shell(), spec)
    sizes, collective = trial_sweep_info(trial)
    assert sizes == [512, 1024, 2048]
    assert collective == "ALGO_ALL_TO_ALL_PARALLEL"


def test_npu_count_read_from_infrastructure_passthrough():
    from fabricgym_kaidcb._trial import npu_count_of

    assert npu_count_of({"host": {"generic": {"npu_count": 8}}}) == 8


def test_npu_count_defaults_to_one_when_absent():
    from fabricgym_kaidcb._trial import npu_count_of

    assert npu_count_of({}) == 1
    assert npu_count_of({"host": {}}) == 1


def test_npu_count_accepts_camelcase_spelling():
    """ParseDict accepts lowerCamelCase, so anything reading the passthrough
    must too, or the camelCase spelling is a silent bypass."""
    from fabricgym_kaidcb._trial import npu_count_of

    assert npu_count_of({"host": {"generic": {"npuCount": 4}}}) == 4


def test_npu_count_rejects_a_non_integer():
    from fabricgym_kaidcb._trial import npu_count_of

    with pytest.raises(ValueError, match="npu_count"):
        npu_count_of({"host": {"generic": {"npu_count": "eight"}}})
