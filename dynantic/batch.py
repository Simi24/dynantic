"""
Batch operations for Dynantic.

Provides batch_get, batch_save, batch_delete, and a BatchWriter
context manager with auto-flush at the DynamoDB 25-item limit.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from ._logging import logger
from .config import ModelOptions, convert_ttl_fields
from .exceptions import handle_dynamo_errors

if TYPE_CHECKING:
    from .model import DynamoModel
    from .serializer import DynamoSerializer

BATCH_WRITE_LIMIT = 25
BATCH_GET_LIMIT = 100
MAX_RETRIES = 5
BASE_BACKOFF = 0.05  # 50ms


class BatchWriter:
    """
    Context manager for mixed batch put/delete operations with auto-flush.

    Usage:
        with User.batch_writer() as batch:
            batch.save(user1)
            batch.save(user2)
            batch.delete(user_id="u3")
    """

    def __init__(
        self,
        model_cls: type[DynamoModel],
        client: Any,
        serializer: DynamoSerializer,
        table_name: str,
    ) -> None:
        self._model_cls = model_cls
        self._client = client
        self._serializer = serializer
        self._table_name = table_name
        self._buffer: list[dict[str, Any]] = []

    def save(self, item: DynamoModel) -> None:
        """Add a PutItem request to the batch."""
        self._add(build_put_request(item, item._meta, self._serializer))

    def delete(self, **key_values: Any) -> None:
        """Add a DeleteItem request to the batch."""
        self._add(build_delete_request(key_values, self._serializer))

    def _add(self, request: dict[str, Any]) -> None:
        self._buffer.append(request)
        if len(self._buffer) >= BATCH_WRITE_LIMIT:
            self._flush()

    def _flush(self) -> None:
        if not self._buffer:
            return

        with handle_dynamo_errors(table_name=self._table_name):
            batch_write_with_retry(self._client, self._table_name, list(self._buffer))
        self._buffer.clear()

    def __enter__(self) -> BatchWriter:
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        if exc_type is None:
            self._flush()


# ── I/O-free helpers (shared with the async API) ──────────────────


def build_put_request(
    item: DynamoModel, config: ModelOptions, serializer: DynamoSerializer
) -> dict[str, Any]:
    data = item.model_dump(mode="python", exclude_none=True)
    convert_ttl_fields(data, config)
    return {"PutRequest": {"Item": serializer.to_dynamo(data)}}


def build_delete_request(key: dict[str, Any], serializer: DynamoSerializer) -> dict[str, Any]:
    return {"DeleteRequest": {"Key": serializer.to_dynamo(key)}}


def chunked(entries: list[dict[str, Any]], size: int) -> Iterator[list[dict[str, Any]]]:
    for i in range(0, len(entries), size):
        yield entries[i : i + size]


def retry_delay(attempt: int) -> float:
    return float(BASE_BACKOFF * (2**attempt))


def unprocessed_writes(
    response: dict[str, Any], table_name: str, attempt: int
) -> list[dict[str, Any]]:
    """Returns the write requests DynamoDB did not process, logging the upcoming retry."""
    pending: list[dict[str, Any]] = response.get("UnprocessedItems", {}).get(table_name, [])
    if pending:
        _log_retry("Retrying unprocessed batch write items", table_name, len(pending), attempt)
    return pending


def unprocessed_keys(
    response: dict[str, Any], table_name: str, attempt: int
) -> list[dict[str, Any]]:
    """Returns the keys DynamoDB did not process, logging the upcoming retry."""
    entry = response.get("UnprocessedKeys", {}).get(table_name, {})
    pending: list[dict[str, Any]] = entry.get("Keys", [])
    if pending:
        _log_retry("Retrying unprocessed batch get keys", table_name, len(pending), attempt)
    return pending


def _log_retry(message: str, table_name: str, count: int, attempt: int) -> None:
    logger.debug(
        message,
        extra={"table": table_name, "unprocessed_count": count, "attempt": attempt + 1},
    )


# ── Sync execution ─────────────────────────────────────────────────


def batch_write_with_retry(client: Any, table_name: str, requests: list[dict[str, Any]]) -> None:
    """Execute batch_write_item with chunking and exponential backoff."""
    for chunk in chunked(requests, BATCH_WRITE_LIMIT):
        pending = chunk
        for attempt in range(MAX_RETRIES):
            response = client.batch_write_item(RequestItems={table_name: pending})
            pending = unprocessed_writes(response, table_name, attempt)
            if not pending:
                break
            time.sleep(retry_delay(attempt))
        else:
            raise RuntimeError(
                f"Failed to write {len(pending)} items to '{table_name}' "
                f"after {MAX_RETRIES} retries"
            )


def batch_get_with_retry(
    client: Any, table_name: str, keys: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Execute batch_get_item with chunking and exponential backoff."""
    items: list[dict[str, Any]] = []
    for chunk in chunked(keys, BATCH_GET_LIMIT):
        pending = chunk
        for attempt in range(MAX_RETRIES):
            response = client.batch_get_item(RequestItems={table_name: {"Keys": pending}})
            items.extend(response.get("Responses", {}).get(table_name, []))
            pending = unprocessed_keys(response, table_name, attempt)
            if not pending:
                break
            time.sleep(retry_delay(attempt))
        else:
            raise RuntimeError(
                f"Failed to get {len(pending)} keys from '{table_name}' after {MAX_RETRIES} retries"
            )
    return items
