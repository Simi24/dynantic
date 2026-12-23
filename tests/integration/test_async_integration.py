"""
Async-specific behavior against AWS Emulator: concurrency, cancellation, scoping.

Functional parity with the sync API is covered by running the whole integration
suite with DYNANTIC_TEST_ASYNC=1 (see tests/helpers/async_parity.py).
"""

import asyncio
import os
import uuid
from contextlib import asynccontextmanager

import pytest

from dynantic import (
    AsyncClientNotConfiguredError,
    Attr,
    ConditionalCheckFailedError,
    DynamoModel,
    Key,
    SortKey,
    TableNotFoundError,
    create_async_client,
    set_async_client,
    using_async_client,
)
from tests.helpers.emulator import client_kwargs

pytest.importorskip("aiobotocore")
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("DYNANTIC_TEST_ASYNC") == "1",
        reason="manages its own clients, which conflicts with the parity mode",
    ),
]


class Event(DynamoModel):
    stream: str = Key()
    seq: int = SortKey()
    total: int = 0

    class Meta:
        table_name = "async_events"


class Missing(DynamoModel):
    id: str = Key()

    class Meta:
        table_name = "async_missing_table"


@pytest.fixture(scope="module", autouse=True)
def table(table_helper):
    table_helper.delete_table("async_events")
    table_helper.create_table("async_events", "stream", sk_name="seq", sk_type="N")
    yield
    table_helper.delete_table("async_events")


@pytest.fixture
def stream() -> str:
    return uuid.uuid4().hex


@pytest.fixture
def open_client():
    @asynccontextmanager
    async def opened():
        async with create_async_client(**client_kwargs()) as client:
            with using_async_client(client):
                yield client

    return opened


def test_concurrent_writes_and_reads(open_client, stream):
    async def main():
        async with open_client():
            await asyncio.gather(*(Event(stream=stream, seq=i, total=i).asave() for i in range(60)))
            events = await asyncio.gather(*(Event.aget(stream, i) for i in range(60)))
            assert [e.total for e in events] == list(range(60))
            assert await Event.query(stream).acount() == 60

    asyncio.run(main())


def test_concurrent_creates_have_a_single_winner(open_client, stream):
    async def main():
        async with open_client():
            results = await asyncio.gather(
                *(Event.acreate(stream=stream, seq=0, total=i) for i in range(15)),
                return_exceptions=True,
            )
        winners = [r for r in results if isinstance(r, Event)]
        assert len(winners) == 1
        assert sum(isinstance(r, ConditionalCheckFailedError) for r in results) == 14

    asyncio.run(main())


def test_concurrent_atomic_updates_are_not_lost(open_client, stream):
    async def main():
        async with open_client():
            await asyncio.gather(
                *(Event.update(stream, 0).add("total", 1).aexecute() for _ in range(40))
            )
            event = await Event.aget(stream, 0)
            assert event is not None and event.total == 40

    asyncio.run(main())


def test_breaking_out_of_iteration_leaves_the_client_usable(open_client, stream):
    async def main():
        async with open_client():
            async with Event.abatch_writer() as batch:
                for i in range(30):
                    await batch.save(Event(stream=stream, seq=i))
            async for event in Event.query(stream).filter(Attr("seq_copy").not_exists()):
                assert event.seq == 0
                break
            assert len(await Event.query(stream).aall()) == 30

    asyncio.run(main())


def test_cancellation_leaves_the_client_usable(open_client, stream):
    async def main():
        async with open_client():
            tasks = [asyncio.create_task(Event.aget(stream, i)) for i in range(20)]
            await asyncio.sleep(0)
            for task in tasks:
                task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            assert all(isinstance(r, asyncio.CancelledError) for r in results)

            await Event(stream=stream, seq=1).asave()
            assert await Event.aget(stream, 1) is not None

    asyncio.run(main())


def test_errors_are_mapped(open_client):
    async def main():
        async with open_client():
            with pytest.raises(TableNotFoundError):
                await Missing.aget("1")
            with pytest.raises(TableNotFoundError):
                await Missing.scan().aall()

    asyncio.run(main())


def test_each_event_loop_can_use_its_own_client(open_client, stream):
    async def write(seq: int):
        async with open_client():
            await Event(stream=stream, seq=seq).asave()
            return await Event.query(stream).acount()

    assert asyncio.run(write(1)) == 1
    assert asyncio.run(write(2)) == 2


def test_global_client_lifecycle(open_client, stream):
    """Mirrors a FastAPI lifespan: tasks started elsewhere see the global client."""

    async def main():
        async with open_client() as client:
            set_async_client(client)
            try:
                await asyncio.create_task(Event(stream=stream, seq=1).asave())
            finally:
                set_async_client(None)
        with pytest.raises(AsyncClientNotConfiguredError):
            await Event.aget(stream, 1)

    asyncio.run(main())
