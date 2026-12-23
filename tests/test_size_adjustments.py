"""DSE adjusts every data size before sending it, so the size a sweep row
reports is not the size that was requested. DSE says so in its status stream
-- ``Automatically adjusting Data Size from <requested>B to <reported>B.`` --
which gives an exact requested -> reported map with no tolerance, no row-order
assumption, and no dependence on how big the size is.

The recorder reads that map off the stream; ``attach_requested_sizes`` puts it
on the rows. Rows are sorted ascending by reported bytes regardless of the
order DSE ran the sizes in, so nothing here pairs by position.
"""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


from dataclasses import dataclass

from fabricgym_kaidcb._dse import _SizeAdjustments, _StatusSink
from fabricgym_kaidcb._parser import attach_requested_sizes

pytestmark = pytest.mark.dse

MB = 1024 * 1024

#  DSE 2.22.8-4, verbatim.
LINE_1024 = "Automatically adjusting Data Size from 1073741824B to 1073750016B."
LINE_256 = "Automatically adjusting Data Size from 268435456B to 268443648B."


@dataclass
class _Status:
    log_messages: str


@pytest.mark.unit
class TestSizeAdjustments:
    def test_reads_the_reported_to_requested_map(self) -> None:
        adj = _SizeAdjustments()
        adj.observe(LINE_1024)
        adj.observe(LINE_256)
        assert adj.reported_to_requested() == {1073750016: 1073741824, 268443648: 268435456}

    def test_reads_a_line_inside_a_longer_message(self) -> None:
        adj = _SizeAdjustments()
        adj.observe(f"Data size 2 - Starting trial for data size 268435456\n{LINE_256}\nConnecting")
        assert adj.reported_to_requested() == {268443648: 268435456}

    def test_reads_several_lines_in_one_message(self) -> None:
        adj = _SizeAdjustments()
        adj.observe(f"{LINE_1024}\n{LINE_256}")
        assert len(adj.reported_to_requested()) == 2

    @pytest.mark.parametrize(
        "text",
        [
            "",
            "Completed trial for data size 268435456",
            "Data size 2 - Starting trial for data size 268435456",
            "Automatically adjusting Data Size from abcB to defB.",
            "Automatically adjusting something else entirely",
        ],
    )
    def test_ignores_everything_else(self, text: str) -> None:
        adj = _SizeAdjustments()
        adj.observe(text)
        assert adj.reported_to_requested() == {}

    def test_two_requests_adjusting_to_one_size_are_ambiguous_and_dropped(self) -> None:
        """Pairing either would be a guess, so neither is offered."""
        adj = _SizeAdjustments()
        adj.observe("Automatically adjusting Data Size from 1000B to 1024B.")
        adj.observe("Automatically adjusting Data Size from 1010B to 1024B.")
        assert adj.reported_to_requested() == {}

    def test_the_same_line_twice_is_not_ambiguous(self) -> None:
        """DSE re-sends a status; the same pair repeated is one pair."""
        adj = _SizeAdjustments()
        adj.observe(LINE_256)
        adj.observe(LINE_256)
        assert adj.reported_to_requested() == {268443648: 268435456}


@pytest.mark.unit
class TestStatusSink:
    """The one callback DSE is handed: the recorder sees every message, and
    the progress bridge (or the DEBUG sink) still gets every status."""

    def test_the_recorder_sees_the_message_and_the_inner_callback_the_status(self) -> None:
        adj, seen = _SizeAdjustments(), []
        sink = _StatusSink(adj, seen.append)
        status = _Status(LINE_256)
        sink(status)
        assert adj.reported_to_requested() == {268443648: 268435456}
        assert seen == [status]

    def test_without_a_progress_callback_the_recorder_still_records(self) -> None:
        adj = _SizeAdjustments()
        _StatusSink(adj, None)(_Status(LINE_256))
        assert adj.reported_to_requested() == {268443648: 268435456}

    def test_a_status_with_no_text_is_harmless(self) -> None:
        adj, seen = _SizeAdjustments(), []
        sink = _StatusSink(adj, seen.append)
        sink(object())
        assert adj.reported_to_requested() == {} and len(seen) == 1

    def test_a_failing_recorder_never_starves_the_inner_callback(self) -> None:
        class Broken(_SizeAdjustments):
            def observe(self, text: str) -> None:
                raise RuntimeError("boom")

        seen: list[object] = []
        _StatusSink(Broken(), seen.append)(_Status(LINE_256))
        assert len(seen) == 1


def _row(reported_bytes: int) -> dict:
    return {"message_size_mb": reported_bytes / MB, "repetitions": 1}


@pytest.mark.unit
class TestAttachRequestedSizes:
    def test_an_adjusted_row_gets_the_size_that_was_requested(self) -> None:
        rows = [_row(268443648)]
        attach_requested_sizes(rows, [268435456], {268443648: 268435456})
        assert rows[0]["requested_size_bytes"] == 268435456

    def test_an_unadjusted_row_is_its_own_request(self) -> None:
        """DSE logs nothing when it changes nothing."""
        rows = [_row(2 * MB)]
        attach_requested_sizes(rows, [2 * MB], {})
        assert rows[0]["requested_size_bytes"] == 2 * MB

    def test_rows_in_ascending_order_pair_with_requests_in_any_order(self) -> None:
        """The scenario a live probe showed: DSE ran 1024, 256, 512 MB; the
        rows are ascending. Pairing by position would swap them."""
        requested = [1024 * MB, 256 * MB, 512 * MB]
        mapping = {
            1024 * MB + 8192: 1024 * MB,
            256 * MB + 8192: 256 * MB,
            512 * MB + 16384: 512 * MB,
        }
        rows = [_row(256 * MB + 8192), _row(512 * MB + 16384), _row(1024 * MB + 8192)]
        attach_requested_sizes(rows, requested, mapping)
        assert [r["requested_size_bytes"] for r in rows] == [256 * MB, 512 * MB, 1024 * MB]

    def test_an_unknown_row_is_left_unannotated_not_guessed(self) -> None:
        """Adjusted, but the line was never seen: no mapping, no exact match."""
        rows = [_row(268443648)]
        attach_requested_sizes(rows, [268435456], {})
        assert "requested_size_bytes" not in rows[0]

    def test_a_mapping_to_a_size_nobody_requested_is_ignored(self) -> None:
        rows = [_row(268443648)]
        attach_requested_sizes(rows, [2 * MB], {268443648: 268435456})
        assert "requested_size_bytes" not in rows[0]

    def test_the_rest_of_the_row_is_untouched(self) -> None:
        rows = [_row(2 * MB)]
        before = dict(rows[0])
        attach_requested_sizes(rows, [2 * MB], {})
        assert {k: v for k, v in rows[0].items() if k != "requested_size_bytes"} == before

    def test_no_rows_is_fine(self) -> None:
        attach_requested_sizes([], [2 * MB], {})
