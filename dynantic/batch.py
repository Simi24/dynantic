"""
Batch operations for Dynantic.

Provides batch_get, batch_save, batch_delete, and a BatchWriter
context manager with auto-flush at the DynamoDB 25-item limit.
"""

from __future__ import annotations

import time
from itertools import count
from typing import TYPE_CHECKING, Any

from ._logging import logger
from .config import ModelOptions, convert_ttl_fields
from .exceptions import BatchRetryError, handle_dynamo_errors
from .retry import DEFAULT_BATCH_RETRY, BatchRetryPolicy
from .serializer import DynamoSerializer

if TYPE_CHECKING:
    from .model import DynamoModel

BATCH_WRITE_LIMIT = 25
BATCH_GET_LIMIT = 100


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
        retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY,
    ) -> None:
        self._model_cls = model_cls
        self._client = client
        self._serializer = serializer
        self._table_name = table_name
        self._retry = retry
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

        try:
            with handle_dynamo_errors(table_name=self._table_name):
                batch_write_with_retry(
                    self._client, self._table_name, list(self._buffer), self._retry
                )
        except BatchRetryError:
            self._buffer.clear()  # the error now carries what was not written
            raise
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


def unprocessed_writes(response: dict[str, Any], table_name: str) -> list[dict[str, Any]]:
    """Returns the write requests DynamoDB did not process."""
    requests: list[dict[str, Any]] = response.get("UnprocessedItems", {}).get(table_name, [])
    return requests


def unprocessed_keys(response: dict[str, Any], table_name: str) -> list[dict[str, Any]]:
    """Returns the keys DynamoDB did not process."""
    keys: list[dict[str, Any]] = (
        response.get("UnprocessedKeys", {}).get(table_name, {}).get("Keys", [])
    )
    return keys


def write_error(table_name: str, requests: list[dict[str, Any]], attempts: int) -> BatchRetryError:
    """Builds the error for a failed batch write from every request not written yet."""
    from_dynamo = DynamoSerializer().from_dynamo
    return BatchRetryError(
        f"Failed to write {len(requests)} items to '{table_name}' after {attempts} attempts",
        unprocessed_items=[
            from_dynamo(r["PutRequest"]["Item"]) for r in requests if "PutRequest" in r
        ],
        unprocessed_keys=[
            from_dynamo(r["DeleteRequest"]["Key"]) for r in requests if "DeleteRequest" in r
        ],
    )


def read_error(table_name: str, keys: list[dict[str, Any]], attempts: int) -> BatchRetryError:
    """Builds the error for a failed batch read from every key not read yet."""
    from_dynamo = DynamoSerializer().from_dynamo
    return BatchRetryError(
        f"Failed to get {len(keys)} keys from '{table_name}' after {attempts} attempts",
        unprocessed_keys=[from_dynamo(key) for key in keys],
    )


def log_retry(table_name: str, count: int, attempt: int) -> None:
    logger.debug(
        "Retrying unprocessed batch items",
        extra={"table": table_name, "unprocessed_count": count, "attempt": attempt},
    )


# ── Sync execution ─────────────────────────────────────────────────


def batch_write_with_retry(
    client: Any,
    table_name: str,
    requests: list[dict[str, Any]],
    retry: BatchRetryPolicy = DEFAULT_BATCH_RETRY,
) -> None:
    """Execute batch_write_item with chunking and exponential backoff."""
    for end in range(BATCH_WRITE_LIMIT, len(requests) + BATCH_WRITE_LIMIT, BATCH_WRITE_LIMIT):
        pending = requests[end - BATCH_WRITE_LIMIT : end]
        for attempt in count(1):
            response = client.batch_write_item(RequestItems={table_name: pending})
            pending = unprocessed_writes(response, table_name)
            if not pending:
                break
            if attempt >= retry.max_attempts:
                raise write_error(table_name, pending + requests[end:], attempt)
            log_retry(table_name, len(pending), attempt)
            time.sleep(retry.delay(attempt))


def batch_get_with_retry(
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
            response = client.batch_get_item(RequestItems={table_name: {"Keys": pending}})
            items.extend(response.get("Responses", {}).get(table_name, []))
            pending = unprocessed_keys(response, table_name)
            if not pending:
                break
            if attempt >= retry.max_attempts:
                raise read_error(table_name, pending + keys[end:], attempt)
            log_retry(table_name, len(pending), attempt)
            time.sleep(retry.delay(attempt))
    return items
