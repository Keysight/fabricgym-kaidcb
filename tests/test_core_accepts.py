"""fabricgym core accepts every entry point this distribution registers."""

from importlib.metadata import distribution

from fabricgym import testing
from fabricgym.reporting import ReportRegistry, discover_reports

NAMESPACE = "keysight.kaidcb"


def test_core_accepts_the_plugin() -> None:
    assert testing.plugin_problems("fabricgym-kaidcb") == []


def test_distribution_declares_exactly_keysight_kaidcb() -> None:
    eps = [
        e for e in distribution("fabricgym-kaidcb").entry_points if e.group == "fabricgym.namespace"
    ]
    assert [(e.name, e.value) for e in eps] == [(NAMESPACE, "fabricgym_kaidcb")]


def test_discovery_registers_the_collective_sweep_report() -> None:
    registry = ReportRegistry()
    discover_reports(registry)
    assert f"{NAMESPACE}.collective_sweep" in registry.names()
