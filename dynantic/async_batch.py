"""Async counterparts of the batch helpers and of ``BatchWriter``."""

from __future__ import annotations

import asyncio
from itertools import count
from typing import TYPE_CHECKING, Any

from .batch import (
    BATCH_GET_LIMIT,
    BATCH_WRITE_LIMIT,
    build_delete_request,
    build_put_request,
    log_retry,
    read_error,
    unprocessed_keys,
    unprocessed_writes,
    write_error,
)
from .exceptions import BatchRetryError, handle_dynamo_errors
from .retry import DEFAULT_BATCH_RETRY, BatchRetryPolicy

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

    def __init__(
        self,
        client: Any,
        serializer: DynamoSerializer,
        table_name: str,
        retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY,
    ) -> None:
        self._client = client
        self._serializer = serializer
        self._table_name = table_name
        self._retry = retry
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

        try:
            with handle_dynamo_errors(table_name=self._table_name):
                await abatch_write_with_retry(
                    self._client, self._table_name, list(self._buffer), self._retry
                )
        except BatchRetryError:
            self._buffer.clear()  # the error now carries what was not written
            raise
        self._buffer.clear()

    async def __aenter__(self) -> AsyncBatchWriter:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if exc_type is None:
            await self._flush()


async def abatch_write_with_retry(
    client: Any,
    table_name: str,
    requests: list[dict[str, Any]],
    retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY,
) -> None:
    """Execute batch_write_item with chunking and exponential backoff."""
    for end in range(BATCH_WRITE_LIMIT, len(requests) + BATCH_WRITE_LIMIT, BATCH_WRITE_LIMIT):
        pending = requests[end - BATCH_WRITE_LIMIT : end]
        for attempt in count(1):
            response = await client.batch_write_item(RequestItems={table_name: pending})
            pending = unprocessed_writes(response, table_name)
            if not pending:
                break
            if attempt >= retry.max_attempts:
                raise write_error(table_name, pending + requests[end:], attempt)
            log_retry(table_name, len(pending), attempt)
            await asyncio.sleep(retry.delay(attempt))


async def abatch_get_with_retry(
    client: Any,
    table_name: str,
    keys: list[dict[str, Any]],
    retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY,
) -> list[dict[str, Any]]:
    """Execute batch_get_item with chunking and exponential backoff."""
    items: list[dict[str, Any]] = []
    for end in range(BATCH_GET_LIMIT, len(keys) + BATCH_GET_LIMIT, BATCH_GET_LIMIT):
        pending = keys[end - BATCH_GET_LIMIT : end]
        for attempt in count(1):
            response = await client.batch_get_item(RequestItems={table_name: {"Keys": pending}})
            items.extend(response.get("Responses", {}).get(table_name, []))
            pending = unprocessed_keys(response, table_name)
            if not pending:
                break
            if attempt >= retry.max_attempts:
                raise read_error(table_name, pending + keys[end:], attempt)
            log_retry(table_name, len(pending), attempt)
            await asyncio.sleep(retry.delay(attempt))
    return items
