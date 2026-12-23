"""
Runs the existing sync test suite against the async API.

Every sync entry point is replaced by a wrapper that drives its ``a``-prefixed
counterpart on a single event loop, so both APIs must satisfy the same tests.
"""

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from dynantic import DynamoModel, UpdateBuilder, create_async_client, set_async_client
from dynantic.builder import BaseBuilder
from dynantic.query import DynamoQueryBuilder
from dynantic.scan import DynamoScanBuilder

MODEL_CLASS_METHODS = [
    "get",
    "create",
    "delete",
    "batch_get",
    "batch_save",
    "batch_delete",
    "transact_save",
    "transact_write",
    "transact_get",
]
MODEL_INSTANCE_METHODS = ["save", "delete_item"]
BUILDER_METHODS = ["all", "first", "one", "count", "values", "values_list"]


class SyncBatchWriter:
    """Drives an AsyncBatchWriter from a regular ``with`` block."""

    def __init__(self, run: Callable[[Any], Any], writer: Any) -> None:
        self._run = run
        self._writer = writer

    def save(self, item: DynamoModel) -> None:
        self._run(self._writer.save(item))

    def delete(self, **keys: Any) -> None:
        self._run(self._writer.delete(**keys))

    def __enter__(self) -> "SyncBatchWriter":
        self._run(self._writer.__aenter__())
        return self

    def __exit__(self, *exc: Any) -> None:
        self._run(self._writer.__aexit__(*exc))


@contextmanager
def route_sync_api_through_async(client_kwargs: dict[str, Any]) -> Iterator[None]:
    loop = asyncio.new_event_loop()
    run = loop.run_until_complete

    def forward(name: str) -> Callable[..., Any]:
        def call(target: Any, *args: Any, **kwargs: Any) -> Any:
            return run(getattr(target, name)(*args, **kwargs))

        return call

    def iterate(builder: Any) -> Iterator[Any]:
        items = builder.__aiter__()
        try:
            while True:
                try:
                    item = run(items.__anext__())
                except StopAsyncIteration:
                    return
                yield item
        finally:
            run(items.aclose())

    opened = create_async_client(**client_kwargs)
    client = run(opened.__aenter__())
    set_async_client(client)

    try:
        with pytest.MonkeyPatch.context() as patch:
            for name in MODEL_CLASS_METHODS:
                patch.setattr(DynamoModel, name, classmethod(forward(f"a{name}")))
            for name in MODEL_INSTANCE_METHODS:
                patch.setattr(DynamoModel, name, forward(f"a{name}"))
            for name in BUILDER_METHODS:
                patch.setattr(BaseBuilder, name, forward(f"a{name}"))
            for builder in (DynamoQueryBuilder, DynamoScanBuilder):
                patch.setattr(builder, "page", forward("apage"))
                patch.setattr(builder, "__iter__", iterate)
            patch.setattr(UpdateBuilder, "execute", forward("aexecute"))
            patch.setattr(
                DynamoModel,
                "batch_writer",
                classmethod(
                    lambda cls, **kwargs: SyncBatchWriter(run, cls.abatch_writer(**kwargs))
                ),
            )
            yield
    finally:
        set_async_client(None)
        run(opened.__aexit__(None, None, None))
        loop.close()
