"""Rate limiting utility for sensitive authentication endpoints."""

import threading
import time
from collections import defaultdict, deque
from typing import Protocol

from app.core.errors import TooManyRequestsError


class RateLimiter(Protocol):
    """Protocol allowing future Redis-backed rate limiters without changing callers."""

    def check(self, key: str, *, max_requests: int, window_seconds: int) -> None: ...


class InMemoryRateLimiter:
    """Thread-safe sliding-window in-memory rate limiter.

    Suitable for single-process deployments and tests. For multi-replica production,
    replace with a Redis-backed implementation adhering to the RateLimiter protocol.
    """

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, *, max_requests: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= max_requests:
                raise TooManyRequestsError(
                    "Too many requests. Please wait before retrying.",
                    details={"retry_after_seconds": window_seconds},
                )
            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()
