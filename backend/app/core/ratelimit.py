"""Small in-process sliding-window rate limiter (no Redis in v1, ADR D-01/D-21)."""

from __future__ import annotations

import re
import time
from collections import deque

from app.core.errors import AppError

_SPEC = re.compile(r"^(\d+)/(second|minute|hour)$")
_UNITS = {"second": 1, "minute": 60, "hour": 3600}


def parse_rate(spec: str) -> tuple[int, int]:
    """Parse "5/minute" into (5, 60 seconds)."""
    match = _SPEC.match(spec.strip())
    if not match:
        raise ValueError(f"Invalid rate limit {spec!r}; use N/second|minute|hour")
    return int(match.group(1)), _UNITS[match.group(2)]


class RateLimiter:
    """Allows ``limit`` hits per ``window`` seconds for each key."""

    def __init__(self, max_keys: int = 10_000) -> None:
        self._hits: dict[str, deque[float]] = {}
        self._max_keys = max_keys

    def hit(self, key: str, spec: str, now: float | None = None) -> None:
        """Record a hit; raise 429 AppError when the key is over the limit."""
        limit, window = parse_rate(spec)
        moment = time.monotonic() if now is None else now
        bucket = self._hits.setdefault(key, deque())
        while bucket and bucket[0] <= moment - window:
            bucket.popleft()
        if len(bucket) >= limit:
            retry = max(1, int(window - (moment - bucket[0])) + 1)
            raise AppError(
                "RATE_LIMITED",
                "Too many requests. Please wait and try again.",
                429,
                [{"retry_after_seconds": retry}],
            )
        bucket.append(moment)
        if len(self._hits) > self._max_keys:  # crude memory guard: drop the emptiest keys
            for stale in [k for k, v in self._hits.items() if not v][: self._max_keys // 10]:
                del self._hits[stale]
