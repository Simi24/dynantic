"""
Async client management for Dynantic.

An async client is bound to the event loop that created it, so Dynantic never
creates one implicitly: the application owns its lifecycle and registers it.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from typing import Any

from botocore.client import BaseClient

from .exceptions import AsyncClientNotConfiguredError

_global_async_client: Any | None = None
_async_client_context: ContextVar[Any | None] = ContextVar("dynamo_async_client", default=None)


def _validate_async_client(client: Any) -> None:
    """Rejects the two easy mistakes: a sync boto3 client, or a client never entered."""
    if isinstance(client, BaseClient) and not hasattr(client, "__aenter__"):
        raise TypeError("Expected an async client, got a sync boto3 client. Use set_client().")
    if not hasattr(client, "get_item"):
        raise TypeError(
            f"Expected an async DynamoDB client, got {type(client).__name__}. "
            "Enter it first: `async with create_async_client() as client:`"
        )


@asynccontextmanager
async def create_async_client(**kwargs: Any) -> AsyncIterator[Any]:
    """
    Opens an aiobotocore DynamoDB client. Requires ``pip install "dynantic[async]"``.

    Args:
        **kwargs: Forwarded to aiobotocore's ``create_client`` (``region_name``,
                  ``endpoint_url``, ``config``, credentials, ...)

    Usage:
        async with create_async_client(region_name="eu-west-1") as client:
            set_async_client(client)
            ...
    """
    try:
        from aiobotocore.session import get_session
    except ImportError as e:
        raise ImportError(
            'Async support requires aiobotocore. Install it with: pip install "dynantic[async]"'
        ) from e

    async with get_session().create_client("dynamodb", **kwargs) as client:
        yield client


def current_async_client() -> Any | None:
    """Returns the context-local or global async client, or None if there is none."""
    ctx_client = _async_client_context.get()
    return ctx_client if ctx_client is not None else _global_async_client


def get_async_client() -> Any:
    """
    Returns the active async client (context-local first, then global).

    Raises:
        AsyncClientNotConfiguredError: If no async client has been registered
    """
    client = current_async_client()
    if client is None:
        raise AsyncClientNotConfiguredError()
    return client


def set_async_client(client: Any | None) -> None:
    """
    Sets the global async client. Pass ``None`` to clear it on shutdown.

    The client must be used only from the event loop that created it.
    """
    global _global_async_client
    if client is not None:
        _validate_async_client(client)
    _global_async_client = client


@contextmanager
def using_async_client(client: Any) -> Generator[None, None, None]:
    """
    Scopes an async client to a block of code, isolated per asyncio task.

    Usage:
        with using_async_client(client):
            await User.aget("...")
    """
    _validate_async_client(client)
    token = _async_client_context.set(client)
    try:
        yield
    finally:
        _async_client_context.reset(token)
