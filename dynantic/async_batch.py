"""Async counterparts of the batch helpers and of ``BatchWriter``."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any

from .batch import (
    BATCH_GET_LIMIT,
    BATCH_WRITE_LIMIT,
    MAX_RETRIES,
    build_delete_request,
    build_put_request,
    chunked,
    retry_delay,
    unprocessed_keys,
    unprocessed_writes,
)
from .exceptions import handle_dynamo_errors

if TYPE_CHECKING:
    from .model import DynamoModel
    from .serializer import DynamoSerializer


class AsyncBatchWriter:
    """
    Async context manager for mixed batch put/delete operations with auto-flush.

    Not meant to be shared between concurrent tasks: use one writer per task.

    Usage:
        async with User.abatch_writer() as batch:
            await batch.save(user1)
            await batch.delete(user_id="u3")
    """

    def __init__(self, client: Any, serializer: DynamoSerializer, table_name: str) -> None:
        self._client = client
        self._serializer = serializer
        self._table_name = table_name
        self._buffer: list[dict[str, Any]] = []

    async def save(self, item: DynamoModel) -> None:
        """Add a PutItem request to the batch."""
        await self._add(build_put_request(item, item._meta, self._serializer))

    async def delete(self, **key_values: Any) -> None:
        """Add a DeleteItem request to the batch."""
        await self._add(build_delete_request(key_values, self._serializer))

    async def _add(self, request: dict[str, Any]) -> None:
        self._buffer.append(request)
        if len(self._buffer) >= BATCH_WRITE_LIMIT:
            await self._flush()

    async def _flush(self) -> None:
        if not self._buffer:
            return

        with handle_dynamo_errors(table_name=self._table_name):
            await abatch_write_with_retry(self._client, self._table_name, list(self._buffer))
        self._buffer.clear()

    async def __aenter__(self) -> AsyncBatchWriter:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if exc_type is None:
            await self._flush()


async def abatch_write_with_retry(
    client: Any, table_name: str, requests: list[dict[str, Any]]
) -> None:
    """Execute batch_write_item with chunking and exponential backoff."""
    for chunk in chunked(requests, BATCH_WRITE_LIMIT):
        pending = chunk
        for attempt in range(MAX_RETRIES):
            response = await client.batch_write_item(RequestItems={table_name: pending})
            pending = unprocessed_writes(response, table_name, attempt)
            if not pending:
                break
            await asyncio.sleep(retry_delay(attempt))
        else:
            raise RuntimeError(
                f"Failed to write {len(pending)} items to '{table_name}' "
                f"after {MAX_RETRIES} retries"
            )


async def abatch_get_with_retry(
    client: Any, table_name: str, keys: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Execute batch_get_item with chunking and exponential backoff."""
    items: list[dict[str, Any]] = []
    for chunk in chunked(keys, BATCH_GET_LIMIT):
        pending = chunk
        for attempt in range(MAX_RETRIES):
            response = await client.batch_get_item(RequestItems={table_name: {"Keys": pending}})
            items.extend(response.get("Responses", {}).get(table_name, []))
            pending = unprocessed_keys(response, table_name, attempt)
            if not pending:
                break
            await asyncio.sleep(retry_delay(attempt))
        else:
            raise RuntimeError(
                f"Failed to get {len(pending)} keys from '{table_name}' after {MAX_RETRIES} retries"
            )
    return items
