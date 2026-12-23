"""Async terminal methods shared by the query and scan builders."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from .async_client import current_async_client, get_async_client
from .exceptions import handle_dynamo_errors

if TYPE_CHECKING:
    from .config import ModelOptions
    from .model import DynamoModel
    from .pagination import PageResult
    from .serializer import DynamoSerializer

T = TypeVar("T", bound="DynamoModel")


class AsyncBuilderMixin(Generic[T]):
    """
    Adds ``async for`` and the ``a``-prefixed terminals to a builder.

    Request building and response parsing come from ``BaseBuilder``; only the
    awaited client calls live here.
    """

    if TYPE_CHECKING:
        model_cls: type[T]
        config: ModelOptions
        serializer: DynamoSerializer
        limit_val: int | None
        _operation_name: str

        def _resolve_executable(self) -> tuple[str, dict[str, Any]]: ...
        def _prepare_count(self) -> tuple[str, dict[str, Any]]: ...
        def _prepare_values(self, fields: tuple[Any, ...]) -> tuple[str, dict[str, Any]]: ...
        def _prepare_page(self, start_key: dict[str, Any] | None) -> tuple[str, dict[str, Any]]: ...
        def _log_iteration(self) -> None: ...
        def _parse_page(self, response: dict[str, Any]) -> PageResult[T]: ...
        def _resolve_field_name(self, field: Any) -> str: ...

    def __init__(self) -> None:
        # Like the sync client, the scoped client is captured when the builder is created
        self._async_client = current_async_client()

    @property
    def async_client(self) -> Any:
        return self._async_client if self._async_client is not None else get_async_client()

    async def __aiter__(self) -> AsyncIterator[T]:
        """Lazily iterates over all pages: ``async for item in User.query("pk")``."""
        operation, kwargs = self._resolve_executable()
        self._log_iteration()
        async with aclosing(self._apaginate_raw(operation, kwargs)) as rows:
            async for raw_data in rows:
                yield self.model_cls._deserialize_item(raw_data)

    async def _apaginate_raw(self, operation: str, kwargs: dict[str, Any]) -> Any:
        """Executes a paginated operation and yields raw deserialized dicts."""
        with handle_dynamo_errors(table_name=self.config.table_name):
            count = 0
            async for page in self.async_client.get_paginator(operation).paginate(**kwargs):
                for item in page["Items"]:
                    yield self.serializer.from_dynamo(item)
                    count += 1
                    if self.limit_val and count >= self.limit_val:
                        return

    async def aall(self) -> list[T]:
        """Async version of ``all()``."""
        return [item async for item in self]

    async def afirst(self) -> T | None:
        """Async version of ``first()``."""
        if self.limit_val is None:
            self.limit_val = 1

        async with aclosing(self.__aiter__()) as items:  # type: ignore[type-var]
            async for item in items:
                return item
        return None

    async def aone(self) -> T:
        """Async version of ``one()``."""
        item = await self.afirst()
        if item is None:
            raise ValueError(f"No items found for this {self._operation_name}")
        return item

    async def acount(self) -> int:
        """Async version of ``count()``."""
        operation, kwargs = self._prepare_count()
        total = 0
        with handle_dynamo_errors(table_name=self.config.table_name):
            async for page in self.async_client.get_paginator(operation).paginate(**kwargs):
                total += page.get("Count", 0)
                if self.limit_val is not None and total >= self.limit_val:
                    return self.limit_val
        return total

    async def avalues(self, *fields: Any) -> list[dict[str, Any]]:
        """Async version of ``values()``."""
        operation, kwargs = self._prepare_values(fields)
        return [row async for row in self._apaginate_raw(operation, kwargs)]

    async def avalues_list(self, field: Any) -> list[Any]:
        """Async version of ``values_list()``."""
        name = self._resolve_field_name(field)
        return [row.get(name) for row in await self.avalues(field)]

    async def apage(self, start_key: dict[str, Any] | None = None) -> PageResult[T]:
        """Async version of ``page()``."""
        operation, kwargs = self._prepare_page(start_key)
        with handle_dynamo_errors(table_name=self.config.table_name):
            response = await getattr(self.async_client, operation)(**kwargs)
        return self._parse_page(response)
