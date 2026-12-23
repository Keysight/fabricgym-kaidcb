"""A fake DSE ``Client`` that cannot drift from the real one.

A bare ``MagicMock`` accepts any attribute and any call, so a typo'd or
renamed vendor method passes every test that uses it. This fake is specced
from ``keysight_dse_client.Client``: an unknown attribute raises
``AttributeError`` and a call the real signature would refuse raises
``TypeError``.

``tests/test_dse_client_contract.py`` pins the same surface against the real
class, so the two cannot disagree silently.
"""

from __future__ import annotations

import inspect
from typing import Any
from unittest.mock import AsyncMock, MagicMock, create_autospec

from keysight_dse_client import Client
from keysight_dse_client.client_result import ClientResult


def awaitable_method(owner: type, name: str) -> AsyncMock:
    """Mock for ``owner.name`` that is awaited and refuses calls the real signature would.

    The vendor's async-mode methods are plain ``def``s that return an
    ``asyncio.Task``, which production awaits. ``create_autospec`` makes those
    a plain ``MagicMock``, which cannot be awaited; this is an ``AsyncMock``
    that binds each call against the real signature.
    """
    sig = inspect.signature(getattr(owner, name))
    mock = AsyncMock(name=name)

    def _check(*args: Any, **kwargs: Any) -> None:
        sig.bind(None, *args, **kwargs)

    # CallableMixin.__call__ runs this before anything else; it is the hook
    # create_autospec itself uses to enforce a signature.
    mock._mock_check_sig = _check
    return mock


def dse_client_fake() -> MagicMock:
    """A ``Client`` instance fake: ``create_autospec(Client, instance=True)``,
    with the Task-returning methods made awaitable and ``results`` specced."""
    client = create_autospec(Client, instance=True)
    for name in ("create_binding", "configure_trial", "abort_trial", "get_trial"):
        setattr(client, name, awaitable_method(Client, name))
    results = create_autospec(ClientResult, instance=True)
    results.read_dataframe = awaitable_method(ClientResult, "read_dataframe")
    client.results = results
    return client
