"""Whether the Keysight DSE packages are installed, and the error when they are not.

Keysight provides ``keysight-dse-client``, ``keysight-dse-models`` and
``keysight-chakra`` directly; they are the ``dse`` extra, not a base
dependency. Without them the plugin still imports, registers its workload
and renders reports; running a trial is what needs them.
"""

from __future__ import annotations

import importlib

from fabricgym.workloads import WorkloadError

DSE_MODULES = ("keysight_dse_client", "keysight_dse_models", "keysight_chakra")
"""The import names of the three DSE packages."""

INSTALL_HINT = (
    "kaidcb needs the Keysight DSE packages keysight-dse-client, keysight-dse-models "
    "and keysight-chakra, which Keysight provides directly; install them, then run again."
)


def _import_error() -> ImportError | None:
    """The error importing the first DSE package that fails, or None."""
    try:
        for module in DSE_MODULES:
            importlib.import_module(module)
    except ImportError as exc:
        return exc
    return None


def dse_available() -> bool:
    """Whether all three DSE packages import."""
    return _import_error() is None


def require_dse() -> None:
    """Raise ``WorkloadError`` naming the packages unless all three import.

    The import failure is chained, so a broken install still shows what broke.
    """
    if (exc := _import_error()) is not None:
        raise WorkloadError(INSTALL_HINT) from exc
