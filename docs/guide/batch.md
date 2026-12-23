# Batch Operations

Read and write items in bulk with automatic chunking and exponential backoff retry.

## Batch Save

Save up to thousands of items — auto-chunked into groups of 25.

```python
users = [
    User(user_id=f"u{i}", name=f"User {i}", email=f"user{i}@example.com", age=20 + i)
    for i in range(50)
]
User.batch_save(users)
```

## Batch Get

Fetch multiple items by key — auto-chunked into groups of 100.

```python
keys = [{"user_id": f"u{i}"} for i in range(50)]
users = User.batch_get(keys)
```

!!! warning "Order not guaranteed"
    DynamoDB does not guarantee order in `batch_get` responses. Sort results after fetching if needed:
    ```python
    sorted_users = sorted(users, key=lambda u: u.user_id)
    ```

## Batch Delete

Delete multiple items by key — auto-chunked into groups of 25.

```python
User.batch_delete([{"user_id": f"u{i}"} for i in range(50)])
```

## Batch Writer (Context Manager)

Mix saves and deletes in a single batch context. Auto-flushes every 25 items and on exit.

```python
with User.batch_writer() as batch:
    # Add new users
    for i in range(100, 110):
        batch.save(
            User(user_id=f"u{i}", name=f"User {i}", email=f"user{i}@example.com", age=25)
        )

    # Delete some existing users
    for i in range(25, 30):
        batch.delete(user_id=f"u{i}")
```

## Automatic Retry

When a table is throttled, DynamoDB processes only part of a batch. Dynantic retries the rest with exponential backoff and jitter: by default 10 attempts for each chunk, over about 16 seconds at most.

Pass a `BatchRetryPolicy` to change that. Every batch method accepts it, sync and async:

```python
from dynantic import BatchRetryPolicy

# A background import on a table with little capacity: be patient
User.batch_save(users, retry=BatchRetryPolicy(max_attempts=30))

# An API endpoint: fail fast
User.batch_get(keys, retry=BatchRetryPolicy(max_attempts=3))
```

If items are still unprocessed after the last attempt, `BatchRetryError` tells you which ones, including the chunks that were never sent, so you can resume later:

```python
from dynantic import BatchRetryError

try:
    User.batch_save(users)
except BatchRetryError as e:
    remaining = [User(**item) for item in e.unprocessed_items]
```

`unprocessed_keys` lists the keys that were not deleted or, for `batch_get`, not read. A failed `batch_get` does not return the items it had already read.

!!! note "Fully throttled batches"
    If DynamoDB rejects a whole request, boto3 retries it with its own policy and then `ProvisionedThroughputExceededError` is raised instead. That error does not list the remaining items.

## Chunk Sizes

| Operation | Chunk Size | DynamoDB Limit |
|---|---|---|
| `batch_save()` | 25 | 25 items per BatchWriteItem |
| `batch_get()` | 100 | 100 keys per BatchGetItem |
| `batch_delete()` | 25 | 25 items per BatchWriteItem |
| `batch_writer()` | 25 | Auto-flushes at 25 items |
