"""Simple per-user sliding-window rate limiter for Telegram updates (in-process)."""
import time
from collections import defaultdict, deque

from app.config import settings


class RateLimiter:
    """Token-bucket-ish limiter: at most `limit` events per `window` seconds per key."""

    def __init__(self, limit: int = 4, window: float = 1.0, min_interval: float = 0.0):
        self.limit = max(1, int(limit))
        self.window = max(0.1, float(window))
        self.min_interval = max(0.0, float(min_interval))
        self._events: dict[int | str, deque[float]] = defaultdict(deque)
        self._last: dict[int | str, float] = {}
        self._last_sweep = time.monotonic()

    def allow(self, key: int | str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.min_interval and key in self._last and (now - self._last[key]) < self.min_interval:
            return False
        q = self._events[key]
        cutoff = now - self.window
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        self._last[key] = now
        if now - self._last_sweep > 300:
            self._sweep(now)
        return True

    def _sweep(self, now: float) -> None:
        cutoff = now - self.window
        for k in [k for k, q in self._events.items() if not q or q[-1] < cutoff]:
            self._events.pop(k, None)
            self._last.pop(k, None)
        self._last_sweep = now


def default_limiter() -> RateLimiter:
    # 6 actions / 2s per user; RATE_LIMIT_SECONDS adds a hard per-action cooldown.
    return RateLimiter(limit=6, window=2.0, min_interval=max(0.0, settings.RATE_LIMIT_SECONDS - 0.5))


_limiter: RateLimiter | None = None


def check_rate_limit(user_id: int) -> bool:
    global _limiter
    if _limiter is None:
        _limiter = default_limiter()
    return _limiter.allow(user_id)


def reset_limiter() -> None:
    """Test hook."""
    global _limiter
    _limiter = None
