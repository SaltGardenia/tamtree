"""Studio widget builder API `/api/widgets`: CRUD, the crew-flow
requirement, origin normalization, and RLS isolation between workspaces."""

import json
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
        auth=AuthDeps(db=app_engine, jwt_secret="widgets-api-secret-0123456789abcd"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Widget Tester",
            "email": f"w-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _register(ws_app)
    yield client, workspace_id
    await client.aclose()


async def _make_flow(engine: AsyncEngine, workspace_id: str, flow_type: str) -> str:
    """Insert a flow directly in the session's workspace (the studio flow
    editor is out of scope here — we only need a target for the widget)."""
    flow_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " draft_definition) VALUES (:id, :ws, :name, :type, 'tq-crew', CAST(:d AS jsonb))"
            ),
            {
                "id": flow_id,
                "ws": workspace_id,
                "name": f"{flow_type}-flow",
                "type": flow_type,
                "d": json.dumps({}),
            },
        )
    return flow_id


async def test_crud_round_trip(api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine) -> None:
    client, workspace_id = api
    flow_id = await _make_flow(app_engine, workspace_id, "crew")

    created = await client.post(
        "/api/widgets",
        json={
            "name": "Support",
            "flow_id": flow_id,
            "allowed_origins": ["https://a.example.com/", "https://a.example.com"],
            "config": {"mode": "bubble"},
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    widget = created.json()
    assert widget["widget_type"] == "chat"
    # Trailing slash stripped + de-duplicated.
    assert widget["allowed_origins"] == ["https://a.example.com"]

    listed = await client.get("/api/widgets")
    assert listed.status_code == 200
    assert [w["id"] for w in listed.json()] == [widget["id"]]

    patched = await client.patch(
        f"/api/widgets/{widget['id']}",
        json={"name": "Renamed", "is_active": False, "rate_limit_rpm": 30},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["name"] == "Renamed"
    assert patched.json()["is_active"] is False
    assert patched.json()["rate_limit_rpm"] == 30

    deleted = await client.delete(f"/api/widgets/{widget['id']}", headers=CSRF)
    assert deleted.status_code == 204
    assert (await client.get(f"/api/widgets/{widget['id']}")).status_code == 404


async def test_create_requires_crew_flow(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    pipeline = await _make_flow(app_engine, workspace_id, "pipeline")
    resp = await client.post("/api/widgets", json={"name": "w", "flow_id": pipeline}, headers=CSRF)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "conflict"

    missing = await client.post(
        "/api/widgets", json={"name": "w", "flow_id": str(uuid.uuid4())}, headers=CSRF
    )
    assert missing.status_code == 404


async def test_bad_origin_rejected(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    flow_id = await _make_flow(app_engine, workspace_id, "crew")
    resp = await client.post(
        "/api/widgets",
        json={"name": "w", "flow_id": flow_id, "allowed_origins": ["not-an-origin"]},
        headers=CSRF,
    )
    assert resp.status_code == 422


@pytest.mark.parametrize(("profile", "status"), [("hosted", 422), ("self_host", 201)])
async def test_a_wildcard_origin_is_refused_on_hosted(
    api: tuple[httpx.AsyncClient, str],
    app_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    profile: str,
    status: int,
) -> None:
    """`*` lets any site spend the workspace's runs; hosted refuses it."""
    monkeypatch.setenv("TAMTREE_DEPLOYMENT_PROFILE", profile)
    client, workspace_id = api
    flow_id = await _make_flow(app_engine, workspace_id, "crew")
    resp = await client.post(
        "/api/widgets",
        json={"name": "w", "flow_id": flow_id, "allowed_origins": ["*"]},
        headers=CSRF,
    )
    assert resp.status_code == status, resp.text


async def test_rls_isolation(ws_app: FastAPI, app_engine: AsyncEngine) -> None:
    client_a, ws_a = await _register(ws_app)
    try:
        flow_a = await _make_flow(app_engine, ws_a, "crew")
        created = await client_a.post(
            "/api/widgets", json={"name": "A", "flow_id": flow_a}, headers=CSRF
        )
        widget_id = created.json()["id"]

        client_b, _ = await _register(ws_app)
        try:
            assert (await client_b.get("/api/widgets")).json() == []
            assert (await client_b.get(f"/api/widgets/{widget_id}")).status_code == 404
        finally:
            await client_b.aclose()
    finally:
        await client_a.aclose()
