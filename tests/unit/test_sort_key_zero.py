"""Regression: a falsy sort key (e.g. ``0``) must not be dropped from the key."""

from unittest.mock import MagicMock

import pytest

from dynantic import DynamoModel, Key, SortKey
from dynantic.client import using_client


class Reading(DynamoModel):
    sensor: str = Key()
    seq: int = SortKey()

    class Meta:
        table_name = "readings"


@pytest.mark.parametrize(
    ("operation", "run"),
    [
        ("get_item", lambda: Reading.get("s", 0)),
        ("delete_item", lambda: Reading.delete("s", 0)),
        ("delete_item", lambda: Reading(sensor="s", seq=0).delete_item()),
        ("update_item", lambda: Reading.update("s", 0).set("seq", 0).execute()),
    ],
)
def test_zero_sort_key_is_sent(operation, run):
    client = MagicMock()
    getattr(client, operation).return_value = {}
    with using_client(client):
        run()
    key = getattr(client, operation).call_args.kwargs["Key"]
    assert key == {"sensor": {"S": "s"}, "seq": {"N": "0"}}
