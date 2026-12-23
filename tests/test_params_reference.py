"""The generated params reference is checked in and must not drift."""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

from pathlib import Path

from scripts.gen_params_reference import generate

pytestmark = pytest.mark.dse

REFERENCE = Path(__file__).parent.parent / "fabricgym_kaidcb" / "docs" / "params-reference.md"
GENERATOR = Path(__file__).parent.parent / "scripts" / "gen_params_reference.py"


def test_the_checked_in_reference_matches_the_installed_protos():
    assert REFERENCE.read_text() == generate(), (
        "fabricgym_kaidcb/docs/params-reference.md is stale. Regenerate with: "
        "uv run python scripts/gen_params_reference.py"
    )


def test_every_carrier_region_is_documented():
    """The carrier's regions are the whole config surface, so each one must
    reach the reference. A third region added to KaiDcbParams that nobody
    documented fails here."""
    from fabricgym_kaidcb._params import KaiDcbParams

    text = REFERENCE.read_text()
    for name in KaiDcbParams.model_fields:
        assert f"`{name}`" in text


def test_generator_does_not_import_the_fence():
    assert "_fence" not in GENERATOR.read_text()


def test_reference_documents_both_passthrough_roots():
    text = generate()
    assert "dse.Trial" in text
    assert "Infrastructure" in text
    assert "binding.custom_binding.nic_bindings" in text


def test_reference_documents_every_public_helper():
    from fabricgym_kaidcb import helpers

    text = generate()
    for name in helpers.__all__:
        assert f"`helpers.{name}(" in text, f"{name} is undocumented"


def test_reference_publishes_vendor_declared_bounds():
    """Bounds come from proto field options, so they track the wheel."""
    text = generate()
    assert "63" in text  # data_dscp max
    assert "4094" in text  # vlan_id max


def test_reference_flags_a_default_that_diverges_from_the_vendor():
    text = generate()
    assert "pfc" in text and "vendor" in text.lower()


def test_reference_lists_the_structural_writes():
    """The paths a passthrough write cannot win. Derived from a single
    declared tuple, not prose, so it cannot drift from the code."""
    from fabricgym_kaidcb._trial import STRUCTURAL_PATHS

    text = generate()
    for path in STRUCTURAL_PATHS:
        assert path in text


def test_the_reference_names_the_vendor_wheel_version():
    from importlib.metadata import version

    assert version("keysight-dse-models") in REFERENCE.read_text()


def test_a_previously_unreachable_algorithm_appears():
    assert "ALGO_ALL_REDUCE_DOUBLE_BINARY_TREE" in REFERENCE.read_text()
