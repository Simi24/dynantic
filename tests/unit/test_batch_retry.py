"""Unit tests for the batch retry policy and for what BatchRetryError reports."""

from unittest.mock import MagicMock

import pytest

from dynantic import BatchRetryError, BatchRetryPolicy, DynamoModel, DynanticError, Key
from dynantic.client import using_client

TABLE = "retry_items"
ONCE = BatchRetryPolicy(max_attempts=1)


class Item(DynamoModel):
    item_id: str = Key()
    total: int = 0

    class Meta:
        table_name = TABLE


@pytest.fixture
def client():
    client = MagicMock()
    with using_client(client):
        yield client


@pytest.fixture
def sleep(monkeypatch):
    sleep = MagicMock()
    monkeypatch.setattr("dynantic.batch.time.sleep", sleep)
    return sleep


def items(count: int) -> list[Item]:
    return [Item(item_id=str(i), total=i) for i in range(count)]


def reject_last(count: int):
    """batch_write_item that leaves the last ``count`` requests of each call unprocessed."""

    def respond(RequestItems):
        return {"UnprocessedItems": {TABLE: RequestItems[TABLE][-count:]}}

    return respond


def test_delay_doubles_up_to_the_maximum_with_jitter():
    policy = BatchRetryPolicy(base_delay=0.1, max_delay=1)
    for attempt, ceiling in [(1, 0.1), (2, 0.2), (3, 0.4), (4, 0.8), (5, 1), (5000, 1)]:
        delays = [policy.delay(attempt) for _ in range(200)]
        assert ceiling / 2 <= min(delays) <= max(delays) <= ceiling
        assert len(set(delays)) > 1


@pytest.mark.parametrize("kwargs", [{"max_attempts": 0}, {"base_delay": -1}, {"max_delay": -1}])
def test_invalid_policy_is_rejected(kwargs):
    with pytest.raises(ValueError):
        BatchRetryPolicy(**kwargs)


def test_does_not_sleep_after_the_last_attempt(client, sleep):
    client.batch_write_item.side_effect = reject_last(1)
    with pytest.raises(BatchRetryError):
        Item.batch_save(items(1), retry=BatchRetryPolicy(max_attempts=3))
    assert client.batch_write_item.call_count == 3
    assert sleep.call_count == 2


def test_error_is_both_a_dynantic_and_a_runtime_error():
    assert issubclass(BatchRetryError, DynanticError)
    assert issubclass(BatchRetryError, RuntimeError)


def test_save_error_includes_chunks_never_sent(client):
    client.batch_write_item.side_effect = lambda RequestItems: (
        {} if client.batch_write_item.call_count == 1 else reject_last(5)(RequestItems)
    )
    with pytest.raises(BatchRetryError, match="Failed to write 15 items") as exc_info:
        Item.batch_save(items(60), retry=ONCE)

    # Chunk 1 is saved, chunk 2 leaves 45-49 behind, chunk 3 (50-59) is never sent
    remaining = [Item(**attributes) for attributes in exc_info.value.unprocessed_items]
    assert remaining == items(60)[45:]
    assert exc_info.value.unprocessed_keys == []


def test_get_error_includes_chunks_never_sent(client):
    client.batch_get_item.side_effect = lambda RequestItems: {
        "UnprocessedKeys": {TABLE: {"Keys": RequestItems[TABLE]["Keys"][-2:]}}
    }
    keys = [{"item_id": str(i)} for i in range(110)]
    with pytest.raises(BatchRetryError) as exc_info:
        Item.batch_get(keys, retry=ONCE)
    assert exc_info.value.unprocessed_keys == keys[98:]


def test_writer_does_not_resend_what_the_error_reported(client):
    client.batch_write_item.side_effect = reject_last(2)
    with Item.batch_writer(retry=ONCE) as batch:
        for item in items(24):
            batch.save(item)
        with pytest.raises(BatchRetryError) as exc_info:
            batch.delete(item_id="x")
        assert exc_info.value.unprocessed_items == [{"item_id": "23", "total": 23}]
        assert exc_info.value.unprocessed_keys == [{"item_id": "x"}]
        client.batch_write_item.side_effect = None
        client.batch_write_item.return_value = {}
        batch.save(Item(item_id="new"))

    sent = client.batch_write_item.call_args.kwargs["RequestItems"][TABLE]
    assert [r["PutRequest"]["Item"]["item_id"]["S"] for r in sent] == ["new"]
