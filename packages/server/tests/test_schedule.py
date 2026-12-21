"""Acceptance: cron triggers as Temporal Schedules — activation creates
the Schedule (overlap policy: skip) tied to `triggers.temporal_schedule_id`,
a fire creates and executes a run of the published version, deactivation
stops firing (Schedule deleted), and deleting the flow removes the Schedule.

Deviation from the accept line: the Java-based time-skipping test
server does not implement the Schedule service (`CreateSchedule is
unimplemented`), so this module runs on `WorkflowEnvironment.start_local()`
(the real Temporal dev server). The fire is exercised deterministically via
`handle.trigger()` plus an assertion that the cron spec has computed future
fire times; wall-clock cron firing is covered by the live dev-stack verify.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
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
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.client import ScheduleOverlapPolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.service import RPCError, RPCStatusCode
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}


def _definition(cron: str | None, policy: dict[str, Any] | None = None) -> dict[str, Any]:
    params: dict[str, Any] = dict(policy or {})
    if cron is not None:
        params["cron"] = cron
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "tick",
                "type": "tamtree.schedule_trigger",
                "position": [0.0, 0.0],
                "params": params,
            },
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"greeting": "hello"}},
            },
        ],
        "connections": [{"from_node": "tick", "to_node": "greet"}],
        "nodes_in_order": ["tick", "greet"],
    }


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter)
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
async def stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[FastAPI]:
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
            workspace_id=str(uuid.uuid4()),
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="schedule-test-secret-0123456789abcdef"),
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
                "name": "Schedule Tester",
                "email": f"schedule-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _activated_flow(api: httpx.AsyncClient, cron: str = "* * * * *") -> dict[str, Any]:
    created = await api.post(
        "/api/flows",
        json={"name": "cron flow", "definition": _definition(cron)},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow: dict[str, Any] = created.json()
    assert (await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)).status_code == 200
    activated = await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)
    assert activated.status_code == 200, activated.text
    body: dict[str, Any] = activated.json()
    return body


async def _schedule_id(admin_engine: AsyncEngine, flow_id: str) -> str | None:
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT temporal_schedule_id FROM triggers"
                    " WHERE flow_id = :id AND type = 'schedule'"
                ),
                {"id": flow_id},
            )
        ).first()
    return str(row.temporal_schedule_id) if row and row.temporal_schedule_id else None


async def _wait_for_scheduled_run(api: httpx.AsyncClient, flow_id: str) -> dict[str, Any]:
    for _ in range(200):
        page = (await api.get(f"/api/runs?flow_id={flow_id}")).json()
        for run in page["items"]:
            if run["status"] == "succeeded":
                result: dict[str, Any] = run
                return result
        await asyncio.sleep(0.05)
    raise AssertionError(f"no scheduled run for flow {flow_id} reached succeeded")


async def test_activation_creates_the_schedule_and_a_fire_runs_the_flow(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    flow = await _activated_flow(api)
    schedule_id = await _schedule_id(admin_engine, flow["id"])
    assert schedule_id is not None

    handle = temporal_env.client.get_schedule_handle(schedule_id)
    description = await handle.describe()
    assert description.schedule.policy.overlap == ScheduleOverlapPolicy.SKIP
    # The cron spec is live: the server has computed upcoming fire times.
    assert description.info.next_action_times, "schedule has no upcoming fires"
    assert description.info.next_action_times[0] - datetime.now(UTC) <= timedelta(minutes=1)

    # Fire once deterministically; the fire workflow creates the run and
    # starts the pipeline child.
    await handle.trigger()
    run = await _wait_for_scheduled_run(api, flow["id"])
    assert run["trigger_type"] == "schedule"
    assert run["flow_version"] == flow["published_version"]


async def test_deactivate_deletes_the_schedule(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    flow = await _activated_flow(api)
    schedule_id = await _schedule_id(admin_engine, flow["id"])
    assert schedule_id is not None

    assert (await api.post(f"/api/flows/{flow['id']}/deactivate", headers=CSRF)).status_code == 200
    assert await _schedule_id(admin_engine, flow["id"]) is None
    with pytest.raises(RPCError):
        await temporal_env.client.get_schedule_handle(schedule_id).describe()


async def test_deleting_the_flow_removes_the_schedule(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    flow = await _activated_flow(api)
    schedule_id = await _schedule_id(admin_engine, flow["id"])
    assert schedule_id is not None

    assert (await api.delete(f"/api/flows/{flow['id']}", headers=CSRF)).status_code == 204
    with pytest.raises(RPCError):
        await temporal_env.client.get_schedule_handle(schedule_id).describe()


async def _activate_with_policy(
    api: httpx.AsyncClient, policy: dict[str, Any]
) -> tuple[httpx.Response, str]:
    """Create → publish → activate a cron flow carrying policy params;
    returns the activate response (which may be a 422) and the flow id."""
    created = await api.post(
        "/api/flows",
        json={"name": "policy flow", "definition": _definition("* * * * *", policy)},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow_id = str(created.json()["id"])
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200
    return await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF), flow_id


@pytest.mark.parametrize(
    ("overlap", "expected"),
    [
        ("skip", ScheduleOverlapPolicy.SKIP),
        ("buffer_one", ScheduleOverlapPolicy.BUFFER_ONE),
        ("allow", ScheduleOverlapPolicy.ALLOW_ALL),
    ],
)
async def test_overlap_param_maps_onto_the_schedule(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
    overlap: str,
    expected: ScheduleOverlapPolicy,
) -> None:
    """Each `overlap` option lands on the created Schedule.

    Deviation from the plan's "time-skipping" tests of the *behaviour*
    (buffer_one queues exactly one, allow runs two children concurrently):
    the time-skipping test server does not implement the Schedule service at
    all (see the module docstring), and on the real dev server those semantics
    are Temporal's own, exercised by Temporal's suite. What is ours — and what
    could actually break — is the param → policy mapping, asserted here from
    the server's own view of the Schedule.
    """
    response, flow_id = await _activate_with_policy(api, {"overlap": overlap})
    assert response.status_code == 200, response.text
    schedule_id = await _schedule_id(admin_engine, flow_id)
    assert schedule_id is not None

    description = await temporal_env.client.get_schedule_handle(schedule_id).describe()
    assert description.schedule.policy.overlap == expected


async def test_catchup_and_jitter_land_on_the_schedule(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    response, flow_id = await _activate_with_policy(
        api, {"catchup_minutes": 30, "jitter_seconds": 45}
    )
    assert response.status_code == 200, response.text
    schedule_id = await _schedule_id(admin_engine, flow_id)
    assert schedule_id is not None

    description = await temporal_env.client.get_schedule_handle(schedule_id).describe()
    assert description.schedule.policy.catchup_window == timedelta(minutes=30)
    assert description.schedule.spec.jitter == timedelta(seconds=45)


async def test_default_policy_is_skip_no_catchup_no_jitter(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    """The defaults are what the registration hard-coded before — and
    `catchup_minutes=0` means *no* catch-up: the SDK's own default window is
    365 days, so leaving it unset would replay a year of missed fires."""
    flow = await _activated_flow(api)
    schedule_id = await _schedule_id(admin_engine, flow["id"])
    assert schedule_id is not None

    description = await temporal_env.client.get_schedule_handle(schedule_id).describe()
    assert description.schedule.policy.overlap == ScheduleOverlapPolicy.SKIP
    assert description.schedule.policy.catchup_window == timedelta(minutes=1)
    assert description.schedule.spec.jitter in (None, timedelta(0))


@pytest.mark.parametrize(
    "policy",
    [
        {"overlap": "run_them_all"},  # not an option
        {"catchup_minutes": -1},  # below zero
        {"catchup_minutes": 1441},  # above the 1-day cap
        {"jitter_seconds": 301},  # above the 5-minute cap
        {"jitter_seconds": "nan"},  # NaN slips past every bound comparison
    ],
)
async def test_bad_policy_params_block_activation(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, policy: dict[str, Any]
) -> None:
    """A bad policy param is a 422 from the DB pass — and because that rolls
    the transaction back before the Temporal pass, no Schedule is left behind."""
    response, flow_id = await _activate_with_policy(api, policy)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"
    assert await _schedule_id(admin_engine, flow_id) is None


async def test_missing_cron_blocks_activation(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/flows",
        json={"name": "no cron", "definition": _definition(None)},
        headers=CSRF,
    )
    flow_id = created.json()["id"]
    await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    response = await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_a_fire_records_trigger_health(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    """End to end: activation seeds the health row, and a fire
    records itself on it through `create_scheduled_run` → the store."""
    flow = await _activated_flow(api)
    schedule_id = await _schedule_id(admin_engine, flow["id"])
    assert schedule_id is not None

    async def _state() -> dict[str, Any] | None:
        async with admin_engine.connect() as conn:
            row = (
                (
                    await conn.execute(
                        text(
                            "SELECT ts.last_status, ts.fired_count FROM trigger_state ts"
                            " JOIN triggers t ON t.id = ts.trigger_id WHERE t.flow_id = :id"
                        ),
                        {"id": flow["id"]},
                    )
                )
                .mappings()
                .first()
            )
        return dict(row) if row is not None else None

    seeded = await _state()
    assert seeded is not None and seeded["last_status"] is None

    await temporal_env.client.get_schedule_handle(schedule_id).trigger()
    await _wait_for_scheduled_run(api, flow["id"])

    fired = await _state()
    assert fired is not None
    assert fired["last_status"] == "ok"
    assert fired["fired_count"] == 1


# -- "Next runs" preview -----------------------------------


async def test_preview_asks_temporal_and_leaves_nothing_behind(
    api: httpx.AsyncClient, temporal_env: WorkflowEnvironment
) -> None:
    """The preview is Temporal's own answer for this cron in this timezone —
    weekdays at 09:30 in Colombo are 04:00 UTC — and the schedule it asked
    with is gone afterwards. Nothing is activated."""
    created = await api.post(
        "/api/flows",
        json={"name": "preview flow", "definition": _definition(None)},
        headers=CSRF,
    )
    flow_id = created.json()["id"]

    preview = await api.post(
        f"/api/flows/{flow_id}/schedule-preview",
        json={"cron": "30 9 * * 1-5", "timezone": "Asia/Colombo"},
        headers=CSRF,
    )
    assert preview.status_code == 200, preview.text
    runs = [datetime.fromisoformat(t) for t in preview.json()["next_runs"]]
    assert len(runs) == 5
    assert runs == sorted(runs)
    assert all((t.hour, t.minute) == (4, 0) and t.weekday() < 5 for t in runs)

    # The listing is Temporal's visibility store, which can still show a
    # schedule for a moment after its delete; `describe` reads the schedule
    # itself, so each preview schedule listed must already be gone there.
    leftover = []
    async for listed in await temporal_env.client.list_schedules():
        if not listed.id.startswith("tamtree-preview-"):
            continue
        try:
            await temporal_env.client.get_schedule_handle(listed.id).describe()
        except RPCError as error:
            if error.status == RPCStatusCode.NOT_FOUND:
                continue
            raise
        leftover.append(listed.id)
    assert leftover == []
    flow = (await api.get(f"/api/flows/{flow_id}")).json()
    assert flow["is_active"] is False


async def test_preview_names_a_bad_cron_in_temporals_words(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/flows",
        json={"name": "bad preview", "definition": _definition(None)},
        headers=CSRF,
    )
    flow_id = created.json()["id"]
    bad = await api.post(
        f"/api/flows/{flow_id}/schedule-preview", json={"cron": "every morning"}, headers=CSRF
    )
    assert bad.status_code == 422
    assert bad.json()["error"]["code"] == "invalid_cron"
    empty = await api.post(
        f"/api/flows/{flow_id}/schedule-preview", json={"cron": "  "}, headers=CSRF
    )
    assert empty.status_code == 422
