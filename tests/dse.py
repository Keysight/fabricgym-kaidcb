"""Tests that need the Keysight DSE wheels, and how they skip without them.

Users get ``keysight-dse-client``, ``keysight-dse-models`` and
``keysight-chakra`` from Keysight; the wheels never go to GitHub. A test
that needs them says so in one of two ways, and either way skips with the
one reason ``DSE_REASON`` when they are absent:

- a module whose imports reach the wheels opens with
  ``pytest.importorskip(WHEELS, reason=DSE_REASON)`` before those imports;
- a single test in an otherwise wheel-free module is marked ``@dse`` and
  imports what it needs inside the test (``tests/conftest.py`` skips it).

``tests/_skip_gate.py`` accepts that skip only when ``KAIDCB_DSE_ABSENT_OK=1``,
which only the wheel-free CI job sets.
"""

from __future__ import annotations

import importlib

import pytest

DSE_REASON = "needs the Keysight DSE wheels"
"""The one reason a test skips with when the DSE wheels are absent."""

WHEELS = "tests._dse_wheels"
"""A module that imports the three wheels: ``pytest.importorskip`` it."""

dse = pytest.mark.dse
"""Marks a test that needs the DSE wheels."""


def wheels_present() -> bool:
    """Whether all three DSE wheels import."""
    try:
        importlib.import_module(WHEELS)
    except ImportError:
        return False
    return True
