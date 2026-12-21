"""Part B — per-key rate limits (follow-through).

The `api_keys` `rate_limit_rpm`/`daily_quota`/`max_concurrency` columns exist
since migration 0002; this enforces them at the `/v1` key gate. Covered here:
the limiter's window/quota/permit mechanics over real Redis (injected clock),
fail-open on an unreachable Redis, and the HTTP surface — mint-with-limits,
429s with plain-language copy, permits returned after the response, and NULL
columns meaning unlimited.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.platform.ratelimit import KeyLimits, KeyRateLimiter, RateLimited
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


def _limits(**overrides: int | None) -> KeyLimits:
    return KeyLimits(key_ref=f"test:{uuid.uuid4().hex[:12]}", **overrides)


# -- limiter mechanics (real Redis, injected clock) ---------------------------


async def test_rpm_window_limits_then_resets(redis_client: Redis) -> None:
    now = 1_000_000.0
    limiter = KeyRateLimiter(redis_client, clock=lambda: now)
    limits = _limits(rate_limit_rpm=2)
    await limiter.acquire(limits)
    await limiter.acquire(limits)
    with pytest.raises(RateLimited) as excinfo:
        await limiter.acquire(limits)
    assert excinfo.value.code == "rate_limited"
    assert excinfo.value.retry_after_s is not None
    now += 60  # next fixed window
    await limiter.acquire(limits)


async def test_daily_quota_exhausts(redis_client: Redis) -> None:
    limiter = KeyRateLimiter(redis_client, clock=lambda: 1_000_000.0)
    limits = _limits(daily_quota=2)
    await limiter.acquire(limits)
    await limiter.acquire(limits)
    with pytest.raises(RateLimited) as excinfo:
        await limiter.acquire(limits)
    assert excinfo.value.code == "quota_exhausted"


async def test_concurrency_permit_cycle(redis_client: Redis) -> None:
    limiter = KeyRateLimiter(redis_client)
    limits = _limits(max_concurrency=1)
    assert await limiter.acquire(limits) is True
    with pytest.raises(RateLimited) as excinfo:
        await limiter.acquire(limits)
    assert excinfo.value.code == "too_many_concurrent"
    await limiter.release(limits)
    assert await limiter.acquire(limits) is True  # permit came back


async def test_release_never_goes_negative(redis_client: Redis) -> None:
    # A TTL-expired gauge plus a late release must not bank negative permits.
    limiter = KeyRateLimiter(redis_client)
    limits = _limits(max_concurrency=1)
    await limiter.release(limits)  # no prior acquire
    assert await limiter.acquire(limits) is True
    with pytest.raises(RateLimited):
        await limiter.acquire(limits)


async def test_fails_open_when_redis_unreachable() -> None:
    dead = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.05)
    limiter = KeyRateLimiter(dead)
    limits = _limits(rate_limit_rpm=1, daily_quota=1, max_concurrency=1)
    assert await limiter.acquire(limits) is False  # admitted, no permit held
    await limiter.release(limits)  # also swallowed
    await dead.aclose()


def test_null_limits_are_not_enforced() -> None:
    assert not KeyLimits(key_ref="x").enforced()
    assert KeyLimits(key_ref="x", rate_limit_rpm=1).enforced()


# -- the /v1 gate over HTTP ----------------------------------------------------


@asynccontextmanager
async def _api_with_limiter(
    app_engine: AsyncEngine, limiter: KeyRateLimiter
) -> AsyncIterator[tuple[httpx.AsyncClient, FastAPI]]:
    app = create_app(
        V1Deps(db=app_engine, registry=PluginRegistry(), workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="p97-test-secret-0123456789abcdef"),
    )
    app.state.rate_limiter = limiter
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Limits Tester",
                "email": f"limits-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, app


async def _mint(client: httpx.AsyncClient, **limits: int) -> str:
    minted = await client.post(
        "/api/keys",
        json={"name": "limited", "scopes": ["read:runs"], **limits},
        headers=CSRF,
    )
    assert minted.status_code == 201, minted.text
    body = minted.json()
    for field, value in limits.items():
        assert body[field] == value  # mint echoes the limits
    key: str = body["key"]
    return key


async def test_v1_rpm_limit_enforced_and_key_scoped(
    app_engine: AsyncEngine, redis_client: Redis
) -> None:
    limiter = KeyRateLimiter(redis_client, clock=lambda: 2_000_000.0)
    async with _api_with_limiter(app_engine, limiter) as (client, _):
        key = await _mint(client, rate_limit_rpm=2)
        unlimited = await _mint(client)  # NULL columns — never limited
        bearer = {"Authorization": f"Bearer {key}"}
        assert (await client.get("/v1/runs", headers=bearer)).status_code == 200
        assert (await client.get("/v1/runs", headers=bearer)).status_code == 200
        limited = await client.get("/v1/runs", headers=bearer)
        assert limited.status_code == 429, limited.text
        error = limited.json()["error"]
        assert error["code"] == "rate_limited"
        assert error["detail"]["retry_after_s"] >= 1
        for _ in range(3):  # the other key is untouched by this key's window
            assert (
                await client.get("/v1/runs", headers={"Authorization": f"Bearer {unlimited}"})
            ).status_code == 200


async def test_v1_daily_quota_enforced(app_engine: AsyncEngine, redis_client: Redis) -> None:
    limiter = KeyRateLimiter(redis_client, clock=lambda: 2_000_000.0)
    async with _api_with_limiter(app_engine, limiter) as (client, _):
        key = await _mint(client, daily_quota=1)
        bearer = {"Authorization": f"Bearer {key}"}
        assert (await client.get("/v1/runs", headers=bearer)).status_code == 200
        exhausted = await client.get("/v1/runs", headers=bearer)
        assert exhausted.status_code == 429
        assert exhausted.json()["error"]["code"] == "quota_exhausted"


async def test_v1_concurrency_permit_returned_after_response(
    app_engine: AsyncEngine, redis_client: Redis
) -> None:
    limiter = KeyRateLimiter(redis_client)
    async with _api_with_limiter(app_engine, limiter) as (client, _):
        key = await _mint(client, max_concurrency=1)
        bearer = {"Authorization": f"Bearer {key}"}
        # Sequential requests all succeed — each response returns its permit
        # via the dependency teardown, so the gauge never accumulates.
        for _ in range(3):
            assert (await client.get("/v1/runs", headers=bearer)).status_code == 200


async def test_keys_list_shows_limits(app_engine: AsyncEngine, redis_client: Redis) -> None:
    limiter = KeyRateLimiter(redis_client)
    async with _api_with_limiter(app_engine, limiter) as (client, _):
        await _mint(client, rate_limit_rpm=30, daily_quota=1000, max_concurrency=5)
        listed = await client.get("/api/keys")
        assert listed.status_code == 200
        item = listed.json()["items"][0]
        assert (item["rate_limit_rpm"], item["daily_quota"], item["max_concurrency"]) == (
            30,
            1000,
            5,
        )


# -- X-RateLimit-* headers ----------------------------------------------------

_RATE_HEADERS = ("x-ratelimit-limit", "x-ratelimit-remaining", "x-ratelimit-reset")


def _rate_headers(response: httpx.Response) -> tuple[int, int, int]:
    limit, remaining, reset = (int(response.headers[name]) for name in _RATE_HEADERS)
    return limit, remaining, reset


async def test_v1_rate_headers_count_down_and_survive_the_429(
    app_engine: AsyncEngine, redis_client: Redis
) -> None:
    """A client can see the refusal coming — and the 429 still
    says where the window stands."""
    limiter = KeyRateLimiter(redis_client, clock=lambda: 2_000_000.0)
    minute_end = (2_000_000 // 60 + 1) * 60
    async with _api_with_limiter(app_engine, limiter) as (client, _):
        bearer = {"Authorization": f"Bearer {await _mint(client, rate_limit_rpm=2)}"}
        first = await client.get("/v1/runs", headers=bearer)
        assert _rate_headers(first) == (2, 1, minute_end)
        second = await client.get("/v1/runs", headers=bearer)
        assert _rate_headers(second) == (2, 0, minute_end)
        refused = await client.get("/v1/runs", headers=bearer)
        assert refused.status_code == 429
        assert _rate_headers(refused) == (2, 0, minute_end)
        assert refused.json()["error"]["detail"]["retry_after_s"] >= 1  # body unchanged


async def test_v1_rate_headers_report_the_tighter_window(
    app_engine: AsyncEngine, redis_client: Redis
) -> None:
    """A generous rpm with a small daily quota: the day is what will refuse
    first, so the day is what the headers describe."""
    limiter = KeyRateLimiter(redis_client, clock=lambda: 2_000_000.0)
    async with _api_with_limiter(app_engine, limiter) as (client, _):
        key = await _mint(client, rate_limit_rpm=600, daily_quota=5)
        response = await client.get("/v1/runs", headers={"Authorization": f"Bearer {key}"})
        assert _rate_headers(response) == (5, 4, (2_000_000 // 86_400 + 1) * 86_400)


async def test_v1_rate_headers_absent_without_a_counted_limit(
    app_engine: AsyncEngine, redis_client: Redis
) -> None:
    """NULL is unlimited: no headers at all, never a `0` that reads as "none
    left". A concurrency cap alone counts no window either."""
    limiter = KeyRateLimiter(redis_client)
    async with _api_with_limiter(app_engine, limiter) as (client, _):
        for limits in ({}, {"max_concurrency": 3}):
            key = await _mint(client, **limits)
            response = await client.get("/v1/runs", headers={"Authorization": f"Bearer {key}"})
            assert response.status_code == 200, response.text
            assert not any(name in response.headers for name in _RATE_HEADERS), limits


async def test_v1_rate_headers_absent_when_redis_fails_open(app_engine: AsyncEngine) -> None:
    dead = Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.05)
    async with _api_with_limiter(app_engine, KeyRateLimiter(dead)) as (client, _):
        key = await _mint(client, rate_limit_rpm=1)
        for _ in range(2):  # past the limit: admitted anyway, and unlabelled
            response = await client.get("/v1/runs", headers={"Authorization": f"Bearer {key}"})
            assert response.status_code == 200, response.text
            assert not any(name in response.headers for name in _RATE_HEADERS)
    await dead.aclose()
