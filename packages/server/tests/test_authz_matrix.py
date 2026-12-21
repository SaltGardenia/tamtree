"""Authz-matrix accept suite.

Two halves, per the acceptance bar ("generated matrix test covers every
`/api` route x every role"):

1. **Totality** — the mounted `/api` surface and `ROUTE_TABLE` U
   `STUDIO_AUTHZ_EXEMPT` stay in exact bijection. Adding a route without
   classifying it (or leaving a stale matrix entry behind) fails here with
   the offending keys named.
2. **Enforcement** — for every matrix route x every role, a real request
   with a real session: a role below the route's minimum gets exactly the
    403 envelope; a role at/above it gets anything but 401/403 (the
   handlers then 404/422 on the bogus ids — authorization, not
   functionality, is under test); an unauthenticated client gets 401.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.authz import ROUTE_TABLE, STUDIO_AUTHZ_EXEMPT
from tamtree_server.auth.permissions import ANY_MEMBER, ROLE_PERMISSIONS
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROLES = ("viewer", "editor", "admin", "owner")

# Low-cost params: login verifies then rehashes to anyway.
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)

# Path params that carry a converter or an enum-ish check the router/handler
# would reject a bare uuid for; everything else gets a random uuid.
_PARAM_VALUES = {"version": "1", "tier": "fast", "detector": "pii", "plugin_name": "example"}


def _mounted_api_routes(app: FastAPI) -> set[tuple[str, str]]:
    """Every (METHOD, path_format) mounted under `/api`, traversing FastAPI's
    lazily included routers."""
    routes: list[APIRoute] = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            routes.append(route)
        elif hasattr(route, "original_router"):  # FastAPI _IncludedRouter
            routes.extend(r for r in route.original_router.routes if isinstance(r, APIRoute))
    return {
        (method, route.path_format)
        for route in routes
        if route.path_format.startswith("/api")
        # An application extension's routes get their rows from its
        # `authorization()`, not from this table (test_extension_authorization.py).
        and not route.path_format.startswith("/api/x/")
        for method in (route.methods or set()) - {"HEAD", "OPTIONS"}
    }


def _fill_path(path_format: str) -> str:
    path = path_format
    while "{" in path:
        start = path.index("{")
        end = path.index("}", start)
        name = path[start + 1 : end]
        path = path[:start] + _PARAM_VALUES.get(name, str(uuid.uuid4())) + path[end + 1 :]
    return path


def test_matrix_and_mounted_routes_are_in_bijection() -> None:
    mounted = _mounted_api_routes(create_app())
    classified = set(ROUTE_TABLE) | set(STUDIO_AUTHZ_EXEMPT)
    unclassified = mounted - classified
    stale = classified - mounted
    assert not unclassified, f"routes missing from the authz matrix: {sorted(unclassified)}"
    assert not stale, f"stale authz matrix entries (no such route): {sorted(stale)}"
    assert not (set(ROUTE_TABLE) & STUDIO_AUTHZ_EXEMPT)


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="authz-test-secret-0123456789abcd"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    # Authorization is under test, not the handlers: with the bogus ids some
    # allowed-role calls legitimately error past authz (e.g. change-proposal
    # writes hold engine-role grants) — surface those as 500s rather
    # than raising through the transport.
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
async def role_clients(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> AsyncIterator[dict[str | None, httpx.AsyncClient]]:
    """One logged-in client per role in a single fresh workspace, plus an
    unauthenticated client keyed `None`."""
    clients: dict[str | None, httpx.AsyncClient] = {}
    owner = _client(ws_app)
    register = await owner.post(
        "/api/auth/register",
        json={
            "name": "Authz Owner",
            "email": f"authz-owner-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    workspace_id = str(register.json()["workspace_id"])
    clients["owner"] = owner

    for role in ("viewer", "editor", "admin"):
        email = f"authz-{role}-{uuid.uuid4().hex[:10]}@example.com"
        password = f"{role} pass long enough"
        async with admin_engine.begin() as conn:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO users (email, password_hash, display_name)"
                        " VALUES (:email, :hash, :name) RETURNING id"
                    ),
                    {"email": email, "hash": _TEST_HASHER.hash(password), "name": f"Authz {role}"},
                )
            ).one()
            await conn.execute(
                text(
                    "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                    " VALUES (:ws, :user, :role)"
                ),
                {"ws": workspace_id, "user": str(row.id), "role": role},
            )
        client = _client(ws_app)
        login = await client.post(
            "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
        )
        assert login.status_code == 200, login.text
        assert login.json()["role"] == role
        clients[role] = client

    clients[None] = _client(ws_app)
    try:
        yield clients
    finally:
        for client in clients.values():
            await client.aclose()


# Routes that deliberately revoke the caller's *own* session on success (like
# logout): a single successful call invalidates the shared per-role client for
# every route tested afterwards, so they cannot ride this sweep. They stay in
# the matrix (default-deny + the bijection test still cover them); only their
# authenticated execution is skipped here — the unauthenticated 401, which
# precedes any side effect, is still asserted. Authorization and behavior are
# covered by the dedicated lifecycle suite (test_workspace_lifecycle.py).
_SESSION_REVOKING: frozenset[tuple[str, str]] = frozenset({("POST", "/api/workspaces/leave")})


async def test_matrix_enforced_for_every_route_and_role(
    role_clients: dict[str | None, httpx.AsyncClient],
) -> None:
    failures: list[str] = []
    for (method, path_format), rule in sorted(ROUTE_TABLE.items()):
        minimum = rule.permission
        path = _fill_path(path_format)
        if (method, path_format) not in _SESSION_REVOKING:
            for role in ROLES:
                client = role_clients[role]
                body: dict[str, object] | None = {} if method in {"POST", "PUT", "PATCH"} else None
                response = await client.request(method, path, json=body, headers=CSRF)
                if minimum == ANY_MEMBER or minimum in ROLE_PERMISSIONS[role]:
                    if response.status_code in (401, 403):
                        failures.append(
                            f"{method} {path_format}: {role} (>= {minimum}) got"
                            f" {response.status_code} {response.text[:120]}"
                        )
                elif response.status_code != 403:
                    failures.append(
                        f"{method} {path_format}: {role} (< {minimum}) got"
                        f" {response.status_code}, expected 403"
                    )
                elif response.json()["error"]["code"] != "forbidden":
                    failures.append(
                        f"{method} {path_format}: {role} 403 without forbidden envelope"
                    )
        anonymous = await role_clients[None].request(method, path, json=None, headers=CSRF)
        if anonymous.status_code != 401:
            failures.append(
                f"{method} {path_format}: unauthenticated got {anonymous.status_code}, expected 401"
            )
    assert not failures, "authz matrix violations:\n" + "\n".join(failures)
