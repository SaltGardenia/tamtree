"""Versioning acceptance: the two invariants — published `flow_versions`
rows never mutate, `flows.active_version_id` always points at a `published`
row — enforced by the migration-0031 triggers; the `/v1` draft/publish
semantics (a definition PUT saves the draft, `POST …/publish` promotes it
through the gate); the studio version-history reads; and rollback =
republish-an-older-version-through-the-gate.

The tamtree-system client is faked (dispatch recorded, not run) — the
promotion machinery itself is covered by `test_promotion_gateway.py` and the
engine's `test_promotion_workflow.py`."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}


def _definition(greeting: str) -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"greeting": greeting}},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "greet"}],
        "nodes_in_order": ["start", "greet"],
    }


DRAFT_A = _definition("hello")
DRAFT_B = _definition("goodbye")


class FakeSystemClient:
    """Records `start_workflow` dispatches instead of running them."""

    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(
        self, workflow: Any, arg: Any, *, id: str, task_queue: str, **_: Any
    ) -> Any:
        self.started.append({"id": id, "arg": arg, "task_queue": task_queue})
        return object()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def system_client() -> FakeSystemClient:
    return FakeSystemClient()


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    registry: PluginRegistry,
    system_client: FakeSystemClient,
    object_store: InMemoryObjectStore,
) -> FastAPI:
    # The studio control plane runs under the engine role; auth under app.
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
            temporal_system=cast(TemporalClient, system_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p91-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Version Tester",
                "email": f"versions-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _create_flow(api: httpx.AsyncClient, definition: dict[str, Any] = DRAFT_A) -> str:
    resp = await api.post(
        "/api/flows", json={"name": "versioned flow", "definition": definition}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    return cast(str, resp.json()["id"])


async def _publish(api: httpx.AsyncClient, flow_id: str) -> dict[str, Any]:
    resp = await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert resp.status_code == 200, resp.text
    return cast(dict[str, Any], resp.json())


async def _save_draft(api: httpx.AsyncClient, flow_id: str, definition: dict[str, Any]) -> None:
    resp = await api.put(f"/api/flows/{flow_id}", json={"definition": definition}, headers=CSRF)
    assert resp.status_code == 200, resp.text


async def _workspace_id(admin_engine: AsyncEngine, flow_id: str) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow_id}
                )
            ).scalar_one()
        )


def _greeting(definition: dict[str, Any]) -> str:
    (node,) = [n for n in definition["nodes"] if n["id"] == "greet"]
    return cast(str, node["params"]["fields"]["greeting"])


# -- invariant 1: published rows never mutate (migration 0031) -----------------


async def test_published_version_definition_is_immutable(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api)
    await _publish(api, flow_id)
    async with admin_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="immutable"):
            await conn.execute(
                text(
                    "UPDATE flow_versions SET definition = '{}'::jsonb"
                    " WHERE flow_id = :fid AND version = 1"
                ),
                {"fid": flow_id},
            )
            await conn.commit()


async def test_published_status_transitions_are_constrained(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api)
    await _publish(api, flow_id)
    # published -> pending_gate would resurrect a live version as a candidate.
    async with admin_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="status transition"):
            await conn.execute(
                text(
                    "UPDATE flow_versions SET status = 'pending_gate'"
                    " WHERE flow_id = :fid AND version = 1"
                ),
                {"fid": flow_id},
            )
            await conn.commit()
    # The gate's own stamp is frozen once the row left pending_gate.
    async with admin_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="frozen"):
            await conn.execute(
                text(
                    "UPDATE flow_versions SET eval_score = 0.1 WHERE flow_id = :fid AND version = 1"
                ),
                {"fid": flow_id},
            )
            await conn.commit()
    # A same-value UPDATE stays legal (the gate finalize activity is retried).
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE flow_versions SET status = 'published' WHERE flow_id = :fid AND version = 1"
            ),
            {"fid": flow_id},
        )


# -- invariant 2: active_version_id only points at a published row -------------


async def test_active_version_must_be_published(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api)
    await _publish(api, flow_id)
    ws = await _workspace_id(admin_engine, flow_id)
    candidate_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions"
                " (id, workspace_id, flow_id, version, definition, status)"
                " VALUES (:id, :ws, :fid, 99, '{}'::jsonb, 'pending_gate')"
            ),
            {"id": candidate_id, "ws": ws, "fid": flow_id},
        )
    async with admin_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="published"):
            await conn.execute(
                text("UPDATE flows SET active_version_id = :vid WHERE id = :fid"),
                {"vid": candidate_id, "fid": flow_id},
            )
            await conn.commit()


# -- version history reads ----------------------------------------------


async def test_version_history_list_and_detail(api: httpx.AsyncClient) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    await _publish(api, flow_id)
    await _save_draft(api, flow_id, DRAFT_B)
    await _publish(api, flow_id)

    listed = (await api.get(f"/api/flows/{flow_id}/versions")).json()
    assert [v["version"] for v in listed["items"]] == [2, 1]
    assert [v["active"] for v in listed["items"]] == [True, False]
    assert all(v["status"] == "published" for v in listed["items"])
    assert listed["items"][0]["published_by"] is not None  # session publisher recorded
    assert listed["items"][0]["published_by_name"] == "Version Tester"  # Name join

    detail = await api.get(f"/api/flows/{flow_id}/versions/1")
    assert detail.status_code == 200, detail.text
    assert _greeting(detail.json()["definition"]) == "hello"
    assert (await api.get(f"/api/flows/{flow_id}/versions/7")).status_code == 404


# -- rollback = republish an older version through the gate --------------------


async def test_rollback_republishes_old_definition_as_new_version(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    await _publish(api, flow_id)  # v1 = hello
    await _save_draft(api, flow_id, DRAFT_B)
    await _publish(api, flow_id)  # v2 = goodbye (active)

    rolled = await api.post(f"/api/flows/{flow_id}/versions/1/rollback", headers=CSRF)
    assert rolled.status_code == 200, rolled.text
    # Ungated: the republished candidate activated inline as a NEW version.
    assert rolled.json()["published_version"] == 3

    listed = (await api.get(f"/api/flows/{flow_id}/versions")).json()["items"]
    assert [v["version"] for v in listed] == [3, 2, 1]
    assert [v["active"] for v in listed] == [True, False, False]
    v3 = (await api.get(f"/api/flows/{flow_id}/versions/3")).json()
    assert _greeting(v3["definition"]) == "hello"  # v1's definition, republished
    # The draft now matches what went live (rollback goes through the draft).
    flow = (await api.get(f"/api/flows/{flow_id}")).json()
    assert _greeting(flow["definition"]) == "hello"

    # Publish + rollback are audited.
    ws = await _workspace_id(admin_engine, flow_id)
    async with admin_engine.begin() as conn:
        actions = [
            row.action
            for row in await conn.execute(
                text(
                    "SELECT action FROM audit_log WHERE workspace_id = :ws"
                    " AND target_id = :fid ORDER BY created_at"
                ),
                {"ws": ws, "fid": flow_id},
            )
        ]
    assert actions.count("flow.publish") == 2
    assert actions.count("flow.rollback") == 1


async def _agent_version(admin_engine: AsyncEngine, agent_id: str) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT active_version_id FROM agents WHERE id = :id"), {"id": agent_id}
                )
            ).scalar_one()
        )


def _agent_step_flow(agent_id: str) -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "ask",
                "type": "tamtree.agent_step",
                "position": [1.0, 0.0],
                "params": {"agent_id": agent_id},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "ask"}],
        "nodes_in_order": ["start", "ask"],
    }


def _pin(definition: dict[str, Any]) -> str | None:
    (node,) = [n for n in definition["nodes"] if n["id"] == "ask"]
    return cast("str | None", node["params"].get("agent_version_id"))


async def _seed_agent_version(
    admin_engine: AsyncEngine, ws: str, agent_id: str, version: int, instructions: str
) -> str:
    """A new agent version, made active — what an agent save does. Seeded as
    admin: the studio app here runs under the engine role, which owns flows,
    not agents."""
    version_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        if version == 1:
            await conn.execute(
                text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Pinned')"),
                {"id": agent_id, "ws": ws},
            )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, :v, :ins)"
            ),
            {"id": version_id, "ws": ws, "aid": agent_id, "v": version, "ins": instructions},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return version_id


async def test_publish_pins_agent_versions_and_the_draft_never_holds_them(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A published version runs the agent version it was published with;
    restore strips the pins; rollback keeps the old version's."""
    flow_id = await _create_flow(api, DRAFT_A)
    ws = await _workspace_id(admin_engine, flow_id)
    agent_id = str(uuid.uuid4())
    first = await _seed_agent_version(admin_engine, ws, agent_id, 1, "First.")
    await _save_draft(api, flow_id, _agent_step_flow(agent_id))

    await _publish(api, flow_id)  # v1 pins the first agent version
    v1 = (await api.get(f"/api/flows/{flow_id}/versions/1")).json()
    assert _pin(v1["definition"]) == first
    draft = (await api.get(f"/api/flows/{flow_id}")).json()["definition"]
    assert _pin(draft) is None

    assert (await api.get(f"/api/flows/{flow_id}/agent-drift")).json()["items"] == []
    second = await _seed_agent_version(admin_engine, ws, agent_id, 2, "Second.")
    # Saving the agent changes nothing that is live — and the editor is told.
    assert _pin((await api.get(f"/api/flows/{flow_id}/versions/1")).json()["definition"]) == first
    drift = (await api.get(f"/api/flows/{flow_id}/agent-drift")).json()["items"]
    assert drift == [
        {
            "place": "ask",
            "node_id": "ask",
            "member_index": None,
            "agent_id": agent_id,
            "agent_name": "Pinned",
            "pinned_version": 1,
            "current_version": 2,
        }
    ]

    await _publish(api, flow_id)  # v2 picks the new agent version up
    assert (await api.get(f"/api/flows/{flow_id}/agent-drift")).json()["items"] == []
    assert _pin((await api.get(f"/api/flows/{flow_id}/versions/2")).json()["definition"]) == second

    restored = await api.post(f"/api/flows/{flow_id}/versions/1/restore", json={}, headers=CSRF)
    assert restored.status_code == 200, restored.text
    assert _pin(restored.json()["definition"]) is None

    rolled = await api.post(f"/api/flows/{flow_id}/versions/1/rollback", headers=CSRF)
    assert rolled.status_code == 200, rolled.text
    v3 = (await api.get(f"/api/flows/{flow_id}/versions/3")).json()
    assert _pin(v3["definition"]) == first  # what v1 ran, not today's agent
    assert _pin((await api.get(f"/api/flows/{flow_id}")).json()["definition"]) is None


async def test_rollback_rejects_active_and_unpublished_targets(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    await _publish(api, flow_id)  # v1, active

    live = await api.post(f"/api/flows/{flow_id}/versions/1/rollback", headers=CSRF)
    assert live.status_code == 409
    assert "already live" in live.json()["error"]["message"]

    ws = await _workspace_id(admin_engine, flow_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions"
                " (id, workspace_id, flow_id, version, definition, status)"
                " VALUES (:id, :ws, :fid, 2, '{}'::jsonb, 'blocked')"
            ),
            {"id": str(uuid.uuid4()), "ws": ws, "fid": flow_id},
        )
    blocked = await api.post(f"/api/flows/{flow_id}/versions/2/rollback", headers=CSRF)
    assert blocked.status_code == 409
    assert "gate" in blocked.json()["error"]["message"]

    missing = await api.post(f"/api/flows/{flow_id}/versions/9/rollback", headers=CSRF)
    assert missing.status_code == 404


async def test_gated_rollback_stages_candidate_through_gate(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, system_client: FakeSystemClient
) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    await _publish(api, flow_id)  # v1
    await _save_draft(api, flow_id, DRAFT_B)
    await _publish(api, flow_id)  # v2 (active)

    # Attach a gate, then roll back: the candidate must land pending_gate.
    ws = await _workspace_id(admin_engine, flow_id)
    suite_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO eval_suites (id, workspace_id, name) VALUES (:id, :ws, 'Gate')"),
            {"id": suite_id, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO eval_cases (id, workspace_id, suite_id, name)"
                " VALUES (:id, :ws, :suite, 'c1')"
            ),
            {"id": str(uuid.uuid4()), "ws": ws, "suite": suite_id},
        )
    attach = await api.put(
        f"/api/flows/{flow_id}/gates/{suite_id}", json={"threshold": 0.9}, headers=CSRF
    )
    assert attach.status_code == 200, attach.text

    rolled = await api.post(f"/api/flows/{flow_id}/versions/1/rollback", headers=CSRF)
    assert rolled.status_code == 200, rolled.text
    # Gated: still on v2 while the gate runs the republished candidate.
    assert rolled.json()["published_version"] == 2
    assert rolled.json()["publish_status"] == "pending_gate"
    assert len(system_client.started) == 1
    assert system_client.started[0]["arg"].candidate_version == 3


# -- Restore to draft -------------------------------------


async def _audit_actions(admin_engine: AsyncEngine, flow_id: str) -> list[str]:
    ws = await _workspace_id(admin_engine, flow_id)
    async with admin_engine.begin() as conn:
        return [
            row.action
            for row in await conn.execute(
                text(
                    "SELECT action FROM audit_log WHERE workspace_id = :ws"
                    " AND target_id = :fid ORDER BY created_at"
                ),
                {"ws": ws, "fid": flow_id},
            )
        ]


async def test_restore_copies_a_version_into_the_draft_and_publishes_nothing(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, system_client: FakeSystemClient
) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    await _publish(api, flow_id)  # v1 = hello
    await _save_draft(api, flow_id, DRAFT_B)
    await _publish(api, flow_id)  # v2 = goodbye (active)
    await _save_draft(api, flow_id, _definition("work in progress"))

    restored = await api.post(f"/api/flows/{flow_id}/versions/1/restore", json={}, headers=CSRF)
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert _greeting(body["definition"]) == "hello"
    # Nothing published: v2 is still live, and no version row was staged.
    assert body["published_version"] == 2
    assert body["publish_status"] == "idle"
    listed = (await api.get(f"/api/flows/{flow_id}/versions")).json()["items"]
    assert [v["version"] for v in listed] == [2, 1]
    assert system_client.started == []

    # A draft edit like any other: a `restore` revision, and the draft it
    # replaced is still in Draft history.
    drafts = (await api.get(f"/api/flows/{flow_id}/drafts")).json()["items"]
    assert drafts[0]["source"] == "restore"
    held = [
        _greeting((await api.get(f"/api/flows/{flow_id}/drafts/{d['id']}")).json()["definition"])
        for d in drafts
    ]
    assert "work in progress" in held

    assert (await _audit_actions(admin_engine, flow_id)).count("flow.version_restore") == 1


async def test_restore_accepts_a_gate_failed_version_and_404s_a_missing_one(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    await _publish(api, flow_id)  # v1, active

    # Restoring a blocked version to fix it is the point — unlike rollback.
    ws = await _workspace_id(admin_engine, flow_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions"
                " (id, workspace_id, flow_id, version, definition, status)"
                " VALUES (:id, :ws, :fid, 2, CAST(:definition AS jsonb), 'blocked')"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": ws,
                "fid": flow_id,
                "definition": json.dumps(DRAFT_B),
            },
        )
    blocked = await api.post(f"/api/flows/{flow_id}/versions/2/restore", json={}, headers=CSRF)
    assert blocked.status_code == 200, blocked.text
    assert _greeting(blocked.json()["definition"]) == "goodbye"
    assert blocked.json()["published_version"] == 1

    # The live version is a valid source too: it is how "discard the draft" works.
    live = await api.post(f"/api/flows/{flow_id}/versions/1/restore", json={}, headers=CSRF)
    assert live.status_code == 200, live.text
    assert _greeting(live.json()["definition"]) == "hello"

    missing = await api.post(f"/api/flows/{flow_id}/versions/9/restore", json={}, headers=CSRF)
    assert missing.status_code == 404


async def test_restore_into_a_code_managed_flow_needs_the_override(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    await _publish(api, flow_id)  # v1 = hello
    await _save_draft(api, flow_id, DRAFT_B)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET managed_by = 'code' WHERE id = :id"), {"id": flow_id}
        )

    refused = await api.post(f"/api/flows/{flow_id}/versions/1/restore", json={}, headers=CSRF)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "managed_by_code"
    flow = (await api.get(f"/api/flows/{flow_id}")).json()
    assert _greeting(flow["definition"]) == "goodbye"

    forced = await api.post(
        f"/api/flows/{flow_id}/versions/1/restore",
        json={"override_managed": True},
        headers=CSRF,
    )
    assert forced.status_code == 200, forced.text
    assert _greeting(forced.json()["definition"]) == "hello"


# -- Publish notes ----------------------------------------


async def test_publish_keeps_what_changed_on_the_version(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow_id = await _create_flow(api, DRAFT_A)
    noted = await api.post(
        f"/api/flows/{flow_id}/publish", json={"note": "  First cut  "}, headers=CSRF
    )
    assert noted.status_code == 200, noted.text
    await _save_draft(api, flow_id, DRAFT_B)
    await _publish(api, flow_id)  # no body: still a publish, no note
    await _save_draft(api, flow_id, _definition("again"))
    blank = await api.post(f"/api/flows/{flow_id}/publish", json={"note": "  "}, headers=CSRF)
    assert blank.status_code == 200, blank.text

    listed = (await api.get(f"/api/flows/{flow_id}/versions")).json()["items"]
    assert [(v["version"], v["note"]) for v in listed] == [
        (3, None),
        (2, None),
        (1, "First cut"),
    ]
    detail = (await api.get(f"/api/flows/{flow_id}/versions/1")).json()
    assert detail["note"] == "First cut"

    too_long = await api.post(
        f"/api/flows/{flow_id}/publish", json={"note": "x" * 2001}, headers=CSRF
    )
    assert too_long.status_code == 422

    # Part of what was published: as immutable as the definition.
    async with admin_engine.connect() as conn:
        with pytest.raises(DBAPIError, match="immutable"):
            await conn.execute(
                text(
                    "UPDATE flow_versions SET note = 'rewritten'"
                    " WHERE flow_id = :fid AND version = 1"
                ),
                {"fid": flow_id},
            )
            await conn.commit()


# -- /v1 draft/publish semantics ----------------------------------------


@pytest.fixture
async def v1_api(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
    system_client: FakeSystemClient,
) -> AsyncIterator[httpx.AsyncClient]:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"v91-{ws_id[:8]}"},
        )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=ws_id,
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, system_client),
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def test_v1_put_saves_draft_only_and_publish_promotes(
    v1_api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    created = await v1_api.post("/v1/flows", json={"name": "g", "definition": DRAFT_A})
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    assert created.json()["version"] == 1  # create still publishes v1

    updated = await v1_api.put(f"/v1/flows/{flow_id}", json={"definition": DRAFT_B})
    assert updated.status_code == 200
    assert updated.json()["version"] == 1  # draft saved, nothing published

    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM flow_versions WHERE flow_id = :fid"),
                {"fid": flow_id},
            )
        ).scalar_one()
        draft = (
            await conn.execute(
                text("SELECT draft_definition FROM flows WHERE id = :fid"), {"fid": flow_id}
            )
        ).scalar_one()
    assert count == 1  # PUT created no version row
    assert _greeting(draft) == "goodbye"
    # But it did record a draft revision — an API save is undoable too.
    async with admin_engine.begin() as conn:
        sources = [
            row.source
            for row in await conn.execute(
                text("SELECT source FROM flow_draft_revisions WHERE flow_id = :fid"),
                {"fid": flow_id},
            )
        ]
    assert "api" in sources

    published = await v1_api.post(f"/v1/flows/{flow_id}/publish")
    assert published.status_code == 200, published.text
    assert published.json() == {"version": 2, "status": "published"}
    assert (await v1_api.get(f"/v1/flows/{flow_id}")).json()["version"] == 2


async def test_v1_publish_takes_an_optional_note(
    v1_api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """On `/v1`: additive — a body with `note` is kept on the version, and
    the bodyless publish above still works."""
    created = await v1_api.post("/v1/flows", json={"name": "noted", "definition": DRAFT_A})
    flow_id = created.json()["id"]
    await v1_api.put(f"/v1/flows/{flow_id}", json={"definition": DRAFT_B})
    published = await v1_api.post(
        f"/v1/flows/{flow_id}/publish", json={"note": "Say goodbye instead"}
    )
    assert published.status_code == 200, published.text
    assert published.json()["version"] == 2
    async with admin_engine.begin() as conn:
        note = (
            await conn.execute(
                text("SELECT note FROM flow_versions WHERE flow_id = :fid AND version = 2"),
                {"fid": flow_id},
            )
        ).scalar_one()
    assert note == "Say goodbye instead"


async def test_version_history_pages_filters_and_pins_live_and_latest(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A paged history keeps the live and the newest
    version on top whatever the filter, and pages the rest by version."""
    flow_id = await _create_flow(api, DRAFT_A)
    for n in range(5):  # v1..v5, alternating drafts; v5 is live
        await _save_draft(api, flow_id, DRAFT_B if n % 2 else DRAFT_A)
        await _publish(api, flow_id)
    ws = await _workspace_id(admin_engine, flow_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions"
                " (id, workspace_id, flow_id, version, definition, status)"
                " VALUES (:id, :ws, :fid, 6, CAST(:definition AS jsonb), 'blocked')"
            ),
            {"id": str(uuid.uuid4()), "ws": ws, "fid": flow_id, "definition": json.dumps(DRAFT_B)},
        )
    base = f"/api/flows/{flow_id}/versions"

    def numbers(rows: list[dict[str, Any]]) -> list[int]:
        return [row["version"] for row in rows]

    first = (await api.get(base, params={"status": "published", "limit": 2})).json()
    assert numbers(first["pinned"]) == [6, 5]  # latest (gate failed) and live
    assert numbers(first["items"]) == [4, 3]  # neither pinned row repeats
    assert first["next_before"] == 3
    second = (await api.get(base, params={"status": "published", "limit": 2, "before": 3})).json()
    assert numbers(second["items"]) == [2, 1] and second["next_before"] is None

    failed = (await api.get(base, params={"status": "gate_failed", "limit": 20})).json()
    assert numbers(failed["pinned"]) == [6, 5] and failed["items"] == []

    # Unpaged: every version, nothing pinned — what the pickers have always had.
    everything = (await api.get(base)).json()
    assert numbers(everything["items"]) == [6, 5, 4, 3, 2, 1]
    assert everything["pinned"] == [] and everything["next_before"] is None

    bad = await api.get(base, params={"status": "deleted"})
    assert bad.status_code == 422


# -- Delete versions with their runs ----------------------


async def _published_flow(api: httpx.AsyncClient, count: int) -> str:
    """A flow with v1..v{count} published; the last is live."""
    flow_id = await _create_flow(api, DRAFT_A)
    for n in range(count):
        await _save_draft(api, flow_id, DRAFT_B if n % 2 else DRAFT_A)
        await _publish(api, flow_id)
    return flow_id


async def _add_run(
    admin_engine: AsyncEngine, ws: str, flow_id: str, version: int, status: str = "succeeded"
) -> str:
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :fid, :v, :status, 'schedule')"
            ),
            {"id": run_id, "ws": ws, "fid": flow_id, "v": version, "status": status},
        )
    return run_id


async def _add_eval_run(
    admin_engine: AsyncEngine, ws: str, flow_id: str, version: int, status: str
) -> None:
    async with admin_engine.begin() as conn:
        suite = (
            await conn.execute(
                text(
                    "INSERT INTO eval_suites (workspace_id, name) VALUES (:ws, :name) RETURNING id"
                ),
                {"ws": ws, "name": f"suite {uuid.uuid4().hex[:8]}"},
            )
        ).scalar_one()
        await conn.execute(
            text(
                "INSERT INTO eval_runs (workspace_id, suite_id, flow_id, flow_version, status)"
                " VALUES (:ws, :suite, :fid, :v, :status)"
            ),
            {"ws": ws, "suite": suite, "fid": flow_id, "v": version, "status": status},
        )


async def _count(admin_engine: AsyncEngine, sql: str, **params: Any) -> int:
    async with admin_engine.connect() as conn:
        return int((await conn.execute(text(sql), params)).scalar_one())


async def test_deleting_versions_refuses_each_one_that_must_stay(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    # v1..v6 published (v6 live), then v7 gate-failed above it as the newest.
    flow_id = await _published_flow(api, 6)
    ws = await _workspace_id(admin_engine, flow_id)
    async with admin_engine.begin() as conn:
        for version, status in ((7, "blocked"),):
            await conn.execute(
                text(
                    "INSERT INTO flow_versions"
                    " (id, workspace_id, flow_id, version, definition, status)"
                    " VALUES (:id, :ws, :fid, :v, CAST(:definition AS jsonb), :status)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "ws": ws,
                    "fid": flow_id,
                    "v": version,
                    "definition": json.dumps(DRAFT_B),
                    "status": status,
                },
            )
    await _add_eval_run(admin_engine, ws, flow_id, 2, "running")
    await _add_run(admin_engine, ws, flow_id, 3, "awaiting_human")
    await _add_eval_run(admin_engine, ws, flow_id, 4, "succeeded")  # finished: no refusal

    resp = await api.post(
        f"/api/flows/{flow_id}/versions/delete",
        json={"versions": [1, 2, 3, 4, 6, 7, 9], "preview": True},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["preview"] is True
    assert sorted(body["deleted"]) == [1, 4]
    reasons = {row["version"]: row["reason"] for row in body["refused"]}
    assert reasons == {
        9: "there is no v9",
        7: "it is the newest version, so its number stays taken",
        6: "it is live",
        3: "a run of it hasn't finished",
        2: "a test run on it is still running",
    }
    assert body["eval_runs"] == 1  # v4's finished one would go with it
    # A preview deleted nothing.
    assert (
        await _count(
            admin_engine, "SELECT count(*) FROM flow_versions WHERE flow_id = :f", f=flow_id
        )
        == 7
    )


async def test_deleting_versions_takes_their_runs_completely_and_never_reuses_a_number(
    api: httpx.AsyncClient, object_store: InMemoryObjectStore, admin_engine: AsyncEngine
) -> None:
    flow_id = await _published_flow(api, 3)  # v3 live
    ws = await _workspace_id(admin_engine, flow_id)
    run_old = await _add_run(admin_engine, ws, flow_id, 1)
    run_kept = await _add_run(admin_engine, ws, flow_id, 3)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                " VALUES (:ws, :run, 1, 'run_started', '{}'::jsonb)"
            ),
            {"ws": ws, "run": run_old},
        )
        asset = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO assets (id, workspace_id, name, kind, mime_type, size_bytes,"
                " storage_key, content_hash, created_by_run_id)"
                " VALUES (:id, :ws, 'clip', 'image', 'image/png', 3, :key, 'h', :run)"
            ),
            {"id": asset, "ws": ws, "key": f"ws/{ws}/assets/{asset}", "run": run_old},
        )
    await _add_eval_run(admin_engine, ws, flow_id, 1, "succeeded")
    payload_key = f"ws/{ws}/runs/{run_old}/output.json"
    kept_key = f"ws/{ws}/runs/{run_kept}/output.json"
    asset_key = f"ws/{ws}/assets/{asset}/content"
    for key in (payload_key, kept_key, asset_key):
        await object_store.put_json(key, {"x": 1})

    resp = await api.post(
        f"/api/flows/{flow_id}/versions/delete", json={"versions": [1]}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["deleted"] == [1] and resp.json()["runs"] == 1

    # No orphan run, event, asset or eval run; the other version's run stays.
    for sql in (
        "SELECT count(*) FROM runs WHERE id = :r",
        "SELECT count(*) FROM run_events WHERE run_id = :r",
        "SELECT count(*) FROM assets WHERE created_by_run_id = :r",
    ):
        assert await _count(admin_engine, sql, r=run_old) == 0, sql
    assert await _count(admin_engine, "SELECT count(*) FROM runs WHERE id = :r", r=run_kept) == 1
    # … and no orphan blob: the run's payloads and its asset's bytes are gone.
    assert await object_store.get_json(payload_key) is None
    assert await object_store.get_json(asset_key) is None
    assert await object_store.get_json(kept_key) == {"x": 1}
    assert (
        await _count(
            admin_engine,
            "SELECT count(*) FROM eval_runs WHERE flow_id = :f AND flow_version = 1",
            f=flow_id,
        )
        == 0
    )
    listed = (await api.get(f"/api/flows/{flow_id}/versions")).json()["items"]
    assert [row["version"] for row in listed] == [3, 2]

    # Audited by the handler, once, with what went.
    async with admin_engine.connect() as conn:
        audits = (
            await conn.execute(
                text(
                    "SELECT metadata FROM audit_log WHERE target_id = :f"
                    " AND action = 'flow.versions_delete'"
                ),
                {"f": flow_id},
            )
        ).all()
    assert len(audits) == 1
    assert audits[0].metadata["versions"] == [1] and audits[0].metadata["runs"] == 1

    # The next publish is v4, never a freed number.
    await _save_draft(api, flow_id, DRAFT_A)
    assert (await _publish(api, flow_id))["published_version"] == 4


@pytest.fixture
async def app_role_api(
    app_engine: AsyncEngine, registry: PluginRegistry, system_client: FakeSystemClient
) -> AsyncIterator[httpx.AsyncClient]:
    """The API as deployed: requests on the non-owner `tamtree_app` role
    (`runtime_database_url`), not the engine role this file's `ws_app` uses."""
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, system_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p91-test-secret-0123456789abcdef"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "App Role",
                "email": f"versions-app-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def test_deleting_versions_works_on_the_deployed_app_role(
    app_role_api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Under `tamtree_app`: the role it runs as in deployment needs DELETE
    on `flow_versions` (migration 1792600000) — the engine-role tests above
    could not see that it was missing."""
    flow_id = await _published_flow(app_role_api, 3)
    ws = await _workspace_id(admin_engine, flow_id)
    await _add_run(admin_engine, ws, flow_id, 1)
    await _add_eval_run(admin_engine, ws, flow_id, 1, "succeeded")
    resp = await app_role_api.post(
        f"/api/flows/{flow_id}/versions/delete", json={"versions": [1]}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["deleted"] == [1] and resp.json()["runs"] == 1


# -- A crew publishes only with every agent set; for older versions ----


def _crew_flow(lead_agent_id: str | None, members: list[dict[str, Any]]) -> dict[str, Any]:
    params: dict[str, Any] = {"members": members}
    if lead_agent_id is not None:
        params["agent_id"] = lead_agent_id
    return {
        "flow_type": "crew",
        "nodes": [
            {"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": params}
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


def _members(definition: dict[str, Any]) -> list[dict[str, Any]]:
    (lead,) = [n for n in definition["nodes"] if n["id"] == "lead"]
    return cast("list[dict[str, Any]]", lead["params"]["members"])


async def test_publish_refuses_a_crew_lead_or_member_without_an_agent(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Save takes a half-built crew; Publish names each missing agent."""
    flow_id = await _create_flow(api, DRAFT_A)
    ws = await _workspace_id(admin_engine, flow_id)
    agent_id = str(uuid.uuid4())
    await _seed_agent_version(admin_engine, ws, agent_id, 1, "Lead.")
    await _save_draft(api, flow_id, _crew_flow(None, [{"name": "Writer", "instructions": "W."}]))

    refused = await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    assert refused.status_code == 422, refused.text
    issues = refused.json()["error"]["issues"]
    assert [(i["title"], i["node_id"], i["field"]) for i in issues] == [
        ("workflow.crew_agent_missing", "lead", "agent_id"),
        ("workflow.crew_agent_missing", "lead", "members[0]"),
    ]

    await _save_draft(
        api, flow_id, _crew_flow(agent_id, [{"name": "Writer", "agent_id": agent_id}])
    )
    await _publish(api, flow_id)


async def test_rollback_and_restore_turn_blank_members_into_agents(
    app_role_api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A version from before comes back with its blank members made
    agents, so a rollback passes the publish gate in one click."""
    api = app_role_api
    flow_id = await _create_flow(api, DRAFT_A)
    ws = await _workspace_id(admin_engine, flow_id)
    agent_id = str(uuid.uuid4())
    await _seed_agent_version(admin_engine, ws, agent_id, 1, "Lead.")
    await _save_draft(
        api, flow_id, _crew_flow(agent_id, [{"name": "Writer", "agent_id": agent_id}])
    )
    await _publish(api, flow_id)  # v1, live
    legacy = _crew_flow(agent_id, [{"name": "Writer", "instructions": "Write it up."}])
    async with admin_engine.begin() as conn:  # v2: published earlier, not live
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition, status)"
                " VALUES (:id, :ws, :fid, 2, CAST(:definition AS jsonb), 'published')"
            ),
            {"id": str(uuid.uuid4()), "ws": ws, "fid": flow_id, "definition": json.dumps(legacy)},
        )

    restored = await api.post(f"/api/flows/{flow_id}/versions/2/restore", json={}, headers=CSRF)
    assert restored.status_code == 200, restored.text
    [member] = _members(restored.json()["definition"])
    assert member["agent_id"] and "instructions" not in member

    rolled = await api.post(f"/api/flows/{flow_id}/versions/2/rollback", headers=CSRF)
    assert rolled.status_code == 200, rolled.text
    [member] = _members((await api.get(f"/api/flows/{flow_id}/versions/3")).json()["definition"])
    async with admin_engine.begin() as conn:
        name, instructions = (
            await conn.execute(
                text(
                    "SELECT a.name, v.instructions FROM agents a"
                    " JOIN agent_versions v ON v.id = a.active_version_id WHERE a.id = :id"
                ),
                {"id": member["agent_id"]},
            )
        ).one()
    assert "· Writer" in name and instructions == "Write it up."  # restore made one too
    assert member.get("agent_version_id")  # pinned like any other agent
