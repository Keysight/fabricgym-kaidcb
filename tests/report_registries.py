"""Registries for the collective sweep report's tests.

Built explicitly rather than discovered: discovery refuses everything a
package registers until it declares its namespace, and a test that
depended on the installed plugin set would pass or fail with whatever else
happens to be installed in the venv.
"""

from __future__ import annotations

from fabricgym.reporting import (
    RoleRegistry,
    SourceRegistry,
    default_role_registry,
    default_source_registry,
)

from fabricgym_kaidcb import _report_sources, _reporting

WORKLOAD_TAG = "kaidcb"
"""The ``tags.workload`` a kaidcb run records: what makes its sources eligible."""


def registries(*, providers: bool = False) -> dict:
    """``generate()``/``check()`` kwargs: core's sources plus this report's.

    ``providers`` adds kaidcb's DSE artifact sources (the per-QP latency,
    congestion and protocol-overhead providers). Off by default: the parity
    baseline was captured with no provider filling any role, and a kaidcb
    run with no recorded MTU would otherwise gain the plugin default's H.
    """
    sources = SourceRegistry()
    # Discovery (the CLI test, the namespace test) fills the default registries
    # with this plugin's own specs; take only core's here and add ours below.
    ours = {spec.name for spec in _report_sources.SOURCES + _reporting.SOURCES}
    for name in default_source_registry.names():
        if name not in ours:
            sources.register(default_source_registry.get(name))
    for spec in _report_sources.SOURCES:
        sources.register(spec)
    if providers:
        for spec in _reporting.SOURCES:
            sources.register(spec)
    roles = RoleRegistry()
    our_roles = {role.name for role in _reporting.ROLES}
    for name in default_role_registry.names():
        if name not in our_roles:
            roles.register(default_role_registry.get(name))
    for role in _reporting.ROLES:
        roles.register(role)
    return {"source_registry": sources, "role_registry": roles}
