"""End-user identity API tests — get-or-create resolution is idempotent,
merge re-points every FK (identities + scope=user memories) onto the survivor
and deletes the source, self-merge is rejected, and RLS keeps one workspace's
end users invisible to another."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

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

from ._paging import walk_pages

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
            "name": "EU Tester",
            "email": f"eu-{uuid.uuid4().hex[:10]}@example.com",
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


async def _resolve(
    api: httpx.AsyncClient, channel: str, external_id: str, **extra: str
) -> dict[str, Any]:
    resp = await api.post(
        "/api/end-users",
        json={"channel": channel, "external_id": external_id, **extra},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    data: dict[str, Any] = resp.json()
    return data


async def test_resolve_is_idempotent(api: httpx.AsyncClient) -> None:
    first = await _resolve(api, "widget", "visitor-1", display_name="Ada")
    second = await _resolve(api, "widget", "visitor-1")
    assert first["id"] == second["id"]
    assert first["display_name"] == "Ada"
    assert first["identities"] == [{"channel": "widget", "external_id": "visitor-1"}]
    assert first["conversation_count"] == 0


async def test_list_and_get(api: httpx.AsyncClient) -> None:
    created = await _resolve(api, "email", "ada@example.com")
    listed = await api.get("/api/end-users")
    assert listed.status_code == 200
    assert any(item["id"] == created["id"] for item in listed.json()["items"])

    got = await api.get(f"/api/end-users/{created['id']}")
    assert got.status_code == 200
    assert got.json()["identities"] == [{"channel": "email", "external_id": "ada@example.com"}]


async def test_get_unknown_is_404(api: httpx.AsyncClient) -> None:
    resp = await api.get(f"/api/end-users/{uuid.uuid4()}")
    assert resp.status_code == 404


async def test_merge_repoints_and_deletes_source(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    target = await _resolve(api, "email", "ada@example.com")
    source = await _resolve(api, "widget", "visitor-9")

    # A durable memory keyed to the source end user (as the extraction step writes).
    async with admin_engine.begin() as conn:
        workspace_id = str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": source["id"]},
                )
            ).scalar_one()
        )
        await conn.execute(
            text(
                "INSERT INTO agent_memories (workspace_id, scope, scope_key, text)"
                " VALUES (:ws, 'user', :key, 'prefers email over phone')"
            ),
            {"ws": workspace_id, "key": source["id"]},
        )
        # An API-triggered run keyed to the source end user.
        flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4())
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": flow_id, "ws": workspace_id, "name": f"merge-{flow_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, trigger_type, end_user_id)"
                " VALUES (:id, :ws, :flow, 'api', :eu)"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id, "eu": source["id"]},
        )

    merged = await api.post(
        f"/api/end-users/{target['id']}/merge",
        json={"source_id": source["id"]},
        headers=CSRF,
    )
    assert merged.status_code == 200, merged.text
    body = merged.json()
    assert body["id"] == target["id"]
    # Both identities now hang off the survivor.
    assert sorted((i["channel"], i["external_id"]) for i in body["identities"]) == [
        ("email", "ada@example.com"),
        ("widget", "visitor-9"),
    ]
    # Source end user is gone.
    assert (await api.get(f"/api/end-users/{source['id']}")).status_code == 404
    # The memory re-keyed onto the survivor.
    async with admin_engine.begin() as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT scope_key FROM agent_memories"
                        " WHERE scope = 'user' AND workspace_id = :ws"
                    ),
                    {"ws": workspace_id},
                )
            )
            .scalars()
            .all()
        )
    assert list(rows) == [target["id"]]
    # ...and so did the run, rather than being nulled by the source's delete.
    async with admin_engine.begin() as conn:
        run_end_user = (
            await conn.execute(text("SELECT end_user_id FROM runs WHERE id = :id"), {"id": run_id})
        ).scalar_one()
    assert str(run_end_user) == target["id"]


async def test_merge_into_self_rejected(api: httpx.AsyncClient) -> None:
    eu = await _resolve(api, "widget", "v-self")
    resp = await api.post(
        f"/api/end-users/{eu['id']}/merge",
        json={"source_id": eu["id"]},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text


async def test_cross_tenant_isolation(ws_app: FastAPI) -> None:
    client_a = await _register(ws_app)
    client_b = await _register(ws_app)
    try:
        eu_a = await _resolve(client_a, "widget", "shared-id")
        # B's own resolve of the same external id gets a DISTINCT identity (its
        # workspace is a separate namespace) and cannot see A's row.
        eu_b = await _resolve(client_b, "widget", "shared-id")
        assert eu_a["id"] != eu_b["id"]
        assert (await client_b.get(f"/api/end-users/{eu_a['id']}")).status_code == 404
        # B cannot merge A's end user into its own.
        merge = await client_b.post(
            f"/api/end-users/{eu_b['id']}/merge",
            json={"source_id": eu_a["id"]},
            headers=CSRF,
        )
        assert merge.status_code == 404, merge.text
    finally:
        await client_a.aclose()
        await client_b.aclose()


async def test_end_user_list_pages_newest_first(api: httpx.AsyncClient) -> None:
    """`limit` + `cursor` page the list in its unpaged order."""
    for i in range(5):
        await _resolve(api, "widget", f"paged-{i}")
    every = [item["id"] for item in (await api.get("/api/end-users")).json()["items"]]
    assert len(every) >= 5
    assert await walk_pages(api, "/api/end-users") == every
