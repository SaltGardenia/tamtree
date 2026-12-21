"""Accept: a flow may reference a standalone agent by `agent_id` —
a crew through its lead, a pipeline through its Agent step —
validated at every definition entry point (draft save, publish).

Unknown or foreign-workspace ids reject with 409 (RLS makes a cross-tenant
agent invisible → not-found, never a leak); publish re-checks so an agent
deleted after the draft was saved cannot slip through. The app runs on the
`tamtree_engine` role, proving the migration-0014 SELECT grant that lets the
flow path read `agents`.

 kept the status and envelope code and changed what they carry: the
refusal now names `resource.agent_unresolvable` — the code the run this gate
prevents would have failed with — and says "is not published in this
workspace", which covers the deleted case and the withdrawn-version case the
old "not found" was wrong about.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps, _pinned_agent_ids, _pinned_skill_versions

CSRF = {"X-Tamtree-Client": "studio"}


class AgentRootNode:
    # Registered under the real `tamtree.agent` type so crew validation
    # recognizes the crew lead — a minimal Agent stand-in.
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tamtree.agent",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            "params": [{"name": "agent_id", "label": "Agent", "type": "string", "default": ""}],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


class AgentStepNode:
    # `tamtree.agent_step`: `ai_root` with an `agent_id`, in a
    # *pipeline*. A minimal stand-in — the point is the kind + param shape the
    # attachment gate keys on, not the node's behaviour.
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tamtree.agent_step",
            "display_name": "Agent step",
            "description": "runs a reusable agent once",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [{"name": "agent_id", "label": "Agent", "type": "string", "default": ""}],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


def _crew_definition(agent_id: str) -> dict[str, Any]:
    return {
        "flow_type": "crew",
        "nodes": [
            {
                "id": "lead",
                "type": "tamtree.agent",
                "position": [0.0, 0.0],
                "params": {"agent_id": agent_id},
            }
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


def _pipeline_definition(agent_id: str) -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "summarize",
                "type": "tamtree.agent_step",
                "position": [0.0, 0.0],
                "params": {"agent_id": agent_id},
            }
        ],
        "connections": [],
        "nodes_in_order": ["summarize"],
    }


@pytest.fixture
def ws_app(engine_role_engine: AsyncEngine, app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    for node in (AgentRootNode(), AgentStepNode()):
        registry.register(GROUP_NODES, node.manifest.name, node, plugin="test-plugin")
    return create_app(
        V1Deps(db=engine_role_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="pagents-test-secret-0123456789ab"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Attach Tester",
                "email": f"pa-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, str(register.json()["workspace_id"])


async def _seed_agent(
    admin_engine: AsyncEngine, workspace_id: str, *, name: str = "Support Lead"
) -> str:
    """Insert an agent + active version directly; returns the agent id."""
    agent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": agent_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Help customers.')"
            ),
            {"id": version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


async def _post_flow(client: httpx.AsyncClient, name: str, agent_id: str) -> httpx.Response:
    return await client.post(
        "/api/flows",
        json={"name": name, "flow_type": "crew", "definition": _crew_definition(agent_id)},
        headers=CSRF,
    )


async def test_valid_agent_reference_saves(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _seed_agent(admin_engine, workspace_id)
    created = await _post_flow(client, "crew with agent", agent_id)
    assert created.status_code == 201, created.text


async def test_unknown_agent_rejected(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _post_flow(client, "crew missing agent", str(uuid.uuid4()))
    assert created.status_code == 409, created.text
    error = created.json()["error"]
    assert "is not published" in error["message"]
    # The same code the run this refusal prevents would have failed with.
    assert [issue["title"] for issue in error["issues"]] == ["resource.agent_unresolvable"]


async def test_foreign_workspace_agent_is_invisible(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, _ = api
    foreign_ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'other', :slug)"),
            {"id": foreign_ws, "slug": f"other-{foreign_ws[:8]}"},
        )
    agent_id = await _seed_agent(admin_engine, foreign_ws, name="Foreign Lead")
    created = await _post_flow(client, "crew with foreign agent", agent_id)
    assert created.status_code == 409, created.text
    assert "is not published" in created.json()["error"]["message"]


async def test_publish_recheck_catches_deleted_agent(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """An agent that existed at draft save but was deleted afterwards must
    not publish (the gate re-runs at publish time)."""
    client, workspace_id = api
    agent_id = await _seed_agent(admin_engine, workspace_id)
    created = await _post_flow(client, "crew that loses its agent", agent_id)
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]

    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM agents WHERE id = :id"), {"id": agent_id})

    published = await client.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert published.status_code == 409, published.text
    assert "is not published" in published.json()["error"]["message"]


# -- The same gate, from a pipeline's Agent step ---------------------


async def _post_pipeline(client: httpx.AsyncClient, name: str, agent_id: str) -> httpx.Response:
    return await client.post(
        "/api/flows",
        json={"name": name, "flow_type": "pipeline", "definition": _pipeline_definition(agent_id)},
        headers=CSRF,
    )


async def test_agent_step_reference_is_checked_like_a_crew_lead(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """`_pinned_agent_ids` harvests any `ai_root` node's `agent_id`, so the
    Agent step's reference goes through the same P-AGENTS gate the crew lead
    does — no flow-type or node-type special case. Wanted: a pipeline that
    ships with a dangling agent would fail at run time instead."""
    client, workspace_id = api
    agent_id = await _seed_agent(admin_engine, workspace_id, name="Summarizer")
    created = await _post_pipeline(client, "pipeline with agent step", agent_id)
    assert created.status_code == 201, created.text

    missing = await _post_pipeline(client, "pipeline missing agent", str(uuid.uuid4()))
    assert missing.status_code == 409, missing.text
    assert "is not published" in missing.json()["error"]["message"]


async def test_agent_step_publish_rechecks_the_agent(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _seed_agent(admin_engine, workspace_id, name="Summarizer")
    created = await _post_pipeline(client, "pipeline that loses its agent", agent_id)
    assert created.status_code == 201, created.text

    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM agents WHERE id = :id"), {"id": agent_id})

    published = await client.post(f"/api/flows/{created.json()['id']}/publish", headers=CSRF)
    assert published.status_code == 409, published.text


def test_agent_step_pins_its_agent_but_harvests_no_skills() -> None:
    """Against the REAL registry, not the stand-in above: the shipped
    `tamtree.agent_step` manifest has an `agent_id` param and deliberately no
    `skills` one (skills come from the agent, not the node), so the publish-time
    skill pinning finds nothing to pin and does not trip over the node."""
    registry = PluginRegistry()
    registry.discover()
    assert "tamtree.agent_step" in registry.nodes()
    definition = FlowDefinition.model_validate(_pipeline_definition("ag-1"))

    assert _pinned_agent_ids(definition, registry) == [("summarize", "ag-1")]
    assert _pinned_skill_versions(definition, registry) == []
