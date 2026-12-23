"""Bridge-to-consumer progress flow using the plain progress callable.

The old version drove fabricgym's ProgressBroker end to end; the broker is
private as of fabricgym 0.12 and the public contract is just the
Callable[[ProgressEvent], None] seam, so the recorded events ARE the contract.
"""

from __future__ import annotations

import pytest
from fabricgym.workloads import ProgressEvent

from tests.dse import dse


class _S:
    def __init__(self, t: str) -> None:
        self.log_messages = t


@pytest.mark.unit
@dse
def test_two_size_two_iter_sweep_emits_progress_per_pair() -> None:
    from fabricgym_kaidcb._dse import _DseProgressBridge

    events: list[ProgressEvent] = []

    bridge = _DseProgressBridge(
        total_sizes=2,
        total_iters=2,
        size_bytes_order=[1048576, 2097152],
        progress_emit=events.append,
    )

    bridge(_S("Configuring trial on the test ports"))
    bridge(_S("Running for data size 1048576"))
    bridge(_S("Completed iteration 1"))
    bridge(_S("Completed iteration 2"))
    bridge(_S("Running for data size 2097152"))
    bridge(_S("Completed iteration 1"))
    bridge(_S("Completed iteration 2"))

    # Filter to (size, iter) events — skip the initial trial event
    # and the final finalizing-trial event (both have "trial" as the
    # outermost level).
    pair_events = [ev for ev in events if len(ev.levels) == 2 and ev.levels[0].label == "size"]
    coords = [(ev.levels[0].current, ev.levels[1].current) for ev in pair_events]
    # Under "completed counts" semantics:
    #   (0, 0) — size 1 starts, no iters done
    #   (0, 1) — one iter of size 1 done
    #   (0, 2) — both iters of size 1 done
    #   (1, 0) — size 2 starts, iter counter reset
    #   (1, 1) — one iter of size 2 done
    #   (1, 2) — both iters of size 2 done (end of trial)
    assert coords == [(0, 0), (0, 1), (0, 2), (1, 0), (1, 1), (1, 2)]

    # The final event should be the finalizing-trial phase — the bars
    # don't sit at 100% once DSE wraps up.
    final = events[-1]
    assert final.levels[0].label == "trial"
    assert final.levels[0].detail == "finalizing trial"
