"""End-to-end: a polling fire runs the flow.

Drives `PollFireWorkflow` directly on `tq-io` (its Schedule queue) against a
local HTTP feed, with a `tq-default` worker for the child pipeline. Covers the
no-backfill baseline, a genuinely-new item starting one run whose trigger input
carries the item, an unchanged feed starting nothing, and the fail-soft path
(an unreachable endpoint records an error and starts no run)."""

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import (
    TQ_DEFAULT,
    TQ_IO,
    EngineSettings,
    InMemoryObjectStore,
    PollFireInput,
    PollFireWorkflow,
    RuntimeContext,
)
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}


class _Feed:
    """A mutable JSON list served at `/feed`; tests append to `items`."""

    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []


@pytest.fixture
def feed() -> Iterator[tuple[_Feed, str]]:
    state = _Feed()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"items": state.items}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: Any) -> None:  # silence test-server logging
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    address = server.server_address
    try:
        yield state, f"http://{address[0]!s}:{address[1]}/feed"
    finally:
        server.shutdown()


def _definition(url: str) -> dict[str, Any]:
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "poll",
                "type": "tamtree.poll_trigger",
                "position": [0.0, 0.0],
                "params": {"url": url, "interval_minutes": 5, "items_path": "{{ $json['items'] }}"},
            },
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"seen": "yes"}},
            },
        ],
        "connections": [{"from_node": "poll", "to_node": "greet"}],
        "nodes_in_order": ["poll", "greet"],
    }


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    # start_local (the real dev server): activation creates a Temporal Schedule,
    # which the time-skipping server does not implement (the test_schedule
    # precedent). We fire PollFireWorkflow directly, so no wall-clock waiting.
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
) -> AsyncIterator[tuple[FastAPI, RuntimeContext]]:
    object_store = InMemoryObjectStore()
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),  # egress_block_private=False → 127.0.0.1 reachable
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
        auth=AuthDeps(db=app_engine, jwt_secret="poll-fire-secret-0123456789abcdef"),
    )
    # Two queues share one context: PollFireWorkflow + execute_poll on tq-io,
    # the child PipelineWorkflow on tq-default.
    async with (
        create_worker(temporal_env.client, ctx, TQ_IO),
        create_worker(temporal_env.client, ctx, TQ_DEFAULT),
    ):
        yield app, ctx


@pytest.fixture
async def api(stack: tuple[FastAPI, RuntimeContext]) -> AsyncIterator[httpx.AsyncClient]:
    app, _ = stack
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Poll Fire",
                "email": f"pollfire-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _activate(api: httpx.AsyncClient, definition: dict[str, Any]) -> str:
    created = await api.post(
        "/api/flows", json={"name": "poll fire flow", "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    flow_id = str(created.json()["id"])
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200
    assert (await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)).status_code == 200
    return flow_id


async def _trigger_id(admin_engine: AsyncEngine, flow_id: str) -> str:
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT id FROM triggers WHERE flow_id = :f AND type = 'polling'"),
                {"f": flow_id},
            )
        ).first()
    assert row is not None
    return str(row.id)


async def _fire(
    temporal_env: WorkflowEnvironment, flow_id: str, trigger_id: str, workspace_id: str
) -> list[str]:
    return await temporal_env.client.execute_workflow(
        PollFireWorkflow.run,
        PollFireInput(trigger_id=trigger_id, flow_id=flow_id, workspace_id=workspace_id),
        id=f"pollfire-{uuid.uuid4().hex}",
        task_queue=TQ_IO,
    )


async def _runs(admin_engine: AsyncEngine, flow_id: str) -> list[Any]:
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, trigger_type, input_ref, status FROM runs"
                    " WHERE flow_id = :f ORDER BY created_at"
                ),
                {"f": flow_id},
            )
        ).all()
    return list(rows)


async def _poll_status(admin_engine: AsyncEngine, trigger_id: str) -> str | None:
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT last_status FROM trigger_state WHERE trigger_id = :t"),
                {"t": trigger_id},
            )
        ).first()
    return str(row.last_status) if row and row.last_status else None


async def test_baseline_then_new_item_starts_one_run(
    api: httpx.AsyncClient,
    stack: tuple[FastAPI, RuntimeContext],
    temporal_env: WorkflowEnvironment,
    admin_engine: AsyncEngine,
    feed: tuple[_Feed, str],
) -> None:
    state, url = feed
    _, ctx = stack
    state.items = [{"id": "a"}]
    flow_id = await _activate(api, _definition(url))
    trigger_id = await _trigger_id(admin_engine, flow_id)
    ws = await _runs_workspace(admin_engine, flow_id)

    # Fire 1: baseline — records the current item as seen, starts nothing.
    assert await _fire(temporal_env, flow_id, trigger_id, ws) == []
    assert await _runs(admin_engine, flow_id) == []
    assert await _poll_status(admin_engine, trigger_id) == "ok"

    # A new item appears; fire 2 starts exactly one run carrying it.
    state.items = [{"id": "a"}, {"id": "b"}]
    started = await _fire(temporal_env, flow_id, trigger_id, ws)
    assert len(started) == 1
    runs = await _runs(admin_engine, flow_id)
    assert len(runs) == 1 and runs[0].trigger_type == "polling"

    # The run's trigger input holds the new item (and only it).
    assert ctx.object_store is not None
    doc = await ctx.object_store.get_json(str(runs[0].input_ref))
    assert doc is not None
    assert [item["json"] for item in doc["main"]] == [{"id": "b"}]

    # Fire 3 with an unchanged feed starts nothing more.
    assert await _fire(temporal_env, flow_id, trigger_id, ws) == []
    assert len(await _runs(admin_engine, flow_id)) == 1


async def test_unreachable_endpoint_fails_soft(
    api: httpx.AsyncClient,
    temporal_env: WorkflowEnvironment,
    admin_engine: AsyncEngine,
) -> None:
    # Port 1 refuses immediately; the fetch fails, retries exhaust, and the
    # fire records an error without starting a run.
    flow_id = await _activate(api, _definition("http://127.0.0.1:1/nope"))
    trigger_id = await _trigger_id(admin_engine, flow_id)
    ws = await _runs_workspace(admin_engine, flow_id)

    assert await _fire(temporal_env, flow_id, trigger_id, ws) == []
    assert await _runs(admin_engine, flow_id) == []
    assert await _poll_status(admin_engine, trigger_id) == "error"


async def _runs_workspace(admin_engine: AsyncEngine, flow_id: str) -> str:
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(text("SELECT workspace_id FROM flows WHERE id = :f"), {"f": flow_id})
        ).first()
    assert row is not None
    return str(row.workspace_id)


# -- "Fetch sample now" ---------------------------------------


async def _seen_state(admin_engine: AsyncEngine, trigger_id: str) -> dict[str, Any]:
    """The whole row — cursor, seen keys, health and `updated_at` — so a sample
    that wrote anything at all, even an unchanged value, shows up."""
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT * FROM trigger_state WHERE trigger_id = :t"), {"t": trigger_id}
            )
        ).first()
    assert row is not None
    return dict(row._mapping)


async def test_sample_shows_the_feed_and_leaves_the_live_trigger_alone(
    api: httpx.AsyncClient,
    temporal_env: WorkflowEnvironment,
    admin_engine: AsyncEngine,
    feed: tuple[_Feed, str],
) -> None:
    state, url = feed
    state.items = [{"id": "a"}]
    flow_id = await _activate(api, _definition(url))
    trigger_id = await _trigger_id(admin_engine, flow_id)
    ws = await _runs_workspace(admin_engine, flow_id)
    assert await _fire(temporal_env, flow_id, trigger_id, ws) == []  # baseline
    before = await _seen_state(admin_engine, trigger_id)

    state.items = [{"id": "a"}, {"id": "b"}]
    sampled = await api.post(f"/api/flows/{flow_id}/steps/poll/poll-sample", headers=CSRF)
    assert sampled.status_code == 200, sampled.text
    body = sampled.json()
    # No dedupe in a sample: the already-seen item shows too.
    assert body["items"] == [{"id": "a"}, {"id": "b"}]
    assert body["run_items"] == body["items"]  # batch mode: one run takes them all
    assert body["total"] == 2 and body["error"] is None

    # The trigger's memory did not move, and no run started …
    assert await _seen_state(admin_engine, trigger_id) == before
    assert await _runs(admin_engine, flow_id) == []
    # … so the live trigger still finds `b` new and fires on it.
    assert len(await _fire(temporal_env, flow_id, trigger_id, ws)) == 1


async def test_sample_works_on_a_draft_that_was_never_published(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, feed: tuple[_Feed, str]
) -> None:
    state, url = feed
    state.items = [{"id": "x", "n": 1}]
    created = await api.post(
        "/api/flows", json={"name": "poll draft", "definition": _definition(url)}, headers=CSRF
    )
    flow_id = str(created.json()["id"])

    sampled = await api.post(f"/api/flows/{flow_id}/steps/poll/poll-sample", headers=CSRF)
    assert sampled.status_code == 200, sampled.text
    assert sampled.json()["items"] == [{"id": "x", "n": 1}]
    # Nothing was registered and nothing ran: a sample is not an activation.
    async with admin_engine.connect() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM triggers WHERE flow_id = :f"), {"f": flow_id}
            )
        ).scalar_one()
    assert count == 0
    assert await _runs(admin_engine, flow_id) == []


async def test_sample_of_an_unreachable_source_answers_with_the_reason(
    api: httpx.AsyncClient,
) -> None:
    created = await api.post(
        "/api/flows",
        json={"name": "poll nope", "definition": _definition("http://127.0.0.1:1/nope")},
        headers=CSRF,
    )
    flow_id = str(created.json()["id"])
    sampled = await api.post(f"/api/flows/{flow_id}/steps/poll/poll-sample", headers=CSRF)
    assert sampled.status_code == 200, sampled.text
    body = sampled.json()
    assert body["items"] == [] and body["error"]
    assert "127.0.0.1" not in body["error"]  # sanitized, like the health row


async def test_sample_refuses_a_step_that_is_not_a_polling_trigger(
    api: httpx.AsyncClient, feed: tuple[_Feed, str]
) -> None:
    _, url = feed
    created = await api.post(
        "/api/flows", json={"name": "poll set", "definition": _definition(url)}, headers=CSRF
    )
    flow_id = str(created.json()["id"])
    refused = await api.post(f"/api/flows/{flow_id}/steps/greet/poll-sample", headers=CSRF)
    assert refused.status_code == 422, refused.text
    missing = await api.post(f"/api/flows/{flow_id}/steps/nope/poll-sample", headers=CSRF)
    assert missing.status_code == 404, missing.text
