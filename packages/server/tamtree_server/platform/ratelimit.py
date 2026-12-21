"""Per-key rate limits (follow-through) — enforce the `api_keys`
`rate_limit_rpm` / `daily_quota` / `max_concurrency` columns on the `/v1`
surface (they have existed since migration 0002 but were never enforced).

Counters live in Redis: fixed one-minute and one-day windows keyed by the UTC
clock (`INCR` + `EXPIRE`), and an in-flight gauge for concurrency with a
safety TTL so a crashed process can never leak permits forever. All three
limits are per **key**, not per workspace (the workspace-level concurrent-run
quota is part A).

Enforcement **fails open**: rate limiting protects availability, so an
unreachable Redis logs a warning and lets the request through rather than
becoming the outage itself. A NULL column means unlimited.

`admit` also reports the window a client is closest to
exhausting (`RateWindow`), which `/v1` turns into `X-RateLimit-*` headers so a
client can slow down before it is refused rather than only after.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass

from redis.asyncio import Redis

from tamtree_server.platform.telemetry import record_soft_failure

__all__ = ["Admission", "KeyLimits", "KeyRateLimiter", "RateLimited", "RateWindow"]

logger = logging.getLogger("tamtree.ratelimit")

# The in-flight gauge would leak a permit if a process died mid-request; the
# TTL (refreshed on every acquire) bounds that leak. Must comfortably exceed
# the longest legitimate /v1 request (a run POST waiting its sync window).
_CONCURRENCY_TTL_S = 600


@dataclass(frozen=True)
class KeyLimits:
    """One key's limit columns plus a stable ref for its counter keys."""

    key_ref: str  # "{workspace_id}:{prefix}" — stable across restarts
    rate_limit_rpm: int | None = None
    daily_quota: int | None = None
    max_concurrency: int | None = None

    def enforced(self) -> bool:
        return any(
            limit is not None
            for limit in (self.rate_limit_rpm, self.daily_quota, self.max_concurrency)
        )


@dataclass(frozen=True)
class RateWindow:
    """One counted window after this request: its cap, what is left, and the
    unix second it resets at."""

    limit: int
    remaining: int
    reset_at: int


@dataclass(frozen=True)
class Admission:
    #: A concurrency permit was taken; the caller must `release` it.
    permit: bool
    #: The counted window with the fewest requests left (the one that will
    #: refuse first). None when the key counts no window — no rpm and no daily
    #: quota (unlimited, or concurrency-only) — or Redis failed open: a
    #: missing window must never be reported as an exhausted one.
    window: RateWindow | None = None


class RateLimited(Exception):
    """A limit was exceeded; the caller maps this to HTTP 429."""

    def __init__(
        self,
        code: str,
        message: str,
        retry_after_s: int | None = None,
        window: RateWindow | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retry_after_s = retry_after_s
        self.window = window


class KeyRateLimiter:
    def __init__(self, redis: Redis, *, clock: Callable[[], float] = time.time) -> None:
        self._redis = redis
        self._clock = clock

    async def claim_once(self, key: str, *, ttl_s: int) -> bool:
        """True the first time `key` is claimed within `ttl_s`, False after
        (single-use stream tickets). Fails open on Redis trouble, like
        every limit here."""
        try:
            return bool(await self._redis.set(f"once:{key}", "1", nx=True, ex=ttl_s))
        except Exception:
            logger.warning("claim_once: Redis unavailable, admitting")
            record_soft_failure("limits.claim_once")
            return True

    async def acquire(self, limits: KeyLimits) -> bool:
        """Check every configured limit; count the request. Returns True when a
        concurrency permit was taken (the caller must `release` it after the
        response). Raises `RateLimited` on any exceeded limit; a Redis failure
        fails open."""
        return (await self.admit(limits)).permit

    async def admit(self, limits: KeyLimits) -> Admission:
        """`acquire`, plus the tightest counted window for the caller to
        report. A `RateLimited` raised here carries that window too."""
        now = self._clock()
        window: RateWindow | None = None
        try:
            if limits.rate_limit_rpm is not None:
                minute = int(now // 60)
                count = await self._bump(f"rlk:{limits.key_ref}:m:{minute}", ttl_s=120)
                window = _tighter(
                    window, _window(limits.rate_limit_rpm, count, reset_at=(minute + 1) * 60)
                )
                if count > limits.rate_limit_rpm:
                    raise RateLimited(
                        "rate_limited",
                        f"this API key is limited to {limits.rate_limit_rpm} requests"
                        " per minute — slow down and retry",
                        retry_after_s=max(1, 60 - int(now % 60)),
                        window=window,
                    )
            if limits.daily_quota is not None:
                day = time.strftime("%Y%m%d", time.gmtime(now))
                count = await self._bump(f"rlk:{limits.key_ref}:d:{day}", ttl_s=90_000)
                window = _tighter(
                    window,
                    _window(limits.daily_quota, count, reset_at=(int(now // 86_400) + 1) * 86_400),
                )
                if count > limits.daily_quota:
                    raise RateLimited(
                        "quota_exhausted",
                        f"this API key's daily quota of {limits.daily_quota} requests"
                        " is used up — it resets at midnight UTC",
                        window=window,
                    )
            if limits.max_concurrency is not None:
                gauge = f"rlk:{limits.key_ref}:c"
                in_flight = int(await self._redis.incr(gauge))
                await self._redis.expire(gauge, _CONCURRENCY_TTL_S)
                if in_flight > limits.max_concurrency:
                    await self._redis.decr(gauge)
                    raise RateLimited(
                        "too_many_concurrent",
                        f"this API key allows {limits.max_concurrency} concurrent"
                        " request(s) — wait for one to finish",
                        window=window,
                    )
                return Admission(permit=True, window=window)
        except RateLimited:
            raise
        except Exception:
            logger.warning("rate-limit check failed open (redis unavailable?)", exc_info=True)
            record_soft_failure("limits.rate_limit")
            return Admission(permit=False)
        return Admission(permit=False, window=window)

    async def release(self, limits: KeyLimits) -> None:
        """Return a concurrency permit. Best-effort: the gauge's TTL is the
        backstop, and a post-expiry DECR is floored back to zero."""
        try:
            gauge = f"rlk:{limits.key_ref}:c"
            if int(await self._redis.decr(gauge)) < 0:
                await self._redis.delete(gauge)
        except Exception:
            logger.warning("rate-limit release failed (redis unavailable?)", exc_info=True)

    async def _bump(self, key: str, *, ttl_s: int) -> int:
        count = int(await self._redis.incr(key))
        if count == 1:  # first hit in this window owns the expiry
            await self._redis.expire(key, ttl_s)
        return count


def _window(limit: int, count: int, *, reset_at: int) -> RateWindow:
    return RateWindow(limit=limit, remaining=max(0, limit - count), reset_at=reset_at)


def _tighter(current: RateWindow | None, candidate: RateWindow) -> RateWindow:
    """Fewest remaining wins; on a tie the earlier reset (the minute window)."""
    if current is None:
        return candidate
    return min(current, candidate, key=lambda w: (w.remaining, w.reset_at))
