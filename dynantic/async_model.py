"""Async (``a``-prefixed) operations of ``DynamoModel``."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, ClassVar, TypeVar, cast

from . import _operations as ops
from .async_batch import AsyncBatchWriter, abatch_get_with_retry, abatch_write_with_retry
from .async_client import get_async_client, set_async_client, using_async_client
from .conditions import Attr
from .exceptions import handle_dynamo_errors
from .retry import DEFAULT_BATCH_RETRY, BatchRetryPolicy
from .transactions import TransactPut

if TYPE_CHECKING:
    from .conditions import Condition
    from .config import ModelOptions
    from .model import DynamoModel
    from .serializer import DynamoSerializer

A = TypeVar("A", bound="AsyncModelMixin")


class AsyncModelMixin:
    """
    Async counterparts of the sync ``DynamoModel`` operations.

    Same arguments, results and exceptions as the sync methods; they require a
    client registered with ``set_async_client()`` or ``using_async_client()``.
    """

    if TYPE_CHECKING:
        _meta: ClassVar[ModelOptions]
        _serializer: ClassVar[DynamoSerializer]

    # ── Client Management ──────────────────────────────────────────

    @classmethod
    def set_async_client(cls, client: Any | None) -> None:
        """Sets the global async client, shared by all models."""
        set_async_client(client)

    @classmethod
    @contextmanager
    def using_async_client(cls, client: Any) -> Generator[None, None, None]:
        """Scopes an async client to a block of code."""
        with using_async_client(client):
            yield

    # ── CRUD Operations ────────────────────────────────────────────

    @classmethod
    async def aget(cls: type[A], pk: Any, sk: Any | None = None) -> A | None:
        """Async version of ``get()``."""
        model_cls = cast("type[DynamoModel]", cls)
        client = get_async_client()
        kwargs = ops.prepare_get(model_cls, pk, sk)
        with handle_dynamo_errors(table_name=cls._meta.table_name):
            response = await client.get_item(**kwargs)
        return cast("A | None", ops.parse_get(model_cls, pk, response))

    async def asave(self, condition: Condition | None = None) -> None:
        """Async version of ``save()``."""
        item = cast("DynamoModel", self)
        client = get_async_client()
        kwargs = ops.prepare_save(item, condition)
        with handle_dynamo_errors(table_name=self._meta.table_name):
            await client.put_item(**kwargs)
        ops.log_success(type(item), "save")

    @classmethod
    async def acreate(cls: type[A], **kwargs: Any) -> A:
        """Async version of ``create()``: fails if the key already exists."""
        instance = cls(**kwargs)
        await instance.asave(condition=Attr(cls._meta.pk_name).not_exists())
        return instance

    @classmethod
    async def adelete(
        cls, pk: Any, sk: Any | None = None, condition: Condition | None = None
    ) -> None:
        """Async version of ``delete()``."""
        model_cls = cast("type[DynamoModel]", cls)
        client = get_async_client()
        kwargs = ops.prepare_delete(model_cls, pk, sk, condition)
        with handle_dynamo_errors(table_name=cls._meta.table_name):
            await client.delete_item(**kwargs)
        ops.log_success(model_cls, "delete")

    async def adelete_item(self, condition: Condition | None = None) -> None:
        """Async version of ``delete_item()``."""
        config = self._meta
        sk = getattr(self, config.sk_name) if config.sk_name else None
        await self.adelete(getattr(self, config.pk_name), sk, condition=condition)

    # ── Batch Operations ───────────────────────────────────────────

    @classmethod
    async def abatch_get(
        cls: type[A], keys: list[dict[str, Any]], retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY
    ) -> list[A]:
        """Async version of ``batch_get()``."""
        model_cls = cast("type[DynamoModel]", cls)
        client = get_async_client()
        dynamo_keys = ops.prepare_batch_get(model_cls, keys)
        with handle_dynamo_errors(table_name=cls._meta.table_name):
            items = await abatch_get_with_retry(client, cls._meta.table_name, dynamo_keys, retry)
        return cast("list[A]", ops.parse_batch_get(model_cls, items))

    @classmethod
    async def abatch_save(
        cls: type[A], items: list[A], retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY
    ) -> None:
        """Async version of ``batch_save()``."""
        client = get_async_client()
        requests = ops.prepare_batch_save(
            cast("type[DynamoModel]", cls), cast("list[DynamoModel]", items)
        )
        with handle_dynamo_errors(table_name=cls._meta.table_name):
            await abatch_write_with_retry(client, cls._meta.table_name, requests, retry)

    @classmethod
    async def abatch_delete(
        cls, keys: list[dict[str, Any]], retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY
    ) -> None:
        """Async version of ``batch_delete()``."""
        client = get_async_client()
        requests = ops.prepare_batch_delete(cast("type[DynamoModel]", cls), keys)
        with handle_dynamo_errors(table_name=cls._meta.table_name):
            await abatch_write_with_retry(client, cls._meta.table_name, requests, retry)

    @classmethod
    def abatch_writer(cls, retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY) -> AsyncBatchWriter:
        """Async version of ``batch_writer()``: use it with ``async with``."""
        return AsyncBatchWriter(get_async_client(), cls._serializer, cls._meta.table_name, retry)

    # ── Transaction Operations ─────────────────────────────────────

    @classmethod
    async def atransact_save(cls, items: list[DynamoModel]) -> None:
        """Async version of ``transact_save()``."""
        client = get_async_client()
        actions = [TransactPut(item) for item in items]
        transact_items = ops.prepare_transaction("transact_save", actions, unit="item")
        with handle_dynamo_errors():
            await client.transact_write_items(TransactItems=transact_items)

    @classmethod
    async def atransact_write(cls, actions: list[Any]) -> None:
        """Async version of ``transact_write()``."""
        client = get_async_client()
        transact_items = ops.prepare_transaction("transact_write", actions)
        with handle_dynamo_errors():
            await client.transact_write_items(TransactItems=transact_items)

    @classmethod
    async def atransact_get(cls, actions: list[Any]) -> list[DynamoModel | None]:
        """Async version of ``transact_get()``."""
        client = get_async_client()
        transact_items = ops.prepare_transaction("transact_get", actions)
        with handle_dynamo_errors():
            response = await client.transact_get_items(TransactItems=transact_items)
        return ops.parse_transact_get(actions, response)
