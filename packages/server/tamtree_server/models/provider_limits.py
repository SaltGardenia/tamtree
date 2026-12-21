"""Crew step mode H-5b: `tamtree_ai.providers.rate_limits.ProviderLimiter`
over Postgres (`provider_rate_buckets`, migration 1793500000).

Postgres first, behind the interface, because it needs no new dependency; the
 load test decides whether Redis is worth it. With no requests-per-minute
figure configured, a call costs one indexed read (is the key parked?), with no
lock. Only a configured bucket takes the row lock, and only for one short
transaction, which serializes the calls on that one key and nothing else.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.providers.rate_limits import Admission

__all__ = ["PgProviderLimiter"]

_PARKED_SQL = text(
    "SELECT GREATEST(EXTRACT(EPOCH FROM blocked_until - now()), 0)"
    " FROM provider_rate_buckets WHERE bucket_key = :key"
)
_SEED_SQL = text(
    "INSERT INTO provider_rate_buckets (bucket_key, tokens) VALUES (:key, :capacity)"
    " ON CONFLICT (bucket_key) DO NOTHING"
)
_LOCK_SQL = text(
    "SELECT tokens,"
    " GREATEST(EXTRACT(EPOCH FROM now() - refilled_at), 0) AS elapsed,"
    " GREATEST(COALESCE(EXTRACT(EPOCH FROM blocked_until - now()), 0), 0) AS parked"
    " FROM provider_rate_buckets WHERE bucket_key = :key FOR UPDATE"
)
_SAVE_SQL = text(
    "UPDATE provider_rate_buckets SET tokens = :tokens, refilled_at = now() WHERE bucket_key = :key"
)
_BLOCK_SQL = text(
    "INSERT INTO provider_rate_buckets (bucket_key, tokens, blocked_until)"
    " VALUES (:key, 0, now() + make_interval(secs => :seconds))"
    " ON CONFLICT (bucket_key) DO UPDATE SET blocked_until = GREATEST("
    "   COALESCE(provider_rate_buckets.blocked_until, now()), EXCLUDED.blocked_until)"
)


class PgProviderLimiter:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def acquire(self, key: str, *, rpm: int | None, max_wait_s: float) -> Admission:
        if rpm is None:
            async with self._engine.connect() as conn:
                parked = (await conn.execute(_PARKED_SQL, {"key": key})).scalar_one_or_none()
            wait = float(parked or 0)
            return Admission(admitted=wait <= max_wait_s, wait_s=wait)
        # A bucket holds a minute's worth, and refills at `rpm` a minute.
        capacity = float(rpm)
        rate = rpm / 60.0
        async with self._engine.begin() as conn:
            await conn.execute(_SEED_SQL, {"key": key, "capacity": capacity})
            row = (await conn.execute(_LOCK_SQL, {"key": key})).one()
            tokens = min(capacity, float(row.tokens) + float(row.elapsed) * rate)
            left = tokens - 1
            wait = max(float(row.parked), max(-left, 0.0) / rate)
            admitted = wait <= max_wait_s
            # Refused, nothing is taken: only the refill is saved.
            await conn.execute(_SAVE_SQL, {"key": key, "tokens": left if admitted else tokens})
        return Admission(admitted=admitted, wait_s=wait)

    async def block(self, key: str, seconds: float) -> None:
        async with self._engine.begin() as conn:
            await conn.execute(_BLOCK_SQL, {"key": key, "seconds": seconds})
