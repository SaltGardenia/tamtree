"""Crew step mode H-5b: `provider_rate_buckets` and
`PgProviderLimiter`, one rate limit per provider key shared by every worker.

A 429 parks a key for all workers, and never for less than an earlier park.
With a requests-per-minute figure, a bucket spaces calls on one key, and its
row lock means calls racing on many workers can never take more turns than
the bucket holds. Only the engine role may touch the table."""

import asyncio
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.models.provider_limits import PgProviderLimiter


@pytest.fixture
def limiter(engine_role_engine: AsyncEngine) -> PgProviderLimiter:
    return PgProviderLimiter(engine_role_engine)


def _key() -> str:
    return f"openrouter:{uuid.uuid4().hex}"


async def test_a_key_never_seen_is_admitted_at_once(limiter: PgProviderLimiter) -> None:
    admission = await limiter.acquire(_key(), rpm=None, max_wait_s=10)
    assert admission.admitted and admission.wait_s == 0


async def test_a_parked_key_waits_or_goes_back_to_temporal(limiter: PgProviderLimiter) -> None:
    key = _key()
    await limiter.block(key, 5)
    short = await limiter.acquire(key, rpm=None, max_wait_s=10)
    assert short.admitted and 4 < short.wait_s <= 5
    long = await limiter.acquire(key, rpm=None, max_wait_s=1)
    assert not long.admitted and 4 < long.wait_s <= 5


async def test_a_shorter_park_never_cuts_a_longer_one(limiter: PgProviderLimiter) -> None:
    key = _key()
    await limiter.block(key, 60)
    await limiter.block(key, 2)
    admission = await limiter.acquire(key, rpm=None, max_wait_s=10)
    assert not admission.admitted and admission.wait_s > 55


async def test_a_bucket_spaces_calls_to_its_rate(limiter: PgProviderLimiter) -> None:
    """rpm 2: a minute's worth (two) at once, then one every 30 s."""
    key = _key()
    for _ in range(2):
        admission = await limiter.acquire(key, rpm=2, max_wait_s=10)
        assert admission.admitted and admission.wait_s == 0
    refused = await limiter.acquire(key, rpm=2, max_wait_s=10)
    assert not refused.admitted and 29 < refused.wait_s <= 30
    # Refused took nothing: a caller willing to wait is next, not one later.
    queued = await limiter.acquire(key, rpm=2, max_wait_s=60)
    assert queued.admitted and 29 < queued.wait_s <= 30


async def test_racing_callers_never_take_more_than_the_bucket(
    limiter: PgProviderLimiter,
) -> None:
    key = _key()
    admissions = await asyncio.gather(
        *(limiter.acquire(key, rpm=5, max_wait_s=0) for _ in range(20))
    )
    assert sum(admission.admitted for admission in admissions) == 5


async def test_only_the_engine_role_reaches_the_table(app_engine: AsyncEngine) -> None:
    with pytest.raises(DBAPIError):
        async with app_engine.begin() as conn:
            await conn.execute(text("SELECT 1 FROM provider_rate_buckets"))
