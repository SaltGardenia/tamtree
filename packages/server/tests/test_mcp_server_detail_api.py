"""Tests: `GET /api/mcp-servers/{id}`, `PATCH .../{id}` (the
detail page's editable description), and `GET /api/mcp-servers/rollup` (one
batched call for the listing — mirrors `test_agent_rollup_api.py`).

The rollup's `calls`/`calls_by_day`/`last_call_at` fields rest on the
spike verdict (2026-08-01, GREEN): `run_events.payload->>
'target'` is the tool's id verbatim for every `act_type='tool'` act event.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)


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
        auth=AuthDeps(db=app_engine, jwt_secret="mcp-detail-test-secret-0123456"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Detail Tester",
            "email": f"mcpd-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


async def _login_editor(
    app: FastAPI, admin_engine: AsyncEngine, workspace_id: str
) -> httpx.AsyncClient:
    email = f"editor-{uuid.uuid4().hex[:10]}@example.com"
    password = "editor pass long enough"
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Detail Editor') RETURNING id"
                ),
                {"email": email, "hash": _TEST_HASHER.hash(password)},
            )
        ).one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'editor')"
            ),
            {"ws": workspace_id, "user": str(row.id)},
        )
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    login = await client.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
    )
    assert login.status_code == 200, login.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _register(ws_app)
    yield client, workspace_id
    await client.aclose()


async def _seed_server(
    admin_engine: AsyncEngine, workspace_id: str, *, status: str = "healthy", name: str = "Fixture"
) -> str:
    server_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO mcp_servers (id, workspace_id, name, url, status, last_sync_at)"
                " VALUES (:id, :ws, :name, 'https://fixture.test/mcp',"
                " CAST(:status AS mcp_server_status),"
                " CASE WHEN CAST(:status AS mcp_server_status) != 'healthy'"
                "   THEN NULL ELSE now() END)"
            ),
            {"id": server_id, "ws": workspace_id, "name": name, "status": status},
        )
    return server_id


async def _seed_tool(
    admin_engine: AsyncEngine,
    workspace_id: str,
    server_id: str,
    *,
    name: str = "echo",
    side_effecting: bool = True,
    review_status: str = "approved",
) -> str:
    tool_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tools ("
                " id, workspace_id, name, description, kind, mcp_server_id,"
                " mcp_tool_name, side_effecting, review_status"
                ") VALUES ("
                " :id, :ws, :name, '', 'mcp_external', :server_id,"
                " :name, :side_effecting, CAST(:review_status AS tool_review_status)"
                ")"
            ),
            {
                "id": tool_id,
                "ws": workspace_id,
                "name": name,
                "server_id": server_id,
                "side_effecting": side_effecting,
                "review_status": review_status,
            },
        )
    return tool_id


async def _seed_agent_using(
    admin_engine: AsyncEngine, workspace_id: str, tool_id: str, *, name: str = "Support agent"
) -> str:
    """An agent whose active version attaches `tool_id` (for `agents_using`)."""
    agent_id = str(uuid.uuid4())
    version_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": agent_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version)"
                " VALUES (:id, :ws, :agent, 1)"
            ),
            {"id": version_id, "ws": workspace_id, "agent": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :v WHERE id = :id"),
            {"v": version_id, "id": agent_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_tools (id, workspace_id, agent_version_id, tool_id)"
                " VALUES (:id, :ws, :version, :tool)"
            ),
            {"id": str(uuid.uuid4()), "ws": workspace_id, "version": version_id, "tool": tool_id},
        )
    return agent_id


async def _seed_act_event(
    admin_engine: AsyncEngine, workspace_id: str, *, target: str, act_type: str = "tool"
) -> None:
    payload = {
        "event": "act",
        "run_id": str(uuid.uuid4()),
        "seq": 1,
        "ts": "2026-08-01T00:00:00Z",
        "iteration": 1,
        "act_type": act_type,
        "target": target,
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                " VALUES (:ws, :run_id, :seq, 'act', CAST(:payload AS jsonb))"
            ),
            {
                "ws": workspace_id,
                "run_id": payload["run_id"],
                "seq": 1,
                "payload": json.dumps(payload),
            },
        )


# -- GET /api/mcp-servers/{id} ------------------------------------------------


async def test_get_server_not_found(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.get(f"/api/mcp-servers/{uuid.uuid4()}")
    assert resp.status_code == 404


async def test_get_server_returns_description(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    resp = await client.get(f"/api/mcp-servers/{server_id}")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["id"] == server_id
    assert body["description"] == ""  # NOT NULL DEFAULT '', never null


async def test_get_server_wrong_workspace_404s(
    api: tuple[httpx.AsyncClient, str], ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """RLS-scoped: a server id from another workspace 404s, not 200 with
    someone else's data."""
    _, other_ws = await _register(ws_app)
    other_server = await _seed_server(admin_engine, other_ws)
    client, _ = api
    resp = await client.get(f"/api/mcp-servers/{other_server}")
    assert resp.status_code == 404


# -- PATCH /api/mcp-servers/{id} ----------------------------------------------


async def test_patch_description_happy_path(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    resp = await client.patch(
        f"/api/mcp-servers/{server_id}",
        json={"description": "Reads and writes tickets."},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["description"] == "Reads and writes tickets."

    refetched = await client.get(f"/api/mcp-servers/{server_id}")
    assert refetched.json()["description"] == "Reads and writes tickets."


async def test_patch_description_not_found(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.patch(
        f"/api/mcp-servers/{uuid.uuid4()}", json={"description": "x"}, headers=CSRF
    )
    assert resp.status_code == 404


async def test_patch_description_too_long_rejected(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    resp = await client.patch(
        f"/api/mcp-servers/{server_id}", json={"description": "x" * 501}, headers=CSRF
    )
    assert resp.status_code == 422


async def test_patch_description_forbidden_for_editor(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """Editing the description is an admin action, same footing as
    every other MCP-server mutation — an editor is refused."""
    owner, workspace_id = await _register(ws_app)
    try:
        server_id = await _seed_server(admin_engine, workspace_id)
        editor = await _login_editor(ws_app, admin_engine, workspace_id)
        try:
            resp = await editor.patch(
                f"/api/mcp-servers/{server_id}", json={"description": "nope"}, headers=CSRF
            )
            assert resp.status_code == 403
        finally:
            await editor.aclose()
    finally:
        await owner.aclose()


# -- GET /api/mcp-servers/{id}/usage -------------------------------------------


async def test_usage_empty_when_no_agent_attaches_a_tool(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    await _seed_tool(admin_engine, workspace_id, server_id)

    resp = await client.get(f"/api/mcp-servers/{server_id}/usage")
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


async def test_usage_lists_agents_by_active_version(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    tool_id = await _seed_tool(admin_engine, workspace_id, server_id)
    agent_a = await _seed_agent_using(admin_engine, workspace_id, tool_id, name="Agent A")
    agent_b = await _seed_agent_using(admin_engine, workspace_id, tool_id, name="Agent B")

    resp = await client.get(f"/api/mcp-servers/{server_id}/usage")
    assert resp.status_code == 200, resp.text
    items = {i["agent_id"]: i["name"] for i in resp.json()["items"]}
    assert items == {agent_a: "Agent A", agent_b: "Agent B"}


async def test_usage_rls_isolates_across_workspaces(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    alice, alice_ws = await _register(ws_app)
    bob, bob_ws = await _register(ws_app)
    try:
        alice_server = await _seed_server(admin_engine, alice_ws)
        alice_tool = await _seed_tool(admin_engine, alice_ws, alice_server)
        await _seed_agent_using(admin_engine, alice_ws, alice_tool, name="Alice's agent")

        bob_resp = await bob.get(f"/api/mcp-servers/{alice_server}/usage")
        assert bob_resp.status_code == 200, bob_resp.text
        assert bob_resp.json()["items"] == []
    finally:
        await alice.aclose()
        await bob.aclose()

    assert alice_ws != bob_ws


# -- GET /api/mcp-servers/rollup ----------------------------------------------


async def test_rollup_empty_workspace(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.get("/api/mcp-servers/rollup")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["window_days"] == 7
    assert body["items"] == []
    assert body["totals"] == {
        "servers_total": 0,
        "servers_healthy": 0,
        "servers_attention": 0,
        "tools_total": 0,
        "needs_review_total": 0,
        "calls": 0,
    }


async def test_rollup_tool_and_review_counts(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    await _seed_tool(admin_engine, workspace_id, server_id, name="read", side_effecting=False)
    await _seed_tool(admin_engine, workspace_id, server_id, name="write", side_effecting=True)
    await _seed_tool(
        admin_engine,
        workspace_id,
        server_id,
        name="drifted",
        review_status="pending_review",
    )

    resp = await client.get("/api/mcp-servers/rollup")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    item = {i["server_id"]: i for i in body["items"]}[server_id]
    assert item["tool_count"] == 3
    assert item["side_effecting_count"] == 2  # write + drifted (default true)
    assert item["needs_review_count"] == 1
    assert body["totals"]["tools_total"] == 3
    assert body["totals"]["needs_review_total"] == 1


async def test_rollup_server_with_no_tools_still_gets_a_row(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id, status="error")

    resp = await client.get("/api/mcp-servers/rollup")
    item = {i["server_id"]: i for i in resp.json()["items"]}[server_id]
    assert item["tool_count"] == 0
    assert item["agents_using"] == 0
    assert item["calls"] == 0
    assert item["calls_by_day"] == [0] * 7
    assert item["last_call_at"] is None
    assert resp.json()["totals"]["servers_attention"] == 1
    assert resp.json()["totals"]["servers_healthy"] == 0


async def test_rollup_agents_using(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    tool_id = await _seed_tool(admin_engine, workspace_id, server_id)
    await _seed_agent_using(admin_engine, workspace_id, tool_id, name="Agent A")
    await _seed_agent_using(admin_engine, workspace_id, tool_id, name="Agent B")

    resp = await client.get("/api/mcp-servers/rollup")
    item = {i["server_id"]: i for i in resp.json()["items"]}[server_id]
    assert item["agents_using"] == 2


async def test_rollup_calls_join_on_tool_id(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The spike's central claim: `act.target` is the tool's id, so this
    join needs no name matching."""
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id)
    tool_id = await _seed_tool(admin_engine, workspace_id, server_id)
    await _seed_act_event(admin_engine, workspace_id, target=tool_id)
    await _seed_act_event(admin_engine, workspace_id, target=tool_id)
    # A delegate act (crew handoff) must never be attributed to a server.
    await _seed_act_event(admin_engine, workspace_id, target="researcher", act_type="delegate")
    # A hallucinated/unknown tool name (non-uuid target) must not 500 the
    # whole rollup query.
    await _seed_act_event(admin_engine, workspace_id, target="not-a-real-tool")

    resp = await client.get("/api/mcp-servers/rollup")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    item = {i["server_id"]: i for i in body["items"]}[server_id]
    assert item["calls"] == 2
    assert item["last_call_at"] is not None
    assert len(item["calls_by_day"]) == 7
    assert sum(item["calls_by_day"]) == 2
    assert item["calls_by_day"][-1] == 2  # seeded "now" -> today's bucket
    assert body["totals"]["calls"] == 2


async def test_rollup_days_clamped(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    assert (await client.get("/api/mcp-servers/rollup?days=0")).status_code == 422
    assert (await client.get("/api/mcp-servers/rollup?days=91")).status_code == 422
    ok = await client.get("/api/mcp-servers/rollup?days=1")
    assert ok.status_code == 200, ok.text
    assert ok.json()["window_days"] == 1


async def test_rollup_rls_isolates_across_workspaces(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    alice, alice_ws = await _register(ws_app)
    bob, bob_ws = await _register(ws_app)
    try:
        alice_server = await _seed_server(admin_engine, alice_ws, name="Alice's server")
        await _seed_tool(admin_engine, alice_ws, alice_server)

        bob_resp = await bob.get("/api/mcp-servers/rollup")
        assert bob_resp.status_code == 200, bob_resp.text
        bob_body = bob_resp.json()
        assert bob_body["items"] == []
        assert bob_body["totals"]["servers_total"] == 0

        alice_resp = await alice.get("/api/mcp-servers/rollup")
        assert alice_resp.status_code == 200, alice_resp.text
        alice_items = {i["server_id"] for i in alice_resp.json()["items"]}
        assert alice_items == {alice_server}
    finally:
        await alice.aclose()
        await bob.aclose()

    assert alice_ws != bob_ws
