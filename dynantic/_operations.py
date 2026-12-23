"""
I/O-free building blocks shared by the sync and async APIs.

``prepare_*`` functions turn model-level arguments into boto3 request kwargs,
``parse_*`` functions turn boto3 responses back into models. The only thing
left to the callers is performing (or awaiting) the client call itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypeVar

from ._logging import logger, redact_key
from .batch import build_delete_request, build_put_request
from .config import convert_ttl_fields
from .exceptions import ValidationError
from .transactions import TRANSACT_LIMIT

if TYPE_CHECKING:
    from .conditions import Condition
    from .model import DynamoModel

T = TypeVar("T", bound="DynamoModel")


def build_key(model_cls: type[DynamoModel], pk: Any, sk: Any | None) -> dict[str, Any]:
    """Builds the plain-Python key dict. Falsy sort keys such as ``0`` are valid."""
    config = model_cls._meta
    key = {config.pk_name: pk}
    if sk is not None and config.sk_name:
        key[config.sk_name] = sk
    return key


def log_success(model_cls: type[DynamoModel], operation: str) -> None:
    logger.info(
        f"{operation.capitalize()} successful",
        extra={"table": model_cls._meta.table_name, "operation": operation},
    )


def _add_condition(
    model_cls: type[DynamoModel],
    kwargs: dict[str, Any],
    condition: Condition | None,
    operation: str,
) -> None:
    if condition is None:
        return

    from .conditions import compile_condition

    kwargs.update(compile_condition(condition, model_cls._serializer))
    logger.debug(
        f"{operation.capitalize()} condition details",
        extra={
            "table": model_cls._meta.table_name,
            "operation": operation,
            "condition_expression": kwargs.get("ConditionExpression"),
        },
    )


# ── Single item ────────────────────────────────────────────────────


def prepare_get(model_cls: type[DynamoModel], pk: Any, sk: Any | None) -> dict[str, Any]:
    key = build_key(model_cls, pk, sk)
    table_name = model_cls._meta.table_name
    logger.debug(
        "Fetching item",
        extra={"table": table_name, "key_hash": redact_key(key), "operation": "get"},
    )
    return {"TableName": table_name, "Key": model_cls._serializer.to_dynamo(key)}


def parse_get(model_cls: type[T], pk: Any, response: dict[str, Any]) -> T | None:
    found = "Item" in response
    logger.info(
        "Item found" if found else "Item not found",
        extra={
            "table": model_cls._meta.table_name,
            "operation": "get",
            "pk_hash": redact_key(pk),
        },
    )
    if not found:
        return None
    return model_cls._deserialize_item(model_cls._serializer.from_dynamo(response["Item"]))


def prepare_save(item: DynamoModel, condition: Condition | None) -> dict[str, Any]:
    model_cls = type(item)
    config = item._meta

    # mode="python" preserves types like sets for the serializer
    data = item.model_dump(mode="python", exclude_none=True)
    convert_ttl_fields(data, config)

    kwargs = {"TableName": config.table_name, "Item": item._serializer.to_dynamo(data)}
    logger.info(
        "Saving item",
        extra={
            "table": config.table_name,
            "operation": "save",
            "pk_hash": redact_key(getattr(item, config.pk_name)),
            "has_condition": condition is not None,
        },
    )
    _add_condition(model_cls, kwargs, condition, "save")
    return kwargs


def prepare_delete(
    model_cls: type[DynamoModel], pk: Any, sk: Any | None, condition: Condition | None
) -> dict[str, Any]:
    key = build_key(model_cls, pk, sk)
    table_name = model_cls._meta.table_name
    kwargs = {"TableName": table_name, "Key": model_cls._serializer.to_dynamo(key)}
    logger.info(
        "Deleting item",
        extra={
            "table": table_name,
            "operation": "delete",
            "key_hash": redact_key(key),
            "has_condition": condition is not None,
        },
    )
    _add_condition(model_cls, kwargs, condition, "delete")
    return kwargs


# ── Batch ──────────────────────────────────────────────────────────


def _log_batch(model_cls: type[DynamoModel], operation: str, count_name: str, count: int) -> None:
    logger.info(
        operation.replace("_", " ").capitalize(),
        extra={"table": model_cls._meta.table_name, count_name: count, "operation": operation},
    )


def prepare_batch_get(
    model_cls: type[DynamoModel], keys: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    _log_batch(model_cls, "batch_get", "key_count", len(keys))
    return [model_cls._serializer.to_dynamo(key) for key in keys]


def parse_batch_get(model_cls: type[T], items: list[dict[str, Any]]) -> list[T]:
    return [model_cls._deserialize_item(model_cls._serializer.from_dynamo(item)) for item in items]


def prepare_batch_save(model_cls: type[T], items: list[T]) -> list[dict[str, Any]]:
    _log_batch(model_cls, "batch_save", "item_count", len(items))
    return [build_put_request(item, model_cls._meta, model_cls._serializer) for item in items]


def prepare_batch_delete(
    model_cls: type[DynamoModel], keys: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    _log_batch(model_cls, "batch_delete", "key_count", len(keys))
    return [build_delete_request(key, model_cls._serializer) for key in keys]


# ── Transactions ───────────────────────────────────────────────────


def prepare_transaction(
    operation: str, actions: list[Any], unit: str = "action"
) -> list[dict[str, Any]]:
    """Validates the transaction size and compiles its actions."""
    if len(actions) > TRANSACT_LIMIT:
        raise ValidationError(f"Transaction limit is {TRANSACT_LIMIT} {unit}s, got {len(actions)}")

    transact_items = [action._to_transact_item() for action in actions]
    logger.info(
        operation.replace("_", " ").capitalize(),
        extra={f"{unit}_count": len(actions), "operation": operation},
    )
    return transact_items


def parse_transact_get(actions: list[Any], response: dict[str, Any]) -> list[DynamoModel | None]:
    results: list[DynamoModel | None] = []
    for action, entry in zip(actions, response.get("Responses", []), strict=False):
        item = entry.get("Item")
        model_cls = action.model_cls
        results.append(
            model_cls._deserialize_item(model_cls._serializer.from_dynamo(item)) if item else None
        )
    return results
