"""Unit tests for the async API with a mocked client: it must mirror the sync one."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from botocore.exceptions import ClientError

from dynantic import (
    Attr,
    BatchRetryError,
    ConditionalCheckFailedError,
    DynamoModel,
    Key,
    SortKey,
    TransactGet,
    ValidationError,
    set_async_client,
)
from dynantic.client import using_client

TABLE = "scores"


class Score(DynamoModel):
    player: str = Key()
    round: int = SortKey()
    points: float = 0

    class Meta:
        table_name = TABLE


def raw(round_: int) -> dict:
    return {"player": {"S": "p"}, "round": {"N": str(round_)}, "points": {"N": "1.5"}}


class Pages:
    """Fake async paginator that records how many pages were fetched."""

    def __init__(self, *pages: dict) -> None:
        self.pages = pages
        self.fetched = 0

    async def __aiter__(self):
        for page in self.pages:
            self.fetched += 1
            yield page


@pytest.fixture
def client():
    client = AsyncMock()
    client.get_paginator = MagicMock()
    set_async_client(client)
    yield client
    set_async_client(None)


@pytest.fixture
def sleep(monkeypatch):
    sleep = AsyncMock()
    monkeypatch.setattr("dynantic.async_batch.asyncio.sleep", sleep)
    return sleep


def paginate(client, *pages: dict) -> Pages:
    result = Pages(*pages)
    client.get_paginator.return_value.paginate.return_value = result
    return result


@pytest.mark.parametrize(
    ("sync_call", "async_call", "operation"),
    [
        (lambda: Score.get("p", 0), lambda: Score.aget("p", 0), "get_item"),
        (
            lambda: Score(player="p", round=1).save(Attr("points") > 1),
            lambda: Score(player="p", round=1).asave(Attr("points") > 1),
            "put_item",
        ),
        (
            lambda: Score.create(player="p", round=1),
            lambda: Score.acreate(player="p", round=1),
            "put_item",
        ),
        (
            lambda: Score.delete("p", 0, Attr("points") > 1),
            lambda: Score.adelete("p", 0, Attr("points") > 1),
            "delete_item",
        ),
        (
            lambda: Score(player="p", round=0).delete_item(),
            lambda: Score(player="p", round=0).adelete_item(),
            "delete_item",
        ),
        (
            lambda: Score.update("p", 0).add("points", 1).execute(),
            lambda: Score.update("p", 0).add("points", 1).aexecute(),
            "update_item",
        ),
        (
            lambda: Score.query("p").gt(1).limit(2).page({"player": "p", "round": 1}),
            lambda: Score.query("p").gt(1).limit(2).apage({"player": "p", "round": 1}),
            "query",
        ),
    ],
)
def test_sends_the_same_request_as_the_sync_api(client, sync_call, async_call, operation):
    sync_client = MagicMock()
    getattr(sync_client, operation).return_value = {}
    getattr(client, operation).return_value = {}

    with using_client(sync_client):
        sync_call()
    asyncio.run(async_call())

    getattr(client, operation).assert_awaited_once()
    assert getattr(client, operation).await_args == getattr(sync_client, operation).call_args


@pytest.mark.parametrize("operation", ["get_item", "delete_item", "update_item"])
def test_falsy_sort_key_is_part_of_the_key(client, operation):
    getattr(client, operation).return_value = {}
    calls = {
        "get_item": lambda: Score.aget("p", 0),
        "delete_item": lambda: Score.adelete("p", 0),
        "update_item": lambda: Score.update("p", 0).set("points", 1).aexecute(),
    }
    asyncio.run(calls[operation]())
    key = getattr(client, operation).await_args.kwargs["Key"]
    assert key == {"player": {"S": "p"}, "round": {"N": "0"}}


def test_client_errors_are_mapped(client):
    client.put_item.side_effect = ClientError(
        {"Error": {"Code": "ConditionalCheckFailedException", "Message": "x"}}, "PutItem"
    )
    with pytest.raises(ConditionalCheckFailedError):
        asyncio.run(Score.acreate(player="p", round=1))


def test_iteration_is_lazy_and_spans_pages(client):
    pages = paginate(client, {"Items": [raw(1), raw(2)]}, {"Items": []}, {"Items": [raw(3)]})

    async def main():
        seen = []
        async for score in Score.query("p"):
            seen.append(score.round)
            if len(seen) == 1:
                assert pages.fetched == 1
        return seen

    assert asyncio.run(main()) == [1, 2, 3]


def test_limit_stops_fetching_pages(client):
    pages = paginate(client, {"Items": [raw(1), raw(2)]}, {"Items": [raw(3)]})
    scores = asyncio.run(Score.query("p").limit(2).aall())
    assert [s.round for s in scores] == [1, 2]
    assert pages.fetched == 1


def test_first_skips_empty_filtered_pages(client):
    pages = paginate(client, {"Items": []}, {"Items": [raw(2)]}, {"Items": [raw(3)]})
    score = asyncio.run(Score.query("p").filter(Attr("points") > 1).afirst())
    assert score is not None and score.round == 2
    assert pages.fetched == 2


def test_one_raises_when_empty(client):
    paginate(client, {"Items": []})
    with pytest.raises(ValueError, match="No items found"):
        asyncio.run(Score.scan().aone())


def test_count_and_values(client):
    paginate(client, {"Count": 2}, {"Count": 3})
    assert asyncio.run(Score.scan().acount()) == 5
    assert asyncio.run(Score.scan().limit(4).acount()) == 4

    paginate(client, {"Items": [{"points": {"N": "1.5"}}, {}]})
    assert asyncio.run(Score.scan().avalues_list("points")) == [1.5, None]
    with pytest.raises(ValueError, match="at least one field"):
        asyncio.run(Score.scan().avalues())


def test_batch_write_chunks_and_retries_only_unprocessed(client, sleep):
    leftover = {"PutRequest": {"Item": raw(3)}}
    client.batch_write_item.side_effect = [
        {"UnprocessedItems": {TABLE: [leftover]}},
        {"UnprocessedItems": {}},
        {},
    ]
    asyncio.run(Score.abatch_save([Score(player="p", round=i) for i in range(30)]))

    sent = [c.kwargs["RequestItems"][TABLE] for c in client.batch_write_item.await_args_list]
    assert [len(requests) for requests in sent] == [25, 1, 5]
    assert sent[1] == [leftover]
    sleep.assert_awaited_once()


def test_batch_get_retries_and_merges(client, sleep):
    client.batch_get_item.side_effect = [
        {"Responses": {TABLE: [raw(1)]}, "UnprocessedKeys": {TABLE: {"Keys": [{"k": 1}]}}},
        {"Responses": {TABLE: [raw(2)]}},
    ]
    scores = asyncio.run(Score.abatch_get([{"player": "p", "round": i} for i in (1, 2)]))
    assert [s.round for s in scores] == [1, 2]
    sleep.assert_awaited_once()


def test_batch_gives_up_after_max_retries(client, sleep):
    request = {"DeleteRequest": {"Key": {"player": {"S": "p"}, "round": {"N": "1"}}}}
    client.batch_write_item.return_value = {"UnprocessedItems": {TABLE: [request]}}
    with pytest.raises(BatchRetryError, match="Failed to write 1 items") as exc_info:
        asyncio.run(Score.abatch_delete([{"player": "p", "round": 1}]))
    assert exc_info.value.unprocessed_keys == [{"player": "p", "round": 1}]
    assert client.batch_write_item.await_count == 10
    assert sleep.await_count == 9


def test_batch_writer_flushes_on_exit_but_not_on_error(client):
    client.batch_write_item.return_value = {}

    async def write(fail: bool):
        async with Score.abatch_writer() as batch:
            for i in range(26):
                await batch.save(Score(player="p", round=i))
            if fail:
                raise KeyError("boom")

    asyncio.run(write(fail=False))
    assert client.batch_write_item.await_count == 2

    client.batch_write_item.reset_mock()
    with pytest.raises(KeyError):
        asyncio.run(write(fail=True))
    assert client.batch_write_item.await_count == 1


def test_transact_get_preserves_order_and_missing_items(client):
    client.transact_get_items.return_value = {"Responses": [{}, {"Item": raw(2)}]}
    missing, found = asyncio.run(
        DynamoModel.atransact_get([TransactGet(Score, player="p", round=i) for i in (1, 2)])
    )
    assert missing is None
    assert isinstance(found, Score) and found.round == 2


def test_transaction_limit(client):
    with pytest.raises(ValidationError, match="100 items, got 101"):
        asyncio.run(DynamoModel.atransact_save([Score(player="p", round=i) for i in range(101)]))
    client.transact_write_items.assert_not_awaited()
