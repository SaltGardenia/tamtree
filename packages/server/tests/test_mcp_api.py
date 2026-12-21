"""MCP studio API + idempotency store tests + `/v1/mcp` auth."""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.tools import ToolResult
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps, generate_api_key
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.mcp.server import mcp_lifespan
from tamtree_server.platform.app import create_app
from tamtree_server.platform.idempotency import PostgresIdempotencyStore
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x01" * 32
PUBLIC_URL = "http://test.local"


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def tools_app(
    crypto: EnvelopeCrypto, app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="mcp-test-secret-0123456789abcd"),
        cors_origin=PUBLIC_URL,
    )


async def _seed_echo_tool(conn: Any, *, workspace_id: str, server_id: str, url: str) -> None:
    await conn.execute(
        text(
            "INSERT INTO tools ("
            " id, workspace_id, name, description, kind, mcp_server_id,"
            " mcp_tool_name, side_effecting, endpoint, entrypoint, review_status"
            ") VALUES ("
            " :id, :workspace_id, 'echo', 'Echo tool', 'mcp_external', :server_id,"
            " 'echo', false, :url, 'echo', 'approved'"
            ")"
        ),
        {"id": str(uuid7()), "workspace_id": workspace_id, "server_id": server_id, "url": url},
    )


@pytest.fixture
async def api(
    tools_app: FastAPI, app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    import tamtree_server.tools.api as tools_api

    async def _sync(
        conn: Any,
        *,
        workspace_id: str,
        server_id: str,
        url: str,
        **kwargs: Any,
    ) -> dict[str, int]:
        del kwargs
        await _seed_echo_tool(conn, workspace_id=workspace_id, server_id=server_id, url=url)
        await conn.execute(
            text(
                "UPDATE mcp_servers SET status = 'healthy',"
                " last_sync_at = now(), updated_at = now()"
                " WHERE id = :id"
            ),
            {"id": server_id},
        )
        return {"created": 1, "updated": 0, "pending_review": 0, "total": 1}

    monkeypatch.setattr(tools_api, "sync_mcp_server", _sync)
    transport = httpx.ASGITransport(app=tools_app)
    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http:
        reg = await http.post(
            "/api/auth/register",
            json={
                "name": "MCP Tester",
                "email": f"mcp-{uuid.uuid4().hex[:10]}@example.com",
                "password": "long-enough-password",
            },
            headers=CSRF,
        )
        reg.raise_for_status()
        workspace_id = reg.json()["workspace_id"]
        tools_app.state.v1.workspace_id = workspace_id
        yield http, workspace_id


@pytest.mark.asyncio
async def test_register_mcp_server_rejects_http(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    response = await client.post(
        "/api/mcp-servers",
        json={"name": "Bad", "url": "http://insecure.test/mcp"},
        headers=CSRF,
    )
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_register_and_list_mcp_tools(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await client.post(
        "/api/mcp-servers",
        json={"name": "Fixture", "url": "https://fixture.test/mcp"},
        headers=CSRF,
    )
    created.raise_for_status()
    body = created.json()
    assert body["status"] == "healthy"
    tools = (await client.get("/api/tools")).json()["items"]
    assert any(item["name"] == "echo" for item in tools)


# -- MCP server auth: api-key / bearer / oauth2 -------------------


def _capture_sync(monkeypatch: pytest.MonkeyPatch, captured: dict[str, Any]) -> None:
    """Replace sync_mcp_server with a fake that records the auth headers it was
    handed (and marks the server healthy), without hitting a real MCP server."""
    import tamtree_server.tools.api as tools_api

    async def _sync(
        conn: Any,
        *,
        workspace_id: str,
        server_id: str,
        url: str,
        headers: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> dict[str, int]:
        del workspace_id, url, kwargs
        captured["called"] = True
        captured["headers"] = headers
        await conn.execute(
            text(
                "UPDATE mcp_servers SET status = 'healthy', last_sync_at = now(),"
                " updated_at = now() WHERE id = :id"
            ),
            {"id": server_id},
        )
        return {"created": 0, "updated": 0, "pending_review": 0, "total": 0}

    monkeypatch.setattr(tools_api, "sync_mcp_server", _sync)


@pytest.mark.asyncio
async def test_register_api_key_server_injects_header(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = api
    captured: dict[str, Any] = {}
    _capture_sync(monkeypatch, captured)
    resp = await client.post(
        "/api/mcp-servers",
        json={
            "name": "Private CRM",
            "url": "https://mcp.example.com/mcp",
            "auth_type": "api_key",
            "auth": {"api_key": "sek-123", "header_name": "X-API-Key"},
        },
        headers=CSRF,
    )
    resp.raise_for_status()
    body = resp.json()
    assert body["auth_type"] == "api_key"
    assert body["credential_id"]
    assert body["authorize_url"] is None
    assert captured["headers"] == {"X-API-Key": "sek-123"}
    assert "sek-123" not in resp.text  # secret never echoed
    servers = (await client.get("/api/mcp-servers")).json()["items"]
    assert any(server["auth_type"] == "api_key" for server in servers)


@pytest.mark.asyncio
async def test_register_bearer_server_injects_header(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = api
    captured: dict[str, Any] = {}
    _capture_sync(monkeypatch, captured)
    resp = await client.post(
        "/api/mcp-servers",
        json={
            "name": "Bearer server",
            "url": "https://mcp.example.com/mcp",
            "auth_type": "bearer",
            "auth": {"token": "tok-abc"},
        },
        headers=CSRF,
    )
    resp.raise_for_status()
    assert captured["headers"] == {"Authorization": "Bearer tok-abc"}


@pytest.mark.asyncio
async def test_register_oauth2_server_defers_sync(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = api
    captured: dict[str, Any] = {}
    _capture_sync(monkeypatch, captured)
    resp = await client.post(
        "/api/mcp-servers",
        json={
            "name": "OAuth server",
            "url": "https://mcp.example.com/mcp",
            "auth_type": "oauth2",
            "auth": {
                "client_id": "cid",
                "client_secret": "csec",
                "authorize_url": "https://idp.example.com/authorize",
                "token_url": "https://idp.example.com/token",
            },
        },
        headers=CSRF,
    )
    resp.raise_for_status()
    body = resp.json()
    assert body["auth_type"] == "oauth2"
    assert body["credential_id"]
    assert body["authorize_url"] == f"/api/credentials/{body['credential_id']}/authorize"
    assert body["tool_count"] == 0
    assert "called" not in captured  # sync deferred until the OAuth flow completes
    assert "csec" not in resp.text


@pytest.mark.asyncio
async def test_register_oauth2_server_requires_https_authorize_url(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The studio sends the browser to this sign-in page, so it must be https."""
    client, _ = api
    _capture_sync(monkeypatch, {})
    resp = await client.post(
        "/api/mcp-servers",
        json={
            "name": "Hostile OAuth server",
            "url": "https://mcp.example.com/mcp",
            "auth_type": "oauth2",
            "auth": {
                "client_id": "cid",
                "client_secret": "csec",
                "authorize_url": "javascript:alert(1)",
                "token_url": "https://idp.example.com/token",
            },
        },
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "authorize_url" in resp.text


@pytest.mark.asyncio
async def test_register_missing_auth_field_rejected(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = api
    _capture_sync(monkeypatch, {})
    resp = await client.post(
        "/api/mcp-servers",
        json={
            "name": "Bad api key",
            "url": "https://mcp.example.com/mcp",
            "auth_type": "api_key",
            "auth": {},  # missing the required api_key field
        },
        headers=CSRF,
    )
    assert resp.status_code == 422


# -- tool detail / status filter / governance / Inspector ---------------------


class _FakeRuntime:
    """Records the execute() call so endpoint gating/idempotency can be asserted
    without hitting a real MCP server (the runtime itself is tested in
    packages/ai/tests/test_mcp.py)."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(
        self,
        tool: Any,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: Any,
    ) -> ToolResult:
        self.calls.append({"input": input, "idempotency_key": idempotency_key})
        return ToolResult(ok=True, output={"echoed": input}, error=None, duration_ms=1)


async def _seed_tool(
    engine: AsyncEngine,
    *,
    workspace_id: str,
    name: str,
    side_effecting: bool,
    review_status: str = "approved",
    description: str = "",
    mcp_server_id: str | None = None,
) -> str:
    tool_id = str(uuid7())
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO tools ("
                " id, workspace_id, name, description, kind, mcp_server_id, side_effecting,"
                " endpoint, entrypoint, input_schema, review_status"
                ") VALUES ("
                " :id, :ws, :name, :description, 'mcp_external', :server_id, :se,"
                " 'https://fixture.test/mcp',"
                ' :name, \'{"type": "object"}\'::jsonb, CAST(:rs AS tool_review_status)'
                ")"
            ),
            {
                "id": tool_id,
                "ws": workspace_id,
                "name": name,
                "description": description,
                "server_id": mcp_server_id,
                "se": side_effecting,
                "rs": review_status,
            },
        )
    return tool_id


@pytest.mark.asyncio
async def test_list_tools_status_filter(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    await _seed_tool(
        app_engine,
        workspace_id=workspace_id,
        name="drifted",
        side_effecting=True,
        review_status="pending_review",
    )
    approved = (await client.get("/api/tools")).json()["items"]
    assert all(item["name"] != "drifted" for item in approved)
    all_tools = (await client.get("/api/tools?status=all")).json()["items"]
    assert any(item["name"] == "drifted" for item in all_tools)
    pending = (await client.get("/api/tools?status=pending_review")).json()["items"]
    assert [item["name"] for item in pending] == ["drifted"]
    assert (await client.get("/api/tools?status=bogus")).status_code == 422


@pytest.mark.asyncio
async def test_list_tools_exposes_schema(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    await _seed_tool(app_engine, workspace_id=workspace_id, name="schematic", side_effecting=False)
    items = (await client.get("/api/tools")).json()["items"]
    tool = next(item for item in items if item["name"] == "schematic")
    assert tool["input_schema"] == {"type": "object"}
    assert tool["egress_allowlist"] == []


@pytest.mark.asyncio
async def test_list_tools_default_call_is_unchanged(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """The picker params are additive — a call with none of them returns
    every approved tool, name-ordered and unwindowed, exactly as before."""
    client, workspace_id = api
    for name in ("beta", "alpha", "gamma"):
        await _seed_tool(app_engine, workspace_id=workspace_id, name=name, side_effecting=False)
    body = (await client.get("/api/tools")).json()
    names = [item["name"] for item in body["items"]]
    assert names == sorted(names)
    assert {"alpha", "beta", "gamma"} <= set(names)
    # `total` mirrors the row count when nothing is windowed.
    assert body["total"] == len(body["items"])


@pytest.mark.asyncio
async def test_list_tools_search_matches_name_and_description(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """`q` is a case-insensitive substring over name **and** description,
    so "refund" finds `issue_credit` when only its description says so."""
    client, workspace_id = api
    await _seed_tool(
        app_engine, workspace_id=workspace_id, name="create_refund", side_effecting=True
    )
    await _seed_tool(
        app_engine,
        workspace_id=workspace_id,
        name="issue_credit",
        side_effecting=True,
        description="Refund a customer out of band.",
    )
    await _seed_tool(
        app_engine, workspace_id=workspace_id, name="lookup_order", side_effecting=False
    )

    matched = (await client.get("/api/tools?q=REFUND")).json()
    assert sorted(item["name"] for item in matched["items"]) == ["create_refund", "issue_credit"]
    assert matched["total"] == 2
    assert (await client.get("/api/tools?q=nothing-matches-this")).json()["items"] == []


@pytest.mark.asyncio
async def test_list_tools_windows_with_limit_offset_and_total(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """`total` is the match count *ignoring* the window — that number is what
    the picker's "showing the first N of M" copy reports."""
    client, workspace_id = api
    for index in range(5):
        await _seed_tool(
            app_engine, workspace_id=workspace_id, name=f"paged_{index}", side_effecting=False
        )
    first = (await client.get("/api/tools?q=paged_&limit=2")).json()
    assert [item["name"] for item in first["items"]] == ["paged_0", "paged_1"]
    assert first["total"] == 5

    second = (await client.get("/api/tools?q=paged_&limit=2&offset=2")).json()
    assert [item["name"] for item in second["items"]] == ["paged_2", "paged_3"]
    assert second["total"] == 5

    tail = (await client.get("/api/tools?q=paged_&limit=2&offset=4")).json()
    assert [item["name"] for item in tail["items"]] == ["paged_4"]
    assert tail["total"] == 5

    assert (await client.get("/api/tools?limit=0")).status_code == 422
    assert (await client.get("/api/tools?limit=201")).status_code == 422
    assert (await client.get("/api/tools?offset=-1")).status_code == 422


@pytest.mark.asyncio
async def test_list_tools_filters_by_mcp_server(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """The picker's browse mode expands one server at a time, so a server scope
    must be a server-side filter, not a client-side pass over everything."""
    client, workspace_id = api
    server_id = str(uuid7())
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO mcp_servers (id, workspace_id, name, url)"
                " VALUES (:id, :ws, 'Scoped', 'https://scoped.test/mcp')"
            ),
            {"id": server_id, "ws": workspace_id},
        )
    await _seed_tool(
        app_engine,
        workspace_id=workspace_id,
        name="scoped_tool",
        side_effecting=False,
        mcp_server_id=server_id,
    )
    await _seed_tool(app_engine, workspace_id=workspace_id, name="loose_tool", side_effecting=False)

    scoped = (await client.get(f"/api/tools?mcp_server_id={server_id}")).json()
    assert [item["name"] for item in scoped["items"]] == ["scoped_tool"]
    assert scoped["items"][0]["mcp_server_name"] == "Scoped"
    assert (await client.get("/api/tools?mcp_server_id=not-a-uuid")).status_code == 422

    # `none` is the picker's "Built-in" group: tools with no server behind them.
    # It has to be a server-side filter — filtering a capped page client-side
    # would show an empty group whenever that page is all MCP tools.
    built_in = (await client.get("/api/tools?mcp_server_id=none")).json()
    names = [item["name"] for item in built_in["items"]]
    assert "loose_tool" in names
    assert "scoped_tool" not in names
    assert all(item["mcp_server_id"] is None for item in built_in["items"])


@pytest.mark.asyncio
async def test_list_tools_bulk_get_by_ids(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """`ids` hydrates a known set in one call, as repeated params or CSV."""
    client, workspace_id = api
    wanted = await _seed_tool(
        app_engine, workspace_id=workspace_id, name="wanted", side_effecting=False
    )
    other = await _seed_tool(
        app_engine, workspace_id=workspace_id, name="other", side_effecting=False
    )
    await _seed_tool(app_engine, workspace_id=workspace_id, name="ignored", side_effecting=False)

    repeated = (await client.get(f"/api/tools?ids={wanted}&ids={other}")).json()
    assert sorted(item["name"] for item in repeated["items"]) == ["other", "wanted"]
    csv = (await client.get(f"/api/tools?ids={wanted},{other}")).json()
    assert sorted(item["name"] for item in csv["items"]) == ["other", "wanted"]
    assert (await client.get("/api/tools?ids=not-a-uuid")).status_code == 422


@pytest.mark.asyncio
async def test_list_tools_ids_cannot_reach_another_workspace(
    tools_app: FastAPI, api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """A bulk-hydration id from another tenant resolves to nothing (RLS) —
    never a leaked row and never a 403 that confirms the id exists."""
    client, _ = api
    transport = httpx.ASGITransport(app=tools_app)
    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as other:
        reg = await other.post(
            "/api/auth/register",
            json={
                "name": "Other Tenant",
                "email": f"other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "long-enough-password",
            },
            headers=CSRF,
        )
        reg.raise_for_status()
        foreign_workspace = reg.json()["workspace_id"]
    foreign_tool = await _seed_tool(
        app_engine, workspace_id=foreign_workspace, name="their_secret", side_effecting=False
    )

    leaked = (await client.get(f"/api/tools?ids={foreign_tool}&status=all")).json()
    assert leaked["items"] == []
    assert leaked["total"] == 0


@pytest.mark.asyncio
async def test_patch_tool_flips_risk(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    tool_id = await _seed_tool(
        app_engine, workspace_id=workspace_id, name="writer", side_effecting=True
    )
    resp = await client.patch(f"/api/tools/{tool_id}", json={"side_effecting": False}, headers=CSRF)
    resp.raise_for_status()
    assert resp.json()["side_effecting"] is False
    # Persisted (and reflected in the approved list projection).
    tool = next(
        item for item in (await client.get("/api/tools")).json()["items"] if item["id"] == tool_id
    )
    assert tool["side_effecting"] is False


@pytest.mark.asyncio
async def test_test_tool_readonly_runs(
    api: tuple[httpx.AsyncClient, str], tools_app: FastAPI, app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    runtime = _FakeRuntime()
    tools_app.state.tool_runtime = runtime
    tool_id = await _seed_tool(
        app_engine, workspace_id=workspace_id, name="echo2", side_effecting=False
    )
    resp = await client.post(f"/api/tools/{tool_id}/test", json={"input": {"x": 1}}, headers=CSRF)
    resp.raise_for_status()
    body = resp.json()
    assert body["ok"] is True
    assert body["output"] == {"echoed": {"x": 1}}
    assert runtime.calls[0]["idempotency_key"] is None  # read-only: no key


@pytest.mark.asyncio
async def test_test_tool_side_effecting_requires_confirm(
    api: tuple[httpx.AsyncClient, str], tools_app: FastAPI, app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    runtime = _FakeRuntime()
    tools_app.state.tool_runtime = runtime
    tool_id = await _seed_tool(
        app_engine, workspace_id=workspace_id, name="writer2", side_effecting=True
    )
    no_confirm = await client.post(f"/api/tools/{tool_id}/test", json={"input": {}}, headers=CSRF)
    assert no_confirm.status_code == 422
    assert runtime.calls == []  # never executed
    confirmed = await client.post(
        f"/api/tools/{tool_id}/test",
        json={"input": {}, "confirm_side_effects": True},
        headers=CSRF,
    )
    confirmed.raise_for_status()
    assert runtime.calls[0]["idempotency_key"].startswith("test:")


@pytest.mark.asyncio
async def test_test_tool_pending_review_blocked(
    api: tuple[httpx.AsyncClient, str], tools_app: FastAPI, app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    runtime = _FakeRuntime()
    tools_app.state.tool_runtime = runtime
    tool_id = await _seed_tool(
        app_engine,
        workspace_id=workspace_id,
        name="drift2",
        side_effecting=False,
        review_status="pending_review",
    )
    resp = await client.post(f"/api/tools/{tool_id}/test", json={"input": {}}, headers=CSRF)
    assert resp.status_code == 409
    assert runtime.calls == []


@pytest.mark.asyncio
async def test_postgres_idempotency_store(app_engine: AsyncEngine) -> None:
    workspace_id = str(uuid.uuid4())
    async with app_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'MCP test', :slug)"),
            {"id": workspace_id, "slug": f"mcp-{workspace_id[:8]}"},
        )
    store = PostgresIdempotencyStore(app_engine, workspace_id=workspace_id)
    assert await store.get("missing") is None
    await store.put("run1:t1", {"status": "sent"}, 3600)
    assert await store.get("run1:t1") == {"status": "sent"}


# -- /v1/mcp API-key auth + tenant scoping ---------------------------

_MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
_MCP_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


async def _seed_workspace(engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'mcp', :slug)"),
            {"id": workspace_id, "slug": f"mcp-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def _seed_published_pipeline(engine: AsyncEngine, workspace_id: str, name: str) -> str:
    flow_id, version_id = str(uuid7()), str(uuid7())
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'pipeline')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:id, :ws, :fid, 1, '{}'::jsonb)"
            ),
            {"id": version_id, "ws": workspace_id, "fid": flow_id},
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :fid"),
            {"vid": version_id, "fid": flow_id},
        )
    return flow_id


async def _issue_api_key(
    engine: AsyncEngine,
    workspace_id: str,
    *,
    scopes: tuple[str, ...] = ("run:flow",),
    rate_limit_rpm: int | None = None,
) -> str:
    token, prefix, key_hash = generate_api_key(workspace_id)
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO api_keys (workspace_id, name, key_hash, prefix, scopes,"
                " rate_limit_rpm) VALUES (:ws, 'mcp', :hash, :prefix, :scopes, :rpm)"
            ),
            {
                "ws": workspace_id,
                "hash": key_hash,
                "prefix": prefix,
                "scopes": list(scopes),
                "rpm": rate_limit_rpm,
            },
        )
    return token


def _sse_payloads(body: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


async def _post_mcp(app: FastAPI, token: str | None, message: dict[str, Any]) -> httpx.Response:
    """Send one JSON-RPC message to `/v1/mcp` (auth is checked before the MCP
    handshake, so a rejected key never reaches `initialize`)."""
    headers = dict(_MCP_HEADERS)
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    transport = httpx.ASGITransport(app=app)
    async with (
        mcp_lifespan(app),
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http,
    ):
        return await http.post("/v1/mcp", headers=headers, json=message)


async def _mcp_op(app: FastAPI, token: str, message: dict[str, Any]) -> dict[str, Any]:
    """Initialize a stateless session then run one op, returning its result."""
    headers = dict(_MCP_HEADERS, Authorization=f"Bearer {token}")
    transport = httpx.ASGITransport(app=app)
    async with (
        mcp_lifespan(app),
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http,
    ):
        await http.post("/v1/mcp", headers=headers, json=_MCP_INIT)
        response = await http.post("/v1/mcp", headers=headers, json=message)
    payloads = _sse_payloads(response.text)
    assert payloads, response.text
    return dict(payloads[-1]["result"])


@pytest.mark.asyncio
async def test_mcp_rejects_missing_and_invalid_key(tools_app: FastAPI) -> None:
    no_key = await _post_mcp(tools_app, None, _MCP_INIT)
    assert no_key.status_code == 401
    bad_key = await _post_mcp(tools_app, "ttk_not-a-uuid_deadbeefsecret", _MCP_INIT)
    assert bad_key.status_code == 401


async def _ws_run_count(admin_engine: AsyncEngine, workspace_id: str) -> int:
    async with admin_engine.begin() as conn:
        return int(
            (
                await conn.execute(
                    text("SELECT count(*) FROM runs WHERE workspace_id = :ws"),
                    {"ws": workspace_id},
                )
            ).scalar_one()
        )


@pytest.mark.asyncio
async def test_published_flows_are_not_listed_as_tools(
    tools_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """MP1: no `flow_<slug>_<id8>` tool per published flow. A flow is run with
    `flows_run`, through `POST /v1/flows/{id}/run`."""
    ws = await _seed_workspace(admin_engine)
    await _seed_published_pipeline(admin_engine, ws, "alpha")
    token = await _issue_api_key(admin_engine, ws)

    result = await _mcp_op(tools_app, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {tool["name"] for tool in result["tools"]}
    assert not any(name.startswith("flow_") for name in names), names
    assert "flows_run" in names


@pytest.mark.asyncio
async def test_a_per_flow_tool_name_is_an_unknown_tool(
    tools_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """A client still calling a removed per-flow tool gets an MCP error payload
    (the session survives) and no run is created."""
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_published_pipeline(admin_engine, ws, "gamma")
    token = await _issue_api_key(admin_engine, ws)
    before = await _ws_run_count(admin_engine, ws)

    result = await _mcp_op(
        tools_app,
        token,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": f"flow_gamma_{flow_id[:8]}", "arguments": {"input": {}}},
        },
    )
    assert result["isError"] is True
    assert "unknown tool" in json.dumps(result), result
    assert await _ws_run_count(admin_engine, ws) == before


@pytest.mark.asyncio
async def test_mcp_revoked_key_rejected(tools_app: FastAPI, admin_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(admin_engine)
    token, prefix, key_hash = generate_api_key(workspace_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO api_keys (workspace_id, name, key_hash, prefix, revoked_at)"
                " VALUES (:ws, 'revoked', :hash, :prefix, now())"
            ),
            {"ws": workspace_id, "hash": key_hash, "prefix": prefix},
        )
    response = await _post_mcp(tools_app, token, _MCP_INIT)
    assert response.status_code == 401


# -- The MCP mount honours the key's scopes and limits -------------------


@pytest.mark.asyncio
async def test_mcp_key_without_run_flow_sees_and_runs_nothing(
    tools_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """A `read:runs` key may not run a flow over MCP: `flows_run` is not
    listed, and a call by name is refused as an MCP error payload (the session
    survives), with no run created."""
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_published_pipeline(admin_engine, ws, "delta")
    reader = await _issue_api_key(admin_engine, ws, scopes=("read:runs",))
    before = await _ws_run_count(admin_engine, ws)

    listed = await _mcp_op(tools_app, reader, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    # Tamtree MCP: a reader sees the read tools its scope allows, and no
    # tool that runs a flow.
    names = {tool["name"] for tool in listed["tools"]}
    assert not any(name.startswith("flow") for name in names), names
    assert "runs_list" in names
    assert "flows_run" not in names
    called = await _mcp_op(
        tools_app,
        reader,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "flows_run", "arguments": {"flow_id": flow_id}},
        },
    )
    # MP2: the route's own refusal, through the `/v1` stack.
    assert called["isError"] is True
    error = json.loads(called["content"][0]["text"])["error"]
    assert error["code"] == "forbidden" and "run:flow" in error["message"], called
    assert await _ws_run_count(admin_engine, ws) == before


@pytest.mark.asyncio
async def test_mcp_refuses_an_admin_key(tools_app: FastAPI, admin_engine: AsyncEngine) -> None:
    """Tamtree MCP: `admin` passes every `/v1` scope check, so an MCP key
    must name the scopes it needs instead — the mount refuses it, 403."""
    ws = await _seed_workspace(admin_engine)
    await _seed_published_pipeline(admin_engine, ws, "epsilon")
    admin = await _issue_api_key(admin_engine, ws, scopes=("admin",))
    response = await _post_mcp(tools_app, admin, _MCP_INIT)
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "forbidden"


@pytest.mark.asyncio
async def test_the_key_rate_limit_counts_tool_calls_not_mcp_requests(
    tools_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """MP2: the mount does not count its own request or its `GET /v1/me`
    preflight. A tool call is counted once, by its own `/v1` request, and a
    refusal comes back as that route's 429 envelope in an MCP error payload."""
    from tamtree_server.platform.ratelimit import RateLimited

    class _CountingLimiter:
        def __init__(self) -> None:
            self.admitted = 0

        async def admit(self, limits: Any) -> Any:
            self.admitted += 1
            raise RateLimited("rate_limited", "slow down", retry_after_s=5)

    ws = await _seed_workspace(admin_engine)
    token = await _issue_api_key(admin_engine, ws, scopes=("read:runs",), rate_limit_rpm=1)
    limiter = _CountingLimiter()
    tools_app.state.rate_limiter = limiter
    try:
        listed = await _mcp_op(
            tools_app, token, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
        )
        assert "runs_list" in {tool["name"] for tool in listed["tools"]}
        assert limiter.admitted == 0  # initialize, tools/list and two preflights
        called = await _mcp_op(
            tools_app,
            token,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "runs_list", "arguments": {}},
            },
        )
    finally:
        tools_app.state.rate_limiter = None
    assert limiter.admitted == 1
    assert called["isError"] is True
    error = json.loads(called["content"][0]["text"])["error"]
    assert error == {"code": "rate_limited", "message": "slow down", "detail": {"retry_after_s": 5}}


class _ProjectDrafter:
    """The minter drafts on one project only, and reads the workspace."""

    resource_scoped = True

    def __init__(self) -> None:
        self.user_id: str | None = None
        self.project_id = str(uuid.uuid4())

    async def grants(self, workspace_id: str, user_id: str, role: str | None) -> Any:
        from tamtree_kernel.hooks import Grants
        from tamtree_server.auth.permissions import ROLE_PERMISSIONS

        if user_id == self.user_id:
            return Grants(
                workspace=frozenset({"manage:keys", "read:workspace"}),
                by_project={self.project_id: frozenset({"draft:flows"})},
            )
        return Grants(workspace=ROLE_PERMISSIONS.get(role or "", frozenset()))


@pytest.mark.asyncio
async def test_a_scope_held_on_some_projects_lists_its_tools(
    crypto: EnvelopeCrypto, app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MP2: the mount no longer requires a scope workspace-wide. A key holding
    `draft:flows` on one project sees the drafting tools; each call is decided
    by the route's own project check, as over REST."""
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    policy = _ProjectDrafter()
    registry = PluginRegistry()
    registry.discover()
    registry.register_hook("authorization_policy", policy)
    app = create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="mcp-project-secret-0123456789abc"),
        cors_origin=PUBLIC_URL,
    )
    csrf = {"X-Tamtree-Client": "studio"}
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as studio:
        me = await studio.post(
            "/api/auth/register",
            json={
                "name": "Drafter",
                "email": f"drafter-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=csrf,
        )
        assert me.status_code == 201, me.text
        policy.user_id = me.json()["id"]
        minted = await studio.post(
            "/api/keys",
            json={"name": "mcp", "scopes": ["read:workspace", "draft:flows"]},
            headers=csrf,
        )
        assert minted.status_code == 201, minted.text
    listed = await _mcp_op(
        app, minted.json()["key"], {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
    )
    names = {tool["name"] for tool in listed["tools"]}
    assert {"flows_list", "flows_create_draft", "flows_update_node"} <= names
    assert "flows_run" not in names  # `run:flow` is held nowhere
