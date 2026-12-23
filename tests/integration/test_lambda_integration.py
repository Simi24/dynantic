"""
Async API inside a real Lambda runtime (FastAPI + Mangum, see tests/lambda_app).

The process stays warm between invocations, which is where a client bound to a
previous event loop would fail.
"""

import json
import os
import urllib.request
import uuid
from typing import Any

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("DYNANTIC_TEST_ASYNC") == "1",
        reason="runs in its own process, so the parity mode has no effect on it",
    ),
]

URL = (
    f"http://127.0.0.1:{os.getenv('LAMBDA_PORT', '9298')}/2015-03-31/functions/function/invocations"
)
TABLE = "lambda_counters"


@pytest.fixture(scope="module", autouse=True)
def table(table_helper):
    table_helper.delete_table(TABLE)
    table_helper.create_table(TABLE, "counter_id")
    yield
    table_helper.delete_table(TABLE)


def invoke(method: str, path: str) -> Any:
    """Invokes the function with an API Gateway HTTP API (v2) event."""
    event = {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": "",
        "headers": {},
        "requestContext": {
            "http": {"method": method, "path": path, "sourceIp": "127.0.0.1"},
            "stage": "$default",
        },
        "isBase64Encoded": False,
    }
    request = urllib.request.Request(URL, data=json.dumps(event).encode())
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read())
    assert result.get("statusCode") == 200, result
    return json.loads(result["body"])


def test_async_api_survives_warm_invocations():
    path = f"/counters/{uuid.uuid4()}"
    hits = [invoke("POST", path)["hits"] for _ in range(4)]
    assert hits == [5, 10, 15, 20]


def test_sync_and_async_endpoints_share_the_same_model():
    counter_id = str(uuid.uuid4())
    created = invoke("POST", f"/counters/{counter_id}")
    assert invoke("GET", f"/sync/{counter_id}") == created
