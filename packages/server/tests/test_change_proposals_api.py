"""Trace-to-fix: `/api/change-proposals` against Postgres under the
engine role (the studio control plane, 0027/0029 precedent).

Covers: raising a proposal from a run (crew member / crew lead / pipeline
node param), the draft-value snapshot, apply rewriting **only**
`flows.draft_definition` (never a `flow_versions` row — publish+gate stays
the sole path to production), the stale-draft 409 + force, the
agent-managed-lead 409, dismiss, and RLS cross-tenant isolation.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

CREW_MEMBERS_DEFINITION: dict[str, Any] = {
    "flow_type": "crew",
    "nodes": [
        {
            "id": "lead",
            "type": "tamtree.agent",
            "position": [0.0, 0.0],
            "params": {
                "members": [
                    {"name": "researcher", "instructions": "Look things up quickly."},
                    {"name": "writer", "instructions": "Draft the reply."},
                ]
            },
        }
    ],
    "connections": [],
    "nodes_in_order": ["lead"],
}

PIPELINE_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "chat",
            "type": "tamtree.llm_chat",
            "position": [1.0, 0.0],
            "params": {"prompt": "Summarize: {{ $json['text'] }}", "system_prompt": "Be brief."},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "chat"}],
    "nodes_in_order": ["start", "chat"],
}


@pytest.fixture
def ws_app(engine_role_engine: AsyncEngine, app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(db=engine_role_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="p77-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Fix Tester",
            "email": f"fix-{uuid.uuid4().hex[:10]}@example.com",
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


async def _create_flow(client: httpx.AsyncClient, definition: dict[str, Any]) -> str:
    resp = await client.post(
        "/api/flows",
        json={"name": f"fixable {uuid.uuid4().hex[:6]}", "definition": definition},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return cast(str, resp.json()["id"])


async def _seed_run(admin_engine: AsyncEngine, workspace_id: str, flow_id: str) -> str:
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
    return run_id


async def _seed_agent(admin_engine: AsyncEngine, workspace_id: str) -> str:
    agent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Lead')"),
            {"id": agent_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Help customers politely.')"
            ),
            {"id": version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


async def _draft(admin_engine: AsyncEngine, flow_id: str) -> dict[str, Any]:
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT draft_definition FROM flows WHERE id = :id"), {"id": flow_id}
            )
        ).first()
    assert row is not None
    return cast(dict[str, Any], row.draft_definition)


async def test_member_fix_round_trip(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Propose a member-instruction fix from a run, apply it into the draft —
    and prove apply never mints a flow version (publish+gate stays the only
    path to production)."""
    client, ws = api
    flow_id = await _create_flow(client, CREW_MEMBERS_DEFINITION)
    run_id = await _seed_run(admin_engine, ws, flow_id)

    created = await client.post(
        "/api/change-proposals",
        json={
            "run_id": run_id,
            "member_name": "researcher",
            "proposed_value": "Look things up and always cite the source.",
            "rationale": "The run invented a citation.",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["status"] == "open"
    assert body["node_id"] == "lead"
    assert body["param"] == "instructions"
    assert body["current_value"] == "Look things up quickly."
    assert body["agent_id"] is None
    assert body["run_id"] == run_id

    applied = await client.post(f"/api/change-proposals/{body['id']}/apply", json={}, headers=CSRF)
    assert applied.status_code == 200, applied.text
    assert applied.json()["status"] == "applied"
    assert applied.json()["applied_at"] is not None

    draft = await _draft(admin_engine, flow_id)
    members = draft["nodes"][0]["params"]["members"]
    assert members[0]["instructions"] == "Look things up and always cite the source."
    assert members[1]["instructions"] == "Draft the reply."  # untouched sibling

    # Apply only edits the draft: no version row, nothing activated.
    async with admin_engine.begin() as conn:
        versions = (
            await conn.execute(
                text("SELECT COUNT(*) FROM flow_versions WHERE flow_id = :id"), {"id": flow_id}
            )
        ).scalar_one()
    assert int(versions) == 0

    listed = await client.get("/api/change-proposals", params={"status": "applied"})
    assert [p["id"] for p in listed.json()["items"]] == [body["id"]]
    assert (await client.get("/api/change-proposals", params={"status": "open"})).json()[
        "items"
    ] == []


async def test_agent_managed_lead_is_captured_but_not_applied(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, ws = api
    agent_id = await _seed_agent(admin_engine, ws)
    definition = {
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
    flow_id = await _create_flow(client, definition)
    run_id = await _seed_run(admin_engine, ws, flow_id)

    created = await client.post(
        "/api/change-proposals",
        json={"run_id": run_id, "proposed_value": "Escalate refunds over $100."},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["agent_id"] == agent_id
    # The snapshot comes from the referenced agent's active version.
    assert body["current_value"] == "Help customers politely."

    applied = await client.post(f"/api/change-proposals/{body['id']}/apply", json={}, headers=CSRF)
    assert applied.status_code == 409
    assert applied.json()["error"]["code"] == "agent_managed"
    got = await client.get(f"/api/change-proposals/{body['id']}")
    assert got.json()["status"] == "open"


async def test_agent_step_is_agent_managed_like_the_lead(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Trace-to-fix on a pipeline's Agent step. The branch keys on the
    node's `agent_id`, not its type, so the step gets the crew lead's semantics
    — the proposal records the agent and apply refuses (the instructions live on
    the agent, and fixing them there fixes every flow that runs it). Only
    `instructions` is proposable for the same reason."""
    client, ws = api
    agent_id = await _seed_agent(admin_engine, ws)
    definition = {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "summarize",
                "type": "tamtree.agent_step",
                "position": [1.0, 0.0],
                "params": {"agent_id": agent_id},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "summarize"}],
        "nodes_in_order": ["start", "summarize"],
    }
    flow_id = await _create_flow(client, definition)
    run_id = await _seed_run(admin_engine, ws, flow_id)

    created = await client.post(
        "/api/change-proposals",
        json={
            "run_id": run_id,
            "node_id": "summarize",
            "proposed_value": "Summarize in three bullets.",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["agent_id"] == agent_id
    assert body["current_value"] == "Help customers politely."

    applied = await client.post(f"/api/change-proposals/{body['id']}/apply", json={}, headers=CSRF)
    assert applied.status_code == 409
    assert applied.json()["error"]["code"] == "agent_managed"

    # The step's own `prompt` is not an instruction surface — the agent owns
    # the text, so the proposal path offers exactly one param.
    bad = await client.post(
        "/api/change-proposals",
        json={
            "run_id": run_id,
            "node_id": "summarize",
            "param": "prompt",
            "proposed_value": "whatever",
        },
        headers=CSRF,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_param"


async def test_pipeline_node_param_fix(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, ws = api
    flow_id = await _create_flow(client, PIPELINE_DEFINITION)
    run_id = await _seed_run(admin_engine, ws, flow_id)

    created = await client.post(
        "/api/change-proposals",
        json={
            "run_id": run_id,
            "node_id": "chat",
            "param": "system_prompt",
            "proposed_value": "Be brief and never speculate.",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert created.json()["current_value"] == "Be brief."

    applied = await client.post(
        f"/api/change-proposals/{created.json()['id']}/apply", json={}, headers=CSRF
    )
    assert applied.status_code == 200, applied.text
    draft = await _draft(admin_engine, flow_id)
    chat = next(node for node in draft["nodes"] if node["id"] == "chat")
    assert chat["params"]["system_prompt"] == "Be brief and never speculate."
    assert chat["params"]["prompt"] == "Summarize: {{ $json['text'] }}"

    # A param the node does not declare is not an editable surface. (The rule
    # is "declared *and* string", not "instruction text" — `model_profile` and
    # `model_tier` are both declared strings and both proposable.)
    bad = await client.post(
        "/api/change-proposals",
        json={
            "run_id": run_id,
            "node_id": "chat",
            "param": "temperature",
            "proposed_value": "0.2",
        },
        headers=CSRF,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_param"


async def test_stale_draft_conflicts_unless_forced(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, ws = api
    flow_id = await _create_flow(client, CREW_MEMBERS_DEFINITION)
    run_id = await _seed_run(admin_engine, ws, flow_id)

    created = await client.post(
        "/api/change-proposals",
        json={"run_id": run_id, "member_name": "writer", "proposed_value": "Draft, then verify."},
        headers=CSRF,
    )
    proposal_id = created.json()["id"]

    # The draft moves underneath the proposal.
    moved = {
        **CREW_MEMBERS_DEFINITION,
        "nodes": [
            {
                **CREW_MEMBERS_DEFINITION["nodes"][0],
                "params": {
                    "members": [
                        {"name": "researcher", "instructions": "Look things up quickly."},
                        {"name": "writer", "instructions": "Someone edited this meanwhile."},
                    ]
                },
            }
        ],
    }
    updated = await client.put(f"/api/flows/{flow_id}", json={"definition": moved}, headers=CSRF)
    assert updated.status_code == 200, updated.text

    conflict = await client.post(
        f"/api/change-proposals/{proposal_id}/apply", json={}, headers=CSRF
    )
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "draft_changed"

    forced = await client.post(
        f"/api/change-proposals/{proposal_id}/apply", json={"force": True}, headers=CSRF
    )
    assert forced.status_code == 200, forced.text
    draft = await _draft(admin_engine, flow_id)
    assert draft["nodes"][0]["params"]["members"][1]["instructions"] == "Draft, then verify."


async def test_dismiss_and_terminal_states(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, ws = api
    flow_id = await _create_flow(client, CREW_MEMBERS_DEFINITION)
    run_id = await _seed_run(admin_engine, ws, flow_id)
    created = await client.post(
        "/api/change-proposals",
        json={"run_id": run_id, "member_name": "writer", "proposed_value": "x"},
        headers=CSRF,
    )
    proposal_id = created.json()["id"]

    dismissed = await client.post(f"/api/change-proposals/{proposal_id}/dismiss", headers=CSRF)
    assert dismissed.status_code == 200
    assert dismissed.json()["status"] == "dismissed"

    for terminal_action in ("apply", "dismiss"):
        again = await client.post(
            f"/api/change-proposals/{proposal_id}/{terminal_action}", json={}, headers=CSRF
        )
        assert again.status_code == 409
        assert again.json()["error"]["code"] == "not_open"


async def test_unknown_targets_404(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, ws = api
    flow_id = await _create_flow(client, CREW_MEMBERS_DEFINITION)
    run_id = await _seed_run(admin_engine, ws, flow_id)

    no_run = await client.post(
        "/api/change-proposals",
        json={"run_id": str(uuid.uuid4()), "proposed_value": "x"},
        headers=CSRF,
    )
    assert no_run.status_code == 404

    no_node = await client.post(
        "/api/change-proposals",
        json={"run_id": run_id, "node_id": "ghost", "param": "prompt", "proposed_value": "x"},
        headers=CSRF,
    )
    assert no_node.status_code == 404
    assert no_node.json()["error"]["code"] == "node_not_found"

    no_member = await client.post(
        "/api/change-proposals",
        json={"run_id": run_id, "member_name": "ghost", "proposed_value": "x"},
        headers=CSRF,
    )
    assert no_member.status_code == 404
    assert no_member.json()["error"]["code"] == "member_not_found"


async def test_cross_tenant_isolation(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    client_a, ws_a = await _register(ws_app)
    client_b, _ = await _register(ws_app)
    try:
        flow_id = await _create_flow(client_a, CREW_MEMBERS_DEFINITION)
        run_id = await _seed_run(admin_engine, ws_a, flow_id)
        created = await client_a.post(
            "/api/change-proposals",
            json={"run_id": run_id, "member_name": "writer", "proposed_value": "x"},
            headers=CSRF,
        )
        proposal_id = created.json()["id"]

        assert (await client_b.get("/api/change-proposals")).json()["items"] == []
        assert (await client_b.get(f"/api/change-proposals/{proposal_id}")).status_code == 404
        assert (
            await client_b.post(f"/api/change-proposals/{proposal_id}/apply", json={}, headers=CSRF)
        ).status_code == 404
        # B can't raise a proposal against A's run either (RLS hides the run).
        assert (
            await client_b.post(
                "/api/change-proposals",
                json={"run_id": run_id, "member_name": "writer", "proposed_value": "x"},
                headers=CSRF,
            )
        ).status_code == 404
    finally:
        await client_a.aclose()
        await client_b.aclose()


async def test_applying_is_the_edit_lock_holders_to_do(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Applying a proposal writes the draft, so while
    an editor tab holds the flow's edit lock, another tab is refused (423) and
    the holder's tab applies it."""
    client, ws = api
    flow_id = await _create_flow(client, PIPELINE_DEFINITION)
    run_id = await _seed_run(admin_engine, ws, flow_id)
    created = await client.post(
        "/api/change-proposals",
        json={
            "run_id": run_id,
            "node_id": "chat",
            "param": "system_prompt",
            "proposed_value": "Be brief and never speculate.",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    holder = {**CSRF, "X-Tamtree-Edit-Session": "tab-holder"}
    other = {**CSRF, "X-Tamtree-Edit-Session": "tab-other"}
    held = await client.post(f"/api/flows/{flow_id}/edit-lock", headers=holder)
    assert held.json()["held"] is True

    apply = f"/api/change-proposals/{created.json()['id']}/apply"
    refused = await client.post(apply, json={}, headers=other)
    assert refused.status_code == 423, refused.text
    assert refused.json()["error"]["code"] == "locked"
    applied = await client.post(apply, json={}, headers=holder)
    assert applied.status_code == 200, applied.text
