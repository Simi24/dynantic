"""FastAPI app deployed to an emulated Lambda by tests/integration/test_lambda_integration.py."""

import asyncio

from fastapi import FastAPI, HTTPException
from mangum import Mangum

from dynantic import DynamoModel, Key, create_async_client, set_async_client


class Counter(DynamoModel):
    counter_id: str = Key()
    hits: int = 0

    class Meta:
        table_name = "lambda_counters"


app = FastAPI()


@app.post("/counters/{counter_id}")
async def hit(counter_id: str) -> Counter:
    """Increments concurrently, so a broken client or event loop would show up."""
    await asyncio.gather(*(Counter.update(counter_id).add("hits", 1).aexecute() for _ in range(5)))
    counter = await Counter.aget(counter_id)
    if counter is None:
        raise HTTPException(404)
    return counter


@app.get("/sync/{counter_id}")
def sync_get(counter_id: str) -> Counter | None:
    return Counter.get(counter_id)


# Mangum runs the FastAPI lifespan on every invocation, but always on the same event loop:
# opening the client once, at cold start, lets warm invocations reuse its connections.
loop = asyncio.new_event_loop()
asyncio.set_event_loop(loop)
client_context = create_async_client()  # keep a reference: the client closes with it
set_async_client(loop.run_until_complete(client_context.__aenter__()))

handler = Mangum(app, lifespan="off")
