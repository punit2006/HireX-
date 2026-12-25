"""Sliding-window rate limiter to protect LLM endpoints from abuse."""

from __future__ import annotations

import os
import threading
import time
from collections import deque


class RateLimitExceeded(Exception):
    """Raised when a caller exceeds the configured request quota."""

    def __init__(self, retry_after_seconds: int) -> None:
        self.retry_after_seconds = max(1, retry_after_seconds)
        super().__init__(
            f"Rate limit exceeded. Please wait {self.retry_after_seconds}s before retrying."
        )


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(
        self, max_requests: int | None = None, window_seconds: int | None = None
    ) -> None:
        self.max_requests = max_requests or int(
            os.getenv("RATE_LIMIT_MAX_REQUESTS", "15")
        )
        self.window_seconds = window_seconds or int(
            os.getenv("RATE_LIMIT_WINDOW_SECONDS", "60")
        )
        self._buckets: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def check_and_consume(self, key: str) -> None:
        now = time.monotonic()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = int(bucket[0] + self.window_seconds - now) + 1
                raise RateLimitExceeded(retry_after)
            bucket.append(now)

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._buckets.clear()
            else:
                self._buckets.pop(key, None)


rate_limiter = SlidingWindowRateLimiter()
