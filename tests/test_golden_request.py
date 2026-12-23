"""The all-defaults trial request is frozen.

Plan C rebuilds the proto assembly on a ParseDict passthrough. Its
non-goal is "changing any default operating point", so the serialized
request for an all-defaults run must stay byte-identical. A diff here is
either a bug or a deliberate change that must be reviewed and the golden
regenerated in the same commit.
"""

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)

import json
from pathlib import Path
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from keysight_dse_models import bind_pb2

from tests.dse_fakes import dse_client_fake

pytestmark = pytest.mark.dse

if TYPE_CHECKING:
    from keysight_dse_models import dse_pb2

GOLDEN_PATH = Path(__file__).parent / "golden" / "all_defaults_trial.json"
INFRA_GOLDEN_PATH = Path(__file__).parent / "golden" / "all_defaults_infrastructure.json"
GOLDEN_UUID = "00000000-0000-4000-8000-000000000001"


def golden_ranks():
    """Two ranks, fixed values, no lab-derived addresses."""
    from fabricgym_kaidcb._trial import RankConfig

    return [
        RankConfig(
            rank_id=0,
            chassis_ip="198.51.100.10",
            port_id="1.1",
            host_ip="192.168.3.2",
            gw_ip="192.168.3.1",
            speed_mode=6,  # MODE_100GE_PAM4_106G_KP4_FEC
        ),
        RankConfig(
            rank_id=1,
            chassis_ip="198.51.100.10",
            port_id="1.2",
            host_ip="192.168.3.3",
            gw_ip="192.168.3.1",
            speed_mode=6,
        ),
    ]


def golden_binding(n):
    """An n-slot binding shell, like the one CreateBinding would return."""
    binding = bind_pb2.Binding()
    for _ in range(n):
        binding.custom_binding.physical_bindings.add()
        binding.custom_binding.nic_bindings.add()
    return binding


def golden_client():
    """A client whose CreateBinding returns a two-slot shell and records its
    request — the Infrastructure never appears in the Trial, so it has to be
    captured here or it is not covered at all."""
    client = dse_client_fake()
    client.create_binding.configure_mock(return_value=MagicMock(binding=golden_binding(2)))
    return client


def recorded_infrastructure(client) -> str:
    """The Infrastructure the client was asked to bind, serialized like the trial."""
    from fabricgym_kaidcb._dse import _serialize_trial_json

    profile = client.create_binding.await_args.kwargs["infrastructure_profile"]
    return _serialize_trial_json(profile.infrastructure)


def golden_spec(**overrides):
    """The all-defaults TrialSpec. ``overrides`` replace named TrialSpec
    fields, so a test that needs one thing different (e.g.
    ``golden_spec(trial={...})``) does not restate the whole default set and
    silently drift from what the golden freezes.

    There is nothing here but the ranks and the uuid: every value the
    friendly kwargs used to carry now lives in ``_defaults``, which is what
    keeps this fixture from declaring a second, drifting copy of them."""
    from fabricgym_kaidcb._trial import TrialSpec

    return TrialSpec(
        **{
            "ranks": golden_ranks(),
            "uuid_str": GOLDEN_UUID,
            **overrides,
        }
    )


def build_golden_trial() -> "dse_pb2.Trial":
    """The assembled all-defaults Trial, synchronously.

    The trial-side half of ``prepare_trial`` is ``build_trial`` over the
    binding shell CreateBinding returns; calling it directly needs no event
    loop and no mock client, so validation tests can assemble the exact
    shape the goldens below freeze. ``build_all_defaults_request`` serializes
    this same trial, which is what keeps the two from drifting.
    """
    from fabricgym_kaidcb._trial import build_trial

    return build_trial(golden_binding(2), golden_spec())


def build_all_defaults_request() -> str:
    """The serialized all-defaults request. Rewritten by Task 6 to drive
    the new builder; the golden file it is compared against does not move."""
    from fabricgym_kaidcb._dse import _serialize_trial_json

    return _serialize_trial_json(build_golden_trial())


async def build_all_defaults_infrastructure() -> str:
    """The CreateBinding-side Infrastructure for an all-defaults run."""
    from fabricgym_kaidcb._dse import prepare_trial

    client = golden_client()
    await prepare_trial(client, golden_spec())
    return recorded_infrastructure(client)


def test_all_defaults_request_is_unchanged():
    actual = build_all_defaults_request()
    expected = GOLDEN_PATH.read_text()
    assert json.loads(actual) == json.loads(expected), (
        "The all-defaults trial request changed. If deliberate, review the "
        "diff and regenerate with `uv run python scripts/regen_golden.py` — "
        "never regenerate just to make a red test green."
    )


def test_golden_is_byte_stable():
    """Serialization is deterministic (sort_keys + defaults printed), so the
    text itself — not just the parsed structure — must match."""
    assert build_all_defaults_request() == GOLDEN_PATH.read_text()


def test_kaidcb_params_defaults_agree_with_golden_spec():
    """Guards the mechanism that guards the goldens.

    ``golden_spec()`` builds a ``TrialSpec`` directly, bypassing
    ``to_spec``/``KaiDcbParams``. With the friendly fields gone there are no
    longer two default sets to drift apart — the defaults live in
    ``_defaults`` and the goldens see them through the same assembly the
    production path uses. What is left to guard is that ``to_spec`` adds
    nothing of its own to an empty carrier: if it ever started injecting a
    value, ``golden_spec()`` would stop describing what production sends
    and the goldens above would go blind to the difference.
    """
    from fabricgym_kaidcb._params import KaiDcbParams, to_spec

    assert to_spec(KaiDcbParams(), golden_ranks(), GOLDEN_UUID) == golden_spec()


async def test_all_defaults_infrastructure_is_unchanged():
    """Infrastructure rides the CreateBinding request, not the Trial, so it
    needs its own golden or Tasks 4 and 7 change it unobserved."""
    actual = await build_all_defaults_infrastructure()
    expected = INFRA_GOLDEN_PATH.read_text()
    assert actual == expected, (
        "The all-defaults CreateBinding infrastructure changed. If deliberate, "
        "review the diff and regenerate with `uv run python scripts/regen_golden.py` "
        "— never regenerate just to make a red test green."
    )
