"""Acceptance: polling-trigger *registration*. Activation
creates a Temporal Schedule (interval spec, overlap SKIP) on `tq-io`
(fairness), seeds the durable `trigger_state` row, and enforces the activation
guards — a non-empty address, the interval floor, and the per-workspace cap.
Deactivation deletes the Schedule and cascades the state row away.

Firing the poll (the `execute_poll` activity + exactly-once ordering) lands in
phase-1 task 3/4 and is covered after — this module never triggers the
Schedule, so it needs no `tq-io` worker.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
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
from temporalio.client import ScheduleActionStartWorkflow, ScheduleOverlapPolicy
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.service import RPCError
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}


def _definition(
    *,
    url: str | None = "https://feed.example.com/items",
    interval_minutes: Any = 5,
    jitter_seconds: Any = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {"interval_minutes": interval_minutes}
    if url is not None:
        params["url"] = url
    if jitter_seconds is not None:
        params["jitter_seconds"] = jitter_seconds
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "poll",
                "type": "tamtree.poll_trigger",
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
        "connections": [{"from_node": "poll", "to_node": "greet"}],
        "nodes_in_order": ["poll", "greet"],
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
        auth=AuthDeps(db=app_engine, jwt_secret="poll-test-secret-0123456789abcdef"),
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
                "name": "Poll Tester",
                "email": f"poll-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _activate(
    api: httpx.AsyncClient, definition: dict[str, Any], name: str = "poll flow"
) -> tuple[httpx.Response, str]:
    """Create → publish → activate; returns the activate response and flow id.
    `name` defaults to a shared literal — fine for the tests that call this
    once, but a workspace's flow names are unique now (migration `0092`), so a
    test that activates two flows in the same workspace must pass two."""
    created = await api.post(
        "/api/flows", json={"name": name, "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    flow_id = str(created.json()["id"])
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200
    response = await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)
    return response, flow_id


async def _poll_trigger_row(admin_engine: AsyncEngine, flow_id: str) -> Any:
    async with admin_engine.begin() as conn:
        return (
            await conn.execute(
                text(
                    "SELECT id, temporal_schedule_id FROM triggers"
                    " WHERE flow_id = :id AND type = 'polling'"
                ),
                {"id": flow_id},
            )
        ).first()


async def test_activation_creates_schedule_on_io_queue_and_seeds_state(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    response, flow_id = await _activate(api, _definition(interval_minutes=5))
    assert response.status_code == 200, response.text

    row = await _poll_trigger_row(admin_engine, flow_id)
    assert row is not None and row.temporal_schedule_id

    # The state row is seeded ready for the first fire.
    async with admin_engine.begin() as conn:
        state = (
            await conn.execute(
                text(
                    "SELECT cursor, seen_keys, fired_count"
                    " FROM trigger_state WHERE trigger_id = :tid"
                ),
                {"tid": str(row.id)},
            )
        ).first()
    assert state is not None
    assert state.fired_count == 0
    assert list(state.seen_keys) == []

    description = await temporal_env.client.get_schedule_handle(
        str(row.temporal_schedule_id)
    ).describe()
    assert description.schedule.policy.overlap == ScheduleOverlapPolicy.SKIP
    action = description.schedule.action
    assert isinstance(action, ScheduleActionStartWorkflow)
    assert action.task_queue == "tq-io"
    assert description.schedule.spec.intervals[0].every == timedelta(minutes=5)


async def test_deactivate_deletes_schedule_and_cascades_state(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    response, flow_id = await _activate(api, _definition())
    assert response.status_code == 200, response.text
    row = await _poll_trigger_row(admin_engine, flow_id)
    assert row is not None
    schedule_id = str(row.temporal_schedule_id)
    trigger_id = str(row.id)

    assert (await api.post(f"/api/flows/{flow_id}/deactivate", headers=CSRF)).status_code == 200

    with pytest.raises(RPCError):
        await temporal_env.client.get_schedule_handle(schedule_id).describe()
    async with admin_engine.begin() as conn:
        remaining = (
            await conn.execute(
                text("SELECT count(*) FROM trigger_state WHERE trigger_id = :tid"),
                {"tid": trigger_id},
            )
        ).scalar_one()
    assert remaining == 0


async def test_jitter_lands_on_the_poll_schedule(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    """Polling shares the schedule-policy read path, but only
    `jitter_seconds` applies to it — overlap stays SKIP and there is no
    catch-up (the durable cursor makes a missed check a no-op)."""
    response, flow_id = await _activate(api, _definition(jitter_seconds=20))
    assert response.status_code == 200, response.text
    row = await _poll_trigger_row(admin_engine, flow_id)
    assert row is not None

    description = await temporal_env.client.get_schedule_handle(
        str(row.temporal_schedule_id)
    ).describe()
    assert description.schedule.spec.jitter == timedelta(seconds=20)
    assert description.schedule.policy.overlap == ScheduleOverlapPolicy.SKIP


async def test_jitter_above_the_cap_blocks_activation(api: httpx.AsyncClient) -> None:
    response, _ = await _activate(api, _definition(jitter_seconds=301))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_missing_url_blocks_activation(api: httpx.AsyncClient) -> None:
    response, _ = await _activate(api, _definition(url=None))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_interval_below_floor_blocks_activation(api: httpx.AsyncClient) -> None:
    response, _ = await _activate(api, _definition(interval_minutes=0))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize("interval", ["nan", "inf", "-inf"])
async def test_non_finite_interval_blocks_activation(api: httpx.AsyncClient, interval: str) -> None:
    """NaN slips past any `<` floor comparison and both NaN and inf blow up
    `timedelta` only *after* the trigger rows are written — reject at
    validation (422), never a 500 mid-activation."""
    response, _ = await _activate(api, _definition(interval_minutes=interval))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


async def test_per_workspace_cap_blocks_activation(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_MAX_POLLING_TRIGGERS_PER_WORKSPACE", "1")
    first, _ = await _activate(api, _definition(), name="poll flow 1")
    assert first.status_code == 200, first.text
    second, _ = await _activate(api, _definition(), name="poll flow 2")
    assert second.status_code == 422
    assert second.json()["error"]["code"] == "validation_error"


# -- The health endpoint -------------------------------------------


async def test_trigger_health_endpoint_reports_a_registered_poll(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A registered-but-never-fired trigger reports itself with null health and
    a live `next_fire_at` from its Temporal Schedule."""
    response, flow_id = await _activate(api, _definition(interval_minutes=5))
    assert response.status_code == 200, response.text

    health = await api.get(f"/api/flows/{flow_id}/triggers")
    assert health.status_code == 200, health.text
    (item,) = health.json()["items"]
    assert item["kind"] == "polling"
    assert item["node_id"] == "poll"
    assert item["enabled"] is True
    assert item["last_status"] is None
    assert item["last_fire_at"] is None
    assert item["fired_count"] == 0
    assert item["filtered_count"] == 0
    assert item["last_sample"] is None
    assert item["next_fire_at"] is not None  # the Schedule has upcoming fires


async def test_trigger_health_reports_a_recorded_fire(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The endpoint reads what the fire paths write — asserted here against a
    state row written directly, so it covers the read half alone."""
    response, flow_id = await _activate(api, _definition())
    assert response.status_code == 200, response.text
    row = await _poll_trigger_row(admin_engine, flow_id)
    assert row is not None

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE trigger_state SET last_status = 'error', last_fire_at = now(),"
                " last_error = 'the endpoint could not be reached', fired_count = 3,"
                " last_sample = CAST(:sample AS jsonb) WHERE trigger_id = :tid"
            ),
            {"tid": str(row.id), "sample": '{"item": {"id": "42", "status": "open"}}'},
        )

    (item,) = (await api.get(f"/api/flows/{flow_id}/triggers")).json()["items"]
    assert item["last_status"] == "error"
    assert item["last_error"] == "the endpoint could not be reached"
    assert item["fired_count"] == 3
    assert item["last_sample"] == {"item": {"id": "42", "status": "open"}}


async def test_the_contract_reads_a_triggers_last_real_fire(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A trigger is the one step a test run says nothing about — it is
    handed an empty item — so its last *real* delivery is what the contract
    observes when nothing else has described it."""
    response, flow_id = await _activate(api, _definition())
    assert response.status_code == 200, response.text
    row = await _poll_trigger_row(admin_engine, flow_id)
    assert row is not None

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE trigger_state SET last_status = 'ok', last_fire_at = now(),"
                " last_sample = CAST(:sample AS jsonb) WHERE trigger_id = :tid"
            ),
            {"tid": str(row.id), "sample": '{"item": {"id": "42", "open": true}}'},
        )

    contract = (await api.get(f"/api/flows/{flow_id}/steps/poll/contract")).json()
    assert contract["provenance"] == "observed"
    assert contract["sample_source"] == "trigger"  # a delivery, not a run
    assert contract["run_id"] is None
    assert [(f["name"], f["type"], f["sample"]) for f in contract["fields"]] == [
        ("id", "string", "42"),
        ("open", "boolean", "true"),
    ]


async def test_a_truncated_sample_offers_no_fields(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """An oversized delivery is stored as `{truncated, bytes}` — a fact about
    storage, not a payload. Offering `truncated` and `bytes` as insertable
    fields would be worse than offering none."""
    response, flow_id = await _activate(api, _definition())
    assert response.status_code == 200
    row = await _poll_trigger_row(admin_engine, flow_id)
    assert row is not None
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE trigger_state SET last_sample = CAST(:sample AS jsonb)"
                " WHERE trigger_id = :tid"
            ),
            {"tid": str(row.id), "sample": '{"truncated": true, "bytes": 20000}'},
        )

    contract = (await api.get(f"/api/flows/{flow_id}/steps/poll/contract")).json()
    assert contract["fields"] == []
    assert contract["provenance"] is None


async def test_trigger_attention_lists_errored_triggers_by_flow(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The workspace-level "needs attention" endpoint lists every enabled trigger
    in error, named by its flow, so the Runs page can warn an owner a workflow
    stopped triggering — a healthy trigger never appears."""
    _, bad_flow = await _activate(api, _definition())
    _, good_flow = await _activate(api, _definition(), name="poll flow (healthy)")
    bad_row = await _poll_trigger_row(admin_engine, bad_flow)
    good_row = await _poll_trigger_row(admin_engine, good_flow)
    assert bad_row is not None and good_row is not None

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE trigger_state SET last_status = 'error', last_fire_at = now(),"
                " last_error = 'the endpoint could not be reached' WHERE trigger_id = :tid"
            ),
            {"tid": str(bad_row.id)},
        )
        await conn.execute(
            text(
                "UPDATE trigger_state SET last_status = 'ok', last_fire_at = now()"
                " WHERE trigger_id = :tid"
            ),
            {"tid": str(good_row.id)},
        )

    resp = await api.get("/api/triggers/attention")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    ids = {item["trigger_id"] for item in body["items"]}
    assert str(bad_row.id) in ids  # the errored trigger surfaces
    assert str(good_row.id) not in ids  # the healthy one does not
    (bad_item,) = [i for i in body["items"] if i["trigger_id"] == str(bad_row.id)]
    assert bad_item["flow_id"] == bad_flow
    assert bad_item["flow_name"] == "poll flow"
    assert bad_item["last_status"] == "error"
    assert bad_item["last_error"] == "the endpoint could not be reached"


async def test_trigger_health_is_empty_before_activation(api: httpx.AsyncClient) -> None:
    """Drawing a trigger node is not registering one: health exists from
    activation, and the editor needs to tell those states apart."""
    created = await api.post(
        "/api/flows", json={"name": "draft only", "definition": _definition()}, headers=CSRF
    )
    flow_id = created.json()["id"]

    health = await api.get(f"/api/flows/{flow_id}/triggers")
    assert health.status_code == 200
    assert health.json()["items"] == []


async def test_trigger_health_404s_on_an_unknown_flow(api: httpx.AsyncClient) -> None:
    response = await api.get(f"/api/flows/{uuid.uuid4()}/triggers")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# -- declarative triggers --------------------------------------------------

_DECLARATIVE_TRIGGER: dict[str, Any] = {
    "kind": "custom.acme-new-tickets",
    "display_name": "New Acme ticket",
    "version": 1,
    "params": [{"name": "project", "label": "Project", "type": "string"}],
    "trigger": {
        "operation": {
            "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
            "response": {"record_path": "data.items"},
        },
        # Deliberately below any sane instance floor: a package author's interval
        # is clamped, never refused — the installer did not type it.
        "interval_s": 30,
        "dedupe_key": "ticket_id",
    },
}


async def _install_trigger_spec(app_engine: AsyncEngine, workspace_id: str) -> None:
    import json as _json

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO declarative_extensions"
                " (id, workspace_id, family, name, spec, version)"
                " VALUES (:id, :ws, 'tamtree.nodes', :name, CAST(:spec AS jsonb), 1)"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": workspace_id,
                "name": _DECLARATIVE_TRIGGER["kind"],
                "spec": _json.dumps(_DECLARATIVE_TRIGGER),
            },
        )


def _declarative_definition() -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "poll",
                "type": "custom.acme-new-tickets",
                "position": [0.0, 0.0],
                "params": {"project": "atlas"},
            },
            {"id": "noop", "type": "tamtree.noop", "position": [200.0, 0.0], "params": {}},
        ],
        "connections": [
            {"from_node": "poll", "from_port": "main", "to_node": "noop", "to_port": "main"}
        ],
        "nodes_in_order": ["poll", "noop"],
    }


async def _workspace_of(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    """The workspace this session's user actually got.

    Read back from a throwaway flow rather than from `V1Deps.workspace_id`: the
    `api` fixture registers a user (creating a workspace), while the injected
    deps carry the fixture's own placeholder id."""
    created = await api.post(
        "/api/flows",
        json={
            "name": "probe",
            "definition": {
                "flow_type": "pipeline",
                "nodes": [],
                "connections": [],
                "nodes_in_order": [],
            },
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM flows WHERE id = :id"),
                    {"id": str(created.json()["id"])},
                )
            ).scalar_one()
        )


async def test_a_declarative_trigger_registers_as_a_polling_trigger(
    api: httpx.AsyncClient,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    """Which node types are triggers is no longer a static map — a
    workspace's own `Node` rows carrying a `trigger` register too."""
    workspace_id = await _workspace_of(api, admin_engine)
    await _install_trigger_spec(app_engine, workspace_id)

    response, flow_id = await _activate(api, _declarative_definition())
    assert response.status_code == 200, response.text

    row = await _poll_trigger_row(admin_engine, flow_id)
    assert row is not None and row.temporal_schedule_id

    async with admin_engine.begin() as conn:
        config = (
            await conn.execute(
                text("SELECT config FROM triggers WHERE id = :tid"), {"tid": str(row.id)}
            )
        ).scalar_one()
    # The worker resolves the spec by type at fire time; the dedupe key is
    # snapshotted with the rest of the node's config, like a `type_version` pin.
    assert config["declarative_type"] == "custom.acme-new-tickets"
    assert config["dedupe_key"] == "ticket_id"
    assert config["project"] == "atlas"


async def test_a_declarative_interval_is_clamped_not_refused(
    api: httpx.AsyncClient,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    """The interval belongs to the package author, not the installer, so a spec
    asking to poll faster than this deployment allows gets the floor — being
    unable to activate would punish the wrong person."""
    from tamtree_server.platform.settings import Settings

    workspace_id = await _workspace_of(api, admin_engine)
    await _install_trigger_spec(app_engine, workspace_id)

    response, flow_id = await _activate(api, _declarative_definition())
    assert response.status_code == 200, response.text

    row = await _poll_trigger_row(admin_engine, flow_id)
    description = await temporal_env.client.get_schedule_handle(
        str(row.temporal_schedule_id)
    ).describe()
    floor = timedelta(minutes=Settings().min_poll_interval_minutes)
    assert description.schedule.spec.intervals[0].every == floor


# -- The record trigger registers as a poll -----------------------


def _record_trigger_definition() -> dict[str, Any]:
    definition = _definition()
    definition["nodes"][0] = {
        "id": "poll",
        "type": "tamtree.records_trigger",
        "position": [0.0, 0.0],
        "params": {
            "source": "google_sheets",
            "location": {"spreadsheet": "sheet-id", "sheet": "Videos"},
            "filters": [{"column": "Status", "value": "TODO"}],
            "interval_minutes": 15,
        },
    }
    return definition


async def test_a_record_trigger_registers_as_a_marked_poll(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    response, flow_id = await _activate(api, _record_trigger_definition(), name="record flow")
    assert response.status_code == 200, response.text

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT config, temporal_schedule_id FROM triggers"
                    " WHERE flow_id = :id AND type = 'polling'"
                ),
                {"id": flow_id},
            )
        ).first()
    assert row is not None
    # The worker's poll branches on this mark rather than fetching a `url`.
    assert row.config["records_trigger"] is True
    assert row.config["location"]["sheet"] == "Videos"
    description = await temporal_env.client.get_schedule_handle(
        str(row.temporal_schedule_id)
    ).describe()
    assert description.schedule.spec.intervals[0].every == timedelta(minutes=15)
