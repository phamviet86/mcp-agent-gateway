"""Failed-attempt limit of contract 0401, kept in memory and keyed by key id, never by peer address."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

WINDOW_S = 60.0
PER_KEY_THRESHOLD = 5
UNKNOWN_THRESHOLD = 30
MAX_RETRY_S = 300


class FailedAttemptLimiter:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self.clock = clock
        self.per_key: dict[str, deque[float]] = {}
        self.unknown: deque[float] = deque()

    def _trim(self, window: deque[float], now: float) -> None:
        while window and now - window[0] >= WINDOW_S:
            window.popleft()

    def fail_known(self, key_id: str) -> int | None:
        """Record a failure for an existing key id; return Retry-After seconds when over the limit."""
        now = self.clock()
        window = self.per_key.setdefault(key_id, deque())
        self._trim(window, now)
        window.append(now)
        over = len(window) - PER_KEY_THRESHOLD
        if over <= 0:
            return None
        return min(MAX_RETRY_S, 2 ** (over - 1))

    def fail_unknown(self) -> int | None:
        """Record a failure with no header, a malformed value, or an unknown id."""
        now = self.clock()
        self._trim(self.unknown, now)
        self.unknown.append(now)
        return 60 if len(self.unknown) > UNKNOWN_THRESHOLD else None

    def success(self, key_id: str) -> None:
        self.per_key.pop(key_id, None)
