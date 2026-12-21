"""Batch 2 /  (regression net): id-addressed studio handlers must not leak a
row across workspaces. A resource created in workspace A is invisible to a
workspace-B session — GET/PATCH/DELETE by A's id all return **404** (not 200,
not a 403 that would confirm the row exists).

The app runs against the `tamtree_app` runtime engine (the `app_engine` fixture),
so Row-Level Security is the enforcing layer — this is the test that would catch
a handler that forgets its `set_config` scope once RLS is the sole backstop.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import api_memory_backing, install_memory_store

CSRF = {"X-Tamtree-Client": "studio"}

# Each entry: the collection route, a minimal create body, the id-addressed verbs
# to probe cross-tenant, and (for the positive control) the list route. "get" and
# "patch" are omitted where the handler has no such id-route.
RESOURCES = [
    {
        "name": "personas",
        "create": "/api/personas",
        "body": {"name": "A persona", "content_md": "secret A"},
        "verbs": {"patch": {"content_md": "hacked"}, "delete": None},  # no GET-by-id route
        "list": "/api/personas",
    },
    {
        "name": "policies",
        "create": "/api/policies",
        "body": {"name": "A policy", "content_md": "secret A", "enforcement": "mandatory"},
        "verbs": {"patch": {"enforcement": "advisory"}, "delete": None},  # no GET-by-id route
        "list": "/api/policies",
    },
    {
        "name": "agents",
        "create": "/api/agents",
        "body": {"name": "A agent"},
        "verbs": {"get": None, "patch": {"name": "hacked"}, "delete": None},
        "list": "/api/agents",
    },
    {
        "name": "knowledge-bases",
        "create": "/api/knowledge-bases",
        "body": {"name": "A kb"},
        "verbs": {"get": None, "patch": {"name": "hacked"}, "delete": None},
        "list": "/api/knowledge-bases",
    },
    {
        "name": "eval-suites",
        "create": "/api/eval-suites",
        "body": {"name": "A suite"},
        "verbs": {"get": None, "patch": {"name": "hacked"}, "delete": None},
        "list": "/api/eval-suites",
    },
    {
        "name": "projects",
        "create": "/api/projects",
        "body": {"name": "A project"},
        "verbs": {"patch": {"name": "hacked"}, "delete": None},
        "list": "/api/projects",
    },
    {
        "name": "folders",
        "create": "/api/folders",
        "body": {"name": "A folder"},
        "verbs": {"patch": {"name": "hacked"}, "delete": None},
        "list": "/api/folders",
    },
    {
        "name": "tags",
        "create": "/api/tags",
        "body": {"name": "atag"},
        "verbs": {"delete": None},
        "list": "/api/tags",
    },
]


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    # KB create validates its vector store against the registry; agents validate
    # their attachments — so discover plugins and register the pgvector default.
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="batch2-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    """Register a fresh user — each registration mints its own workspace — and
    return an authenticated client plus the user's email (to find its ws id)."""
    email = f"iso-{uuid.uuid4().hex[:10]}@example.com"
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={"name": "Iso Tester", "email": email, "password": "correct horse ok"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return client, email


@pytest.fixture
async def tenants(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, httpx.AsyncClient]]:
    client_a, _ = await _register(ws_app)
    client_b, _ = await _register(ws_app)
    try:
        yield client_a, client_b
    finally:
        await client_a.aclose()
        await client_b.aclose()


@pytest.mark.parametrize("res", RESOURCES, ids=lambda r: r["name"])
async def test_cross_tenant_id_addressed_handler_returns_404(
    tenants: tuple[httpx.AsyncClient, httpx.AsyncClient], res: dict[str, Any]
) -> None:
    client_a, client_b = tenants

    body = dict(res["body"])
    if res["name"] == "knowledge-bases":
        # A KB names its store; the connection is client A's own.
        body.update(await api_memory_backing(client_a))
    created = await client_a.post(res["create"], json=body, headers=CSRF)
    assert created.status_code == 201, created.text
    rid = created.json()["id"]
    item = f"{res['create']}/{rid}"

    # Workspace B must not see, modify, or delete A's row — 404, never 200/403.
    if "get" in res["verbs"]:
        r = await client_b.get(item)
        assert r.status_code == 404, f"GET leaked {res['name']}: {r.status_code} {r.text}"
    if "patch" in res["verbs"]:
        r = await client_b.patch(item, json=res["verbs"]["patch"], headers=CSRF)
        assert r.status_code == 404, f"PATCH leaked {res['name']}: {r.status_code} {r.text}"
    r = await client_b.delete(item, headers=CSRF)
    assert r.status_code == 404, f"DELETE leaked {res['name']}: {r.status_code} {r.text}"

    # Positive control: A still sees its own row — the row really existed, so the
    # 404s above are isolation, not a create that silently failed.
    listed = await client_a.get(res["list"])
    assert listed.status_code == 200, listed.text
    assert any(item_["id"] == rid for item_ in listed.json()["items"])


async def test_cross_tenant_memory_is_isolated(
    tenants: tuple[httpx.AsyncClient, httpx.AsyncClient], admin_engine: AsyncEngine
) -> None:
    # agent_memories has no create API (the worker extracts them), so seed one in
    # workspace A directly, then assert B cannot reach it by id.
    client_a, client_b = tenants
    whoami = await client_a.get("/api/auth/me")
    assert whoami.status_code == 200, whoami.text
    ws_a = whoami.json()["workspace_id"]

    memory_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO agent_memories (id, workspace_id, scope, scope_key, text) "
                "VALUES (:id, :ws, 'workspace', 'global', :t)"
            ),
            {"id": memory_id, "ws": ws_a, "t": "secret A memory"},
        )

    assert (await client_b.get(f"/api/memories/{memory_id}")).status_code == 404
    patched = await client_b.patch(
        f"/api/memories/{memory_id}", json={"text": "hacked"}, headers=CSRF
    )
    assert patched.status_code == 404
    assert (await client_b.delete(f"/api/memories/{memory_id}", headers=CSRF)).status_code == 404

    # A can read its own memory.
    a_get = await client_a.get(f"/api/memories/{memory_id}")
    assert a_get.status_code == 200, a_get.text
