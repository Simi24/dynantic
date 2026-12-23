"""Batch writes on a table with too little provisioned capacity (enforced by AWS Emulator)."""

import pytest

from dynantic import BatchRetryError, BatchRetryPolicy, DynamoModel, Key

pytestmark = pytest.mark.integration

TABLE = "batch_throttling"


class Item(DynamoModel):
    item_id: str = Key()
    total: int = 0

    class Meta:
        table_name = TABLE


@pytest.fixture
def throttled_table(table_helper, dynamodb_client):
    table_helper.delete_table(TABLE)
    table_helper.create_table(TABLE, "item_id", write_capacity=5)
    Item.set_client(dynamodb_client)
    yield
    table_helper.delete_table(TABLE)


def test_nothing_is_lost_when_giving_up_and_resuming(throttled_table):
    remaining = [Item(item_id=str(i), total=i) for i in range(60)]

    with pytest.raises(BatchRetryError) as exc_info:
        Item.batch_save(remaining, retry=BatchRetryPolicy(max_attempts=1))

    unsaved = {item["item_id"] for item in exc_info.value.unprocessed_items}
    saved = {item.item_id for item in Item.scan().all()}
    assert unsaved
    assert saved.isdisjoint(unsaved)
    assert saved | unsaved == {item.item_id for item in remaining}

    # The default policy is patient enough for the rest
    Item.batch_save([Item(**attributes) for attributes in exc_info.value.unprocessed_items])
    assert Item.scan().count() == 60
