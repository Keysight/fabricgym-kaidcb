"""The vendor ``Client`` has every method the plugin calls, with these shapes.

``_dse.py`` and ``_session.py`` drive the vendor client; the fakes in the
other tests are specced from it (``tests/dse_fakes.py``). This pins the real
class so a vendor rename or signature change fails here, not in a lab run.
"""

from __future__ import annotations

import pytest

from tests.dse import DSE_REASON, WHEELS

pytest.importorskip(WHEELS, reason=DSE_REASON)


import inspect
from unittest import mock

from keysight_dse_client import Client
from keysight_dse_client.client_result import ClientResult

from fabricgym_kaidcb import _dse
from tests.dse_fakes import dse_client_fake

pytestmark = pytest.mark.dse

# Every attribute the package reads off a client: (owner, name, args, kwargs),
# the args/kwargs being the shape of the call in _dse.py (line in the comment).
CALLS = [
    (Client, "create_binding", (), {"infrastructure_profile": None, "platform": 0}),  # _dse:417
    (Client, "configure_trial", (None,), {"status_callback": None}),  # _dse:432
    (Client, "run_trial", (), {"status_callback": None}),  # _dse:445
    (Client, "get_trial", (), {}),  # _dse:480
    (Client, "abort_trial", (), {}),  # _dse:492
    (Client, "get_trial_report_details", (), {}),  # _dse:521
    (ClientResult, "read_dataframe", (None, None), {}),  # _dse:529, via client.results
]
IDS = [f"{owner.__name__}.{name}" for owner, name, _, _ in CALLS]


@pytest.mark.parametrize(("owner", "name", "args", "kwargs"), CALLS, ids=IDS)
def test_client_has_every_method_we_call(owner, name, args, kwargs):
    assert callable(getattr(owner, name, None))


def test_client_has_the_properties_we_read():
    # results -> ClientResult, _dse_client -> the raw DseServiceStub.
    assert isinstance(Client.results, property)
    assert isinstance(Client._dse_client, property)


@pytest.mark.parametrize(("owner", "name", "args", "kwargs"), CALLS, ids=IDS)
def test_called_signatures_bind(owner, name, args, kwargs):
    inspect.signature(getattr(owner, name)).bind(None, *args, **kwargs)


def test_run_trial_is_sync():
    """``start_run`` must not wrap it in create_task: it already returns the Task."""
    assert not inspect.iscoroutinefunction(Client.run_trial)


def test_client_sets_dse_client():
    """``trial_state`` reads ``client._dse_client.GetTrialState``; the stub exists after
    construction with the arguments ``make_client`` passes (channel creation patched)."""
    with mock.patch(
        "keysight_dse_client.grpc_helper.GrpcConnectionHelper.create_channel"
    ) as create_channel:
        client = Client(
            server_address="localhost",
            server_port=50001,
            storage_address="localhost",
            storage_port=49999,
            secure=False,
        )
    create_channel.assert_called()
    assert client._dse_client is not None
    assert "GetTrialState" in vars(client._dse_client)


def test_make_client_passes_arguments_the_constructor_accepts():
    inspect.signature(Client).bind(
        server_address="h", server_port=1, storage_address="s", storage_port=2, secure=False
    )
    assert inspect.iscoroutinefunction(_dse.make_client)


class TestTheFakeEnforcesTheRealClass:
    def test_unknown_method_is_refused(self):
        with pytest.raises(AttributeError):
            dse_client_fake().create_bindng  # noqa: B018

    def test_a_call_the_real_signature_refuses_is_refused(self):
        client = dse_client_fake()
        with pytest.raises(TypeError):
            client.run_trial(nonsense=1)
        with pytest.raises(TypeError):
            client.get_trial(1)

    async def test_awaitable_methods_refuse_bad_calls_when_called(self):
        client = dse_client_fake()
        with pytest.raises(TypeError):
            await client.create_binding(bogus=1)
        with pytest.raises(TypeError):
            await client.results.read_dataframe("only-one-arg")
