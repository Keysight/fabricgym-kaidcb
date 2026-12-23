"""The project resolves without the Keysight DSE wheels.

uv locks every extra and dependency group on every platform, so a Keysight
package named anywhere it resolves breaks ``uv lock`` and ``uv sync`` in any
checkout without ``wheels/`` -- every checkout outside Keysight. The wheels
are installed beside the package instead, from ``wheels/requirements.txt``
(``just dse``).

Without the extra nothing ties the wheel-free install to the protobuf the
wheels pin, so the plugin declares that range itself: with and without the
wheels it runs on the same protobuf.
"""

import tomllib
from importlib import metadata
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from tests.dse import dse

ROOT = Path(__file__).resolve().parents[1]


def _resolved_names() -> list[str]:
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())
    extras = meta["project"].get("optional-dependencies", {})
    groups = meta.get("dependency-groups", {})
    return [
        *meta["project"]["dependencies"],
        *(dep for deps in extras.values() for dep in deps),
        *(dep for deps in groups.values() for dep in deps if isinstance(dep, str)),
        *meta["tool"]["uv"].get("sources", {}),
    ]


def test_project_metadata_names_no_keysight_package():
    assert [n for n in _resolved_names() if "keysight" in n.lower() or "[dse]" in n] == []


def _declared(name: str) -> Requirement:
    meta = tomllib.loads((ROOT / "pyproject.toml").read_text())
    (req,) = [r for r in map(Requirement, meta["project"]["dependencies"]) if r.name == name]
    return req


def test_protobuf_is_bounded_to_the_major_the_wheels_pin():
    # Unbounded, a wheel-free install resolves a protobuf the plugin never ran on.
    spec = _declared("protobuf").specifier
    assert spec.contains("5.28.3") and not spec.contains("6.0.0")


@dse
def test_declared_protobuf_admits_the_wheels_pin():
    # A wheel upgrade that moves protobuf must move the declared range with it.
    pins = [
        Requirement(r)
        for r in metadata.requires("keysight-dse-models") or []
        if Requirement(r).name == "protobuf"
    ]
    (pinned,) = [str(s.version) for p in pins for s in p.specifier]
    assert _declared("protobuf").specifier.contains(pinned)


@dse
def test_wheel_requirements_name_existing_wheels():
    requirements = ROOT / "wheels/requirements.txt"
    if not requirements.exists():
        pytest.skip("no wheels/requirements.txt: the DSE packages were installed another way")
    lines = [
        line
        for line in requirements.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    ]
    assert len(lines) == 3
    assert [line for line in lines if not (ROOT / line).is_file()] == []


@dse
def test_installed_versions_match_the_wheels_pins():
    # `uv run` re-syncs locked packages: unless uv's lock holds the wheels' exact
    # pins, it moves protobuf/grpcio back off them after `just dse`.
    pinned = {
        req.name: str(spec.version)
        for req in map(Requirement, metadata.requires("keysight-dse-models") or [])
        for spec in req.specifier
        if spec.operator == "=="
    }
    assert pinned, "keysight-dse-models pins nothing"
    installed = {name: metadata.version(name) for name in pinned}
    assert installed == pinned
