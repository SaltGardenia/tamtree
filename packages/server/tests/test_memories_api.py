"""Memory inspection API tests — list/filter, get, edit (text re-embed →
text-only when no profile is configured; metadata-only leaves the embedding),
delete, 404s, and RLS keeping one workspace's memories invisible to another."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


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
        auth=AuthDeps(db=app_engine, jwt_secret="p6-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Mem Tester",
            "email": f"mem-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app)
    yield client
    await client.aclose()


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    """The caller's workspace id, via an end user it resolves (same trick the
    end-users tests use to reach the tenant from the outside)."""
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"v-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )


async def _seed(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    scope: str,
    scope_key: str,
    body: str,
    embedding: str | None = None,
) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text(
                        "INSERT INTO agent_memories"
                        " (workspace_id, scope, scope_key, text, embedding, embed_profile)"
                        " VALUES (:ws, :scope, :key, :text, CAST(:emb AS vector), :prof)"
                        " RETURNING id"
                    ),
                    {
                        "ws": workspace_id,
                        "scope": scope,
                        "key": scope_key,
                        "text": body,
                        "emb": embedding,
                        "prof": "seed-profile" if embedding else "",
                    },
                )
            ).scalar_one()
        )


async def test_list_filter_and_get(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    ws = await _workspace_id(api, admin_engine)
    a = await _seed(admin_engine, ws, scope="user", scope_key="alice", body="likes email")
    await _seed(admin_engine, ws, scope="user", scope_key="bob", body="likes phone")

    listed = await api.get("/api/memories")
    assert listed.status_code == 200
    assert {m["id"] for m in listed.json()["items"]} >= {a}

    by_key = await api.get("/api/memories", params={"scope_key": "alice"})
    assert [m["id"] for m in by_key.json()["items"]] == [a]

    by_q = await api.get("/api/memories", params={"q": "phone"})
    assert [m["text"] for m in by_q.json()["items"]] == ["likes phone"]

    got = await api.get(f"/api/memories/{a}")
    assert got.status_code == 200
    assert got.json()["scope_key"] == "alice"
    assert got.json()["has_embedding"] is False


async def test_edit_metadata_keeps_embedding(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    mem = await _seed(
        admin_engine, ws, scope="user", scope_key="alice", body="fact", embedding="[0.1,0.2,0.3]"
    )
    resp = await api.patch(
        f"/api/memories/{mem}", json={"metadata": {"note": "verified"}}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["metadata"] == {"note": "verified"}
    assert resp.json()["has_embedding"] is True  # metadata-only edit left the vector alone
    assert resp.json()["text"] == "fact"


async def test_edit_text_reembeds_text_only_without_profile(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    mem = await _seed(
        admin_engine, ws, scope="user", scope_key="alice", body="old", embedding="[0.1,0.2,0.3]"
    )
    resp = await api.patch(f"/api/memories/{mem}", json={"text": "new fact"}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    # No model profile configured in the test app ⇒ honest text-only degrade:
    # the text changes and the stale vector is dropped rather than kept.
    assert resp.json()["text"] == "new fact"
    assert resp.json()["has_embedding"] is False
    assert resp.json()["embed_profile"] == ""


async def test_delete(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    ws = await _workspace_id(api, admin_engine)
    mem = await _seed(admin_engine, ws, scope="user", scope_key="alice", body="gone soon")
    assert (await api.delete(f"/api/memories/{mem}", headers=CSRF)).status_code == 204
    assert (await api.get(f"/api/memories/{mem}")).status_code == 404


async def test_get_unknown_is_404(api: httpx.AsyncClient) -> None:
    assert (await api.get(f"/api/memories/{uuid.uuid4()}")).status_code == 404


async def test_cross_tenant_isolation(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    client_a = await _register(ws_app)
    client_b = await _register(ws_app)
    try:
        ws_a = await _workspace_id(client_a, admin_engine)
        mem = await _seed(admin_engine, ws_a, scope="user", scope_key="alice", body="secret")
        # B cannot see or address A's memory.
        assert (await client_b.get(f"/api/memories/{mem}")).status_code == 404
        listed_b = await client_b.get("/api/memories")
        assert all(m["id"] != mem for m in listed_b.json()["items"])
        assert (await client_b.delete(f"/api/memories/{mem}", headers=CSRF)).status_code == 404
    finally:
        await client_a.aclose()
        await client_b.aclose()
