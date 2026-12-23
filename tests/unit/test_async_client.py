"""Unit tests for async client registration, scoping and misuse guards."""

import asyncio
import sys
from unittest.mock import MagicMock

import boto3
import pytest

from dynantic import (
    AsyncClientNotConfiguredError,
    DynamoModel,
    Key,
    create_async_client,
    set_async_client,
    using_async_client,
)
from dynantic.async_client import get_async_client
from dynantic.client import set_client, using_client

CREDENTIALS = {
    "region_name": "eu-south-1",
    "aws_access_key_id": "test",
    "aws_secret_access_key": "test",
}


class Item(DynamoModel):
    item_id: str = Key()

    class Meta:
        table_name = "items"


@pytest.fixture(autouse=True)
def reset_async_client():
    set_async_client(None)
    yield
    set_async_client(None)


@pytest.mark.parametrize(
    "operation",
    [
        lambda: Item.aget("1"),
        lambda: Item(item_id="1").asave(),
        lambda: Item.acreate(item_id="1"),
        lambda: Item.adelete("1"),
        lambda: Item.query("1").aall(),
        lambda: Item.scan().apage(),
        lambda: Item.abatch_get([{"item_id": "1"}]),
        lambda: Item.atransact_save([Item(item_id="1")]),
        lambda: Item.update("1").aexecute(),
    ],
)
def test_missing_client_raises_clear_error(operation):
    with pytest.raises(AsyncClientNotConfiguredError, match="set_async_client"):
        asyncio.run(operation())


def test_scoped_client_overrides_global_and_is_restored():
    global_client, scoped = MagicMock(), MagicMock()
    Item.set_async_client(global_client)

    with Item.using_async_client(scoped):
        assert get_async_client() is scoped
        builder = Item.query("1")

    assert get_async_client() is global_client
    assert builder.async_client is scoped


def test_scoped_clients_are_isolated_between_tasks():
    async def task(client):
        with using_async_client(client):
            await asyncio.sleep(0)
            return get_async_client()

    async def main():
        clients = [MagicMock() for _ in range(10)]
        assert await asyncio.gather(*(task(c) for c in clients)) == clients

    asyncio.run(main())


def test_building_an_async_query_does_not_create_a_sync_client(monkeypatch):
    monkeypatch.setattr("dynantic.client._global_client", None)
    create = MagicMock()
    monkeypatch.setattr("boto3.client", create)
    set_async_client(MagicMock())

    Item.query("1")
    Item.scan()

    create.assert_not_called()


def test_sync_client_is_rejected():
    client = boto3.client("dynamodb", **CREDENTIALS)
    with pytest.raises(TypeError, match="sync boto3 client"):
        set_async_client(client)
    with pytest.raises(TypeError, match="sync boto3 client"), using_async_client(client):
        pass


def test_client_that_was_never_entered_is_rejected():
    with pytest.raises(TypeError, match="Enter it first"):
        set_async_client(create_async_client(**CREDENTIALS))


def test_async_client_is_rejected_by_the_sync_api():
    pytest.importorskip("aiobotocore")

    async def main():
        async with create_async_client(**CREDENTIALS) as client:
            set_async_client(client)
            with pytest.raises(TypeError, match="set_async_client"):
                set_client(client)
            with pytest.raises(TypeError, match="set_async_client"), using_client(client):
                pass

    asyncio.run(main())


def test_missing_extra_explains_how_to_install_it(monkeypatch):
    monkeypatch.setitem(sys.modules, "aiobotocore", None)
    monkeypatch.setitem(sys.modules, "aiobotocore.session", None)

    async def main():
        async with create_async_client(**CREDENTIALS):
            pass

    with pytest.raises(ImportError, match=r"dynantic\[async\]"):
        asyncio.run(main())
