"""Tests: `GET /api/agents/{agent_id}/versions[/{version}]` (the
history-panel feed and restore-source read) and `GET /api/agents/{agent_id}/
usage` (the active-graph reference scan behind the header subtitle and the
delete-confirm copy)."""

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
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="agent-versions-usage-test-secret-01"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Versions Tester",
            "email": f"av-{uuid.uuid4().hex[:10]}@example.com",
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


async def _create_agent(client: httpx.AsyncClient, name: str = "Support agent") -> str:
    resp = await client.post("/api/agents", json={"name": name}, headers=CSRF)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _patch_agent(client: httpx.AsyncClient, agent_id: str, **fields: object) -> None:
    resp = await client.patch(f"/api/agents/{agent_id}", json=fields, headers=CSRF)
    assert resp.status_code == 200, resp.text


async def _seed_flow(admin_engine: AsyncEngine, workspace_id: str, name: str) -> str:
    flow_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'crew')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": name},
        )
    return flow_id


def _root_definition(agent_id: str) -> str:
    node = {"id": "root", "type": "ai_root", "params": {"agent_id": agent_id}}
    return json.dumps({"nodes": [node]})


def _empty_definition() -> str:
    return json.dumps({"nodes": []})


async def _seed_flow_version(
    admin_engine: AsyncEngine, workspace_id: str, flow_id: str, version: int, definition: str
) -> str:
    version_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:id, :ws, :flow, :version, CAST(:def AS jsonb))"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "flow": flow_id,
                "version": version,
                "def": definition,
            },
        )
    return version_id


async def _activate_flow_version(admin_engine: AsyncEngine, flow_id: str, version_id: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET active_version_id = :v WHERE id = :id"),
            {"v": version_id, "id": flow_id},
        )


async def _set_draft_definition(admin_engine: AsyncEngine, flow_id: str, definition: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET draft_definition = CAST(:def AS jsonb) WHERE id = :id"),
            {"def": definition, "id": flow_id},
        )


# -- versions -----------------------------------------------------------


async def test_versions_new_agent_has_exactly_v1(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    agent_id = await _create_agent(client)
    resp = await client.get(f"/api/agents/{agent_id}/versions")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 1
    assert len(body["items"]) == 1
    assert body["items"][0]["version"] == 1
    assert body["items"][0]["tool_count"] == 0
    assert body["items"][0]["skill_count"] == 0
    assert body["items"][0]["knowledge_count"] == 0


async def test_versions_ordering_and_pagination(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    agent_id = await _create_agent(client)
    # A name-only PATCH must NOT publish a new version — confirms
    # the count below is driven by version-bearing edits only.
    await _patch_agent(client, agent_id, name="Renamed agent")
    for i in range(2, 6):
        await _patch_agent(client, agent_id, instructions=f"Step {i}")

    resp = await client.get(f"/api/agents/{agent_id}/versions")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 5
    assert [item["version"] for item in body["items"]] == [5, 4, 3, 2, 1]

    page = await client.get(f"/api/agents/{agent_id}/versions?limit=2&offset=1")
    assert page.status_code == 200, page.text
    page_body = page.json()
    assert page_body["total"] == 5
    assert [item["version"] for item in page_body["items"]] == [4, 3]


async def test_versions_preview_strips_markdown_markers(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    agent_id = await _create_agent(client)
    await _patch_agent(
        client,
        agent_id,
        instructions="# Heading\n\n- **bold** item\n- a [link](https://example.com) here",
    )
    resp = await client.get(f"/api/agents/{agent_id}/versions")
    assert resp.status_code == 200, resp.text
    preview = resp.json()["items"][0]["instructions_preview"]
    for marker in ("#", "**", "[", "](", "- "):
        assert marker not in preview, preview
    assert "Heading" in preview
    assert "bold item" in preview
    assert "link here" in preview


async def test_versions_unknown_agent_404s(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.get(f"/api/agents/{uuid.uuid4()}/versions")
    assert resp.status_code == 404, resp.text


async def test_versions_cross_tenant_404(ws_app: FastAPI) -> None:
    alice, _ = await _register(ws_app)
    bob, _ = await _register(ws_app)
    try:
        agent_id = await _create_agent(alice, "Alice's agent")
        assert (await bob.get(f"/api/agents/{agent_id}/versions")).status_code == 404
    finally:
        await alice.aclose()
        await bob.aclose()


async def test_version_detail_full_shape(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    agent_id = await _create_agent(client)
    await _patch_agent(client, agent_id, instructions="v2 instructions")

    v1 = await client.get(f"/api/agents/{agent_id}/versions/1")
    assert v1.status_code == 200, v1.text
    body = v1.json()
    assert body["agent_id"] == agent_id
    assert body["version"] == 1
    assert body["instructions"] != "v2 instructions"
    assert body["tools"] == []
    assert body["skills"] == []
    assert body["knowledge"] == []

    v2 = await client.get(f"/api/agents/{agent_id}/versions/2")
    assert v2.status_code == 200, v2.text
    assert v2.json()["instructions"] == "v2 instructions"


async def test_version_detail_unknown_version_404s(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    agent_id = await _create_agent(client)
    resp = await client.get(f"/api/agents/{agent_id}/versions/99")
    assert resp.status_code == 404, resp.text


async def test_version_detail_cross_tenant_404(ws_app: FastAPI) -> None:
    alice, _ = await _register(ws_app)
    bob, _ = await _register(ws_app)
    try:
        agent_id = await _create_agent(alice, "Alice's agent")
        assert (await bob.get(f"/api/agents/{agent_id}/versions/1")).status_code == 404
    finally:
        await alice.aclose()
        await bob.aclose()


# -- usage ----------------------------------------------------------------


async def test_usage_referencing_flow_found(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Support triage")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, flow_id, 1, _root_definition(agent_id)
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)

    resp = await client.get(f"/api/agents/{agent_id}/usage")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["flow_id"] == flow_id
    assert items[0]["name"] == "Support triage"
    assert items[0]["flow_type"] == "crew"
    assert items[0]["updated_at"] is not None


async def test_usage_non_referencing_flow_excluded(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _create_agent(client)
    other_flow = await _seed_flow(admin_engine, workspace_id, "Unrelated crew")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, other_flow, 1, _empty_definition()
    )
    await _activate_flow_version(admin_engine, other_flow, version_id)

    resp = await client.get(f"/api/agents/{agent_id}/usage")
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


async def test_usage_draft_only_reference_excluded(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A flow whose *draft* references the agent, but whose active (published)
    version does not, must not count as usage — active version only, per the
    endpoint's own docstring and the header copy."""
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Drafted crew")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, flow_id, 1, _empty_definition()
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)
    await _set_draft_definition(admin_engine, flow_id, _root_definition(agent_id))

    resp = await client.get(f"/api/agents/{agent_id}/usage")
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


async def test_usage_unknown_agent_404s(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.get(f"/api/agents/{uuid.uuid4()}/usage")
    assert resp.status_code == 404, resp.text


async def test_usage_cross_tenant_excluded(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    alice, alice_ws = await _register(ws_app)
    bob, bob_ws = await _register(ws_app)
    try:
        agent_id = await _create_agent(alice, "Alice's agent")
        flow_id = await _seed_flow(admin_engine, alice_ws, "Alice's crew")
        version_id = await _seed_flow_version(
            admin_engine, alice_ws, flow_id, 1, _root_definition(agent_id)
        )
        await _activate_flow_version(admin_engine, flow_id, version_id)

        # Bob has no such agent at all -- 404, not a cross-tenant leak.
        assert (await bob.get(f"/api/agents/{agent_id}/usage")).status_code == 404

        mine = await alice.get(f"/api/agents/{agent_id}/usage")
        assert mine.status_code == 200, mine.text
        assert len(mine.json()["items"]) == 1
    finally:
        await alice.aclose()
        await bob.aclose()

    assert alice_ws != bob_ws
