"""Accept suite: `/v1` API-key auth + `/api/keys` management.

Three halves:

1. **Collection (default-deny)** — every mounted `/v1` route carries exactly
   one `scope(...)` declaration; an undeclared route fails here, not in
   review. (`/v1/mcp` is a raw ASGI `Route` doing its own key auth and
   `/v1/openapi.json` is the public committed snapshot — both exempt.)
2. **Lifecycle** — mint a key in the studio (plaintext exactly once), call
   `/v1` with it (200), without it (401), with garbage (401), revoke, call
   again (401, immediately). Reads come back from the *key's* workspace, not
   the boot default (`V1Deps.workspace_id` is a decoy workspace here).
3. **Scopes** — a `read:runs`-only key reads runs but cannot touch flows
   (403 forbidden envelope); an `admin` key passes everything (superset);
   key creation rejects unknown or empty scopes (422).
"""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_DEFAULT
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

# Routes deliberately without a scope declaration (see module docstring).
# `GET /v1/me` needs a key but no scope: any key may read itself.
V1_SCOPE_EXEMPT = frozenset({("GET", "/v1/openapi.json"), ("GET", "/v1/me")})

# The widget runtime authenticates browser visitors with an origin check +
# a `vt_` visitor token, not an API key with scopes — so every
# `/v1/widgets/*` route is exempt from the scope-collection rule.
V1_SCOPE_EXEMPT_PREFIXES = ("/v1/widgets",)

FLOW_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "greet",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "greet"}],
    "nodes_in_order": ["start", "greet"],
}


def _v1_api_routes(app: FastAPI) -> list[APIRoute]:
    routes: list[APIRoute] = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            routes.append(route)
        elif hasattr(route, "original_router"):  # FastAPI _IncludedRouter
            routes.extend(r for r in route.original_router.routes if isinstance(r, APIRoute))
    return [r for r in routes if r.path_format.startswith("/v1")]


def test_every_v1_route_declares_exactly_one_scope() -> None:
    """Default-deny: a `/v1` route without a scope declaration is a CI
    failure, never a silently open endpoint."""
    offenders: list[str] = []
    for route in _v1_api_routes(create_app()):
        declared = [
            required
            for dep in route.dependencies
            if (required := getattr(dep.dependency, "required_scope", None)) is not None
        ]
        if route.path_format.startswith(V1_SCOPE_EXEMPT_PREFIXES):
            if declared:
                offenders.append(f"{route.path_format}: widget route must not declare a scope")
            continue
        for method in (route.methods or set()) - {"HEAD", "OPTIONS"}:
            if (method, route.path_format) in V1_SCOPE_EXEMPT:
                if declared:
                    offenders.append(
                        f"{method} {route.path_format}: exempt but declares {declared}"
                    )
            elif len(declared) != 1:
                offenders.append(f"{method} {route.path_format}: declares {declared}")
    assert not offenders, "\n".join(offenders)


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            # A decoy: Auth must resolve the workspace from the key, and
            # only injected mode (no AuthDeps) may fall back to this value.
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="keys-test-secret-0123456789abcd"),
    )


@pytest.fixture
async def owner(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A registered owner session client plus its workspace id."""
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Keys Owner",
                "email": f"keys-owner-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, str(register.json()["workspace_id"])


async def _mint(client: httpx.AsyncClient, **body: Any) -> dict[str, Any]:
    response = await client.post("/api/keys", json={"name": "ci", **body}, headers=CSRF)
    assert response.status_code == 201, response.text
    minted: dict[str, Any] = response.json()
    return minted


async def _seed_flow(engine: AsyncEngine, workspace_id: str, name: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (workspace_id, name, flow_type, task_queue, draft_definition)"
                " VALUES (:ws, :name, 'pipeline', :tq, CAST(:definition AS jsonb))"
            ),
            {
                "ws": workspace_id,
                "name": name,
                "tq": TQ_DEFAULT,
                "definition": json.dumps(FLOW_DEFINITION),
            },
        )


async def test_api_key_lifecycle(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    studio, workspace_id = owner
    minted = await _mint(studio)
    assert minted["key"].startswith("ttk_")
    assert len(minted["prefix"]) == 8
    assert set(minted["scopes"]) == {"run:flow", "read:runs", "write:flows"}

    # The plaintext appears exactly once: the list surface never carries it.
    listing = await studio.get("/api/keys")
    assert listing.status_code == 200, listing.text
    (row,) = listing.json()["items"]
    assert row["id"] == minted["id"] and "key" not in row

    await _seed_flow(admin_engine, workspace_id, "keys-lifecycle-flow")
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as v1:
        # No key / malformed key / unknown key -> 401 with the envelope.
        bare = await v1.get("/v1/flows")
        assert bare.status_code == 401, bare.text
        assert bare.json()["error"]["code"] == "unauthorized"
        for bad in ("Bearer not-a-key", f"Bearer ttk_{uuid.uuid4()}_0123456789abcdef", "Basic x"):
            response = await v1.get("/v1/flows", headers={"Authorization": bad})
            assert response.status_code == 401, f"{bad}: {response.text}"

        # The key works, and reads resolve the KEY's workspace (decoy ignored).
        good = {"Authorization": f"Bearer {minted['key']}"}
        flows = await v1.get("/v1/flows", headers=good)
        assert flows.status_code == 200, flows.text
        assert [f["name"] for f in flows.json()["items"]] == ["keys-lifecycle-flow"]

        # Revoke in the studio -> the very next /v1 call is 401 (soft flip,
        # idempotent, row survives for the audit trail).
        revoke = await studio.delete(f"/api/keys/{minted['id']}", headers=CSRF)
        assert revoke.status_code == 204, revoke.text
        after = await v1.get("/v1/flows", headers=good)
        assert after.status_code == 401, after.text
        again = await studio.delete(f"/api/keys/{minted['id']}", headers=CSRF)
        assert again.status_code == 204, again.text

    listing = await studio.get("/api/keys")
    assert listing.json()["items"][0]["revoked_at"] is not None

    async with admin_engine.begin() as conn:
        actions = [
            row.action
            for row in await conn.execute(
                text(
                    "SELECT action FROM audit_log WHERE workspace_id = :ws"
                    " AND target_type = 'api_key' ORDER BY created_at"
                ),
                {"ws": workspace_id},
            )
        ]
    assert actions == ["api_key.create", "api_key.revoke"]


async def test_scopes_are_enforced(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    studio, workspace_id = owner
    await _seed_flow(admin_engine, workspace_id, "keys-scopes-flow")
    reader = await _mint(studio, scopes=["read:runs"])
    superset = await _mint(studio, scopes=["admin"])

    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as v1:
        read_headers = {"Authorization": f"Bearer {reader['key']}"}
        runs = await v1.get("/v1/runs", headers=read_headers)
        assert runs.status_code == 200, runs.text

        denied = await v1.get("/v1/flows", headers=read_headers)
        assert denied.status_code == 403, denied.text
        assert denied.json()["error"]["code"] == "forbidden"
        denied_run = await v1.post(f"/v1/flows/{uuid.uuid4()}/run", headers=read_headers)
        assert denied_run.status_code == 403, denied_run.text

        # `admin` is the superset scope: it passes every declaration.
        admin_headers = {"Authorization": f"Bearer {superset['key']}"}
        flows = await v1.get("/v1/flows", headers=admin_headers)
        assert flows.status_code == 200, flows.text


async def test_key_creation_rejects_bad_scopes(owner: tuple[httpx.AsyncClient, str]) -> None:
    studio, _ = owner
    for scopes in (["bogus"], [], ["read:runs", "bogus"]):
        response = await studio.post(
            "/api/keys", json={"name": "bad", "scopes": scopes}, headers=CSRF
        )
        assert response.status_code == 422, f"{scopes}: {response.text}"
        assert response.json()["error"]["code"] == "validation_error"
