"""Friendly names for vendor proto enums.

Descriptor lookup handles every canonical ``ALGO_*`` / ``MODE_*`` name, so
a vendor wheel that adds an algorithm or a lane rate is reachable with no
code change here. The hand-written tables below are purely our own short
aliases — the everyday names lab configs actually use — and each one is a
deliberate opinion, not a mirror of the vendor schema.
"""

from __future__ import annotations

import re

from keysight_dse_models import common_pb2

from fabricgym_kaidcb._protos import enum_names, resolve_enum

_ALGORITHM = common_pb2.AlgorithmType.DESCRIPTOR
_SPEED_MODE = common_pb2.SpeedMode.DESCRIPTOR

# Short aliases → canonical proto name. Every entry here predates Plan C and
# appears in existing lab configs; the set is closed by policy (new
# algorithms are reachable by their proto name, which is why the 8-of-21
# hole cannot re-form).
_COLLECTIVE_ALIASES: dict[str, str] = {
    "all_to_all": "ALGO_ALL_TO_ALL_PARALLEL",
    "all_reduce_uni_ring": "ALGO_ALL_REDUCE_UNIDIRECTIONAL_RING",
    "all_reduce_bi_ring": "ALGO_ALL_REDUCE_BIDIRECTIONAL_RING",
    "all_reduce_hd": "ALGO_ALL_REDUCE_VECTOR_HALVING_DOUBLING",
    "all_gather_ring": "ALGO_ALL_GATHER_RING",
    "reduce_scatter_ring": "ALGO_REDUCE_SCATTER_RING",
    "gather": "ALGO_GATHER_PARALLEL",
    "broadcast": "ALGO_BROADCAST_PARALLEL",
}

# Compact speed-mode aliases (no MODE_ prefix, GE → G in the rate). The 106G
# entries without an explicit lane rate keep 106G as the compact default,
# matching the pre-Plan-C table.
_SPEED_MODE_ALIASES: dict[str, str] = {
    "100g_nrz_no_fec": "MODE_100GE_NRZ_NO_FEC",
    "100g_nrz_rs_fec": "MODE_100GE_NRZ_RS_FEC",
    "100g_pam4_kp4_fec": "MODE_100GE_PAM4_106G_KP4_FEC",
    "100g_pam4_106g_kp4_fec": "MODE_100GE_PAM4_106G_KP4_FEC",
    "100g_pam4_rs_fec": "MODE_100GE_PAM4_106G_RS_FEC",
    "100g_pam4_106g_rs_fec": "MODE_100GE_PAM4_106G_RS_FEC",
    "100g_pam4_53g_kp4_fec": "MODE_100GE_PAM4_53G_KP4_FEC",
    "200g_pam4_106g_kp4_fec": "MODE_200GE_PAM4_106G_KP4_FEC",
    "200g_pam4_53g_kp4_fec": "MODE_200GE_PAM4_53G_KP4_FEC",
    "400g_pam4_106g_kp4_fec": "MODE_400GE_PAM4_106G_KP4_FEC",
    "400g_pam4_53g_kp4_fec": "MODE_400GE_PAM4_53G_KP4_FEC",
    "400g_pam4_212g_kp4_fec": "MODE_400GE_PAM4_212G_KP4_FEC",
    "800g_pam4_106g_kp4_fec": "MODE_800GE_PAM4_106G_KP4_FEC",
    "800g_pam4_212g_kp4_fec": "MODE_800GE_PAM4_212G_KP4_FEC",
}

_DEFAULT_SPEED_MODE = "MODE_100GE_NRZ_NO_FEC"


def collective_to_proto(value: str) -> int:
    """Resolve a collective name — short alias or canonical ALGO_* name."""
    key = value.strip().lower()
    return resolve_enum(_ALGORITHM, _COLLECTIVE_ALIASES.get(key, value))


def collective_from_proto(value: int) -> str:
    """The canonical proto name for an AlgorithmType value."""
    for v in _ALGORITHM.values:
        if v.number == value:
            return str(v.name)
    raise ValueError(f"AlgorithmType value {value!r} is not in this vendor wheel")


def collective_choices() -> list[str]:
    return sorted(set(enum_names(_ALGORITHM)) | set(_COLLECTIVE_ALIASES))


def l1_speed_mode_to_proto(value: str | None) -> int:
    """Translate a fabric l1_speed_mode string to a SpeedMode enum value.

    Empty / None falls through to MODE_100GE_NRZ_NO_FEC for symmetry with
    the prior harness behavior; callers that mean "leave speed alone" must
    omit the speed-mode field at the binding level instead.
    """
    if not value:
        return resolve_enum(_SPEED_MODE, _DEFAULT_SPEED_MODE)
    key = value.strip().lower()
    return resolve_enum(_SPEED_MODE, _SPEED_MODE_ALIASES.get(key, value))


def speed_mode_name(value: int) -> str:
    """The SpeedMode enum name of ``value``, e.g. ``MODE_100GE_NRZ_RS_FEC``."""
    return str(_SPEED_MODE.values_by_number[value].name)


def speed_mode_choices() -> list[str]:
    return sorted(set(enum_names(_SPEED_MODE)) | set(_SPEED_MODE_ALIASES))


_RATE = re.compile(r"^(?:MODE_)?(\d+)G")


def speed_gbps(mode: str | None) -> int | None:
    """The line rate in Gbps encoded in a SpeedMode name, or None.

    ``MODE_400GE_PAM4_212G_KP4_FEC`` -> 400. Reads the *first* rate token so
    the lane rate (212G) is never mistaken for the port rate. Returns None
    rather than raising: an unreadable speed means "don't describe it to
    DSE", which is a weaker claim than a wrong number.
    """
    if not mode:
        return None
    match = _RATE.match(mode.strip().upper())
    return int(match.group(1)) if match else None
