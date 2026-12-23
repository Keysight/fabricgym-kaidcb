"""Tests for _DseProgressBridge — parses DSE status text into
ProgressEvents emitted via a caller-supplied progress hook."""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


from dataclasses import dataclass

from fabricgym.workloads import ProgressEvent, ProgressLevel

from fabricgym_kaidcb._dse import _DseProgressBridge

pytestmark = pytest.mark.dse


@dataclass
class _FakeStatus:
    log_messages: str


def _bridge_with_capture(
    total_sizes: int = 5, total_iters: int = 20
) -> tuple[_DseProgressBridge, list[ProgressEvent]]:
    captured: list[ProgressEvent] = []
    bridge = _DseProgressBridge(
        total_sizes=total_sizes,
        total_iters=total_iters,
        size_bytes_order=[1048576, 2097152, 4194304, 8388608, 16777216],
        progress_emit=captured.append,
    )
    return bridge, captured


@pytest.mark.unit
class TestDseProgressBridge:
    def test_configuring_text_emits_trial_event(self) -> None:
        bridge, captured = _bridge_with_capture()
        bridge(_FakeStatus(log_messages="Configuring trial on the test ports"))
        assert len(captured) == 1
        assert captured[0].levels == (
            ProgressLevel(label="trial", current=1, total=1, detail="configuring on test ports"),
        )

    def test_size_then_iteration_emits_hierarchical_event(self) -> None:
        bridge, captured = _bridge_with_capture()
        bridge(_FakeStatus(log_messages="Running for data size 8388608"))
        bridge(_FakeStatus(log_messages="Completed iteration 1"))
        # "Running for data size 8388608" → 8 MB is the 4th of 5 sizes
        # in the sweep order, so 3 sizes are completed before this one.
        # The first "Running for data size" also emits state (iter=0),
        # so we expect 2 captures: (size=3, iter=0), then (size=3, iter=1).
        # DSE uses 1-indexed iteration numbers: "Completed iteration 1"
        # means the 1st iteration just finished, so iters_completed=1.
        assert len(captured) == 2
        first = captured[0]
        assert first.levels[0].label == "size"
        assert first.levels[0].current == 3
        assert first.levels[0].total == 5
        assert first.levels[0].detail == "8 MB"
        assert first.levels[1].label == "iteration"
        assert first.levels[1].current == 0
        assert first.levels[1].total == 20
        last = captured[-1]
        assert last.levels[1].current == 1  # 1 iteration completed

    def test_unknown_text_emits_no_event(self) -> None:
        bridge, captured = _bridge_with_capture()
        bridge(_FakeStatus(log_messages="A new status string nobody planned for"))
        assert captured == []

    def test_configuring_match_is_case_insensitive(self) -> None:
        # DSE emits "Configuring Trial" with a capital T in real runs;
        # the original case-sensitive regex missed it entirely.
        bridge, captured = _bridge_with_capture()
        bridge(_FakeStatus(log_messages="Configuring Trial"))
        assert len(captured) == 1
        assert captured[0].levels[0].label == "trial"
        assert captured[0].levels[0].detail == "configuring on test ports"

    def test_additional_phase_boundaries_emit_trial_events(self) -> None:
        cases = [
            ("Pre-flight Checks", "pre-flight checks"),
            ("Connecting to test appliance", "connecting to test appliance"),
            ("Preparing test ports", "preparing test ports"),
            ("Starting Trial Run", "starting trial run"),
            # DSE also emits this phrasing when transitioning from
            # configuration to running; both should map to the same
            # "starting trial run" phase so the bar doesn't stay stuck
            # on the previous detail.
            ("Starting trial on the test ports", "starting trial run"),
        ]
        for text, expected_detail in cases:
            bridge, captured = _bridge_with_capture()
            bridge(_FakeStatus(log_messages=text))
            assert len(captured) == 1, f"no event for {text!r}"
            level = captured[0].levels[0]
            assert level.label == "trial"
            assert level.detail == expected_detail

    def test_phase_event_mid_sweep_includes_latest_size_and_iter(self) -> None:
        # Between sizes, DSE re-emits configuration messages. Those
        # phase events should include the latest size/iter state so
        # the operator doesn't lose track of where we are in the sweep.
        bridge, captured = _bridge_with_capture(total_sizes=5, total_iters=20)
        bridge(_FakeStatus(log_messages="Running for data size 2097152"))
        bridge(_FakeStatus(log_messages="Completed iteration 1"))
        bridge(_FakeStatus(log_messages="Completed iteration 2"))
        # Now DSE re-emits a phase marker — state should persist.
        bridge(_FakeStatus(log_messages="Configuring Trial"))
        last = captured[-1]
        labels = [lv.label for lv in last.levels]
        assert labels == ["trial", "size", "iteration"]
        assert last.levels[0].detail == "configuring on test ports"
        # 2MB is index 2 in the sweep order → 1 size completed before it.
        assert last.levels[1].current == 1
        assert last.levels[2].current == 2  # 2 iterations completed

    def test_iteration_event_clears_trial_phase(self) -> None:
        bridge, captured = _bridge_with_capture(total_sizes=5, total_iters=20)
        bridge(_FakeStatus(log_messages="Running for data size 1048576"))
        bridge(_FakeStatus(log_messages="Configuring Trial"))
        # While in the configuring phase, the trial level is visible.
        assert captured[-1].levels[0].label == "trial"
        # Next iteration event should clear the trial level — steady-state
        # work is dominant info, phase becomes implicit.
        bridge(_FakeStatus(log_messages="Completed iteration 1"))
        labels = [lv.label for lv in captured[-1].levels]
        assert labels == ["size", "iteration"]

    def test_end_of_trial_emits_finalizing_phase(self) -> None:
        # After the last iteration of the last size, the bridge should
        # promote sizes_completed to total and surface a "finalizing
        # trial" phase event so the display transitions off the 100%
        # bars while DSE wraps up.
        bridge, captured = _bridge_with_capture(total_sizes=2, total_iters=2)
        bridge(_FakeStatus(log_messages="Running for data size 1048576"))
        bridge(_FakeStatus(log_messages="Completed iteration 1"))
        bridge(_FakeStatus(log_messages="Completed iteration 2"))
        bridge(_FakeStatus(log_messages="Running for data size 2097152"))
        bridge(_FakeStatus(log_messages="Completed iteration 1"))
        bridge(_FakeStatus(log_messages="Completed iteration 2"))
        # The very last capture should be the finalizing-trial event.
        last = captured[-1]
        assert last.levels[0].label == "trial"
        assert last.levels[0].detail == "finalizing trial"
        # Size promoted to total — display says all sizes done.
        size_level = next(lv for lv in last.levels if lv.label == "size")
        assert size_level.current == 2
        assert size_level.total == 2

    def test_new_format_segment_marker_starts_first_size(self) -> None:
        # DSE >= 2.19 no longer emits "Running for data size N". Each
        # sweep-size segment instead opens with "Running for N
        # iterations" and never names the size — it must be inferred
        # from the sweep order.
        bridge, captured = _bridge_with_capture(total_sizes=5, total_iters=5)
        bridge(_FakeStatus(log_messages="Running for 5 iterations"))
        assert len(captured) == 1
        size_level = next(lv for lv in captured[0].levels if lv.label == "size")
        assert size_level.current == 0
        assert size_level.total == 5
        assert size_level.detail == "1 MB"  # first size in sweep order
        iter_level = next(lv for lv in captured[0].levels if lv.label == "iteration")
        assert iter_level.current == 0
        assert iter_level.total == 5

    def test_new_format_sweep_advances_sizes_and_finalizes(self) -> None:
        # Two-size sweep in the 2.19 format: each segment is
        # "Running for N iterations" followed by its completed
        # iterations. The second marker must advance to the next size
        # in the sweep order, and the last iteration of the last size
        # must still trigger the finalizing-trial phase.
        bridge, captured = _bridge_with_capture(total_sizes=2, total_iters=2)
        bridge(_FakeStatus(log_messages="Running for 2 iterations"))
        bridge(_FakeStatus(log_messages="Completed iteration 1"))
        bridge(_FakeStatus(log_messages="Completed iteration 2"))
        bridge(_FakeStatus(log_messages="Running for 2 iterations"))
        size_level = next(lv for lv in captured[-1].levels if lv.label == "size")
        assert size_level.current == 1
        assert size_level.detail == "2 MB"  # second size in sweep order
        iter_level = next(lv for lv in captured[-1].levels if lv.label == "iteration")
        assert iter_level.current == 0
        bridge(_FakeStatus(log_messages="Completed iteration 1"))
        bridge(_FakeStatus(log_messages="Completed iteration 2"))
        last = captured[-1]
        assert last.levels[0].label == "trial"
        assert last.levels[0].detail == "finalizing trial"
        size_level = next(lv for lv in last.levels if lv.label == "size")
        assert size_level.current == 2

    def test_new_format_marker_clears_stale_phase(self) -> None:
        # A segment marker means work is starting — any lingering
        # phase detail from trial setup must not stick to the event.
        bridge, captured = _bridge_with_capture(total_sizes=5, total_iters=5)
        bridge(_FakeStatus(log_messages="Pre-flight Checks"))
        bridge(_FakeStatus(log_messages="Running for 5 iterations"))
        labels = [lv.label for lv in captured[-1].levels]
        assert labels == ["size", "iteration"]

    def test_old_and_new_markers_together_do_not_double_advance(self) -> None:
        # If a DSE version emits both "Running for data size N" and
        # "Running for N iterations" at a segment boundary (either
        # order), the segment must advance exactly once — the explicit
        # data-size line stays authoritative.
        bridge, captured = _bridge_with_capture(total_sizes=5, total_iters=2)
        # data-size line first, then iterations marker
        bridge(_FakeStatus(log_messages="Running for data size 1048576"))
        bridge(_FakeStatus(log_messages="Running for 2 iterations"))
        size_level = next(lv for lv in captured[-1].levels if lv.label == "size")
        assert size_level.current == 0
        assert size_level.detail == "1 MB"
        # iterations marker first, then data-size line
        bridge2, captured2 = _bridge_with_capture(total_sizes=5, total_iters=2)
        bridge2(_FakeStatus(log_messages="Running for 2 iterations"))
        bridge2(_FakeStatus(log_messages="Running for data size 1048576"))
        size_level = next(lv for lv in captured2[-1].levels if lv.label == "size")
        assert size_level.current == 0
        assert size_level.detail == "1 MB"

    def test_new_format_extra_markers_clamp_at_last_size(self) -> None:
        # More segment markers than enumerated sizes (e.g. a retried
        # segment) must not run past the end of the sweep order.
        bridge, captured = _bridge_with_capture(total_sizes=2, total_iters=1)
        for _ in range(4):
            bridge(_FakeStatus(log_messages="Running for 1 iterations"))
            bridge(_FakeStatus(log_messages="Completed iteration 1"))
        size_level = next(lv for lv in captured[-1].levels if lv.label == "size")
        assert size_level.current <= 2
        assert size_level.detail == "2 MB"  # pinned to last reachable size

    def test_initial_iter_emits_zero_completed(self) -> None:
        # User's key insight: during the first iteration, nothing is
        # complete yet — display should be 0/N, not 1/N. The first
        # emit on "Running for data size" is what surfaces that
        # initial state.
        bridge, captured = _bridge_with_capture(total_sizes=5, total_iters=2)
        bridge(_FakeStatus(log_messages="Running for data size 1048576"))
        first = captured[0]
        iter_level = next(lv for lv in first.levels if lv.label == "iteration")
        assert iter_level.current == 0
        assert iter_level.total == 2

    def test_emit_failure_does_not_propagate(self) -> None:
        def boom(_e: ProgressEvent) -> None:
            raise RuntimeError("broker exploded")

        bridge = _DseProgressBridge(
            total_sizes=5,
            total_iters=20,
            size_bytes_order=[1048576, 2097152, 4194304, 8388608, 16777216],
            progress_emit=boom,
        )
        # No raise.
        bridge(_FakeStatus(log_messages="Configuring trial on the test ports"))


def _size_levels(captured: list[ProgressEvent]):
    """The (current, total, detail) of the last event that carried a size."""
    for event in reversed(captured):
        for level in event.levels:
            if level.label == "size":
                return (level.current, level.total, level.detail)
    return None


@pytest.mark.unit
class TestDseStartingTrialAnnouncement:
    """DSE 2.22 announces each size as ``Data size N - Starting trial for data
    size <bytes>`` and never says ``Running for data size``. The bytes are the
    REQUESTED size (the adjusted one is logged on a separate line), so the
    bridge's exact lookup against the requested sweep order works."""

    def test_the_announcement_selects_the_size(self) -> None:
        bridge, captured = _bridge_with_capture()
        bridge(_FakeStatus(log_messages="Data size 4 - Starting trial for data size 8388608"))
        assert _size_levels(captured) == (3, 5, "8 MB")

    def test_the_announcement_advances_without_any_iteration_line(self) -> None:
        """DSE delivers status sparsely; a size whose ``Completed iteration``
        line never arrives must not hold the bar on the previous size."""
        bridge, captured = _bridge_with_capture()
        bridge(_FakeStatus(log_messages="Data size 1 - Starting trial for data size 1048576"))
        bridge(_FakeStatus(log_messages="Running for 5 iterations"))
        bridge(_FakeStatus(log_messages="Data size 2 - Starting trial for data size 2097152"))
        assert _size_levels(captured) == (1, 5, "2 MB")

    def test_an_out_of_order_sweep_follows_the_requested_order(self) -> None:
        captured: list[ProgressEvent] = []
        bridge = _DseProgressBridge(
            total_sizes=3,
            total_iters=3,
            size_bytes_order=[1073741824, 268435456, 536870912],
            progress_emit=captured.append,
        )
        bridge(_FakeStatus(log_messages="Data size 1 - Starting trial for data size 1073741824"))
        assert _size_levels(captured) == (0, 3, "1024 MB")
        bridge(_FakeStatus(log_messages="Data size 2 - Starting trial for data size 268435456"))
        assert _size_levels(captured) == (1, 3, "256 MB")
        bridge(_FakeStatus(log_messages="Data size 3 - Starting trial for data size 536870912"))
        assert _size_levels(captured) == (2, 3, "512 MB")

    @pytest.mark.parametrize(
        "text",
        [
            "Retrieving results for data size 2097152",
            "Completed trial for data size 2097152",
            "Automatically adjusting Data Size from 2097152B to 2105344B.",
        ],
    )
    def test_the_other_lines_that_name_a_size_do_not_move_the_bar(self, text: str) -> None:
        bridge, captured = _bridge_with_capture()
        bridge(_FakeStatus(log_messages=text))
        assert _size_levels(captured) is None
