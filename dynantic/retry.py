"""Retry policy for batch operations."""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass(frozen=True)
class BatchRetryPolicy:
    """
    How batch operations retry the items DynamoDB leaves unprocessed.

    The delay doubles at every attempt up to ``max_delay``. Half of it is random, so
    that concurrent writers do not retry at the same moment. The defaults keep trying
    each chunk for up to about 16 seconds.

    Args:
        max_attempts: Requests sent for each chunk, the first one included
        base_delay: Delay in seconds before the first retry
        max_delay: Upper bound in seconds for a single delay

    Usage:
        User.batch_save(users, retry=BatchRetryPolicy(max_attempts=20))
    """

    max_attempts: int = 10
    base_delay: float = 0.05
    max_delay: float = 5.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if self.base_delay < 0 or self.max_delay < 0:
            raise ValueError("delays cannot be negative")

    def delay(self, attempt: int) -> float:
        """Seconds to wait after the given failed attempt, counted from 1."""
        # The exponent is capped to avoid overflowing with a very high max_attempts
        ceiling = min(self.max_delay, self.base_delay * 2.0 ** min(attempt - 1, 60))
        return ceiling * random.uniform(0.5, 1)


DEFAULT_BATCH_RETRY = BatchRetryPolicy()
