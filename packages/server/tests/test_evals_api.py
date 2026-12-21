"""Evals API tests — suite + case CRUD, assertion validation against the
 catalog, the workspace judge-profile setting, RLS cross-tenant isolation,
and seeding a case from a real run's stored payloads."""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

from ._paging import walk_pages

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, object_store: InMemoryObjectStore) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p7-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Eval Tester",
            "email": f"eval-{uuid.uuid4().hex[:10]}@example.com",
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


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"v-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )


async def _seed_profile(admin_engine: AsyncEngine, workspace_id: str, name: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_profiles (workspace_id, name, provider, model)"
                " VALUES (:ws, :name, 'fake', 'fakemodel')"
            ),
            {"ws": workspace_id, "name": name},
        )


async def test_suite_crud_round_trip(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    ws = await _workspace_id(api, admin_engine)
    await _seed_profile(admin_engine, ws, "judge-a")

    created = await api.post("/api/eval-suites", json={"name": "Refund flows"}, headers=CSRF)
    assert created.status_code == 201, created.text
    suite_id = created.json()["id"]
    assert created.json()["judge_profile_name"] is None
    assert created.json()["case_count"] == 0

    listed = await api.get("/api/eval-suites")
    assert [(s["name"], s["case_count"]) for s in listed.json()["items"]] == [("Refund flows", 0)]

    got = await api.get(f"/api/eval-suites/{suite_id}")
    assert got.status_code == 200
    assert got.json()["name"] == "Refund flows"

    patched = await api.patch(
        f"/api/eval-suites/{suite_id}",
        json={"description": "customer refunds", "judge_profile_name": "judge-a"},
        headers=CSRF,
    )
    assert patched.status_code == 200
    assert patched.json()["description"] == "customer refunds"
    assert patched.json()["judge_profile_name"] == "judge-a"

    cleared = await api.patch(
        f"/api/eval-suites/{suite_id}", json={"judge_profile_name": None}, headers=CSRF
    )
    assert cleared.status_code == 200
    assert cleared.json()["judge_profile_name"] is None

    assert (await api.delete(f"/api/eval-suites/{suite_id}", headers=CSRF)).status_code == 204
    assert (await api.get(f"/api/eval-suites/{suite_id}")).status_code == 404


async def test_suite_reads_expose_kind(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    """`kind` distinguishes a policy suite from a standard one, and the
    policy detail page needs it (with `case_count`) to say whether a publish
    gate is really in force — an empty suite gates nothing, however mandatory
    the policy. Asserted server-side so the field can't quietly vanish."""
    ws = await _workspace_id(api, admin_engine)

    standard = await api.post("/api/eval-suites", json={"name": "Refund flows"}, headers=CSRF)
    assert standard.status_code == 201, standard.text
    assert standard.json()["kind"] == "standard"

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_suites (workspace_id, name, kind)"
                " VALUES (:ws, 'Policy checks', 'policy_compliance')"
            ),
            {"ws": ws},
        )

    listed = await api.get("/api/eval-suites")
    assert listed.status_code == 200, listed.text
    kinds = {suite["name"]: suite["kind"] for suite in listed.json()["items"]}
    assert kinds == {"Refund flows": "standard", "Policy checks": "policy_compliance"}


async def test_duplicate_and_unknown_profile(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    first = await api.post("/api/eval-suites", json={"name": "dupe"}, headers=CSRF)
    assert first.status_code == 201
    dup = await api.post("/api/eval-suites", json={"name": "dupe"}, headers=CSRF)
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "duplicate_name"

    bad_create = await api.post(
        "/api/eval-suites",
        json={"name": "with-ghost", "judge_profile_name": "ghost"},
        headers=CSRF,
    )
    assert bad_create.status_code == 422
    assert bad_create.json()["error"]["code"] == "unknown_profile"

    suite_id = first.json()["id"]
    bad_patch = await api.patch(
        f"/api/eval-suites/{suite_id}", json={"judge_profile_name": "ghost"}, headers=CSRF
    )
    assert bad_patch.status_code == 422
    assert bad_patch.json()["error"]["code"] == "unknown_profile"


async def test_case_crud_and_normalization(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    suite = await api.post("/api/eval-suites", json={"name": "cases"}, headers=CSRF)
    suite_id = suite.json()["id"]

    created = await api.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={
            "name": "case-1",
            "input": {"question": "hi"},
            "assertions": [
                {"type": "contains", "value": "hello"},
                {"type": "max_tokens", "limit": 100},
            ],
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    case_id = created.json()["id"]
    assert created.json()["source"] == "manual"
    assert created.json()["weight"] == 1.0
    assert {a["type"] for a in created.json()["assertions"]} == {"contains", "max_tokens"}

    listed = await api.get(f"/api/eval-suites/{suite_id}/cases")
    assert [c["id"] for c in listed.json()["items"]] == [case_id]

    # The suite now reports one case.
    suite_now = await api.get(f"/api/eval-suites/{suite_id}")
    assert suite_now.json()["case_count"] == 1

    patched = await api.patch(
        f"/api/eval-suites/{suite_id}/cases/{case_id}",
        json={
            "weight": 2.5,
            "assertions": [{"type": "json_schema", "schema": {"type": "object"}}],
        },
        headers=CSRF,
    )
    assert patched.status_code == 200
    assert patched.json()["weight"] == 2.5
    # The json_schema assertion round-trips with its aliased "schema" key.
    assert patched.json()["assertions"] == [{"type": "json_schema", "schema": {"type": "object"}}]

    assert (
        await api.delete(f"/api/eval-suites/{suite_id}/cases/{case_id}", headers=CSRF)
    ).status_code == 204
    assert (
        await api.delete(f"/api/eval-suites/{suite_id}/cases/{case_id}", headers=CSRF)
    ).status_code == 404


async def test_invalid_assertions_rejected(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    suite = await api.post("/api/eval-suites", json={"name": "bad"}, headers=CSRF)
    suite_id = suite.json()["id"]

    unknown = await api.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={"assertions": [{"type": "sentiment"}]},
        headers=CSRF,
    )
    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "invalid_assertions"

    bad_limit = await api.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={"assertions": [{"type": "max_tokens", "limit": -1}]},
        headers=CSRF,
    )
    assert bad_limit.status_code == 422
    assert bad_limit.json()["error"]["code"] == "invalid_assertions"

    zero_weight = await api.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={"weight": 0},
        headers=CSRF,
    )
    assert zero_weight.status_code == 422


async def test_a_case_of_several_turns_is_checked_on_save(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    suite = await api.post("/api/eval-suites", json={"name": "turns"}, headers=CSRF)
    cases = f"/api/eval-suites/{suite.json()['id']}/cases"

    turns = {"turns": [{"message": "hi"}, {"message": "and?", "new_topic": True}]}
    created = await api.post(
        cases,
        json={"input": turns, "assertions": [{"type": "contains", "value": "x", "turn": 1}]},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert created.json()["input"] == turns
    assert created.json()["assertions"] == [{"type": "contains", "value": "x", "turn": 1}]

    bad: dict[str, Any]
    for bad in ({"turns": []}, {"turns": [{"message": "a"}], "message": "b"}):
        refused = await api.post(cases, json={"input": bad}, headers=CSRF)
        assert refused.status_code == 422
        assert refused.json()["error"]["code"] == "invalid_input"
    patched = await api.patch(
        f"{cases}/{created.json()['id']}", json={"input": {"turns": [{}]}}, headers=CSRF
    )
    assert patched.status_code == 422


async def test_judge_profile_setting(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> None:
    ws = await _workspace_id(api, admin_engine)

    initial = await api.get("/api/eval-suites/judge-profile")
    assert initial.status_code == 200
    assert initial.json()["profile_name"] is None

    bad = await api.put(
        "/api/eval-suites/judge-profile", json={"profile_name": "ghost"}, headers=CSRF
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "unknown_profile"

    await _seed_profile(admin_engine, ws, "wide-judge")
    ok = await api.put(
        "/api/eval-suites/judge-profile", json={"profile_name": "wide-judge"}, headers=CSRF
    )
    assert ok.status_code == 200
    assert ok.json()["profile_name"] == "wide-judge"
    assert (await api.get("/api/eval-suites/judge-profile")).json()["profile_name"] == "wide-judge"

    cleared = await api.put(
        "/api/eval-suites/judge-profile", json={"profile_name": None}, headers=CSRF
    )
    assert cleared.status_code == 200
    assert cleared.json()["profile_name"] is None
    assert (await api.get("/api/eval-suites/judge-profile")).json()["profile_name"] is None


async def test_cross_tenant_isolation(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    client_a = await _register(ws_app)
    client_b = await _register(ws_app)
    try:
        await _workspace_id(client_a, admin_engine)
        await _workspace_id(client_b, admin_engine)
        created = await client_a.post("/api/eval-suites", json={"name": "a-only"}, headers=CSRF)
        assert created.status_code == 201
        suite_id = created.json()["id"]
        # B sees none of A's suites and cannot fetch or delete them.
        assert (await client_b.get("/api/eval-suites")).json()["items"] == []
        assert (await client_b.get(f"/api/eval-suites/{suite_id}")).status_code == 404
        assert (
            await client_b.delete(f"/api/eval-suites/{suite_id}", headers=CSRF)
        ).status_code == 404
    finally:
        await client_a.aclose()
        await client_b.aclose()


async def _seed_run(
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    workspace_id: str,
    *,
    with_refs: bool,
) -> str:
    flow_id = str(uuid7())
    run_id = str(uuid7())
    input_ref = f"ws/{workspace_id}/runs/{run_id}/input.json" if with_refs else None
    output_ref = f"ws/{workspace_id}/runs/{run_id}/output.json" if with_refs else None
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'pipeline')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": f"eval-flow-{flow_id[-12:]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type,"
                " input_ref, output_ref)"
                " VALUES (:id, :ws, :flow, 'succeeded', 'api', :input_ref, :output_ref)"
            ),
            {
                "id": run_id,
                "ws": workspace_id,
                "flow": flow_id,
                "input_ref": input_ref,
                "output_ref": output_ref,
            },
        )
    if with_refs:
        assert input_ref is not None and output_ref is not None
        await object_store.put_json(
            input_ref, {"main": [{"json": {"question": "refund order 42?"}}]}
        )
        await object_store.put_json(
            output_ref, {"answer": "Refund approved for order 42.", "meta": {"short": "ok"}}
        )
    return run_id


async def test_seed_case_from_run(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    ws = await _workspace_id(api, admin_engine)
    suite = await api.post("/api/eval-suites", json={"name": "seeded"}, headers=CSRF)
    suite_id = suite.json()["id"]
    run_id = await _seed_run(admin_engine, object_store, ws, with_refs=True)

    seeded = await api.post(
        f"/api/eval-suites/{suite_id}/cases/from-run/{run_id}", json={}, headers=CSRF
    )
    assert seeded.status_code == 201, seeded.text
    body = seeded.json()
    assert body["source"] == "run"
    assert body["source_run_id"] == run_id
    assert body["input"] == {"question": "refund order 42?"}
    assert len(body["assertions"]) == 1
    judge = body["assertions"][0]
    assert judge["type"] == "judge"
    assert judge["threshold"] == 3.5
    assert "Refund approved for order 42." in judge["rubric"]

    # Explicit assertions override the default judge seed.
    explicit = await api.post(
        f"/api/eval-suites/{suite_id}/cases/from-run/{run_id}",
        json={"assertions": [{"type": "contains", "value": "refund"}]},
        headers=CSRF,
    )
    assert explicit.status_code == 201
    assert explicit.json()["assertions"] == [{"type": "contains", "value": "refund"}]

    # Unknown run -> 404.
    missing = await api.post(
        f"/api/eval-suites/{suite_id}/cases/from-run/{uuid7()}", json={}, headers=CSRF
    )
    assert missing.status_code == 404

    # Run without any payload refs -> 422 run_has_no_payloads.
    bare_run = await _seed_run(admin_engine, object_store, ws, with_refs=False)
    no_payload = await api.post(
        f"/api/eval-suites/{suite_id}/cases/from-run/{bare_run}", json={}, headers=CSRF
    )
    assert no_payload.status_code == 422
    assert no_payload.json()["error"]["code"] == "run_has_no_payloads"


async def _seed_step(
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    workspace_id: str,
    run_id: str,
    *,
    node_id: str,
    step_index: int,
    output: Any = None,
) -> None:
    output_ref = (
        f"ws/{workspace_id}/runs/{run_id}/steps/{node_id}.json" if output is not None else None
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id, node_type,"
                " status, output_ref)"
                " VALUES (:run, :ws, :idx, :node, 'tamtree.llm_chat', 'succeeded', :ref)"
            ),
            {
                "run": run_id,
                "ws": workspace_id,
                "idx": step_index,
                "node": node_id,
                "ref": output_ref,
            },
        )
    if output_ref is not None:
        await object_store.put_json(output_ref, output)


async def test_seed_case_from_run_step(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """`node_id` seeds the judge reference from that step's output —
    the case input stays the run's trigger input."""
    ws = await _workspace_id(api, admin_engine)
    suite = await api.post("/api/eval-suites", json={"name": "step seeded"}, headers=CSRF)
    suite_id = suite.json()["id"]
    run_id = await _seed_run(admin_engine, object_store, ws, with_refs=True)
    await _seed_step(
        admin_engine,
        object_store,
        ws,
        run_id,
        node_id="chat",
        step_index=1,
        output={"main": [{"json": {"text": "Step said: refund escalated to a human."}}]},
    )
    await _seed_step(admin_engine, object_store, ws, run_id, node_id="notify", step_index=2)

    seeded = await api.post(
        f"/api/eval-suites/{suite_id}/cases/from-run/{run_id}",
        json={"node_id": "chat"},
        headers=CSRF,
    )
    assert seeded.status_code == 201, seeded.text
    body = seeded.json()
    assert body["input"] == {"question": "refund order 42?"}  # still the run's trigger input
    assert body["name"] == f"run {run_id[:8]} · chat"
    rubric = body["assertions"][0]["rubric"]
    assert "Step said: refund escalated to a human." in rubric
    assert "Refund approved for order 42." not in rubric  # not the run's final output

    # A recorded step without an output payload still seeds (input-only case,
    # reference-free rubric).
    no_output = await api.post(
        f"/api/eval-suites/{suite_id}/cases/from-run/{run_id}",
        json={"node_id": "notify"},
        headers=CSRF,
    )
    assert no_output.status_code == 201, no_output.text
    assert "REFERENCE" not in no_output.json()["assertions"][0]["rubric"]

    # A node the run never executed -> 404.
    missing = await api.post(
        f"/api/eval-suites/{suite_id}/cases/from-run/{run_id}",
        json={"node_id": "ghost"},
        headers=CSRF,
    )
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "step_not_found"


# -- Trigger + read eval runs -------------------------------------------


class _SpyTemporal:
    """temporal_system double: records EvalRunWorkflow dispatches."""

    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(self, run_fn: Any, arg: Any, *, id: str, task_queue: str) -> None:
        self.started.append({"arg": arg, "id": id, "task_queue": task_queue})


@pytest.fixture
def spy_temporal() -> _SpyTemporal:
    return _SpyTemporal()


@pytest.fixture
def ws_app_with_system(
    app_engine: AsyncEngine, object_store: InMemoryObjectStore, spy_temporal: _SpyTemporal
) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
            temporal_system=cast(TemporalClient, spy_temporal),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p7-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api_sys(ws_app_with_system: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app_with_system)
    yield client
    await client.aclose()


async def _seed_published_flow(admin_engine: AsyncEngine, workspace_id: str) -> str:
    flow_id = str(uuid7())
    version_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'pipeline')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": f"target-{flow_id[-8:]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:vid, :ws, :fid, 1, CAST('{}' AS jsonb))"
            ),
            {"vid": version_id, "ws": workspace_id, "fid": flow_id},
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :fid"),
            {"vid": version_id, "fid": flow_id},
        )
    return flow_id


async def test_trigger_eval_run_validates_and_dispatches(
    api_sys: httpx.AsyncClient, admin_engine: AsyncEngine, spy_temporal: _SpyTemporal
) -> None:
    ws = await _workspace_id(api_sys, admin_engine)
    suite = await api_sys.post("/api/eval-suites", json={"name": "runnable"}, headers=CSRF)
    suite_id = suite.json()["id"]
    flow_id = await _seed_published_flow(admin_engine, ws)

    # No cases yet -> 422.
    empty = await api_sys.post(
        f"/api/eval-suites/{suite_id}/run", json={"flow_id": flow_id}, headers=CSRF
    )
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "suite_has_no_cases"

    case = await api_sys.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={"input": {"message": "hi"}, "assertions": [{"type": "contains", "value": "x"}]},
        headers=CSRF,
    )
    assert case.status_code == 201

    # Unknown suite / unknown flow / unpublished flow.
    missing_suite = await api_sys.post(
        f"/api/eval-suites/{uuid7()}/run", json={"flow_id": flow_id}, headers=CSRF
    )
    assert missing_suite.status_code == 404
    missing_flow = await api_sys.post(
        f"/api/eval-suites/{suite_id}/run", json={"flow_id": str(uuid7())}, headers=CSRF
    )
    assert missing_flow.status_code == 404
    unpublished = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, 'draft-only', 'pipeline')"
            ),
            {"id": unpublished, "ws": ws},
        )
    draft_only = await api_sys.post(
        f"/api/eval-suites/{suite_id}/run", json={"flow_id": unpublished}, headers=CSRF
    )
    assert draft_only.status_code == 409

    # Happy path: 202, row queued and pinned to the published version, one
    # EvalRunWorkflow dispatched to tamtree-system.
    accepted = await api_sys.post(
        f"/api/eval-suites/{suite_id}/run", json={"flow_id": flow_id}, headers=CSRF
    )
    assert accepted.status_code == 202, accepted.text
    body = accepted.json()
    assert body["status"] == "queued"
    assert body["flow_id"] == flow_id
    assert body["flow_version"] == 1
    assert body["score"] is None
    assert len(spy_temporal.started) == 1
    dispatch = spy_temporal.started[0]
    assert dispatch["id"] == f"eval-run-{body['id']}"
    assert dispatch["arg"].eval_run_id == body["id"]

    listed = await api_sys.get(f"/api/eval-suites/{suite_id}/runs")
    assert [item["id"] for item in listed.json()["items"]] == [body["id"]]

    detail = await api_sys.get(f"/api/eval-suites/{suite_id}/runs/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["results"] == []

    # Unknown eval run -> 404; another suite's id path -> 404.
    assert (await api_sys.get(f"/api/eval-suites/{suite_id}/runs/{uuid7()}")).status_code == 404


async def test_draft_eval_run_snapshots_the_definition_it_was_sent(
    api_sys: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    """Run all from the editor sends the definition on screen, so an edit
    autosave has not stored yet is what runs (found by the /verify run)."""
    ws = await _workspace_id(api_sys, admin_engine)
    suite = await api_sys.post("/api/eval-suites", json={"name": "draft-def"}, headers=CSRF)
    suite_id = suite.json()["id"]
    await api_sys.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={"input": {"message": "hi"}, "assertions": [{"type": "contains", "value": "x"}]},
        headers=CSRF,
    )
    stored = {"nodes": [{"id": "start", "type": "tamtree.manual_trigger"}], "connections": []}
    flow_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, draft_definition)"
                " VALUES (:id, :ws, 'draft-def', 'pipeline', CAST(:d AS jsonb))"
            ),
            {"id": flow_id, "ws": ws, "d": json.dumps(stored)},
        )
    on_screen = {
        "api_version": "tamtree.dev/v1",
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0, 0]},
            {
                "id": "seed",
                "type": "tamtree.set",
                "position": [200, 0],
                "params": {"fields": {"a": "1"}},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "seed"}],
        "nodes_in_order": ["start", "seed"],
    }
    accepted = await api_sys.post(
        f"/api/eval-suites/{suite_id}/run",
        json={"flow_id": flow_id, "draft": True, "definition": on_screen},
        headers=CSRF,
    )
    assert accepted.status_code == 202, accepted.text
    run_id = accepted.json()["id"]
    snapshot = await object_store.get_json(f"ws/{ws}/eval-runs/{run_id}/definition.json")
    assert snapshot is not None
    assert [node["id"] for node in snapshot["nodes"]] == ["start", "seed"]

    bad = await api_sys.post(
        f"/api/eval-suites/{suite_id}/run",
        json={"flow_id": flow_id, "draft": True, "definition": {"nodes": "nope"}},
        headers=CSRF,
    )
    assert bad.status_code == 422


async def test_eval_run_targets_a_chosen_version(
    api_sys: httpx.AsyncClient, admin_engine: AsyncEngine, spy_temporal: _SpyTemporal
) -> None:
    """`flow_version` runs a chosen published version
    instead of the live one; it is exclusive with `draft`, 404s a version the
    flow doesn't have, 409s one that never passed its gate, and the eval run
    records the version it ran."""
    ws = await _workspace_id(api_sys, admin_engine)
    suite = await api_sys.post("/api/eval-suites", json={"name": "by-version"}, headers=CSRF)
    suite_id = suite.json()["id"]
    await api_sys.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={"input": {"message": "hi"}, "assertions": [{"type": "contains", "value": "x"}]},
        headers=CSRF,
    )
    flow_id = await _seed_published_flow(admin_engine, ws)  # v1, live
    async with admin_engine.begin() as conn:
        for version, status in ((2, "published"), (3, "blocked")):
            await conn.execute(
                text(
                    "INSERT INTO flow_versions"
                    " (id, workspace_id, flow_id, version, definition, status)"
                    " VALUES (:vid, :ws, :fid, :ver, CAST('{}' AS jsonb), :status)"
                ),
                {"vid": str(uuid7()), "ws": ws, "fid": flow_id, "ver": version, "status": status},
            )
    run = f"/api/eval-suites/{suite_id}/run"

    pinned = await api_sys.post(run, json={"flow_id": flow_id, "flow_version": 2}, headers=CSRF)
    assert pinned.status_code == 202, pinned.text
    assert pinned.json()["flow_version"] == 2
    listed = (await api_sys.get(f"/api/eval-suites/{suite_id}/runs")).json()["items"]
    assert [item["flow_version"] for item in listed] == [2]

    live = await api_sys.post(run, json={"flow_id": flow_id}, headers=CSRF)
    assert live.json()["flow_version"] == 1  # unchanged default: the live version

    both = await api_sys.post(
        run, json={"flow_id": flow_id, "draft": True, "flow_version": 2}, headers=CSRF
    )
    assert both.status_code == 422
    missing = await api_sys.post(run, json={"flow_id": flow_id, "flow_version": 9}, headers=CSRF)
    assert missing.status_code == 404
    blocked = await api_sys.post(run, json={"flow_id": flow_id, "flow_version": 3}, headers=CSRF)
    assert blocked.status_code == 409
    assert "gate" in blocked.json()["error"]["message"]
    # Refusals dispatch nothing: the two accepted runs only.
    assert len(spy_temporal.started) == 2


async def test_trigger_eval_run_requires_temporal(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The default test app has no tamtree-system client: triggering must
    fail loudly instead of leaving a forever-queued eval run."""
    ws = await _workspace_id(api, admin_engine)
    suite = await api.post("/api/eval-suites", json={"name": "no-temporal"}, headers=CSRF)
    suite_id = suite.json()["id"]
    flow_id = await _seed_published_flow(admin_engine, ws)
    resp = await api.post(
        f"/api/eval-suites/{suite_id}/run", json={"flow_id": flow_id}, headers=CSRF
    )
    assert resp.status_code == 500
    assert "temporal" in resp.json()["error"]["message"]


async def test_case_and_run_lists_page_in_their_order(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`limit` + `cursor` page a suite's cases (oldest first) and its eval
    runs (newest first, by `created_at` rather than the old random-uuid order)."""
    ws = await _workspace_id(api, admin_engine)
    suite_id = (await api.post("/api/eval-suites", json={"name": "paged"}, headers=CSRF)).json()[
        "id"
    ]
    for i in range(5):
        made = await api.post(
            f"/api/eval-suites/{suite_id}/cases",
            json={"name": f"case-{i}", "input": {"q": i}, "assertions": []},
            headers=CSRF,
        )
        assert made.status_code == 201, made.text
    cases_url = f"/api/eval-suites/{suite_id}/cases"
    cases = [item["id"] for item in (await api.get(cases_url)).json()["items"]]
    assert len(cases) == 5
    assert await walk_pages(api, cases_url) == cases

    async with admin_engine.begin() as conn:
        for age in range(5):
            await conn.execute(
                text(
                    "INSERT INTO eval_runs (workspace_id, suite_id, flow_id, flow_version,"
                    " created_at) VALUES (:ws, :suite, gen_random_uuid(), 1,"
                    " now() - make_interval(mins => :age))"
                ),
                {"ws": ws, "suite": suite_id, "age": age},
            )
    runs_url = f"/api/eval-suites/{suite_id}/runs"
    runs = (await api.get(runs_url)).json()["items"]
    stamps = [item["created_at"] for item in runs]
    assert stamps == sorted(stamps, reverse=True)
    assert await walk_pages(api, runs_url) == [item["id"] for item in runs]


async def test_a_member_runs_a_suite_against_their_own_assistant(
    api_sys: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    spy_temporal: _SpyTemporal,
) -> None:
    """`POST /api/assistant/evals/run`: a shared suite runs against the
    caller's assistant as it is now (roster refreshed, draft snapshotted),
    and only through this route: the generic one treats the flow as unknown."""
    from .test_assistant_api import _publish_agent

    ws = await _workspace_id(api_sys, admin_engine)
    suite = await api_sys.post("/api/eval-suites", json={"name": "Ask behaviour"}, headers=CSRF)
    suite_id = suite.json()["id"]

    empty = await api_sys.post(
        "/api/assistant/evals/run", json={"suite_id": suite_id}, headers=CSRF
    )
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "suite_has_no_cases"

    await api_sys.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={
            "input": {"message": "@research hi"},
            "assertions": [{"type": "contains", "value": "x"}],
        },
        headers=CSRF,
    )
    # Published after the assistant exists: the run still sees it.
    assistant = (await api_sys.get("/api/assistant")).json()
    assert assistant["agents"] == []
    agent_id = await _publish_agent(admin_engine, ws, "Research")

    accepted = await api_sys.post(
        "/api/assistant/evals/run", json={"suite_id": suite_id}, headers=CSRF
    )
    assert accepted.status_code == 202, accepted.text
    run = accepted.json()
    assert (run["flow_id"], run["flow_version"], run["status"]) == (
        assistant["flow_id"],
        0,
        "queued",
    )
    assert [s["arg"].eval_run_id for s in spy_temporal.started] == [run["id"]]
    async with admin_engine.begin() as conn:
        ref = (
            await conn.execute(
                text("SELECT definition_ref FROM eval_runs WHERE id = :id"), {"id": run["id"]}
            )
        ).scalar_one()
    snapshot = await object_store.get_json(ref)
    assert snapshot is not None
    members = snapshot["nodes"][0]["params"]["members"]
    assert [(m["name"], m["agent_id"]) for m in members] == [("research", agent_id)]

    # The run reads back through the suite like any other.
    detail = await api_sys.get(f"/api/eval-suites/{suite_id}/runs/{run['id']}")
    assert detail.status_code == 200

    # The generic route will not run somebody's assistant.
    generic = await api_sys.post(
        f"/api/eval-suites/{suite_id}/run",
        json={"flow_id": assistant["flow_id"], "draft": True},
        headers=CSRF,
    )
    assert generic.status_code == 404

    # Another flow's own tests are not the assistant's to run.
    other = await _seed_published_flow(admin_engine, ws)
    async with admin_engine.begin() as conn:
        tests_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO eval_suites (id, workspace_id, name, description, kind, flow_id)"
                " VALUES (:id, :ws, 'own tests', '', 'flow_tests', :flow)"
            ),
            {"id": tests_id, "ws": ws, "flow": other},
        )
        await conn.execute(
            text(
                "INSERT INTO eval_cases (id, workspace_id, suite_id, input, assertions)"
                ' VALUES (:id, :ws, :suite, CAST(\'{"message": "hi"}\' AS jsonb),'
                " CAST('[]' AS jsonb))"
            ),
            {"id": str(uuid7()), "ws": ws, "suite": tests_id},
        )
    refused = await api_sys.post(
        "/api/assistant/evals/run", json={"suite_id": tests_id}, headers=CSRF
    )
    assert refused.status_code == 422, refused.text
    bad = await api_sys.post("/api/assistant/evals/run", json={"suite_id": "nope"}, headers=CSRF)
    assert bad.status_code == 422
    assert len(spy_temporal.started) == 1


async def test_an_ask_case_with_its_own_roster_gets_its_own_crew(
    api_sys: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
) -> None:
    """A case's `ask.agents` picks from every published agent, whatever the
    person's own picks; a handle not published here refuses the run."""
    from tamtree_server.ask.crew import case_definition_ref

    from .test_assistant_api import _publish_agent

    ws = await _workspace_id(api_sys, admin_engine)
    research = await _publish_agent(admin_engine, ws, "Research")
    billing = await _publish_agent(admin_engine, ws, "Billing")
    # The person narrowed their assistant to research alone.
    narrowed = await api_sys.patch("/api/assistant", json={"agent_ids": [research]}, headers=CSRF)
    assert [a["handle"] for a in narrowed.json()["agents"]] == ["research"]

    suite_id = (
        await api_sys.post("/api/eval-suites", json={"name": "Ask roster"}, headers=CSRF)
    ).json()["id"]
    bad = await api_sys.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={"input": {"message": "hi", "ask": {"agents": ["Bad Handle"]}}, "assertions": []},
        headers=CSRF,
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_input"
    case = await api_sys.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={
            "input": {"message": "refund 1042", "ask": {"agents": ["billing"]}},
            "assertions": [{"type": "contains", "value": "x"}],
        },
        headers=CSRF,
    )
    assert case.status_code == 201, case.text
    case_id = case.json()["id"]

    run = await api_sys.post("/api/assistant/evals/run", json={"suite_id": suite_id}, headers=CSRF)
    assert run.status_code == 202, run.text
    async with admin_engine.begin() as conn:
        ref = (
            await conn.execute(
                text("SELECT definition_ref FROM eval_runs WHERE id = :id"),
                {"id": run.json()["id"]},
            )
        ).scalar_one()
    own = await object_store.get_json(case_definition_ref(ref, case_id))
    assert own is not None
    assert [m["agent_id"] for m in own["nodes"][0]["params"]["members"]] == [billing]
    shared = await object_store.get_json(ref)
    assert shared is not None
    assert [m["agent_id"] for m in shared["nodes"][0]["params"]["members"]] == [research]

    await api_sys.post(
        f"/api/eval-suites/{suite_id}/cases",
        json={
            "input": {"message": "hi", "ask": {"agents": ["nobody"]}},
            "assertions": [{"type": "contains", "value": "x"}],
        },
        headers=CSRF,
    )
    unknown = await api_sys.post(
        "/api/assistant/evals/run", json={"suite_id": suite_id}, headers=CSRF
    )
    assert unknown.status_code == 422
    assert "@nobody" in unknown.json()["error"]["message"]
