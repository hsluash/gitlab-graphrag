"""A small shared request pacer.

GitLab.com's Free plan allows 100 authenticated API requests per minute per user, and the
ingester makes about one request per file. All workers share one limiter so that together
they stay under the limit, and a 429 pauses every worker, not just the one that hit it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable


class RateLimiter:
    """Spaces requests evenly. `per_minute <= 0` disables pacing."""

    def __init__(
        self,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self._clock = clock
        self._sleep = sleep
        self._next_slot = 0.0
        self._cooldown_until = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = self._clock()
            start = max(now, self._next_slot, self._cooldown_until)
            self._next_slot = start + self._interval
        wait = start - now
        if wait > 0:
            await self._sleep(wait)
        # A 429 may have arrived while this caller was waiting for its slot.
        while (remaining := self._cooldown_until - self._clock()) > 0:
            await self._sleep(remaining)

    def penalize(self, seconds: float) -> None:
        """Pause every caller for `seconds` (called when the server says 429)."""
        self._cooldown_until = max(self._cooldown_until, self._clock() + seconds)
