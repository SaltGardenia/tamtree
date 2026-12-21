"""Acceptance: 401/403 matrix, cookie flags asserted, every `/api`
handler runs inside workspace context (collection test), plus the…
behaviors — Argon2id parameters + rehash-on-login, throttling + enumeration
resistance, alg-pinned JWT + token_version revocation, CSRF header."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import jwt as pyjwt
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.routing import APIRoute
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import (
    AuthDeps,
    LoginThrottle,
    require_workspace,
    resolve_jwt_secret,
)
from tamtree_server.platform.app import create_app
from tamtree_server.platform.settings import Settings

JWT_SECRET = "x" * 32
CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def auth_app(app_engine: AsyncEngine, registry: PluginRegistry) -> FastAPI:
    app = create_app(auth=AuthDeps(db=app_engine, jwt_secret=JWT_SECRET))
    app.state.registry = registry
    return app


@pytest.fixture
async def api(auth_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=auth_app, client=("203.0.113.7", 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://studio") as client:
        yield client


def _email() -> str:
    return f"user-{uuid.uuid4().hex[:10]}@example.com"


async def _register(api: httpx.AsyncClient, email: str, password: str = "correct horse ok") -> Any:
    return await api.post(
        "/api/auth/register",
        json={"name": "Ada", "email": email, "password": password},
        headers=CSRF,
    )


# -- register / login roundtrip ----------------------------------------------


async def test_register_login_me_roundtrip(api: httpx.AsyncClient) -> None:
    email = _email()
    created = await _register(api, email)
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["email"] == email
    assert body["role"] == "owner"
    assert body["workspace_name"] == "Ada's workspace"

    me = await api.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["workspace_id"] == body["workspace_id"]
    assert me.json()["workspace_name"] == body["workspace_name"]

    api.cookies.clear()
    logged_in = await api.post(
        "/api/auth/login", json={"email": email, "password": "correct horse ok"}, headers=CSRF
    )
    assert logged_in.status_code == 200
    assert logged_in.json() == body


async def test_session_cookie_flags(api: httpx.AsyncClient) -> None:
    response = await _register(api, _email())
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("tamtree_session=")
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie or "SameSite=Lax" in cookie
    assert "Path=/" in cookie
    assert "Secure" not in cookie  # dev app; prod sets secure_cookies=True


async def test_a_secure_deployment_uses_the_host_prefixed_cookie(
    app_engine: AsyncEngine,
) -> None:
    """`__Host-` so a subdomain cannot shadow the session. The old name
    was accepted for one pre-release build and no longer is."""
    app = create_app(auth=AuthDeps(db=app_engine, jwt_secret=JWT_SECRET, secure_cookies=True))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://test") as client:
        response = await _register(client, _email())
        assert response.status_code == 201, response.text
        cookies = response.headers.get_list("set-cookie")
        session = next(c for c in cookies if c.startswith("__Host-tamtree_session="))
        assert "Secure" in session and "Path=/" in session and "Domain" not in session
        token = session.split(";", 1)[0].split("=", 1)[1]
        assert (await client.get("/api/auth/me")).status_code == 200

        client.cookies.clear()
        client.cookies.set("tamtree_session", token)  # what a subdomain could set
        assert (await client.get("/api/auth/me")).status_code == 401


async def test_duplicate_email_conflict(api: httpx.AsyncClient) -> None:
    email = _email()
    assert (await _register(api, email)).status_code == 201
    duplicate = await _register(api, email)
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "conflict"


@pytest.mark.parametrize("password", ["short", "x" * 1025])
async def test_password_length_bounds(api: httpx.AsyncClient, password: str) -> None:
    response = await _register(api, _email(), password=password)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


# -- Throttling + enumeration resistance ------------------------------


async def test_unknown_email_and_wrong_password_are_indistinguishable(
    api: httpx.AsyncClient,
) -> None:
    email = _email()
    await _register(api, email)
    api.cookies.clear()

    wrong = await api.post(
        "/api/auth/login", json={"email": email, "password": "wrong password!"}, headers=CSRF
    )
    unknown = await api.post(
        "/api/auth/login",
        json={"email": _email(), "password": "wrong password!"},
        headers=CSRF,
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


async def test_login_throttles_after_ten_failures(api: httpx.AsyncClient) -> None:
    email = _email()
    for _ in range(10):
        failed = await api.post(
            "/api/auth/login", json={"email": email, "password": "not it, sorry"}, headers=CSRF
        )
        assert failed.status_code == 401
    throttled = await api.post(
        "/api/auth/login", json={"email": email, "password": "not it, sorry"}, headers=CSRF
    )
    assert throttled.status_code == 429
    assert throttled.json()["error"]["code"] == "rate_limited"


async def test_throttle_window_slides() -> None:
    throttle = LoginThrottle(max_failures=2, window_s=0.0)
    await throttle.record_failure("a@b.c", "ip")
    await throttle.record_failure("a@b.c", "ip")
    assert not await throttle.throttled("a@b.c", "ip")  # entries aged out instantly


async def test_the_login_throttle_is_shared_through_redis(redis_client: Redis) -> None:
    """Two replicas (two throttles) on one Redis share one budget."""
    email = f"shared-{uuid.uuid4().hex[:8]}@example.com"
    first, second = LoginThrottle(max_failures=2), LoginThrottle(max_failures=2)
    first.attach(redis_client)
    second.attach(redis_client)
    await first.record_failure(email, "ip")
    await second.record_failure(email, "ip")
    assert await first.throttled(email, "ip")
    assert await second.throttled(email, "ip")
    await second.clear(email, "ip")
    assert not await first.throttled(email, "ip")


async def test_the_throttle_falls_back_to_the_local_window_when_redis_fails() -> None:
    class _Down:
        def pipeline(self) -> Any:
            raise ConnectionError("redis is down")

    throttle = LoginThrottle(max_failures=1)
    throttle.attach(_Down())
    await throttle.record_failure("a@b.c", "ip")
    assert await throttle.throttled("a@b.c", "ip")


async def test_register_is_limited_per_ip(redis_client: Redis) -> None:
    throttle = LoginThrottle()
    throttle.attach(redis_client)
    ip = f"203.0.113.{uuid.uuid4().int % 250}-{uuid.uuid4().hex[:6]}"
    assert [await throttle.register_admitted(ip, per_hour=2) for _ in range(3)] == [
        True,
        True,
        False,
    ]
    assert await LoginThrottle().register_admitted(ip, per_hour=2)  # no Redis: fail-open
    assert await throttle.register_admitted(ip, per_hour=0)  # 0 turns it off


# -- Session hardening -------------------------------------------------


async def test_401_matrix_no_cookie_bad_token_wrong_alg(api: httpx.AsyncClient) -> None:
    assert (await api.get("/api/auth/me")).status_code == 401

    api.cookies.set("tamtree_session", "garbage")
    assert (await api.get("/api/auth/me")).status_code == 401

    forged = pyjwt.encode(
        {"sub": "u", "ws": "w", "role": "owner", "tv": 1}, JWT_SECRET, algorithm="HS512"
    )
    api.cookies.set("tamtree_session", forged)
    assert (await api.get("/api/auth/me")).status_code == 401  # alg pinned to HS256


async def test_token_version_bump_revokes_sessions(
    api: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    email = _email()
    created = await _register(api, email)
    user_id = created.json()["id"]
    assert (await api.get("/api/auth/me")).status_code == 200

    async with app_engine.begin() as conn:  # "log out everywhere"
        await conn.execute(
            text("UPDATE users SET token_version = token_version + 1 WHERE id = :id"),
            {"id": user_id},
        )
    assert (await api.get("/api/auth/me")).status_code == 401


async def test_rehash_on_login_with_outdated_parameters(
    api: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    email = _email()
    weak_hash = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1).hash(
        "correct horse ok"
    )
    async with app_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name) "
                    "VALUES (:email, :hash, 'Weak') RETURNING id"
                ),
                {"email": email, "hash": weak_hash},
            )
        ).one()
        ws = (
            await conn.execute(
                text("INSERT INTO workspaces (name, slug) VALUES ('W', :slug) RETURNING id"),
                {"slug": f"ws-{uuid.uuid4().hex[:8]}"},
            )
        ).one()
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": str(ws.id)}
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role) "
                "VALUES (:ws, :user, 'owner')"
            ),
            {"ws": str(ws.id), "user": str(row.id)},
        )

    logged_in = await api.post(
        "/api/auth/login", json={"email": email, "password": "correct horse ok"}, headers=CSRF
    )
    assert logged_in.status_code == 200, logged_in.text

    async with app_engine.connect() as conn:
        stored = (
            await conn.execute(
                text("SELECT password_hash FROM users WHERE id = :id"), {"id": str(row.id)}
            )
        ).one()
    assert stored.password_hash != weak_hash
    assert "m=65536,t=3,p=4" in stored.password_hash  # Parameters


def test_prod_boot_refuses_missing_or_short_jwt_secret() -> None:
    prod_no_secret = Settings.model_validate({"TAMTREE_ENV": "prod", "TAMTREE_JWT_SECRET": ""})
    with pytest.raises(RuntimeError, match="TAMTREE_JWT_SECRET"):
        resolve_jwt_secret(prod_no_secret)
    prod_short = Settings.model_validate({"TAMTREE_ENV": "prod", "TAMTREE_JWT_SECRET": "short"})
    with pytest.raises(RuntimeError, match="TAMTREE_JWT_SECRET"):
        resolve_jwt_secret(prod_short)
    dev = Settings.model_validate({"TAMTREE_ENV": "dev", "TAMTREE_JWT_SECRET": ""})
    assert len(resolve_jwt_secret(dev)) >= 32


# -- CSRF header --------------------------------------------------------


async def test_mutations_without_studio_header_are_403(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/api/auth/login", json={"email": "a@b.c", "password": "irrelevant!!"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


# -- workspace gate --------------------------------------------------------------


async def test_node_types_requires_session_then_serves_manifests(
    api: httpx.AsyncClient,
) -> None:
    assert (await api.get("/api/node-types")).status_code == 401

    await _register(api, _email())
    response = await api.get("/api/node-types")
    assert response.status_code == 200
    names = [item["name"] for item in response.json()["items"]]
    assert "tamtree.set" in names
    assert "tamtree.wait" in names
    assert "tamtree.agent" in names
    agent = next(item for item in response.json()["items"] if item["name"] == "tamtree.agent")
    assert agent["kind"] == "ai_root"
    # The lead's attachments live on the referenced agent, not on canvas ports.
    assert [port["name"] for port in agent["inputs"]] == ["main"]


def _route_dependencies(route: APIRoute, router: Any) -> set[Any]:
    seen: set[Any] = set()
    stack = list(route.dependant.dependencies)
    while stack:
        dependant = stack.pop()
        if dependant.call is not None:
            seen.add(dependant.call)
        stack.extend(dependant.dependencies)
    if router is not None:  # router-level dependencies (studio_router)
        seen.update(dependency.dependency for dependency in router.dependencies)
    return seen


def _api_routes(app: FastAPI) -> list[tuple[APIRoute, Any]]:
    """Every mounted route, flattening this FastAPI version's lazy
    `_IncludedRouter` wrappers (which carry `original_router`)."""
    routes: list[tuple[APIRoute, Any]] = []
    for route in app.routes:
        original = getattr(route, "original_router", None)
        if original is not None:
            routes.extend((sub, original) for sub in original.routes if isinstance(sub, APIRoute))
        elif isinstance(route, APIRoute):
            routes.append((route, None))
    return routes


def test_every_api_route_runs_inside_workspace_context(auth_app: FastAPI) -> None:
    """The accept line: every /api handler is workspace-gated. The only open
    routes are health and the session bootstrap itself."""
    open_paths = {
        "/api/health",
        "/api/auth/register",
        "/api/auth/login",
        "/api/auth/logout",
        "/api/auth/mfa/verify",  # the second sign-in step, before a session exists
        # Sign-in through identity providers, before a session exists.
        "/api/auth/providers",
        "/api/auth/providers/{provider_id}/login",
        "/api/auth/callback/{provider_id}",
    }
    checked = 0
    for route, router in _api_routes(auth_app):
        if not route.path.startswith("/api") or route.path in open_paths:
            continue
        assert require_workspace in _route_dependencies(route, router), (
            f"/api route {route.path!r} is not workspace-gated"
        )
        checked += 1
    assert checked >= 2  # /api/auth/me and /api/node-types today
