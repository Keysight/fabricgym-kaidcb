"""Keysight KAI DCBuilder workload plugin for fabricgym.

Public surface: the session API (KaiDcbSession / KaiDcbParams /
KaiDcbTrialResult), the passthrough helpers module, workload_result (a
collected trial as the results a run stores), and the workload_definition
entry-point hook.

The package imports without the Keysight DSE packages (the ``dse`` extra), so
the workload registers and its reports render on a base install. The names
that need them -- ``KaiDcbSession``, ``KaiDcbParams`` and ``helpers`` -- load
on first use, and without the packages raise ``WorkloadError`` naming them.
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

from fabricgym_kaidcb._definition import workload_definition
from fabricgym_kaidcb._dse_available import require_dse
from fabricgym_kaidcb._results import KaiDcbTrialResult, workload_result

if TYPE_CHECKING:
    from fabricgym_kaidcb import _helpers as helpers
    from fabricgym_kaidcb._params import KaiDcbParams
    from fabricgym_kaidcb._session import KaiDcbSession

__all__ = [
    "KaiDcbParams",
    "KaiDcbSession",
    "KaiDcbTrialResult",
    "helpers",
    "workload_definition",
    "workload_result",
]

# Public name -> (module, attribute in it; None for the module itself).
_NEEDS_DSE: dict[str, tuple[str, str | None]] = {
    "KaiDcbParams": ("fabricgym_kaidcb._params", "KaiDcbParams"),
    "KaiDcbSession": ("fabricgym_kaidcb._session", "KaiDcbSession"),
    "helpers": ("fabricgym_kaidcb._helpers", None),
}


def __getattr__(name: str) -> Any:
    try:
        module_name, attr = _NEEDS_DSE[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    require_dse()
    module = importlib.import_module(module_name)
    value = module if attr is None else getattr(module, attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_NEEDS_DSE})
