"""Part A — per-workspace concurrent-run quota. DB source of truth:
admission counts live (`queued`/`running`) runs under a per-workspace
advisory lock inside the INSERT's own transaction; the terminal transition
IS the decrement. HTTP surfaces refuse with 429 `too_many_concurrent_runs`
(budget-402 precedent); engine-fired surfaces skip + audit
(`run.concurrency_skip`, outcome denied). Cap = `workspaces.max_concurrent_runs`
(0038), NULL → `TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS`, NULL/0/unset = unlimited.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_api_v1 import _create_flow
from .test_eval_gateway import _seed_eval_run, _seed_suite
from .test_studio import CSRF, DRAFT_DEFINITION

QUOTA_ERROR = {
    "code": "too_many_concurrent_runs",
    "message": "the workspace has reached its concurrent-run limit — try again when a run finishes",
}


# -- helpers -------------------------------------------------------------------


async def _seed_workspace(admin_engine: AsyncEngine, *, cap: int | None = None) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO workspaces (id, name, slug, max_concurrent_runs)"
                " VALUES (:id, :slug, :slug, :cap)"
            ),
            {"id": ws_id, "slug": f"quota-{ws_id[:8]}", "cap": cap},
        )
    return ws_id


async def _set_cap(admin_engine: AsyncEngine, workspace_id: str, cap: int | None) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE workspaces SET max_concurrent_runs = :cap WHERE id = :id"),
            {"cap": cap, "id": workspace_id},
        )


async def _seed_active_flow(admin_engine: AsyncEngine, ws_id: str) -> str:
    """A published, active flow (flow_versions row + active_version_id) the
    engine-fired surfaces can admit against — the test_audit_events shape."""
    flow_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    definition = '{"flow_type": "pipeline", "nodes": [], "connections": [], "nodes_in_order": []}'
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, is_active)"
                " VALUES (:id, :ws, 'quota flow', true)"
            ),
            {"id": flow_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version,"
                " definition, status)"
                " VALUES (:id, :ws, :flow, 1, CAST(:def AS jsonb), 'published')"
            ),
            {"id": version_id, "ws": ws_id, "flow": flow_id, "def": definition},
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": flow_id},
        )
    return flow_id


async def _seed_live_run(
    admin_engine: AsyncEngine, ws_id: str, flow_id: str, *, status: str = "running"
) -> str:
    run_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                f" VALUES (:id, :ws, :flow, '{status}', 'api')"
            ),
            {"id": run_id, "ws": ws_id, "flow": flow_id},
        )
    return run_id


async def _run_count(admin_engine: AsyncEngine, workspace_id: str) -> int:
    async with admin_engine.begin() as conn:
        return int(
            (
                await conn.execute(
                    text("SELECT count(*) FROM runs WHERE workspace_id = :ws"),
                    {"ws": workspace_id},
                )
            ).scalar_one()
        )


async def _audit_actions(
    admin_engine: AsyncEngine, workspace_id: str, action: str
) -> list[dict[str, Any]]:
    async with admin_engine.connect() as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT outcome, actor_role, metadata FROM audit_log"
                        " WHERE workspace_id = :ws AND action = :action ORDER BY created_at"
                    ),
                    {"ws": workspace_id, "action": action},
                )
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


# -- fixtures ------------------------------------------------------------------


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()  # real tamtree-nodes plugin via entry points
    return reg


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture
async def workspace_id(admin_engine: AsyncEngine) -> str:
    return await _seed_workspace(admin_engine)


@pytest.fixture
async def v1_api(
    registry: PluginRegistry, engine_role_engine: AsyncEngine, workspace_id: str
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A /v1 app without Temporal — the 429 fires inside the INSERT
    transaction, before the run workflow would ever start."""
    app = create_app(V1Deps(db=engine_role_engine, registry=registry, workspace_id=workspace_id))
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, workspace_id


async def _registered_session(app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Quota Tester",
                "email": f"quota-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


@pytest.fixture
async def studio_session(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """Session-authenticated studio app (registered owner), engine-role db
    (test-run INSERTs runs) with the object store and Temporal client the
    test-run endpoint's preflight requires."""
    app: FastAPI = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            temporal=temporal_env.client,
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="concurrency-quota-test-secret-0123456789"),
    )
    async for session in _registered_session(app):
        yield session


@pytest.fixture
async def admin_session(
    registry: PluginRegistry, app_engine: AsyncEngine
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """Session-authenticated workspace-admin app on the `tamtree_app` role —
    the role that owns `/api/workspaces` PATCH (test_workspace_api shape)."""
    app: FastAPI = create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="concurrency-quota-test-secret-0123456789"),
    )
    async for session in _registered_session(app):
        yield session


@pytest.fixture
def store(engine_role_engine: AsyncEngine) -> PostgresRunStore:
    return PostgresRunStore(engine_role_engine)


# -- HTTP surfaces: 429 refusal (budget-402 precedent) ---------------------------


async def test_v1_run_flow_rejects_at_cap(
    v1_api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    api, workspace_id = v1_api
    flow = await _create_flow(api)
    await _set_cap(admin_engine, workspace_id, 1)
    await _seed_live_run(admin_engine, workspace_id, flow["id"])
    before = await _run_count(admin_engine, workspace_id)

    response = await api.post(f"/v1/flows/{flow['id']}/run")
    assert response.status_code == 429, response.text
    error = response.json()["error"]
    assert error["code"] == QUOTA_ERROR["code"]
    assert error["message"] == QUOTA_ERROR["message"]
    assert await _run_count(admin_engine, workspace_id) == before  # no row leaked


async def test_v1_run_flow_unlimited_when_no_cap_configured(
    v1_api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """NULL column + no env default = unlimited: the admit proceeds past the
    quota gate (and only then fails on this stack's missing Temporal)."""
    api, workspace_id = v1_api
    flow = await _create_flow(api)
    for _ in range(3):
        await _seed_live_run(admin_engine, workspace_id, flow["id"])

    response = await api.post(f"/v1/flows/{flow['id']}/run")
    assert response.status_code == 500  # past the gate: this app has no Temporal
    assert response.json()["error"]["code"] == "internal"


async def test_studio_test_run_rejects_at_cap(
    studio_session: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    studio, workspace_id = studio_session
    created = await studio.post(
        "/api/flows", json={"name": "draft", "definition": DRAFT_DEFINITION}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    await _set_cap(admin_engine, workspace_id, 1)
    await _seed_live_run(admin_engine, workspace_id, flow_id, status="queued")
    before = await _run_count(admin_engine, workspace_id)

    response = await studio.post(f"/api/flows/{flow_id}/test-run", headers=CSRF)
    assert response.status_code == 429, response.text
    error = response.json()["error"]
    assert error["code"] == QUOTA_ERROR["code"]
    assert error["message"] == QUOTA_ERROR["message"]
    assert await _run_count(admin_engine, workspace_id) == before


# -- engine-fired surfaces: skip + audit ------------------------------------------


async def test_triggered_run_skips_and_audits_at_cap(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine, cap=1)
    flow_id = await _seed_active_flow(admin_engine, ws)
    await _seed_live_run(admin_engine, ws, flow_id)

    skipped = await store.create_triggered_run(
        ws, flow_id, "schedule", idempotency_key=f"sched:{flow_id}:atcap"
    )
    assert skipped is None
    rows = await _audit_actions(admin_engine, ws, "run.concurrency_skip")
    assert len(rows) == 1
    assert rows[0]["outcome"] == "denied"
    assert rows[0]["actor_role"] == "system"
    assert rows[0]["metadata"] == {"trigger": "schedule", "reason": "fire_skipped"}
    assert await _audit_actions(admin_engine, ws, "run.trigger") == []


async def test_terminal_transition_frees_the_slot(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine, cap=1)
    flow_id = await _seed_active_flow(admin_engine, ws)
    live = await _seed_live_run(admin_engine, ws, flow_id)

    assert (
        await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"a:{ws}")
    ) is None
    await store.transition_run(ws, live, "succeeded")  # the decrement IS the transition
    fired = await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"b:{ws}")
    assert fired is not None


async def test_replayed_fire_at_cap_returns_the_original_run(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """An activity retry whose original run is still live (and holding the
    last slot) must replay it, not skip — a skip would orphan the queued row."""
    ws = await _seed_workspace(admin_engine, cap=1)
    flow_id = await _seed_active_flow(admin_engine, ws)
    key = f"sched:{flow_id}:replay"

    fired = await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=key)
    assert fired is not None  # fills the single slot
    replay = await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=key)
    assert replay is not None and replay.run_id == fired.run_id
    assert await _audit_actions(admin_engine, ws, "run.concurrency_skip") == []


async def test_two_admits_at_cap_minus_one_serialize(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """Advisory-lock exactness: two concurrent admits into the last slot
    serialize on the per-workspace lock — exactly one passes."""
    ws = await _seed_workspace(admin_engine, cap=1)
    flow_id = await _seed_active_flow(admin_engine, ws)

    first, second = await asyncio.gather(
        store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"race-a:{ws}"),
        store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"race-b:{ws}"),
    )
    assert [first, second].count(None) == 1
    async with admin_engine.begin() as conn:
        live = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM runs WHERE workspace_id = :ws"
                    " AND status IN ('queued', 'running')"
                ),
                {"ws": ws},
            )
        ).scalar_one()
    assert int(live) == 1


async def test_error_run_skips_and_audits_at_cap(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine, cap=1)
    flow_id = await _seed_active_flow(admin_engine, ws)
    failed = await _seed_live_run(admin_engine, ws, flow_id)  # also fills the slot

    skipped = await store.create_error_run(
        ws, flow_id, failed_run_id=failed, idempotency_key=f"errflow:{failed}"
    )
    assert skipped is None
    rows = await _audit_actions(admin_engine, ws, "run.concurrency_skip")
    assert len(rows) == 1
    assert rows[0]["metadata"] == {"trigger": "error", "reason": "fire_skipped"}


# -- cap resolution ----------------------------------------------------------------


async def test_env_default_applies_when_column_is_null(
    store: PostgresRunStore, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _seed_workspace(admin_engine)  # cap column NULL
    flow_id = await _seed_active_flow(admin_engine, ws)
    await _seed_live_run(admin_engine, ws, flow_id)

    monkeypatch.setenv("TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS", "1")
    assert (
        await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"env:{ws}")
    ) is None

    # Lenient parse: a malformed default degrades to unlimited (fail-open).
    monkeypatch.setenv("TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS", "not-a-number")
    assert (
        await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"env2:{ws}")
    ) is not None


async def test_explicit_zero_column_means_unlimited(
    store: PostgresRunStore, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = await _seed_workspace(admin_engine, cap=0)  # explicit 0 beats the env default
    flow_id = await _seed_active_flow(admin_engine, ws)
    await _seed_live_run(admin_engine, ws, flow_id)

    monkeypatch.setenv("TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS", "1")
    assert (
        await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"zero:{ws}")
    ) is not None


async def test_cross_tenant_runs_do_not_count(
    store: PostgresRunStore, admin_engine: AsyncEngine
) -> None:
    """The live count is RLS- and predicate-scoped to the admitting
    workspace — another tenant's runs never consume this tenant's slots."""
    ws = await _seed_workspace(admin_engine, cap=1)
    flow_id = await _seed_active_flow(admin_engine, ws)
    other = await _seed_workspace(admin_engine, cap=1)
    other_flow = await _seed_active_flow(admin_engine, other)
    await _seed_live_run(admin_engine, other, other_flow)

    fired = await store.create_triggered_run(ws, flow_id, "schedule", idempotency_key=f"xt:{ws}")
    assert fired is not None


# -- eval children count and are gated ----------------------------------------------


async def test_eval_case_run_refused_at_cap(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    from tamtree_server.evals.gateway import PgEvalGateway

    ws = await _seed_workspace(admin_engine, cap=1)
    suite_id, case_ids = await _seed_suite(admin_engine, ws, cases=[{"assertions": []}])
    flow_id = await _seed_active_flow(admin_engine, ws)
    eval_run_id = await _seed_eval_run(admin_engine, ws, suite_id, flow_id)
    await _seed_live_run(admin_engine, ws, flow_id)
    gateway = PgEvalGateway(
        engine_role_engine, registry=registry, object_store=InMemoryObjectStore()
    )

    refused = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=case_ids[0], flow_id=flow_id, flow_version=1
    )
    assert refused is None
    rows = await _audit_actions(admin_engine, ws, "run.concurrency_skip")
    assert len(rows) == 1
    assert rows[0]["outcome"] == "denied"
    assert rows[0]["metadata"]["trigger"] == "eval"
    assert rows[0]["metadata"]["case_id"] == case_ids[0]


# -- /api/workspaces surface ---------------------------------------------------------


async def test_workspace_cap_settable_via_patch(
    admin_session: tuple[httpx.AsyncClient, str],
) -> None:
    studio, workspace_id = admin_session
    current = await studio.get("/api/workspaces")
    assert current.status_code == 200
    assert current.json()["max_concurrent_runs"] is None  # default: instance-level

    updated = await studio.patch("/api/workspaces", json={"max_concurrent_runs": 2}, headers=CSRF)
    assert updated.status_code == 200, updated.text
    assert updated.json()["max_concurrent_runs"] == 2
    assert (await studio.get("/api/workspaces")).json()["max_concurrent_runs"] == 2

    # A name-only PATCH leaves the cap untouched.
    renamed = await studio.patch("/api/workspaces", json={"name": "Capped HQ"}, headers=CSRF)
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Capped HQ"
    assert renamed.json()["max_concurrent_runs"] == 2

    # Explicit null clears the cap back to the instance default.
    cleared = await studio.patch(
        "/api/workspaces", json={"max_concurrent_runs": None}, headers=CSRF
    )
    assert cleared.status_code == 200
    assert cleared.json()["max_concurrent_runs"] is None

    negative = await studio.patch("/api/workspaces", json={"max_concurrent_runs": -1}, headers=CSRF)
    assert negative.status_code == 422
    assert workspace_id  # silence unused warnings on skinny asserts
