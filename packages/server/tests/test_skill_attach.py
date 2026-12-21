"""Acceptance: only `clean` skill versions can attach.

Attach = pinning a `skill_version_id` on an Agent root node. Quarantined
and pending versions are rejected with 409 at every definition entry
point (draft save, publish) — and publish re-checks, so a scan flip after
the draft was saved cannot slip through.

The app runs on the `tamtree_engine` role like test_studio.py, which also
proves the migration-0009 SELECT grant that lets the flow path read
`skill_versions`. Skill rows are seeded via admin SQL (the /api/skills
role/RLS behavior is covered in test_skills_api.py); a manual
`scan_status` flip stands in for a git-sourced pending skill or a
re-scan.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

CLEAN_SKILL_MD = "---\nname: refunds\ndescription: Refund rules.\n---\nRefunds within 30 days.\n"


class AgentRootNode:
    # Registered under the real crew-lead type name so crew validation
    # recognizes the lead (keys the lead rule on `tamtree.agent`); this
    # is a minimal Agent stand-in carrying only the `skills` param under test.
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tamtree.agent",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            "params": [
                {"name": "agent_id", "label": "Agent", "type": "string"},
                {"name": "skills", "label": "Skills", "type": "json", "default": []},
            ],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


def _crew_definition(skill_version_ids: list[str], agent_id: str | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {"skills": skill_version_ids}
    if agent_id:
        params["agent_id"] = agent_id
    return {
        "flow_type": "crew",
        "nodes": [
            {
                "id": "lead",
                "type": "tamtree.agent",
                "position": [0.0, 0.0],
                "params": params,
            }
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


@pytest.fixture
def ws_app(engine_role_engine: AsyncEngine, app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    root = AgentRootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return create_app(
        V1Deps(db=engine_role_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="p48-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """(client, workspace_id) — the session workspace scopes seeded skills."""
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Skill Tester",
                "email": f"p48-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, str(register.json()["workspace_id"])


async def _seed_skill(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    name: str = "refunds",
    scan_status: str = "clean",
) -> str:
    """Insert a skill + active version directly; returns the version id."""
    skill_id = str(uuid.uuid4())
    version_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO skills (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": skill_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO skill_versions"
                " (id, workspace_id, skill_id, version, content_md, scan_status)"
                " VALUES (:id, :ws, :skill_id, 1, :content_md,"
                " CAST(:scan_status AS skill_scan_status))"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "skill_id": skill_id,
                "content_md": CLEAN_SKILL_MD,
                "scan_status": scan_status,
            },
        )
        await conn.execute(
            text("UPDATE skills SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": skill_id},
        )
    return version_id


async def _set_scan_status(admin_engine: AsyncEngine, version_id: str, status: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE skill_versions SET scan_status = CAST(:status AS skill_scan_status)"
                " WHERE id = :id"
            ),
            {"status": status, "id": version_id},
        )


async def _post_flow(
    client: httpx.AsyncClient, name: str, skill_version_ids: list[str], agent_id: str | None = None
) -> httpx.Response:
    return await client.post(
        "/api/flows",
        json={
            "name": name,
            "flow_type": "crew",
            "definition": _crew_definition(skill_version_ids, agent_id),
        },
        headers=CSRF,
    )


async def test_clean_skill_attaches(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    version_id = await _seed_skill(admin_engine, workspace_id)
    created = await _post_flow(client, "crew with skill", [version_id])
    assert created.status_code == 201, created.text


async def test_quarantined_attach_rejected_with_409(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    version_id = await _seed_skill(
        admin_engine, workspace_id, name="leaky", scan_status="quarantined"
    )
    created = await _post_flow(client, "crew with leaky skill", [version_id])
    assert created.status_code == 409, created.text
    assert "quarantined" in created.json()["error"]["message"]


async def test_pending_state_blocks_attach(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    version_id = await _seed_skill(
        admin_engine, workspace_id, name="unscanned", scan_status="pending"
    )
    created = await _post_flow(client, "crew with pending skill", [version_id])
    assert created.status_code == 409, created.text
    assert "pending" in created.json()["error"]["message"]


async def test_unknown_skill_version_rejected(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _post_flow(client, "crew with missing skill", [str(uuid.uuid4())])
    assert created.status_code == 409, created.text


async def test_foreign_workspace_skill_is_invisible(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """RLS keeps another workspace's skill invisible — attaching it reads
    as not-found, never a cross-tenant leak."""
    client, _workspace_id = api
    foreign_ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'other', :slug)"),
            {"id": foreign_ws, "slug": f"other-{foreign_ws[:8]}"},
        )
    version_id = await _seed_skill(admin_engine, foreign_ws, name="foreign")
    created = await _post_flow(client, "crew with foreign skill", [version_id])
    assert created.status_code == 409, created.text
    assert "not found" in created.json()["error"]["message"]


async def test_draft_update_rejects_quarantined_pin(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    version_id = await _seed_skill(
        admin_engine, workspace_id, name="leaky", scan_status="quarantined"
    )
    created = await _post_flow(client, "crew", [])
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    updated = await client.put(
        f"/api/flows/{flow_id}",
        json={"definition": _crew_definition([version_id])},
        headers=CSRF,
    )
    assert updated.status_code == 409, updated.text


async def test_publish_recheck_catches_scan_flip(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A skill that was clean at draft save but flipped afterwards must not
    publish (the scan/gate step re-runs at publish time)."""
    client, workspace_id = api
    version_id = await _seed_skill(admin_engine, workspace_id)
    # Publish wants the lead's agent, which it checks before the skills.
    agent_id, agent_version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Lead')"),
            {"id": agent_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Lead.')"
            ),
            {"id": agent_version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": agent_version_id, "id": agent_id},
        )
    created = await _post_flow(client, "crew that flips", [version_id], agent_id)
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]

    await _set_scan_status(admin_engine, version_id, "quarantined")
    published = await client.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert published.status_code == 409, published.text
    assert "quarantined" in published.json()["error"]["message"]
