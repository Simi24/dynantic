# Async

Every operation that talks to DynamoDB has an async counterpart with an `a` prefix, on the **same models** you use for sync code. Arguments, results and exceptions are identical.

## Installation

```bash
pip install "dynantic[async]"
```

The extra installs [aiobotocore](https://github.com/aio-libs/aiobotocore), which pins a narrow botocore range: expect your boto3 version to follow it.

## Client Setup

An async client belongs to the event loop that created it, so Dynantic never creates one for you. Open it once, register it, and close it on shutdown:

```python
import asyncio
from dynantic import create_async_client, set_async_client

async def main():
    async with create_async_client(region_name="eu-west-1") as client:
        set_async_client(client)
        try:
            user = await User.aget("user-123")
        finally:
            set_async_client(None)

asyncio.run(main())
```

`create_async_client()` forwards its arguments to aiobotocore, so you can pass `endpoint_url`, credentials or a `config`. botocore allows 10 connections per client by default; raise it for concurrent workloads:

```python
from aiobotocore.config import AioConfig

create_async_client(config=AioConfig(max_pool_connections=100))
```

Use `using_async_client(client)` to scope a client to a block; it is isolated per asyncio task. For FastAPI, see the [lifespan example](../integration/fastapi.md#async-endpoints).

!!! warning "One client per event loop"
    Do not reuse a client across several `asyncio.run()` calls. Open a new one in each.

## Usage

```python
user = await User.acreate(user_id="u1", name="Ada")
user = await User.aget("u1")
await user.asave(condition=Attr("version") == 3)
await User.update("u1").add(User.visits, 1).aexecute()
await User.adelete("u1")

# Queries and scans: same builders, async terminals
async for order in Order.query("u1").filter(Attr("total") > 10):
    print(order)

orders = await Order.query("u1").limit(20).aall()
page = await Order.query("u1").limit(20).apage()

# Batch
async with User.abatch_writer() as batch:
    await batch.save(user)
    await batch.delete(user_id="u2")
```

Independent operations can run concurrently:

```python
user, orders = await asyncio.gather(User.aget("u1"), Order.query("u1").aall())
```

## AWS Lambda

Mangum runs the FastAPI lifespan on **every invocation**, so a client opened there is reopened each time, TLS handshake included. It always uses the same event loop though, so you can open the client once, at cold start, and reuse it:

```python
import asyncio
from mangum import Mangum
from dynantic import create_async_client, set_async_client

loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)
client_context = create_async_client()  # keep a reference: the client closes with it
set_async_client(loop.run_until_complete(client_context.__aenter__()))

handler = Mangum(app, lifespan="off")
```

If your function only makes one DynamoDB call at a time, the sync API is simpler and starts faster.

## Method Reference

| Sync | Async |
|---|---|
| `get`, `save`, `create`, `delete`, `delete_item` | `aget`, `asave`, `acreate`, `adelete`, `adelete_item` |
| `update(...).execute()`, `patch().execute()` | `update(...).aexecute()`, `patch().aexecute()` |
| `for item in query` | `async for item in query` |
| `all`, `first`, `one`, `page` | `aall`, `afirst`, `aone`, `apage` |
| `count`, `values`, `values_list` | `acount`, `avalues`, `avalues_list` |
| `batch_get`, `batch_save`, `batch_delete` | `abatch_get`, `abatch_save`, `abatch_delete` |
| `with batch_writer()` | `async with abatch_writer()` |
| `transact_save`, `transact_write`, `transact_get` | `atransact_save`, `atransact_write`, `atransact_get` |

`update()`, `patch()`, `query()` and `scan()` only build a request, so they have no async version.

## Good to Know

- Running an async operation without a client raises `AsyncClientNotConfiguredError`.
- Registering a sync client for async use, or the opposite, raises `TypeError`.
- Batch chunks are sent one after the other, as in the sync API.
- An `AsyncBatchWriter` must not be shared between concurrent tasks.
