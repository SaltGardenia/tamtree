"""Acceptance: the studio flow surface end to end — session-auth flows
CRUD, a draft test-run whose definition snapshot rides `input_ref` with
`flow_version = 0`, real execution through a live worker sharing the API's
object store, the per-node output endpoint, and the SSE stream (replay from
the start and `Last-Event-ID` re-attach)."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_DEFAULT, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_kernel.errors import RunError
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}

DRAFT_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "greet",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "greet"}],
    "nodes_in_order": ["start", "greet"],
}

# The same flow rooted in a Sub-workflow Trigger — what makes it callable as a
# Run Sub-workflow target or a Loop body.
SUBFLOW_DEFINITION: dict[str, Any] = dict(
    DRAFT_DEFINITION,
    nodes=[
        {"id": "start", "type": "tamtree.subworkflow_trigger", "position": [0.0, 0.0]},
        DRAFT_DEFINITION["nodes"][1],
    ],
)


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()  # real tamtree-nodes plugin via entry points
    return reg


@pytest.fixture
async def stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[FastAPI]:
    """The vertical: session-auth app + live worker. The object store is
    shared between the API (writes the draft snapshot) and the worker (reads
    it back in `load_execution_plan`) — as the file:// volume is in dev."""
    object_store = InMemoryObjectStore()
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=object_store,
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
        events=RedisRunEventStream(redis_client),
    )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),  # /v1 bootstrap ws; studio ignores it
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="studio-test-secret-0123456789abcdef"),
    )
    async with create_worker(temporal_env.client, worker_ctx, TQ_DEFAULT):
        yield app


@pytest.fixture
async def api(stack: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Studio Tester",
                "email": f"studio-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _create_flow(api: httpx.AsyncClient, name: str = "draft flow") -> dict[str, Any]:
    response = await api.post(
        "/api/flows", json={"name": name, "definition": DRAFT_DEFINITION}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def _wait_terminal(api: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    for _ in range(200):
        run: dict[str, Any] = (await api.get(f"/api/runs/{run_id}")).json()
        if run["status"] in ("succeeded", "failed", "cancelled"):
            return run
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_id} never reached a terminal status")


# -- flows CRUD ----------------------------------------------------------------


async def test_flow_draft_crud_roundtrip(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    assert flow["published_version"] == 0  # drafts never publish (that's)
    assert flow["definition"]["nodes_in_order"] == ["start", "greet"]

    got = (await api.get(f"/api/flows/{flow['id']}")).json()
    # Only the single-flow GET says who holds the edit lock
    # (nobody, here); every other response leaves it out.
    assert got.pop("edit_lock") == {
        "held": False,
        "holder": None,
        "acquired_at": None,
        "renewed_at": None,
        "stale": False,
    }
    assert flow.pop("edit_lock") is None
    assert got == flow

    listed = (await api.get("/api/flows")).json()
    assert flow["id"] in [item["id"] for item in listed["items"]]

    changed = dict(DRAFT_DEFINITION, nodes_in_order=["start", "greet"])
    updated = await api.put(
        f"/api/flows/{flow['id']}",
        json={"name": "renamed", "definition": changed},
        headers=CSRF,
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "renamed"
    assert updated.json()["published_version"] == 0  # draft saves never version

    deleted = await api.delete(f"/api/flows/{flow['id']}", headers=CSRF)
    assert deleted.status_code == 204
    assert (await api.get(f"/api/flows/{flow['id']}")).status_code == 404


async def test_flow_list_sends_summaries_and_pages_by_keyset(api: httpx.AsyncClient) -> None:
    """The list carries no draft definition (only its step count), and
    `limit` + `cursor` page it newest-edited first without gaps or repeats."""
    made = [await _create_flow(api, name=f"page-{i}") for i in range(3)]
    listed = (await api.get("/api/flows")).json()
    assert listed["next_cursor"] is None
    mine = [item for item in listed["items"] if item["id"] in {f["id"] for f in made}]
    assert len(mine) == 3
    assert all("definition" not in item for item in mine)
    assert {item["step_count"] for item in mine} == {len(DRAFT_DEFINITION["nodes"])}

    every = [item["id"] for item in listed["items"]]
    paged: list[str] = []
    cursor: str | None = None
    while True:
        query = "/api/flows?limit=2" + (f"&cursor={cursor}" if cursor else "")
        page = (await api.get(query)).json()
        paged += [item["id"] for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert paged == every
    assert (await api.get("/api/flows?cursor=not-a-cursor")).status_code == 422


async def test_flow_reports_the_children_it_runs(api: httpx.AsyncClient) -> None:
    """Workflow-v3: `sub_workflow_ids` is what lets `/flows` nest a loop
    body under the flow that owns it. Derived from the definition on every
    read, so it cannot drift the way a stored `parent_flow_id` would."""
    child = await _create_flow(api, name="enrich leads")
    crew_child = await _create_flow(api, name="triage crew")
    plain = await _create_flow(api, name="ordinary flow")
    assert plain["sub_workflow_ids"] == []

    # All three child-flow step types, and both param spellings: Loop and
    # Sub-workflow keep the id in `flow_id`, Crew in `crew_flow_id`.
    parent_definition = dict(
        DRAFT_DEFINITION,
        nodes=[
            DRAFT_DEFINITION["nodes"][0],
            {
                "id": "each",
                "type": "tamtree.loop",
                "position": [1.0, 0.0],
                "params": {"flow_id": child["id"]},
            },
            {
                "id": "again",
                "type": "tamtree.subworkflow",
                "position": [2.0, 0.0],
                "params": {"flow_id": child["id"]},
            },
            {
                "id": "crew",
                "type": "tamtree.crew",
                "position": [3.0, 0.0],
                "params": {"crew_flow_id": crew_child["id"]},
            },
        ],
        connections=[],
        nodes_in_order=["start", "each", "again", "crew"],
    )
    created = await api.post(
        "/api/flows", json={"name": "parent", "definition": parent_definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    parent = created.json()

    # Two steps run the same child; the listing wants the set, not the multiset.
    assert parent["sub_workflow_ids"] == sorted([child["id"], crew_child["id"]])

    # Draft-first, deliberately unlike `has_subworkflow_trigger`: a Loop added
    # and not yet published must still nest, or `/flows` shows a stale tree.
    assert parent["published_version"] == 0
    listed = (await api.get("/api/flows")).json()["items"]
    children = {item["id"]: item["sub_workflow_ids"] for item in listed}
    assert children[parent["id"]] == sorted([child["id"], crew_child["id"]])
    assert children[child["id"]] == []
    assert children[plain["id"]] == []

    # A reference to a flow that no longer exists is kept, not filtered: the
    # listing tolerates a dangling id and the canvas card flags it.
    removed = await api.delete(f"/api/flows/{crew_child['id']}", headers=CSRF)
    assert removed.status_code in (200, 204), removed.text
    after = (await api.get(f"/api/flows/{parent['id']}")).json()
    assert crew_child["id"] in after["sub_workflow_ids"]


async def test_flow_reports_whether_it_is_callable_as_a_subworkflow(
    api: httpx.AsyncClient,
) -> None:
    """`has_subworkflow_trigger` is what lets the Loop/Run
    Sub-workflow picker offer only the flows the engine will accept, instead of
    every pipeline — the failure it replaces was "flow … has no Sub-workflow
    Trigger" raised after the parent run had already started."""
    plain = await _create_flow(api, name="ordinary flow")
    assert plain["has_subworkflow_trigger"] is False

    created = await api.post(
        "/api/flows", json={"name": "loop body", "definition": SUBFLOW_DEFINITION}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    body = created.json()
    # An unpublished sub-workflow still reports true (draft), so the picker can
    # list it as "publish first" rather than hide a body still being built.
    assert body["published_version"] == 0
    assert body["has_subworkflow_trigger"] is True

    published = await api.post(f"/api/flows/{body['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    assert published.json()["has_subworkflow_trigger"] is True

    # Draft edits do not change what a parent loads: the published version
    # still carries the trigger, so the flag holds until the next publish.
    edited = await api.put(
        f"/api/flows/{body['id']}",
        json={"name": "loop body", "definition": DRAFT_DEFINITION},
        headers=CSRF,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["has_subworkflow_trigger"] is True

    listed = (await api.get("/api/flows")).json()["items"]
    flags = {item["id"]: item["has_subworkflow_trigger"] for item in listed}
    assert flags[body["id"]] is True
    assert flags[plain["id"]] is False


async def test_code_managed_flow_requires_override_to_hand_edit(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A `managed_by: code` flow's source of truth is the repo. A draft
    PUT that changes the definition is refused (409) unless `override_managed`,
    which the studio sets only after its explicit-override confirm."""
    flow = await _create_flow(api, name="coded flow")
    # a push would set this; stamp it directly here (git_sync owns the push path)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET managed_by = 'code' WHERE id = :id"), {"id": flow["id"]}
        )

    got = (await api.get(f"/api/flows/{flow['id']}")).json()
    assert got["managed_by"] == "code"

    changed = dict(DRAFT_DEFINITION, nodes_in_order=["start", "greet"])
    blocked = await api.put(f"/api/flows/{flow['id']}", json={"definition": changed}, headers=CSRF)
    assert blocked.status_code == 409, blocked.text
    assert blocked.json()["error"]["code"] == "managed_by_code"

    overridden = await api.put(
        f"/api/flows/{flow['id']}",
        json={"definition": changed, "override_managed": True},
        headers=CSRF,
    )
    assert overridden.status_code == 200, overridden.text
    # provenance is sticky: a hand-edit doesn't take the flow out of code management
    assert overridden.json()["managed_by"] == "code"


CREW_DEFINITION: dict[str, Any] = {
    "flow_type": "crew",
    "nodes": [{"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": {}}],
    "connections": [],
    "nodes_in_order": ["lead"],
}


async def test_crew_flow_create_sets_type_and_queue(api: httpx.AsyncClient) -> None:
    response = await api.post(
        "/api/flows",
        json={"name": "support crew", "flow_type": "crew", "definition": CREW_DEFINITION},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["flow_type"] == "crew"
    assert body["definition"]["flow_type"] == "crew"

    row = (await api.get(f"/api/flows/{body['id']}")).json()
    assert row["flow_type"] == "crew"


async def test_crew_flow_cannot_be_test_run(api: httpx.AsyncClient) -> None:
    """A crew root runs through the harness, not the pipeline path — a test run
    must be refused with a clear 409, not a cryptic activity crash."""
    created = await api.post(
        "/api/flows",
        json={"name": "no-run crew", "flow_type": "crew", "definition": CREW_DEFINITION},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    resp = await api.post(f"/api/flows/{created.json()['id']}/test-run", headers=CSRF)
    assert resp.status_code == 409, resp.text
    error = resp.json()["error"]
    assert error["code"] == "conflict"
    assert "conversation" in error["message"]


async def test_flow_description_create_update_duplicate(api: httpx.AsyncClient) -> None:
    """`description` (listing conformance): settable on create, updatable in
    place, and carried byte-for-byte into a duplicate — the same "copied
    verbatim" contract `draft_definition` already gets."""
    created = await api.post(
        "/api/flows",
        json={
            "name": "described flow",
            "definition": DRAFT_DEFINITION,
            "description": "Handles support triage.",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow = created.json()
    assert flow["description"] == "Handles support triage."

    fetched = await api.get(f"/api/flows/{flow['id']}")
    assert fetched.json()["description"] == "Handles support triage."

    updated = await api.put(
        f"/api/flows/{flow['id']}", json={"description": "Escalates refunds."}, headers=CSRF
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["description"] == "Escalates refunds."

    duplicated = await api.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)
    assert duplicated.status_code == 201, duplicated.text
    assert duplicated.json()["description"] == "Escalates refunds."


async def test_flow_description_defaults_to_none(api: httpx.AsyncClient) -> None:
    """No backfill: a flow created without a description reads `None`, the
    honest render `EntityCard` falls back to "No description yet" for."""
    flow = await _create_flow(api, name="undescribed flow")
    assert flow["description"] is None


async def test_type_switch_reroutes_and_flips_run_guard(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """crew-canvas trivial switch: posting a definition whose flow_type
    differs from the stored row re-derives BOTH `flow_type` and `task_queue` in
    the one update (`_flow_routing`), and the run guard flips with it — a
    pipeline switched to a crew now 409s on a test run. No dedicated server
    endpoint: the ordinary draft PUT carries the switch."""
    flow = await _create_flow(api, name="switch me")
    assert flow["flow_type"] == "pipeline"
    # A pipeline test-run is accepted (202) before the switch.

    async with admin_engine.begin() as conn:
        before = (
            await conn.execute(
                text("SELECT flow_type, task_queue FROM flows WHERE id = :id"),
                {"id": flow["id"]},
            )
        ).one()
    assert (before.flow_type, before.task_queue) == ("pipeline", "tq-default")

    # Switch to a crew by posting the crew starter definition.
    switched = await api.put(
        f"/api/flows/{flow['id']}",
        json={"definition": CREW_DEFINITION},
        headers=CSRF,
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["flow_type"] == "crew"

    async with admin_engine.begin() as conn:
        after = (
            await conn.execute(
                text("SELECT flow_type, task_queue FROM flows WHERE id = :id"),
                {"id": flow["id"]},
            )
        ).one()
    assert (after.flow_type, after.task_queue) == ("crew", "tq-crew")

    # The run guard flipped: the switched-to-crew flow now refuses a test run.
    resp = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    assert resp.status_code == 409, resp.text

    # Switching back to a pipeline reroutes to tq-default again.
    back = await api.put(
        f"/api/flows/{flow['id']}",
        json={"definition": DRAFT_DEFINITION},
        headers=CSRF,
    )
    assert back.status_code == 200, back.text
    assert back.json()["flow_type"] == "pipeline"
    async with admin_engine.begin() as conn:
        restored = (
            await conn.execute(
                text("SELECT flow_type, task_queue FROM flows WHERE id = :id"),
                {"id": flow["id"]},
            )
        ).one()
    assert (restored.flow_type, restored.task_queue) == ("pipeline", "tq-default")


async def test_invalid_draft_rejected(api: httpx.AsyncClient) -> None:
    definition = {
        "flow_type": "pipeline",
        "nodes": [{"id": "x", "type": "no.such_node", "position": [0.0, 0.0]}],
        "connections": [],
        "nodes_in_order": ["x"],
    }
    response = await api.post(
        "/api/flows", json={"name": "bad", "definition": definition}, headers=CSRF
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_rejected_definition_speaks_the_run_taxonomy(api: httpx.AsyncClient) -> None:
    """The 422 carries `issues` — one RFC 9457 object per defect, in the
    same vocabulary a failed run uses — alongside the unchanged envelope,
    so the editor renders a rejected publish with the run banner's machinery and
    every existing client keeps reading exactly what it read before."""
    definition = {
        "flow_type": "crew",
        "nodes": [{"id": "m", "type": "tamtree.llm_chat", "position": [0.0, 0.0], "params": {}}],
        "connections": [],
        "nodes_in_order": ["m"],
    }
    response = await api.post(
        "/api/flows",
        json={"name": "leaderless", "flow_type": "crew", "definition": definition},
        headers=CSRF,
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    # Envelope, untouched.
    assert error["code"] == "validation_error"
    assert error["message"] == "flow definition is invalid"
    assert all(isinstance(detail, str) for detail in error["detail"])

    issues = error["issues"]
    assert len(issues) == len(error["detail"])
    no_lead = next(issue for issue in issues if issue["title"] == "workflow.missing_agent_root")
    assert no_lead["type"] == "tamtree:error:workflow.missing_agent_root"
    assert no_lead["category"] == "workflow"
    # A publish-time issue has no run and therefore no `ERR-` report to resolve.
    assert "instance" not in no_lead
    # Never `platform`: the author's own definition is never our bug to own.
    assert {issue["category"] for issue in issues} == {"workflow"}


async def test_crew_with_two_leads_rejected_node_anchored(api: httpx.AsyncClient) -> None:
    """DoD-1: a crew with two Agent leads is rejected at save, and the issue is
    anchored to the extra lead node so the editor can chip it."""
    definition = {
        "flow_type": "crew",
        "nodes": [
            {"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": {}},
            {"id": "lead2", "type": "tamtree.agent", "position": [200.0, 0.0], "params": {}},
        ],
        "connections": [],
        "nodes_in_order": ["lead", "lead2"],
    }
    response = await api.post(
        "/api/flows",
        json={"name": "two-lead crew", "flow_type": "crew", "definition": definition},
        headers=CSRF,
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert any("lead2" in detail and "one lead" in detail for detail in error["detail"])


async def test_pre_existing_invalid_crew_draft_still_loads(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Repair path: a crew draft that is invalid under the rules
    (saved before them, or corrupted) must still open in the editor so the user
    can fix it — loading never validates. Only save/publish/test-run 422."""
    created = await api.post(
        "/api/flows",
        json={"name": "old crew", "flow_type": "crew", "definition": CREW_DEFINITION},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    invalid = {
        "flow_type": "crew",
        "nodes": [
            {"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": {}},
            {"id": "lead2", "type": "tamtree.agent", "position": [200.0, 0.0], "params": {}},
        ],
        "connections": [],
        "nodes_in_order": ["lead", "lead2"],
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET draft_definition = CAST(:d AS jsonb) WHERE id = :id"),
            {"d": json.dumps(invalid), "id": flow_id},
        )
    got = await api.get(f"/api/flows/{flow_id}")
    assert got.status_code == 200, got.text
    assert got.json()["definition"]["nodes_in_order"] == ["lead", "lead2"]


async def test_studio_flows_require_session(stack: FastAPI) -> None:
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anon:
        assert (await anon.get("/api/flows")).status_code == 401
        response = await anon.post(
            "/api/flows", json={"name": "x", "definition": DRAFT_DEFINITION}, headers=CSRF
        )
        assert response.status_code == 401


async def test_flows_are_workspace_scoped(api: httpx.AsyncClient, stack: FastAPI) -> None:
    flow = await _create_flow(api, name="mine")
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        register = await other.post(
            "/api/auth/register",
            json={
                "name": "Other",
                "email": f"other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201
        assert (await other.get(f"/api/flows/{flow['id']}")).status_code == 404
        listed = (await other.get("/api/flows")).json()
        assert flow["id"] not in [item["id"] for item in listed["items"]]


# -- duplicate / clone ------------------------------------------------


async def _add_viewer(
    api: httpx.AsyncClient, stack: FastAPI, admin_engine: AsyncEngine
) -> httpx.AsyncClient:
    """A second, viewer-role client in the same workspace as `api`'s owner."""
    from argon2 import PasswordHasher

    hasher = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)
    workspace_id = (await api.get("/api/auth/me")).json()["workspace_id"]
    email = f"viewer-{uuid.uuid4().hex[:10]}@example.com"
    password = "viewer pass long enough"
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Viewer') RETURNING id"
                ),
                {"email": email, "hash": hasher.hash(password)},
            )
        ).one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'viewer')"
            ),
            {"ws": workspace_id, "user": str(row.id)},
        )
    transport = httpx.ASGITransport(app=stack)
    viewer = httpx.AsyncClient(transport=transport, base_url="http://test")
    login = await viewer.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
    )
    assert login.status_code == 200, login.text
    return viewer


async def test_duplicate_makes_an_independent_draft(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api, name="orig flow")

    dup = await api.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)
    assert dup.status_code == 201, dup.text
    copy = dup.json()
    assert copy["id"] != flow["id"]
    assert copy["name"] == "orig flow (copy)"
    assert copy["published_version"] == 0
    assert copy["is_active"] is False
    assert copy["definition"] == flow["definition"]  # draft copied verbatim

    # Editing the copy must not touch the source: change the Set node's field.
    changed = json.loads(json.dumps(DRAFT_DEFINITION))
    changed["nodes"][1]["params"]["fields"]["greeting"] = "changed"
    await api.put(f"/api/flows/{copy['id']}", json={"definition": changed}, headers=CSRF)
    source_after = (await api.get(f"/api/flows/{flow['id']}")).json()
    assert source_after["definition"]["nodes"][1]["params"]["fields"]["greeting"] == "hello"
    copy_after = (await api.get(f"/api/flows/{copy['id']}")).json()
    assert copy_after["definition"]["nodes"][1]["params"]["fields"]["greeting"] == "changed"


async def test_duplicate_dedups_the_name(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api, name="report")
    first = await api.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)
    assert first.json()["name"] == "report (copy)"
    second = await api.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)
    assert second.json()["name"] == "report (copy 2)"
    # Duplicating a copy chains predictably rather than colliding.
    third = await api.post(f"/api/flows/{first.json()['id']}/duplicate", headers=CSRF)
    assert third.json()["name"] == "report (copy) (copy)"


async def test_duplicate_is_workspace_scoped_404(api: httpx.AsyncClient, stack: FastAPI) -> None:
    flow = await _create_flow(api, name="mine to keep")
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        register = await other.post(
            "/api/auth/register",
            json={
                "name": "Other",
                "email": f"other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201
        resp = await other.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "not_found"


async def test_duplicate_forbidden_for_viewer(
    api: httpx.AsyncClient, stack: FastAPI, admin_engine: AsyncEngine
) -> None:
    flow = await _create_flow(api, name="viewer cannot copy")
    viewer = await _add_viewer(api, stack, admin_engine)
    try:
        resp = await viewer.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "forbidden"
    finally:
        await viewer.aclose()


async def test_duplicate_copies_no_versions_or_active_pointer(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow = await _create_flow(api, name="published source")
    await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)

    copy = (await api.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)).json()
    assert copy["published_version"] == 0

    async with admin_engine.begin() as conn:
        versions = (
            await conn.execute(
                text("SELECT count(*) AS n FROM flow_versions WHERE flow_id = :id"),
                {"id": copy["id"]},
            )
        ).one()
        active = (
            await conn.execute(
                text("SELECT active_version_id FROM flows WHERE id = :id"),
                {"id": copy["id"]},
            )
        ).one()
    assert versions.n == 0
    assert active.active_version_id is None


async def test_duplicate_writes_audit_row(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow = await _create_flow(api, name="audited copy")
    copy = (await api.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)).json()

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT action, target_type, target_id, metadata FROM audit_log"
                    " WHERE action = 'flow.duplicate' AND target_id = :id"
                ),
                {"id": copy["id"]},
            )
        ).one()
    assert row.target_type == "flow"
    assert str(row.target_id) == copy["id"]
    assert row.metadata["source_flow_id"] == flow["id"]


async def test_duplicate_preserves_the_source_folder(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api, name="filed flow")
    folder = await api.post("/api/folders", json={"name": "Campaigns"}, headers=CSRF)
    assert folder.status_code == 201, folder.text
    folder_id = folder.json()["id"]
    filed = await api.put(
        f"/api/flows/{flow['id']}/organization",
        json={"folder_id": folder_id, "tag_ids": []},
        headers=CSRF,
    )
    assert filed.status_code == 200, filed.text
    assert filed.json()["folder_id"] == folder_id

    copy = (await api.post(f"/api/flows/{flow['id']}/duplicate", headers=CSRF)).json()
    # The duplicate lands in the same folder as its source (INSERT … SELECT
    # carries folder_id), rather than silently unfiled.
    assert copy["folder_id"] == folder_id


# -- publish + activation lifecycle ----------------------------------------


async def test_publish_versions_the_draft(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow = await _create_flow(api)
    assert flow["published_version"] == 0
    assert flow["is_active"] is False

    published = await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    assert published.json()["published_version"] == 1

    republished = await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    assert republished.json()["published_version"] == 2

    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT version, status, published_by FROM flow_versions"
                    " WHERE flow_id = :id ORDER BY version"
                ),
                {"id": flow["id"]},
            )
        ).all()
    assert [row.version for row in rows] == [1, 2]
    assert all(row.status == "published" and row.published_by is not None for row in rows)


async def _seed_published_agent(engine: AsyncEngine, workspace_id: str) -> str:
    """An agent with an active version — what `resolve_agent` needs to find."""
    agent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": agent_id, "ws": workspace_id, "name": f"Agent {agent_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Be helpful.')"
            ),
            {"id": version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


def _crew_referencing(
    agent_id: str, *, members: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    params: dict[str, Any] = {"agent_id": agent_id}
    if members is not None:
        params["members"] = members
    return {
        "flow_type": "crew",
        "nodes": [
            {"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": params}
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


async def _post_crew(api: httpx.AsyncClient, name: str, definition: dict[str, Any]) -> Any:
    return await api.post(
        "/api/flows",
        json={"name": name, "flow_type": "crew", "definition": definition},
        headers=CSRF,
    )


class TestAgentReferencesAreGatedInTheRunsLanguage:
    """The P-AGENTS reference gate, extended and re-voiced.

    The gate itself is not new: `_check_agent_attachment` has refused a flow
    whose `ai_root` node names an agent with no published active version since,
    at save and again at publish. Two things were missing.

    **Crew members were never checked at all.** They live in the lead's
    `members` param (composition is per-flow, decision 1), so a walk over node
    params could not see them — which is how a crew with a dangling member agent
    saved, published, and then died in `_resolve_member_agents` at 3am.

    **And the refusal did not speak the taxonomy**: a bare `409 conflict` with
    no code and no coordinates, while the run it prevented would have failed
    with `resource.agent_unresolvable`. Now both surfaces say the same thing.
    """

    async def test_a_crew_whose_lead_and_members_resolve_publishes(
        self, api: httpx.AsyncClient, admin_engine: AsyncEngine
    ) -> None:
        workspace_id = (await api.get("/api/auth/me")).json()["workspace_id"]
        lead = await _seed_published_agent(admin_engine, workspace_id)
        member = await _seed_published_agent(admin_engine, workspace_id)
        created = await _post_crew(
            api,
            "resolvable crew",
            _crew_referencing(lead, members=[{"name": "Billing", "agent_id": member}]),
        )
        assert created.status_code == 201, created.text
        published = await api.post(f"/api/flows/{created.json()['id']}/publish", headers=CSRF)
        assert published.status_code == 200, published.text

    async def test_an_unresolvable_lead_is_refused_with_the_code_a_run_would_use(
        self, api: httpx.AsyncClient
    ) -> None:
        ghost = str(uuid.uuid4())
        refused = await _post_crew(api, "dangling crew", _crew_referencing(ghost))
        # The HTTP contract is unchanged — clients have handled 409 `conflict`
        # from this gate for a while, and a machine-readable issue list is
        # no reason to move it.
        assert refused.status_code == 409, refused.text
        error = refused.json()["error"]
        assert error["code"] == "conflict"

        issues = error["issues"]
        assert [issue["title"] for issue in issues] == ["resource.agent_unresolvable"]
        assert issues[0]["category"] == "resource"
        # Coordinates the editor opens on — a message alone leaves the author
        # hunting for which node names the missing agent.
        assert (issues[0]["node_id"], issues[0]["field"]) == ("lead", "agent_id")
        assert ghost in str(issues[0]["detail"])

    async def test_an_unresolvable_member_is_refused_too(
        self, api: httpx.AsyncClient, admin_engine: AsyncEngine
    ) -> None:
        """The gap this task closes: the lead resolves, so every earlier check
        passed and the crew shipped with a member that could not be built."""
        workspace_id = (await api.get("/api/auth/me")).json()["workspace_id"]
        lead = await _seed_published_agent(admin_engine, workspace_id)
        ghost = str(uuid.uuid4())
        refused = await _post_crew(
            api,
            "dangling member",
            _crew_referencing(lead, members=[{"name": "Billing", "agent_id": ghost}]),
        )
        assert refused.status_code == 409, refused.text
        issues = refused.json()["error"]["issues"]
        assert [issue["title"] for issue in issues] == ["resource.agent_unresolvable"]
        assert ghost in str(issues[0]["detail"])
        # Anchored to the lead: members are a projection of that node, so
        # it is the only real node the canvas could highlight.
        assert issues[0]["node_id"] == "lead"

    async def test_every_unresolvable_reference_is_reported_at_once(
        self, api: httpx.AsyncClient
    ) -> None:
        """One save, one list — the way `validate_flow` has always worked. The
        gate used to raise on the first missing id, so a crew with three dead
        references took three round trips to learn about three problems."""
        ghosts = [str(uuid.uuid4()) for _ in range(3)]
        refused = await _post_crew(
            api,
            "all dangling",
            _crew_referencing(
                ghosts[0],
                members=[
                    {"name": "Billing", "agent_id": ghosts[1]},
                    {"name": "Support", "agent_id": ghosts[2]},
                ],
            ),
        )
        assert refused.status_code == 409, refused.text
        reported = str(refused.json()["error"]["issues"])
        assert all(ghost in reported for ghost in ghosts)

    async def test_a_member_configured_inline_references_nothing(
        self, api: httpx.AsyncClient, admin_engine: AsyncEngine
    ) -> None:
        """The negative that keeps the check honest: a member with no `agent_id`
        is configured in the flow itself and has nothing to resolve, so it must
        not be dragged into the gate."""
        workspace_id = (await api.get("/api/auth/me")).json()["workspace_id"]
        lead = await _seed_published_agent(admin_engine, workspace_id)
        created = await _post_crew(
            api,
            "inline member",
            _crew_referencing(lead, members=[{"name": "Billing", "instructions": "Refunds."}]),
        )
        assert created.status_code == 201, created.text


async def test_draft_flow_cannot_activate(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    response = await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


async def test_activation_lifecycle_roundtrip(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)

    activated = await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)
    assert activated.status_code == 200, activated.text
    assert activated.json()["is_active"] is True
    # idempotent: re-activating re-converges instead of erroring
    assert (await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)).json()[
        "is_active"
    ] is True

    listed = (await api.get("/api/flows")).json()
    by_id = {item["id"]: item for item in listed["items"]}
    assert by_id[flow["id"]]["is_active"] is True

    deactivated = await api.post(f"/api/flows/{flow['id']}/deactivate", headers=CSRF)
    assert deactivated.json()["is_active"] is False
    assert (await api.post(f"/api/flows/{flow['id']}/deactivate", headers=CSRF)).json()[
        "is_active"
    ] is False


async def test_manual_triggers_register_nothing(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The registration seam runs on activate but manual triggers never
    register (they fire from the editor/API); webhook rows land,
    schedule rows."""
    flow = await _create_flow(api)
    await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)
    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM triggers WHERE flow_id = :id"), {"id": flow["id"]}
            )
        ).scalar_one()
    assert count == 0


async def test_lifecycle_is_workspace_scoped(api: httpx.AsyncClient, stack: FastAPI) -> None:
    flow = await _create_flow(api)
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        register = await other.post(
            "/api/auth/register",
            json={
                "name": "Other",
                "email": f"other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201
        for verb in ("publish", "activate", "deactivate"):
            response = await other.post(f"/api/flows/{flow['id']}/{verb}", headers=CSRF)
            assert response.status_code == 404, verb


# -- draft test-run --------------------------------------------------------------


async def test_draft_test_run_executes_the_snapshot(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    started = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    assert started.status_code == 202, started.text
    run = started.json()
    assert run["flow_version"] == 0  # 0 marks a draft test run

    finished = await _wait_terminal(api, run["id"])
    assert finished["status"] == "succeeded"
    assert finished["flow_name"] == "draft flow"  # Run reads carry the flow name
    assert finished["trigger_type"] == "api"
    assert finished["step_count"] == 2

    steps = (await api.get(f"/api/runs/{run['id']}/steps")).json()["items"]
    assert [step["node_id"] for step in steps] == ["start", "greet"]
    assert all(step["status"] == "succeeded" for step in steps)

    output = (await api.get(f"/api/runs/{run['id']}/nodes/greet/output")).json()
    assert output["node_id"] == "greet"
    items = output["ports"]["main"]
    assert items[0]["json"]["greeting"] == "hello"


async def test_run_definition_serves_the_draft_snapshot(api: httpx.AsyncClient) -> None:
    """A draft test-run can say what it executed, which is the whole point.

    The snapshot has always been written (`draft_definition_key`, recorded as
    `input_ref`); nothing served it, so `/runs/:id` could not draw a run map for
    any draft run and fell back to the live draft for everything else it needed
    the wiring for.

    The draft is edited *after* the run here on purpose: the assertion is not
    that the endpoint returns a definition, it is that it returns the one the
    run was handed rather than the one the flow has now.
    """
    flow = await _create_flow(api)
    started = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    run = started.json()
    await _wait_terminal(api, run["id"])

    edited = await api.put(
        f"/api/flows/{flow['id']}",
        json={
            "definition": {
                "flow_type": "pipeline",
                "nodes": [
                    {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]}
                ],
                "connections": [],
                "nodes_in_order": ["start"],
            }
        },
        headers=CSRF,
    )
    assert edited.status_code == 200, edited.text

    served = await api.get(f"/api/runs/{run['id']}/definition")
    assert served.status_code == 200, served.text
    body = served.json()
    assert body["source"] == "snapshot"
    assert body["flow_version"] == 0
    assert [node["id"] for node in body["definition"]["nodes"]] == ["start", "greet"]


async def test_run_definition_serves_the_published_version(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The other half of the same question, through the same route.

    The run row is written directly because starting a *published* run needs a
    trigger or `/v1`, and what is under test is which definition the route
    reaches for — not how the run came to exist.
    """
    flow = await _create_flow(api)
    published = await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        ws = (
            await conn.execute(
                text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow["id"]}
            )
        ).scalar_one()
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type) VALUES (:id, :ws, :flow, 1, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": ws, "flow": flow["id"]},
        )
    served = (await api.get(f"/api/runs/{run_id}/definition")).json()
    assert served["source"] == "version"
    assert served["flow_version"] == 1
    assert [node["id"] for node in served["definition"]["nodes"]] == ["start", "greet"]


async def test_run_definition_serves_an_eval_case_runs_snapshot(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A draft eval case run's `input_ref` is its trigger input, not its
    definition (the gateway stages the snapshot at `draft_definition_key`
    alone), so reading the definition off `input_ref` answered 500 — and the
    editor showed "This run can't be drawn" for every run Run all made. The
    snapshot key is where every draft run's definition lives."""
    flow = await _create_flow(api)
    started = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    run = started.json()
    await _wait_terminal(api, run["id"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET input_ref = input_ref || '.trigger' WHERE id = :id"),
            {"id": run["id"]},
        )
    served = await api.get(f"/api/runs/{run['id']}/definition")
    assert served.status_code == 200, served.text
    assert [node["id"] for node in served.json()["definition"]["nodes"]] == ["start", "greet"]


async def test_run_definition_serves_a_crew_chat_runs_snapshot(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A Studio chat that starts a draft crew stages the snapshot at
    `draft_definition_key` but records no `input_ref`, and the route used to
    gate on `input_ref` — so every crew chat run opened in the editor said
    "This run can't be drawn" while the crew engine had read that very
    snapshot to run it. Simulated by clearing `input_ref` on a test-run."""
    flow = await _create_flow(api)
    started = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    run = started.json()
    await _wait_terminal(api, run["id"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET input_ref = NULL WHERE id = :id"), {"id": run["id"]}
        )
    served = await api.get(f"/api/runs/{run['id']}/definition")
    assert served.status_code == 200, served.text
    assert served.json()["source"] == "snapshot"
    assert [node["id"] for node in served.json()["definition"]["nodes"]] == ["start", "greet"]


async def test_run_definition_on_a_draft_run_without_a_snapshot_is_404(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A draft run from before snapshots has nothing at the key: still a 404,
    the honest answer, not the live draft."""
    flow = await _create_flow(api)
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        ws = (
            await conn.execute(
                text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow["id"]}
            )
        ).scalar_one()
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type) VALUES (:id, :ws, :flow, 0, 'succeeded', 'chat')"
            ),
            {"id": run_id, "ws": ws, "flow": flow["id"]},
        )
    response = await api.get(f"/api/runs/{run_id}/definition")
    assert response.status_code == 404


async def test_run_definition_on_unknown_run_is_404(api: httpx.AsyncClient) -> None:
    response = await api.get(f"/api/runs/{uuid.uuid4()}/definition")
    assert response.status_code == 404


async def test_test_run_on_unknown_flow_is_404(api: httpx.AsyncClient) -> None:
    response = await api.post(f"/api/flows/{uuid.uuid4()}/test-run", headers=CSRF)
    assert response.status_code == 404


async def test_test_run_refuses_an_unpublished_sub_workflow(api: httpx.AsyncClient) -> None:
    """Issues batch 2 #1: a draft that runs a never-published child is refused
    with a warning naming it — and *no run is created*. It used to start, fail
    in the engine's planner, and leave the run `queued` with the worker
    logging errors in the background."""
    created = await api.post(
        "/api/flows", json={"name": "beat", "definition": SUBFLOW_DEFINITION}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    child = created.json()
    parent_definition = dict(
        DRAFT_DEFINITION,
        nodes=[
            DRAFT_DEFINITION["nodes"][0],
            {
                "id": "per_beat",
                "type": "tamtree.subworkflow",
                "position": [1.0, 0.0],
                "params": {"flow_id": child["id"]},
            },
        ],
        connections=[{"from_node": "start", "to_node": "per_beat"}],
        nodes_in_order=["start", "per_beat"],
    )
    created = await api.post(
        "/api/flows", json={"name": "parent", "definition": parent_definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    parent = created.json()
    runs_before = (await api.get("/api/runs")).json()["items"]

    refused = await api.post(f"/api/flows/{parent['id']}/test-run", headers=CSRF)
    assert refused.status_code == 409, refused.text
    error = refused.json()["error"]
    assert "“beat”" in error["message"]
    assert "not published" in error["message"]
    assert error["detail"] == ["step 'per_beat' runs “beat”, which has no published version"]
    assert (await api.get("/api/runs")).json()["items"] == runs_before

    published = await api.post(f"/api/flows/{child['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    started = await api.post(f"/api/flows/{parent['id']}/test-run", headers=CSRF)
    assert started.status_code == 202, started.text


# -- resolved output contract ---------------------------------------------


async def test_contract_offers_a_triggers_fields_before_it_has_ever_run(
    api: httpx.AsyncClient,
) -> None:
    """The whole point of a declared/authored contract: a fresh flow can be
    mapped without executing anything."""
    definition = dict(
        DRAFT_DEFINITION,
        nodes=[
            {
                "id": "start",
                "type": "tamtree.manual_trigger",
                "position": [0.0, 0.0],
                "params": {
                    "input_schema": {
                        "type": "object",
                        "properties": {"topic": {"type": "string"}},
                        "required": ["topic"],
                    }
                },
            },
            DRAFT_DEFINITION["nodes"][1],
        ],
    )
    created = await api.post(
        "/api/flows", json={"name": "contract flow", "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    flow = created.json()

    contract = (await api.get(f"/api/flows/{flow['id']}/steps/start/contract")).json()
    assert contract["provenance"] == "authored"
    assert contract["sources"] == ["authored"]
    assert [(f["name"], f["type"], f["required"]) for f in contract["fields"]] == [
        ("topic", "string", True)
    ]
    assert contract["sample_source"] is None  # a declaration has no values
    assert contract["drift"] == []


async def test_contract_reads_the_shape_the_last_run_produced(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    started = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    run = started.json()
    assert (await _wait_terminal(api, run["id"]))["status"] == "succeeded"

    contract = (await api.get(f"/api/flows/{flow['id']}/steps/greet/contract")).json()
    assert contract["provenance"] == "observed"
    assert (contract["sample_source"], contract["run_id"]) == ("run", run["id"])
    greeting = next(f for f in contract["fields"] if f["name"] == "greeting")
    # Is subscript-only, so the row carries the path a pill can paste.
    assert (greeting["type"], greeting["sample"], greeting["expression"]) == (
        "string",
        "hello",
        '["greeting"]',
    )


async def test_contract_for_a_step_that_is_not_in_the_draft_is_404(
    api: httpx.AsyncClient,
) -> None:
    flow = await _create_flow(api)
    response = await api.get(f"/api/flows/{flow['id']}/steps/absent/contract")
    assert response.status_code == 404


async def test_preview_run_simulate_flag_reaches_the_workflow(
    api: httpx.AsyncClient, temporal_env: WorkflowEnvironment
) -> None:
    """Editor Preview run: `{"simulate": true}` rides `RunInput` into
    the started workflow (the harness then mocks side-effecting tools)."""
    flow = await _create_flow(api, name="preview flow")
    started = await api.post(
        f"/api/flows/{flow['id']}/test-run", json={"simulate": True}, headers=CSRF
    )
    assert started.status_code == 202, started.text
    run = started.json()
    assert (await _wait_terminal(api, run["id"]))["status"] == "succeeded"

    history = await temporal_env.client.get_workflow_handle(f"run-{run['id']}").fetch_history()
    start_event = history.events[0].workflow_execution_started_event_attributes
    run_input = json.loads(start_event.input.payloads[0].data)
    assert run_input["simulate"] is True


async def _create_topic_flow(api: httpx.AsyncClient) -> dict[str, Any]:
    """A draft that reads the trigger payload: `greet` copies `$json['topic']`."""
    definition = dict(
        DRAFT_DEFINITION,
        nodes=[
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"greeting": "{{ $json['topic'] }}"}},
            },
        ],
    )
    response = await api.post(
        "/api/flows", json={"name": "payload flow", "definition": definition}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_test_run_input_reaches_the_trigger(api: httpx.AsyncClient) -> None:
    """The editor's trigger payload is injected as the trigger's item, so an
    expression over `$json` resolves exactly as it does on a `/v1 …/run`."""
    flow = await _create_topic_flow(api)
    started = await api.post(
        f"/api/flows/{flow['id']}/test-run",
        json={"input": {"topic": "the water cycle"}},
        headers=CSRF,
    )
    assert started.status_code == 202, started.text
    run = started.json()
    assert (await _wait_terminal(api, run["id"]))["status"] == "succeeded"

    output = (await api.get(f"/api/runs/{run['id']}/nodes/greet/output")).json()
    assert output["ports"]["main"][0]["json"]["greeting"] == "the water cycle"


async def test_test_run_without_input_still_emits_one_empty_item(
    api: httpx.AsyncClient,
) -> None:
    """No payload keeps the pre-existing behaviour: the manual trigger emits a
    single empty item, so the same flow runs with nothing to read — the
    whole-string expression resolves to the raw missing value."""
    flow = await _create_topic_flow(api)
    started = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    assert started.status_code == 202, started.text
    run = started.json()
    assert (await _wait_terminal(api, run["id"]))["status"] == "succeeded"

    output = (await api.get(f"/api/runs/{run['id']}/nodes/greet/output")).json()
    assert output["ports"]["main"][0]["json"]["greeting"] is None


async def test_test_run_input_is_not_saved_into_the_draft(api: httpx.AsyncClient) -> None:
    """The payload is run state: it rides the request and the stored draft is
    untouched (sample data that *is* saved with the flow is `pinned_data`)."""
    flow = await _create_topic_flow(api)
    started = await api.post(
        f"/api/flows/{flow['id']}/test-run",
        json={"input": {"topic": "photosynthesis"}},
        headers=CSRF,
    )
    assert started.status_code == 202, started.text

    reloaded = (await api.get(f"/api/flows/{flow['id']}")).json()
    assert reloaded["definition"]["pinned_data"] == {}
    assert reloaded["definition"] == flow["definition"]


# -- pinned data + partial execution ---------------------------------------

PINNED_START = [{"json": {"seed": "s1"}, "binary": None}]


async def _create_pinned_flow(api: httpx.AsyncClient) -> dict[str, Any]:
    definition = dict(DRAFT_DEFINITION, pinned_data={"start": PINNED_START})
    response = await api.post(
        "/api/flows", json={"name": "pinned flow", "definition": definition}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_publish_strips_pinned_data(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    flow = await _create_pinned_flow(api)
    assert flow["definition"]["pinned_data"] == {"start": PINNED_START}  # draft keeps pins
    published = await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    async with admin_engine.begin() as conn:
        definition = (
            await conn.execute(
                text("SELECT definition FROM flow_versions WHERE flow_id = :id"),
                {"id": flow["id"]},
            )
        ).scalar_one()
    assert definition["pinned_data"] == {}


async def test_publish_strips_test_data_provenance_with_the_fixture(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A source is a statement *about* a fixture, so it leaves with it.

    Left behind, a published definition would claim "from run #x" for a payload
    that publishing has already removed — which is worse than saying nothing,
    because it reads as a payload the published flow still uses."""
    definition = dict(
        DRAFT_DEFINITION,
        pinned_data={"start": PINNED_START},
        settings={
            "test_data_sources": {
                "start": {"kind": "previous_run", "run_id": "r1", "at": "2026-08-18T00:00:00Z"}
            }
        },
    )
    created = await api.post(
        "/api/flows", json={"name": "sourced flow", "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    flow = created.json()
    assert flow["definition"]["settings"]["test_data_sources"]["start"]["run_id"] == "r1"

    published = await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    async with admin_engine.begin() as conn:
        stored = (
            await conn.execute(
                text("SELECT definition FROM flow_versions WHERE flow_id = :id"),
                {"id": flow["id"]},
            )
        ).scalar_one()
    assert stored["pinned_data"] == {}
    assert stored["settings"]["test_data_sources"] == {}


async def test_run_from_node_uses_pinned_upstream(api: httpx.AsyncClient) -> None:
    flow = await _create_pinned_flow(api)
    started = await api.post(
        f"/api/flows/{flow['id']}/test-run",
        json={"start_node_id": "greet"},
        headers=CSRF,
    )
    assert started.status_code == 202, started.text

    finished = await _wait_terminal(api, started.json()["id"])
    assert finished["status"] == "succeeded"

    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    by_node = {step["node_id"]: step for step in steps}
    assert set(by_node) == {"start", "greet"}
    assert by_node["start"]["status"] == "succeeded"  # pre-completed from the pin
    assert by_node["start"]["duration_ms"] == 0
    # Metered-spend contract: the replayed step says it never ran, so its zero
    # reads "pinned, not re-run" rather than "free".
    assert by_node["start"]["origin"] == "pinned"
    assert by_node["greet"]["origin"] == "executed"
    run = (await api.get(f"/api/runs/{finished['id']}")).json()
    assert (run["pinned_steps"], run["metered_steps"], run["unpriced_steps"]) == (1, 0, 0)

    output = (await api.get(f"/api/runs/{finished['id']}/nodes/greet/output")).json()
    item = output["ports"]["main"][0]["json"]
    assert item == {"seed": "s1", "greeting": "hello"}  # pin flowed into the set node


async def test_run_from_node_runs_an_unpinned_trigger(api: httpx.AsyncClient) -> None:
    """The step right after a Manual Trigger with no test data: the trigger
    runs as part of the partial run instead of the run being refused — the
    case a fresh two-step flow hits on its very first "Run from here"."""
    flow = await _create_flow(api)  # no pins
    started = await api.post(
        f"/api/flows/{flow['id']}/test-run",
        json={"start_node_id": "greet"},
        headers=CSRF,
    )
    assert started.status_code == 202, started.text

    finished = await _wait_terminal(api, started.json()["id"])
    assert finished["status"] == "succeeded"
    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    by_node = {step["node_id"]: step for step in steps}
    assert by_node["start"]["origin"] == "executed"
    assert by_node["greet"]["origin"] == "executed"


async def test_run_from_node_runs_unpinned_upstream_actions_first(
    api: httpx.AsyncClient,
) -> None:
    """Two steps back from a trigger, nothing pinned: the run is not refused.
    The unpinned steps before the start step run first, then it does."""
    definition = dict(
        DRAFT_DEFINITION,
        nodes=[
            *DRAFT_DEFINITION["nodes"],
            {
                "id": "again",
                "type": "tamtree.set",
                "position": [2.0, 0.0],
                "params": {"fields": {"again": "yes"}},
            },
        ],
        connections=[
            *DRAFT_DEFINITION["connections"],
            {"from_node": "greet", "to_node": "again"},
        ],
        nodes_in_order=["start", "greet", "again"],
    )
    created = await api.post(
        "/api/flows", json={"name": "three steps", "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    started = await api.post(
        f"/api/flows/{created.json()['id']}/test-run",
        json={"start_node_id": "again"},
        headers=CSRF,
    )
    assert started.status_code == 202, started.text

    finished = await _wait_terminal(api, started.json()["id"])
    assert finished["status"] == "succeeded"
    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    assert {step["node_id"]: step["origin"] for step in steps} == {
        "start": "executed",
        "greet": "executed",
        "again": "executed",
    }
    output = (await api.get(f"/api/runs/{finished['id']}/nodes/again/output")).json()
    assert output["ports"]["main"][0]["json"] == {"greeting": "hello", "again": "yes"}


def _three_step_definition() -> dict[str, Any]:
    return dict(
        DRAFT_DEFINITION,
        nodes=[
            *DRAFT_DEFINITION["nodes"],
            {
                "id": "again",
                "type": "tamtree.set",
                "position": [2.0, 0.0],
                "params": {"fields": {"again": "yes"}},
            },
        ],
        connections=[
            *DRAFT_DEFINITION["connections"],
            {"from_node": "greet", "to_node": "again"},
        ],
        nodes_in_order=["start", "greet", "again"],
    )


async def test_scope_step_with_a_source_run_runs_one_step(api: httpx.AsyncClient) -> None:
    """Test with run #X, then test `greet` alone. The
    trigger takes #X's recorded output, `greet` runs, `again` does not, and the
    new run records where its data came from."""
    created = await api.post(
        "/api/flows",
        json={"name": "scoped", "definition": _three_step_definition()},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    source = await api.post(f"/api/flows/{flow_id}/test-run", headers=CSRF)
    assert (await _wait_terminal(api, source.json()["id"]))["status"] == "succeeded"

    body = {"start_node_id": "greet", "scope": "step", "source_run_id": source.json()["id"]}
    preflight = await api.post(f"/api/flows/{flow_id}/run-plan", json=body, headers=CSRF)
    assert preflight.status_code == 200, preflight.text
    assert {step["node_id"]: step["how"] for step in preflight.json()["plan"]} == {
        "start": "recorded",
        "greet": "run",
        "again": "skipped",
    }

    started = await api.post(f"/api/flows/{flow_id}/test-run", json=body, headers=CSRF)
    assert started.status_code == 202, started.text
    assert [step["how"] for step in started.json()["plan"]] == ["recorded", "run", "skipped"]
    finished = await _wait_terminal(api, started.json()["id"])
    assert finished["status"] == "succeeded"
    assert (finished["replay_of_run_id"], finished["replay_scope"], finished["replay_step"]) == (
        source.json()["id"],
        "step",
        "greet",
    )
    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    assert {step["node_id"]: step["origin"] for step in steps} == {
        "start": "pinned",
        "greet": "executed",
    }
    # The reused row says where its output came from.
    by_id = {step["node_id"]: step for step in steps}
    assert (by_id["start"]["source"], by_id["start"]["source_run_id"]) == (
        "recorded",
        source.json()["id"],
    )
    assert by_id["start"]["stale"] is False
    assert (by_id["greet"]["source"], by_id["greet"]["stale"]) == (None, False)


async def test_rerun_and_stop_before_reach_the_plan_and_the_run(api: httpx.AsyncClient) -> None:
    """Continue from `greet` on run #X, running the recorded
    trigger again and stopping before `again`. The plan says so, each row
    carries its options and default, and the run ends cleanly at the stop."""
    created = await api.post(
        "/api/flows",
        json={"name": "rerun", "definition": _three_step_definition()},
        headers=CSRF,
    )
    flow_id = created.json()["id"]
    source = await api.post(f"/api/flows/{flow_id}/test-run", headers=CSRF)
    assert (await _wait_terminal(api, source.json()["id"]))["status"] == "succeeded"

    body = {
        "start_node_id": "greet",
        "scope": "from",
        "source_run_id": source.json()["id"],
        "rerun": ["start"],
        "stop_before": ["again"],
    }
    preflight = await api.post(f"/api/flows/{flow_id}/run-plan", json=body, headers=CSRF)
    assert preflight.status_code == 200, preflight.text
    plan = {step["node_id"]: step for step in preflight.json()["plan"]}
    assert {node_id: step["how"] for node_id, step in plan.items()} == {
        "start": "run",
        "greet": "run",
        "again": "stopped",
    }
    # continue-gating: the author named the trigger to run again, and every
    # other step before the start is recorded, so nothing blocks.
    assert preflight.json()["blocked"] is None
    assert preflight.json()["starts"] == []
    # Unchanged and recorded: the row would reuse by default; the request chose Run.
    assert plan["start"]["default"] == "reuse"
    assert plan["start"]["recorded_cost"] is not None
    assert {option["source"] for option in plan["again"]["options"] if option["available"]} >= {
        "run",
        "stop",
    }

    started = await api.post(f"/api/flows/{flow_id}/test-run", json=body, headers=CSRF)
    assert started.status_code == 202, started.text
    finished = await _wait_terminal(api, started.json()["id"])
    assert finished["status"] == "succeeded"
    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    assert {step["node_id"]: step["origin"] for step in steps} == {
        "start": "executed",
        "greet": "executed",
    }

    unknown = await api.post(
        f"/api/flows/{flow_id}/run-plan", json={**body, "rerun": ["ghost"]}, headers=CSRF
    )
    assert unknown.status_code == 422


async def test_a_step_reused_after_it_changed_is_recorded_stale(api: httpx.AsyncClient) -> None:
    """`greet` is edited after run #X, then the run resumes
    from `again` reusing #X's `greet`. The plan names the changed field, and
    the reused row is recorded stale."""
    created = await api.post(
        "/api/flows",
        json={"name": "stale", "definition": _three_step_definition()},
        headers=CSRF,
    )
    flow_id = created.json()["id"]
    source = await api.post(f"/api/flows/{flow_id}/test-run", headers=CSRF)
    assert (await _wait_terminal(api, source.json()["id"]))["status"] == "succeeded"
    edited = _three_step_definition()
    edited["nodes"] = [
        {**node, "params": {"fields": {**node["params"]["fields"], "edited": "yes"}}}
        if node["id"] == "greet"
        else node
        for node in edited["nodes"]
    ]
    updated = await api.put(f"/api/flows/{flow_id}", json={"definition": edited}, headers=CSRF)
    assert updated.status_code == 200, updated.text

    body = {"start_node_id": "again", "scope": "from", "source_run_id": source.json()["id"]}
    preflight = await api.post(f"/api/flows/{flow_id}/run-plan", json=body, headers=CSRF)
    greet = next(step for step in preflight.json()["plan"] if step["node_id"] == "greet")
    assert greet["how"] == "recorded"
    assert [change["path"] for change in greet["changed"]] == ["params.fields.edited"]
    assert greet["default"] == "reuse"  # changed, but before the start

    started = await api.post(f"/api/flows/{flow_id}/test-run", json=body, headers=CSRF)
    finished = await _wait_terminal(api, started.json()["id"])
    assert finished["status"] == "succeeded"
    steps = {
        step["node_id"]: step
        for step in (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    }
    assert (steps["greet"]["source"], steps["greet"]["stale"]) == ("recorded", True)
    assert steps["start"]["stale"] is False


async def test_source_run_of_another_flow_is_422(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    other = await _create_flow(api, name="other flow")
    source = await api.post(f"/api/flows/{other['id']}/test-run", headers=CSRF)
    response = await api.post(
        f"/api/flows/{flow['id']}/run-plan",
        json={"start_node_id": "greet", "scope": "step", "source_run_id": source.json()["id"]},
        headers=CSRF,
    )
    assert response.status_code == 422


# -- Ephemeral Test step ------------------------------------


async def test_test_step_matches_a_real_run_and_leaves_no_run(api: httpx.AsyncClient) -> None:
    """Parity: the step's output from a Test step is the output a run of
    the same draft records, and the Test step adds nothing to the runs list."""
    flow = await _create_flow(api)
    started = await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    run = await _wait_terminal(api, started.json()["id"])
    assert run["status"] == "succeeded"
    recorded = (await api.get(f"/api/runs/{run['id']}/nodes/greet/output")).json()["ports"]
    runs_before = (await api.get("/api/runs", params={"flow_id": flow["id"]})).json()["items"]

    tested = await api.post(f"/api/flows/{flow['id']}/nodes/greet/test-step", json={}, headers=CSRF)
    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert body["status"] == "succeeded"
    assert body["ports"]["main"][0]["json"] == recorded["main"][0]["json"]
    # The trigger had no data, so it ran first and is named in the plan.
    assert [step["node_id"] for step in body["upstream"]] == ["start"]
    assert {step["node_id"]: step["how"] for step in body["plan"]} == {
        "start": "run",
        "greet": "run",
    }
    runs_after = (await api.get("/api/runs", params={"flow_id": flow["id"]})).json()["items"]
    assert len(runs_after) == len(runs_before)


async def test_test_step_takes_inline_inputs_and_unsaved_edits(api: httpx.AsyncClient) -> None:
    flow = await _create_topic_flow(api)
    edited = dict(flow["definition"])
    edited["nodes"] = [
        flow["definition"]["nodes"][0],
        {
            **flow["definition"]["nodes"][1],
            "params": {"fields": {"greeting": "Hi {{ $json['topic'] }}"}},
        },
    ]
    tested = await api.post(
        f"/api/flows/{flow['id']}/nodes/greet/test-step",
        json={
            "definition": edited,
            "inputs": {"main": [{"json": {"topic": "a"}}, {"json": {"topic": "b"}}]},
            "item": 1,
        },
        headers=CSRF,
    )
    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert body["upstream"] == []
    assert [item["json"]["greeting"] for item in body["ports"]["main"]] == ["Hi b"]


async def test_test_step_dry_runs_an_http_post_and_shows_what_it_would_send(
    api: httpx.AsyncClient,
) -> None:
    definition = dict(
        DRAFT_DEFINITION,
        nodes=[
            DRAFT_DEFINITION["nodes"][0],
            {
                "id": "post",
                "type": "tamtree.http_request",
                "position": [1.0, 0.0],
                "params": {
                    "method": "POST",
                    "url": "https://orders.invalid/api/orders",
                    "body": {"sku": "A-1"},
                },
            },
        ],
        connections=[{"from_node": "start", "to_node": "post"}],
        nodes_in_order=["start", "post"],
    )
    created = await api.post(
        "/api/flows", json={"name": "poster", "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    tested = await api.post(
        f"/api/flows/{created.json()['id']}/nodes/post/test-step", json={}, headers=CSRF
    )
    assert tested.status_code == 200, tested.text
    body = tested.json()
    # `orders.invalid` cannot resolve: had the call gone out, the step failed.
    assert body["status"] == "succeeded", body
    assert body["dry_run"] is True
    assert body["ports"]["main"][0]["json"]["status"] == "dry_run"
    assert body["sent"]["method"] == "POST"
    assert body["sent"]["body"] == {"sku": "A-1"}
    post_plan = next(step for step in body["plan"] if step["node_id"] == "post")
    assert (post_plan["side_effecting"], post_plan["mode"]) == (True, "dry_run")


async def test_test_step_tests_with_a_case(api: httpx.AsyncClient) -> None:
    """4.1/4.2: a test case as the Test with source — its trigger items are
    the input the upstream trigger passes through."""
    flow = await _create_topic_flow(api)
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={
            "name": "topic from the case",
            "fixture": {
                "v": 1,
                "scope": {"kind": "flow"},
                "trigger": {"items": [{"json": {"topic": "from the case"}}]},
            },
        },
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    tested = await api.post(
        f"/api/flows/{flow['id']}/nodes/greet/test-step",
        json={"source": {"case_id": saved.json()["id"]}},
        headers=CSRF,
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["ports"]["main"][0]["json"]["greeting"] == "from the case"
    # The bench shows every earlier step's data from the same test: here the
    # trigger, passing the case's payload on.
    upstream = tested.json()["upstream_outputs"]
    assert upstream["start"]["main"][0]["json"]["topic"] == "from the case"


async def _topic_flow_with_typed_values_and_case(api: httpx.AsyncClient) -> tuple[str, str]:
    """A topic flow whose trigger holds typed values (its pin), plus a case
    with different trigger items."""
    flow = await _create_topic_flow(api)
    definition = dict(flow["definition"], pinned_data={"start": [{"json": {"topic": "typed"}}]})
    updated = await api.put(
        f"/api/flows/{flow['id']}", json={"definition": definition}, headers=CSRF
    )
    assert updated.status_code == 200, updated.text
    saved = await api.post(
        f"/api/flows/{flow['id']}/test-cases",
        json={
            "name": "from the case",
            "fixture": {
                "v": 1,
                "scope": {"kind": "flow"},
                "trigger": {"items": [{"json": {"topic": "from the case"}}]},
            },
        },
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    return flow["id"], saved.json()["id"]


async def test_a_picked_case_wins_over_the_triggers_typed_values(api: httpx.AsyncClient) -> None:
    """The trigger's pin is for runs with no case.
    With a case picked, testing a later step runs the trigger on the case's
    items instead of precompleting it from the pin."""
    flow_id, case_id = await _topic_flow_with_typed_values_and_case(api)
    tested = await api.post(
        f"/api/flows/{flow_id}/nodes/greet/test-step",
        json={"source": {"case_id": case_id}},
        headers=CSRF,
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["ports"]["main"][0]["json"]["greeting"] == "from the case"
    plan = await api.post(
        f"/api/flows/{flow_id}/run-plan",
        json={"case_id": case_id, "start_node_id": "greet", "scope": "from"},
        headers=CSRF,
    )
    assert plan.status_code == 200, plan.text
    assert {step["node_id"]: step["how"] for step in plan.json()["plan"]}["start"] != "pinned"


async def test_with_no_case_the_triggers_typed_values_are_used(api: httpx.AsyncClient) -> None:
    flow_id, _ = await _topic_flow_with_typed_values_and_case(api)
    tested = await api.post(f"/api/flows/{flow_id}/nodes/greet/test-step", json={}, headers=CSRF)
    assert tested.status_code == 200, tested.text
    assert tested.json()["ports"]["main"][0]["json"]["greeting"] == "typed"


async def test_test_step_with_a_case_runs_a_step_only_referenced_past_a_mock(
    api: httpx.AsyncClient,
) -> None:
    """The case mocks `greet`, so the wired walk back from `again` stops there.
    Its override reads `$node("start")`, which is not wired to it: the plan
    still runs `start`, rather than skipping it and failing the test with
    `unknown node 'start'` (hosted bug, 2026-10-23)."""
    created = await api.post(
        "/api/flows",
        json={"name": "referenced", "definition": _three_step_definition()},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    saved = await api.post(
        f"/api/flows/{flow_id}/test-cases",
        json={
            "name": "greet mocked",
            "fixture": {
                "v": 1,
                "scope": {"kind": "flow"},
                "trigger": {"items": [{"json": {"topic": "from the case"}}]},
                "mocks": {"greet": {"port": "main", "items": [{"json": {"greeting": "hi"}}]}},
                "overrides": {"again": {"fields": {"topic": "{{ $node('start').json['topic'] }}"}}},
            },
        },
        headers=CSRF,
    )
    assert saved.status_code == 201, saved.text
    tested = await api.post(
        f"/api/flows/{flow_id}/nodes/again/test-step",
        json={"source": {"case_id": saved.json()["id"]}},
        headers=CSRF,
    )
    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert body["status"] == "succeeded", body
    assert {step["node_id"]: step["how"] for step in body["plan"]} == {
        "start": "run",
        "greet": "mocked",
        "again": "run",
    }
    assert body["ports"]["main"][0]["json"]["topic"] == "from the case"


async def test_test_step_with_pinned_mode_returns_the_pin(api: httpx.AsyncClient) -> None:
    flow = await _create_pinned_flow(api)
    tested = await api.post(
        f"/api/flows/{flow['id']}/nodes/start/test-step", json={"mode": "pinned"}, headers=CSRF
    )
    assert tested.status_code == 200, tested.text
    assert tested.json()["pinned"] is True
    assert tested.json()["ports"]["main"][0]["json"] == {"seed": "s1"}


async def test_test_step_on_a_pinned_trigger_hands_on_its_pin(api: httpx.AsyncClient) -> None:
    """Testing the trigger itself (default mode) outputs its test data, the
    same items the next step receives; it used to emit one empty item."""
    flow = await _create_pinned_flow(api)
    tested = await api.post(f"/api/flows/{flow['id']}/nodes/start/test-step", json={}, headers=CSRF)
    assert tested.status_code == 200, tested.text
    assert tested.json()["status"] == "succeeded"
    assert tested.json()["ports"]["main"][0]["json"] == {"seed": "s1"}


# -- Live preview ---------------------------------------------


async def test_preview_equals_the_value_a_run_resolved(api: httpx.AsyncClient) -> None:
    """Parity: the preview is the engine's own evaluator over the open run, so
    the value under the field is the value the run produced."""
    flow = await _create_topic_flow(api)
    started = await api.post(
        f"/api/flows/{flow['id']}/test-run", json={"input": {"topic": "tides"}}, headers=CSRF
    )
    run = await _wait_terminal(api, started.json()["id"])
    output = (await api.get(f"/api/runs/{run['id']}/nodes/greet/output")).json()
    # `fields` is the Set step's own param: a map of output field -> value.
    preview = await api.post(
        f"/api/flows/{flow['id']}/nodes/greet/preview",
        json={"fields": {"fields": {"greeting": "{{ $json['topic'] }}"}}, "run_id": run["id"]},
        headers=CSRF,
    )
    assert preview.status_code == 200, preview.text
    got = preview.json()["fields"]["fields"]
    assert got["status"] == "ok"
    assert got["value"] == {"greeting": output["ports"]["main"][0]["json"]["greeting"]}


async def test_preview_flags_a_missing_field_and_suggests_one(api: httpx.AsyncClient) -> None:
    flow = await _create_topic_flow(api)
    preview = await api.post(
        f"/api/flows/{flow['id']}/nodes/greet/preview",
        json={
            "fields": {"fields": {"greeting": "{{ $json['topik'] }}"}, "static": "plain"},
            "sample_items": [{"json": {"topic": "x"}}, {"json": {"topic": "y"}}],
            "item": 1,
        },
        headers=CSRF,
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert (body["item"], body["items"]) == (1, 2)
    flagged = body["fields"]["fields"]
    assert flagged["status"] == "warning"
    assert flagged["suggestion"] == "topic"
    assert body["fields"]["static"]["status"] == "static"


async def test_run_from_unknown_node_is_422(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    response = await api.post(
        f"/api/flows/{flow['id']}/test-run",
        json={"start_node_id": "ghost"},
        headers=CSRF,
    )
    assert response.status_code == 422


async def test_steps_carry_the_usage_and_timings_the_timeline_draws(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The run-detail timeline and usage chips read this payload.

    `run_steps` stores neither a start nor a finish — `record_step` writes the
    row once, when the step is already over — so the server derives the pair
    from `updated_at` and `duration_ms` rather than making every client repeat
    the trick. `model`/`provider` come off `usage_ledger`, which is the only
    row carrying both — `run_steps` gained a written `model` with the
    Router-poisoning fix but has no `provider` column, and a run recorded
    before that fix has a NULL one.
    """
    flow = await _create_flow(api)
    started = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    finished = await _wait_terminal(api, started["id"])

    async with admin_engine.begin() as conn:
        workspace_id = (
            await conn.execute(
                text("SELECT workspace_id FROM runs WHERE id = :id"), {"id": finished["id"]}
            )
        ).scalar_one()
        await conn.execute(
            text(
                "UPDATE run_steps SET tokens_in = 120, tokens_out = 45,"
                " cost_usd = 0.0031, duration_ms = 250"
                " WHERE run_id = :run AND node_id = 'greet'"
            ),
            {"run": finished["id"]},
        )
        await conn.execute(
            text(
                "INSERT INTO usage_ledger (workspace_id, run_id, node_id, provider,"
                " model, tokens_in, tokens_out, cost_usd)"
                " VALUES (:ws, :run, 'greet', 'openai', 'gpt-4o', 120, 45, 0.0031)"
            ),
            {"ws": str(workspace_id), "run": finished["id"]},
        )

    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    greet = next(step for step in steps if step["node_id"] == "greet")

    assert greet["tokens_in"] == 120
    assert greet["tokens_out"] == 45
    assert float(greet["cost_usd"]) == pytest.approx(0.0031)
    assert greet["model"] == "gpt-4o"
    assert greet["provider"] == "openai"

    # The derived window: finish - duration = start, to the millisecond.
    started_at = datetime.fromisoformat(greet["started_at"])
    finished_at = datetime.fromisoformat(greet["finished_at"])
    assert (finished_at - started_at).total_seconds() == pytest.approx(0.250, abs=0.001)


async def test_steps_carry_the_item_counts_and_nesting_the_run_tree_is_built_from(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The four fields that let a client draw a run's real shape.

    Two things are being asserted at once, and they are the whole reason this
    endpoint needs no companion:

    * **The counts arrive.** `items_in → items_out` and the per-port split are
      what make a run diagnosable by reading down it. `null` survives as `null`:
      a step nothing measured must not arrive as a step that emitted nothing.
    * **The nesting arrives with them.** A sub-flow and each loop pass share
      this run and prefix their rows, so `node_id` is the qualified path and the
      *whole tree* comes back from this one call. If that ever stopped being
      true the client would need a child-run id and a fetch per expand, which is
      exactly the design this replaces.
    """
    flow = await _create_flow(api)
    started = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    finished = await _wait_terminal(api, started["id"])

    async with admin_engine.begin() as conn:
        workspace_id = (
            await conn.execute(
                text("SELECT workspace_id FROM runs WHERE id = :id"), {"id": finished["id"]}
            )
        ).scalar_one()
        await conn.execute(
            text(
                "UPDATE run_steps SET items_in = 5, items_out = 5,"
                ' ports = CAST(\'{"true": 2, "false": 3}\' AS jsonb),'
                " variables = CAST('{\"retries\": 3}' AS jsonb)"
                " WHERE run_id = :run AND node_id = 'greet'"
            ),
            {"run": finished["id"]},
        )
        # A step of a sub-flow this run invoked, and one pass of a loop: both
        # are rows of *this* run, told apart by the prefix on `node_id` alone.
        await conn.execute(
            text(
                "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id,"
                " node_type, status, duration_ms, items_in, items_out, iteration)"
                " VALUES (:run, :ws, 1, 'enrich.format', 'tamtree.set', 'succeeded',"
                "  4, 5, 5, NULL),"
                "        (:run, :ws, 2, 'batch:3.send', 'tamtree.http', 'succeeded',"
                "  7, 1, 1, 3)"
            ),
            {"run": finished["id"], "ws": str(workspace_id)},
        )

    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    by_id = {step["node_id"]: step for step in steps}

    greet = by_id["greet"]
    assert (greet["items_in"], greet["items_out"]) == (5, 5)
    assert greet["ports"] == {"true": 2, "false": 3}

    # The run's state at the end of the step, served by the same endpoint
    # — no second fetch, and no new route.
    assert greet["variables"] == {"retries": 3}

    nested = by_id["enrich.format"]
    assert (nested["items_in"], nested["items_out"]) == (5, 5)
    # Unmeasured stays unmeasured all the way to the client — the one place a
    # `0` here would make an earlier run indistinguishable from an empty one.
    assert nested["ports"] is None
    # And the same rule for state: an older row has none, and `{}`
    # would claim the flow declared no variables.
    assert nested["variables"] is None
    assert nested["iteration"] is None

    a_pass = by_id["batch:3.send"]
    assert a_pass["iteration"] == 3


async def test_a_failed_steps_whole_error_bag_reaches_the_client(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The loop ramp reads `input_items` off the failed step — how many items
    went down with it — so nothing between the worker and the browser may be a
    per-key allowlist: a key the worker starts writing has to arrive without a
    server release. `run_steps.error` is jsonb and `StepOut` types it as an open
    dict; this test is what keeps that true."""
    flow = await _create_flow(api)
    started = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    finished = await _wait_terminal(api, started["id"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE run_steps SET status = 'failed', error = CAST(:error AS jsonb)"
                " WHERE run_id = :run AND node_id = 'greet'"
            ),
            {
                "run": finished["id"],
                "error": '{"code": "RuntimeError", "message": "boom", "input_items": "50"}',
            },
        )

    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    greet = next(step for step in steps if step["node_id"] == "greet")

    assert greet["error"] == {"code": "RuntimeError", "message": "boom", "input_items": "50"}


async def test_a_step_with_no_duration_reports_no_window(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A running (or never-timed) step has no width to draw. Inventing one
    would put a bar on the timeline that claims a duration nobody measured."""
    flow = await _create_flow(api)
    started = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    finished = await _wait_terminal(api, started["id"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE run_steps SET duration_ms = NULL WHERE run_id = :run AND node_id = 'greet'"
            ),
            {"run": finished["id"]},
        )

    steps = (await api.get(f"/api/runs/{finished['id']}/steps")).json()["items"]
    greet = next(step for step in steps if step["node_id"] == "greet")

    assert greet["duration_ms"] is None
    assert greet["started_at"] is None
    assert greet["finished_at"] is not None  # it did finish; we just can't say when it began


async def test_a_run_carries_its_usage_rollup(api: httpx.AsyncClient) -> None:
    """The run header's totals come from the run row, not a client-side sum:
    `record_run_status` rolls them up in the terminal transition, so the server
    already holds the truth (and it stays right when steps are paginated)."""
    flow = await _create_flow(api)
    started = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    finished = await _wait_terminal(api, started["id"])

    detail = (await api.get(f"/api/runs/{finished['id']}")).json()

    assert detail["tokens_in"] == 0  # a Set-node flow spends nothing...
    assert detail["tokens_out"] == 0
    assert float(detail["total_cost_usd"]) == 0.0  # ...but the fields are there to read


# -- executions list -------------------------------------------------------


async def test_runs_list_newest_first_with_flow_filter(api: httpx.AsyncClient) -> None:
    flow_a = await _create_flow(api, name="flow a")
    flow_b = await _create_flow(api, name="flow b")
    run_a = (await api.post(f"/api/flows/{flow_a['id']}/test-run", headers=CSRF)).json()
    await asyncio.sleep(0.002)  # uuid7 orders by millisecond; keep the ids distinct
    run_b = (await api.post(f"/api/flows/{flow_b['id']}/test-run", headers=CSRF)).json()

    listed = (await api.get("/api/runs")).json()
    assert [item["id"] for item in listed["items"]] == [run_b["id"], run_a["id"]]
    by_id = {item["id"]: item for item in listed["items"]}
    assert by_id[run_a["id"]]["flow_name"] == "flow a"
    assert by_id[run_a["id"]]["trigger_type"] == "api"
    assert by_id[run_a["id"]]["flow_version"] == 0  # A draft test run

    only_a = (await api.get(f"/api/runs?flow_id={flow_a['id']}")).json()
    assert [item["id"] for item in only_a["items"]] == [run_a["id"]]
    assert only_a["next_cursor"] is None


async def test_runs_list_filters_by_status(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The explorer's status filter. `status` takes a comma list so
    "only with failures" is one request, not one per status."""
    flow = await _create_flow(api)
    ok = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await asyncio.sleep(0.002)
    bad = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, ok["id"])
    await _wait_terminal(api, bad["id"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET status = 'failed' WHERE id = :id"), {"id": bad["id"]}
        )

    failed = (await api.get("/api/runs?status=failed")).json()
    assert [item["id"] for item in failed["items"]] == [bad["id"]]

    both = (await api.get("/api/runs?status=failed,succeeded")).json()
    assert {item["id"] for item in both["items"]} == {ok["id"], bad["id"]}


async def test_failed_run_poll_returns_the_classified_error(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A client that missed the SSE frame polls the run instead, and has
    to reach the same conclusion. The whole classified record is on the run row
    — code, blame and ref — so the UI reads fields rather than parsing prose."""
    flow = await _create_flow(api)
    run = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, run["id"])
    failure = RunError.sanitized("platform.schema_drift", node_id="lookup")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET status = 'failed', error = CAST(:error AS jsonb) WHERE id = :id"),
            {
                "id": run["id"],
                "error": json.dumps(
                    {k: str(v) for k, v in failure.model_dump(mode="json").items() if v is not None}
                ),
            },
        )

    polled = (await api.get(f"/api/runs/{run['id']}")).json()
    assert polled["status"] == "failed"
    assert polled["error"]["code"] == "platform.schema_drift"
    assert polled["error"]["category"] == "platform"
    assert polled["error"]["ref"] == failure.ref
    assert polled["error"]["node_id"] == "lookup"
    # The sanitized sentence is all a tenant-reachable surface may carry.
    body = json.dumps(polled)
    for leak in ("allow_autonomous", "Traceback", "SELECT "):
        assert leak not in body


async def _fail_run_with_a_capture(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> tuple[str, RunError]:
    """A failed run whose `error_reports` capture exists — the state the
    toggle decides what to do with."""
    from tamtree_engine import ErrorReport
    from tamtree_server.runs.error_store import PostgresErrorReporter

    flow = await _create_flow(api)
    run = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, run["id"])
    failure = RunError.sanitized("platform.schema_drift", node_id="lookup")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET status = 'failed', error = CAST(:error AS jsonb) WHERE id = :id"),
            {
                "id": run["id"],
                "error": json.dumps(
                    {k: str(v) for k, v in failure.model_dump(mode="json").items() if v is not None}
                ),
            },
        )
    await PostgresErrorReporter(admin_engine).report(
        ErrorReport(
            ref=failure.ref,
            code=failure.code,
            category=str(failure.category),
            run_id=run["id"],
            activity="run_crew_segment",
            exception_class="asyncpg.exceptions.UndefinedColumnError",
            message="column at.allow_autonomous does not exist",
            traceback="Traceback (most recent call last):\n  SELECT at.allow_autonomous\n",
            context={"chain": ["sqlalchemy.exc.ProgrammingError"]},
        )
    )
    return str(run["id"]), failure


async def test_no_response_carries_a_traceback_with_the_flag_off(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The default, and the assertion that makes it worth having: the report
    exists, and the API still cannot serve it. Not a formatting choice — the
    app holds no connection with SELECT on `error_reports` unless the operator
    handed it one."""
    run_id, _ = await _fail_run_with_a_capture(api, admin_engine)

    polled = (await api.get(f"/api/runs/{run_id}")).json()
    assert polled["error_details"] is None
    body = json.dumps(polled)
    for leak in ("allow_autonomous", "Traceback", "UndefinedColumnError", "SELECT "):
        assert leak not in body


async def test_the_operators_capture_joins_on_when_the_deployment_asks(
    api: httpx.AsyncClient, stack: FastAPI, admin_engine: AsyncEngine
) -> None:
    """`TAMTREE_SHOW_ERROR_DETAILS` on a dev box or a single-tenant install:
    the incident's whole chain is readable on the run page, under a banner that
    still leads with blame."""
    run_id, failure = await _fail_run_with_a_capture(api, admin_engine)
    # What the flag does at boot, and the only thing it does: hand the request
    # path the owner connection.
    stack.state.v1 = replace(stack.state.v1, error_details_db=admin_engine)
    try:
        polled = (await api.get(f"/api/runs/{run_id}")).json()
    finally:
        stack.state.v1 = replace(stack.state.v1, error_details_db=None)

    details = polled["error_details"]
    assert details["ref"] == failure.ref
    assert details["exception_class"] == "asyncpg.exceptions.UndefinedColumnError"
    assert "allow_autonomous" in details["traceback"]
    assert details["activity"] == "run_crew_segment"
    assert details["context"] == {"chain": ["sqlalchemy.exc.ProgrammingError"]}
    # The banner's contract is unchanged: the sanitized record is still what
    # `error` holds, and the raw text lives only under the toggle.
    assert "allow_autonomous" not in json.dumps(polled["error"])


async def test_a_run_that_did_not_fail_has_nothing_to_detail(
    api: httpx.AsyncClient, stack: FastAPI, admin_engine: AsyncEngine
) -> None:
    """The join is keyed off the run's own error. A succeeded run must not go
    looking for one — flag or no flag."""
    flow = await _create_flow(api)
    run = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, run["id"])
    stack.state.v1 = replace(stack.state.v1, error_details_db=admin_engine)
    try:
        polled = (await api.get(f"/api/runs/{run['id']}")).json()
    finally:
        stack.state.v1 = replace(stack.state.v1, error_details_db=None)
    assert polled["error_details"] is None


async def test_runs_list_filters_by_a_date_window(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`since`/`until` bound `created_at`, which is what the workspace index is
    keyed on — so a date-ranged explorer query stays on the index."""
    flow = await _create_flow(api)
    recent = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await asyncio.sleep(0.002)
    old = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET created_at = now() - interval '40 days' WHERE id = :id"),
            {"id": old["id"]},
        )

    last_week = (await api.get("/api/runs?since=7")).json()
    assert [item["id"] for item in last_week["items"]] == [recent["id"]]

    last_quarter = (await api.get("/api/runs?since=90")).json()
    assert {item["id"] for item in last_quarter["items"]} == {recent["id"], old["id"]}


async def test_runs_list_filters_combine_and_stay_scoped_to_the_workspace(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Filters narrow; they never widen past the tenant. A status filter that
    matched another workspace's run would be a leak, not a feature."""
    flow = await _create_flow(api)
    mine = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, mine["id"])

    async with admin_engine.begin() as conn:
        other_ws = str(uuid.uuid4())
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'other', :slug)"),
            {"id": other_ws, "slug": f"other-{other_ws[:8]}"},
        )
        other_flow, other_run = str(uuid.uuid4()), str(uuid.uuid4())
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'theirs')"),
            {"id": other_flow, "ws": other_ws},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type) VALUES (:id, :ws, :flow, 1, 'succeeded', 'api')"
            ),
            {"id": other_run, "ws": other_ws, "flow": other_flow},
        )

    listed = (await api.get("/api/runs?status=succeeded&since=90&flow_id=" + flow["id"])).json()

    assert [item["id"] for item in listed["items"]] == [mine["id"]]


async def test_runs_list_filters_by_what_the_checks_did(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`trust_status` is a second, independent axis — a run that
    succeeded can still have been blocked, so filtering on one must not be
    answerable from the other."""
    flow = await _create_flow(api)
    clean = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await asyncio.sleep(0.002)
    blocked = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, clean["id"])
    await _wait_terminal(api, blocked["id"])
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET trust_status = 'blocked' WHERE id = :id"), {"id": blocked["id"]}
        )

    # Every run defaults to clean, and the field is on the list, not just detail.
    listed = (await api.get("/api/runs")).json()
    assert {item["id"]: item["trust_status"] for item in listed["items"]} == {
        clean["id"]: "clean",
        blocked["id"]: "blocked",
    }

    only_blocked = (await api.get("/api/runs?trust_status=blocked")).json()
    assert [item["id"] for item in only_blocked["items"]] == [blocked["id"]]

    # "Anything the checks did" is one request over the comma list.
    acted = (
        await api.get("/api/runs?trust_status=flagged,redacted,regenerated,escalated,blocked")
    ).json()
    assert [item["id"] for item in acted["items"]] == [blocked["id"]]

    # ...and it is independent of how the run ended: both succeeded.
    assert {item["status"] for item in listed["items"]} == {"succeeded"}


async def test_runs_list_rejects_an_unknown_trust_status(api: httpx.AsyncClient) -> None:
    """A rung that does not exist must not read as "no filter" — that would
    quietly answer "which runs were tampered with?" with "all of them"."""
    response = await api.get("/api/runs?trust_status=singed")
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"
    assert "singed" in response.json()["error"]["message"]


async def test_runs_list_rejects_an_unknown_status(api: httpx.AsyncClient) -> None:
    """A typo'd status must not silently return everything."""
    response = await api.get("/api/runs?status=explod")
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"


async def test_runs_list_paginates_and_counts_steps(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    first = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await asyncio.sleep(0.002)  # uuid7 orders by millisecond; keep the ids distinct
    second = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, first["id"])
    await _wait_terminal(api, second["id"])

    page_one = (await api.get("/api/runs?limit=1")).json()
    assert [item["id"] for item in page_one["items"]] == [second["id"]]
    assert page_one["items"][0]["step_count"] == 2  # both steps recorded
    assert page_one["next_cursor"] == second["id"]

    page_two = (await api.get(f"/api/runs?limit=1&cursor={page_one['next_cursor']}")).json()
    assert [item["id"] for item in page_two["items"]] == [first["id"]]


async def test_runs_list_is_workspace_scoped(api: httpx.AsyncClient, stack: FastAPI) -> None:
    flow = await _create_flow(api)
    run = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        register = await other.post(
            "/api/auth/register",
            json={
                "name": "Other",
                "email": f"other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201
        listed = (await other.get("/api/runs")).json()
        assert run["id"] not in [item["id"] for item in listed["items"]]
        assert (await other.get(f"/api/runs/{run['id']}")).status_code == 404


async def test_runs_list_rejects_bad_params(api: httpx.AsyncClient) -> None:
    assert (await api.get("/api/runs?flow_id=not-a-uuid")).status_code == 422
    assert (await api.get("/api/runs?cursor=not-a-uuid")).status_code == 422


# -- run cancel (a person can now stop a run) ---------------------------------

APPROVAL_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "gate",
            "type": "tamtree.approval",
            "position": [1.0, 0.0],
            "params": {"title": "Send it?"},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "gate"}],
    "nodes_in_order": ["start", "gate"],
}


async def _wait_status(api: httpx.AsyncClient, run_id: str, status: str) -> dict[str, Any]:
    for _ in range(200):
        run: dict[str, Any] = (await api.get(f"/api/runs/{run_id}")).json()
        if run["status"] == status:
            return run
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_id} never reached {status}")


async def _parked_run(api: httpx.AsyncClient, name: str) -> dict[str, Any]:
    flow = await api.post(
        "/api/flows", json={"name": name, "definition": APPROVAL_DEFINITION}, headers=CSRF
    )
    assert flow.status_code == 201, flow.text
    started = (await api.post(f"/api/flows/{flow.json()['id']}/test-run", headers=CSRF)).json()
    return await _wait_status(api, started["id"], "awaiting_human")


async def test_cancelling_a_parked_run_finishes_it_cancelled(api: httpx.AsyncClient) -> None:
    """The engine has modelled `cancelled` since (budget kill-switch, a
    gate's own timeout) — this endpoint is the first thing that lets a
    person actually ask for it, exercised here through the same
    `_run_approval` cancel-then-finalize path Temporal's cancellation
    delivers into."""
    run = await _parked_run(api, "gated")

    resp = await api.post(f"/api/runs/{run['id']}/cancel", headers=CSRF)
    assert resp.status_code == 202, resp.text

    finished = await _wait_terminal(api, run["id"])
    assert finished["status"] == "cancelled"


async def test_cancel_is_audited(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    run = await _parked_run(api, "gated 2")
    resp = await api.post(f"/api/runs/{run['id']}/cancel", headers=CSRF)
    assert resp.status_code == 202

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT target_type, target_id FROM audit_log"
                    " WHERE action = 'run.cancel' AND target_id = :id"
                ),
                {"id": run["id"]},
            )
        ).one()
    assert row.target_type == "run"
    assert str(row.target_id) == run["id"]


async def test_cancelling_a_finished_run_is_409(api: httpx.AsyncClient) -> None:
    """A run cannot be stopped twice, and finishing first is not a race to
    treat as a no-op — the caller asked to stop something that is already
    over, and should be told so."""
    flow = await _create_flow(api)
    run = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, run["id"])

    resp = await api.post(f"/api/runs/{run['id']}/cancel", headers=CSRF)
    assert resp.status_code == 409


async def test_cancelling_an_unknown_run_is_404(api: httpx.AsyncClient) -> None:
    resp = await api.post(f"/api/runs/{uuid.uuid4()}/cancel", headers=CSRF)
    assert resp.status_code == 404


# -- SSE stream -------------------------------------------------------------------


def _parse_sse(payload: str) -> list[dict[str, str]]:
    frames = []
    for block in payload.strip().split("\n\n"):
        frame: dict[str, str] = {}
        for line in block.splitlines():
            key, _, value = line.partition(": ")
            frame[key] = value
        if frame:
            frames.append(frame)
    return frames


async def test_stream_replays_lifecycle_events(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    run = (await api.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)).json()
    await _wait_terminal(api, run["id"])

    async with api.stream("GET", f"/api/runs/{run['id']}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        payload = (await response.aread()).decode()

    frames = _parse_sse(payload)
    names = [frame["event"] for frame in frames]
    assert names[0] == "step_start"
    assert names[-1] in ("run_complete", "run_failed")
    assert names[-1] == "run_complete"
    assert all(frame["id"] for frame in frames)  # stream entry id = SSE id

    # Last-Event-ID re-attach: replay resumes strictly after the given id.
    second_id = frames[1]["id"]
    async with api.stream(
        "GET", f"/api/runs/{run['id']}/stream", headers={"Last-Event-ID": second_id}
    ) as response:
        replay = _parse_sse((await response.aread()).decode())
    assert [frame["id"] for frame in replay] == [frame["id"] for frame in frames[2:]]


async def test_stream_404s_for_unknown_run(api: httpx.AsyncClient) -> None:
    assert (await api.get(f"/api/runs/{uuid.uuid4()}/stream")).status_code == 404
