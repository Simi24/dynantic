"""
Base builder for DynamoDB query and scan operations.

Extracts shared logic (filtering, pagination, terminal methods)
from DynamoQueryBuilder and DynamoScanBuilder.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from typing import TYPE_CHECKING, Any, TypeVar

if TYPE_CHECKING:
    from typing_extensions import Self

    from .conditions import Condition
    from .model import DynamoModel
    from .pagination import PageResult

from .async_builder import AsyncBuilderMixin
from .client import current_client, get_client
from .exceptions import handle_dynamo_errors

T = TypeVar("T", bound="DynamoModel")


class BaseBuilder(AsyncBuilderMixin[T], Iterable[T]):
    """
    Shared base for DynamoQueryBuilder and DynamoScanBuilder.

    Provides common state (model, client, serializer, filters),
    filter composition, discriminator handling, terminal methods,
    and deserialization helpers.
    """

    def __init__(self, model_cls: type[T], index_name: str | None = None) -> None:
        super().__init__()
        self.model_cls = model_cls
        self.config = model_cls._meta
        # Captured now to honor using_client(); the default client is only created on sync use
        self._client = current_client()
        self.serializer = model_cls._serializer

        self.limit_val: int | None = None
        self.index_name = index_name
        self._operation_name = "operation"  # Overridden by subclasses

        # Discriminator filtering (internal)
        self.filter_conditions: list[str] = []
        self.filter_values: dict[str, Any] = {}
        self.filter_names: dict[str, str] = {}

        # User-provided filter condition
        self.user_filter_condition: Condition | None = None

        # Auto-add discriminator filter for subclass operations
        if self.config.discriminator_value and self.config.discriminator_field:
            self._add_discriminator_filter()

    @property
    def client(self) -> Any:
        return self._client if self._client is not None else get_client()

    def _add_discriminator_filter(self) -> None:
        """Adds a filter expression for the discriminator value."""
        disc_field = self.config.discriminator_field
        disc_value = self.config.discriminator_value

        if disc_field is None or disc_value is None:
            return

        self.filter_conditions.append("#disc = :disc_val")
        self.filter_names["#disc"] = disc_field
        self.filter_values[":disc_val"] = self.serializer.to_dynamo_value(disc_value)

    # ── Shared builder methods ─────────────────────────────────────

    def limit(self, count: int) -> Self:
        """Sets the maximum number of items to evaluate."""
        self.limit_val = count
        return self

    def filter(self, condition: Condition) -> Self:
        """
        Adds a filter condition on non-key attributes.

        Multiple calls to filter() are combined with AND.
        Use & and | operators on Attr() for complex conditions.

        Args:
            condition: A DynCondition or boto3 condition object
        """
        from .conditions import wrap_condition

        new_condition = wrap_condition(condition)

        if self.user_filter_condition is not None:
            self.user_filter_condition = self.user_filter_condition & new_condition
        else:
            self.user_filter_condition = new_condition

        return self

    # ── Terminal methods ───────────────────────────────────────────

    def all(self) -> list[T]:
        """
        Executes the operation and consumes the entire iterator into a list.
        WARNING: Can consume high memory for large datasets.
        """
        return list(self)

    def first(self) -> T | None:
        """
        Executes the operation fetching only the first result.
        Optimized: Forces Limit=1 to save Read Capacity Units (RCU).
        """
        if self.limit_val is None:
            self.limit_val = 1

        try:
            return next(iter(self))
        except StopIteration:
            return None

    def one(self) -> T:
        """
        Expects exactly one result. Raises ValueError if not found.
        """
        item = self.first()
        if item is None:
            raise ValueError(f"No items found for this {self._operation_name}")
        return item

    def count(self) -> int:
        """
        Returns the number of matching items without materializing them.

        Uses DynamoDB's ``Select=COUNT`` so items are counted server-side
        (filters still consume Read Capacity Units for every scanned item).
        Honors any ``filter()`` and ``limit()`` already set on the builder.
        """
        operation, kwargs = self._prepare_count()
        total = 0
        with handle_dynamo_errors(table_name=self.config.table_name):
            paginator = self.client.get_paginator(operation)
            for page in paginator.paginate(**kwargs):
                total += page.get("Count", 0)
                if self.limit_val is not None and total >= self.limit_val:
                    return self.limit_val
        return total

    def values(self, *fields: Any) -> list[dict[str, Any]]:
        """
        Projects a subset of attributes, returning raw dicts (not model instances).

        Projection returns partial data, so it intentionally bypasses Pydantic
        validation and returns plain dicts with native Python types. This keeps
        model instances always complete and valid.

        Args:
            fields: Attribute names as ``Attr`` objects or plain strings.

        Usage:
            rows = User.query("tenant#1").values("email", "status")
        """
        operation, kwargs = self._prepare_values(fields)
        return list(self._paginate_raw(operation, kwargs))

    def values_list(self, field: Any) -> list[Any]:
        """
        Projects a single attribute, returning a flat list of its values.

        Missing attributes on an item yield ``None``.

        Usage:
            emails = User.query("tenant#1").values_list("email")
        """
        name = self._resolve_field_name(field)
        return [row.get(name) for row in self.values(field)]

    # ── Helpers ────────────────────────────────────────────────────

    def _prepare_count(self) -> tuple[str, dict[str, Any]]:
        operation, kwargs = self._resolve_executable()
        kwargs["Select"] = "COUNT"
        return operation, kwargs

    def _prepare_values(self, fields: tuple[Any, ...]) -> tuple[str, dict[str, Any]]:
        if not fields:
            raise ValueError("values() requires at least one field")

        operation, kwargs = self._resolve_executable()
        self._apply_projection([self._resolve_field_name(f) for f in fields], kwargs)
        return operation, kwargs

    def _prepare_page(self, start_key: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
        operation, kwargs = self._resolve_executable()
        if start_key:
            kwargs["ExclusiveStartKey"] = self.serializer.to_dynamo(start_key)
        self._log_page(has_cursor=start_key is not None)
        return operation, kwargs

    @staticmethod
    def _resolve_field_name(field: Any) -> str:
        """Resolves an Attr or str into the underlying attribute name."""
        from .conditions import Attr

        return field.name if isinstance(field, Attr) else field

    def _apply_projection(self, fields: list[str], kwargs: dict[str, Any]) -> None:
        """Adds a ProjectionExpression for the given attribute names to kwargs."""
        names = kwargs.setdefault("ExpressionAttributeNames", {})
        placeholders: dict[str, str] = {}
        proj_parts: list[str] = []

        for real_name in fields:
            if real_name not in placeholders:
                ph = f"#p_n{len(placeholders)}"
                placeholders[real_name] = ph
                names[ph] = real_name
            proj_parts.append(placeholders[real_name])

        kwargs["ProjectionExpression"] = ", ".join(proj_parts)

    def _paginate_raw(self, operation: str, kwargs: dict[str, Any]) -> Iterator[dict[str, Any]]:
        """Executes a paginated operation and yields raw deserialized dicts."""
        with handle_dynamo_errors(table_name=self.config.table_name):
            paginator = self.client.get_paginator(operation)
            count = 0
            for page in paginator.paginate(**kwargs):
                for item in page["Items"]:
                    yield self.serializer.from_dynamo(item)
                    count += 1
                    if self.limit_val and count >= self.limit_val:
                        return

    def _build_filter_kwargs(
        self,
        existing_names: dict[str, str] | None = None,
        existing_values: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        Builds filter expression kwargs from discriminator + user filters.

        Args:
            existing_names: Expression attribute names to merge with (e.g., from key conditions)
            existing_values: Expression attribute values to merge with

        Returns:
            Dict with FilterExpression, ExpressionAttributeNames, ExpressionAttributeValues
            to merge into the request kwargs.
        """
        if not self.filter_conditions and not self.user_filter_condition:
            return {}

        filter_parts: list[str] = []
        all_names = dict(existing_names or {})
        all_values = dict(existing_values or {})

        # Merge discriminator filter state
        all_names.update(self.filter_names)
        all_values.update(self.filter_values)

        if self.filter_conditions:
            filter_parts.extend(self.filter_conditions)

        if self.user_filter_condition:
            from .conditions import compile_condition

            user_filter_params = compile_condition(self.user_filter_condition, self.serializer)
            filter_parts.append(user_filter_params["ConditionExpression"])

            if "ExpressionAttributeNames" in user_filter_params:
                all_names.update(user_filter_params["ExpressionAttributeNames"])
            if "ExpressionAttributeValues" in user_filter_params:
                all_values.update(user_filter_params["ExpressionAttributeValues"])

        result: dict[str, Any] = {"FilterExpression": " AND ".join(filter_parts)}
        if all_names:
            result["ExpressionAttributeNames"] = all_names
        if all_values:
            result["ExpressionAttributeValues"] = all_values
        return result

    def _build_base_kwargs(self) -> dict[str, Any]:
        """Builds common kwargs shared by query and scan operations."""
        kwargs: dict[str, Any] = {"TableName": self.config.table_name}
        if self.index_name:
            kwargs["IndexName"] = self.index_name
        if self.limit_val:
            kwargs["Limit"] = self.limit_val
        return kwargs

    def _paginate_and_yield(self, operation: str, kwargs: dict[str, Any]) -> Iterator[T]:
        """
        Executes a paginated operation and yields deserialized items.

        Args:
            operation: "query" or "scan"
            kwargs: Full kwargs dict for the boto3 operation
        """
        for raw_data in self._paginate_raw(operation, kwargs):
            yield self.model_cls._deserialize_item(raw_data)

    def _parse_page(self, response: dict[str, Any]) -> PageResult[T]:
        """Converts a single query/scan response into a PageResult."""
        from .pagination import PageResult

        items = [
            self.model_cls._deserialize_item(self.serializer.from_dynamo(item))
            for item in response.get("Items", [])
        ]

        raw_key = response.get("LastEvaluatedKey")
        cursor = self.serializer.from_dynamo(raw_key) if raw_key else None

        return PageResult(items=items, last_evaluated_key=cursor, count=len(items))

    def _execute_page(self, start_key: dict[str, Any] | None) -> PageResult[T]:
        operation, kwargs = self._prepare_page(start_key)
        with handle_dynamo_errors(table_name=self.config.table_name):
            response = getattr(self.client, operation)(**kwargs)
        return self._parse_page(response)

    def _log_page(self, has_cursor: bool) -> None:
        raise NotImplementedError

    def _resolve_executable(self) -> tuple[str, dict[str, Any]]:
        """Returns the (operation_name, kwargs) pair for terminal execution."""
        raise NotImplementedError

    def __iter__(self) -> Iterator[T]:
        raise NotImplementedError
