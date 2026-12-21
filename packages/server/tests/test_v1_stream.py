"""Acceptance: the public `GET /v1/runs/{run_id}/stream` SSE
surface. Functional replay/token behaviour runs the full vertical
(API → Postgres → Temporal → worker → Redis events) in injected mode; the
scope and cross-workspace guards run against a key-authed app.
"""

import json
import uuid
from collections.abc import AsyncIterator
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
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}

FLOW_DEFINITION: dict[str, Any] = {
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


# -- injected-mode vertical (real run, no key auth) ---------------------------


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
    reg.discover()
    return reg


@pytest.fixture
async def workspace_id(admin_engine: AsyncEngine) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"stream-{ws_id[:8]}"},
        )
    return ws_id


@pytest.fixture
async def api(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    workspace_id: str,
) -> AsyncIterator[httpx.AsyncClient]:
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
        events=RedisRunEventStream(redis_client),
    )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=workspace_id,
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
        )
    )
    transport = httpx.ASGITransport(app=app)
    async with (
        create_worker(temporal_env.client, worker_ctx, TQ_DEFAULT),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        yield client


async def _terminal_run(api: httpx.AsyncClient) -> str:
    flow = await api.post("/v1/flows", json={"name": "streamer", "definition": FLOW_DEFINITION})
    assert flow.status_code == 201, flow.text
    run = await api.post(f"/v1/flows/{flow.json()['id']}/run")
    assert run.status_code == 200, run.text  # terminal inside the sync window
    return str(run.json()["run"]["id"])


async def test_stream_replays_lifecycle_to_run_complete(api: httpx.AsyncClient) -> None:
    run_id = await _terminal_run(api)
    async with api.stream("GET", f"/v1/runs/{run_id}/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = _parse_sse((await response.aread()).decode())

    names = [frame["event"] for frame in frames]
    assert names[0] == "step_start"
    assert names[-1] == "run_complete"
    assert all(frame["id"] for frame in frames)  # stream entry id = SSE id
    assert "token" not in names  # Replay never carries token deltas


async def test_stream_after_replays_from_position(api: httpx.AsyncClient) -> None:
    run_id = await _terminal_run(api)
    async with api.stream("GET", f"/v1/runs/{run_id}/stream") as response:
        frames = _parse_sse((await response.aread()).decode())

    second_id = frames[1]["id"]
    async with api.stream("GET", f"/v1/runs/{run_id}/stream", params={"after": second_id}) as resp:
        replay = _parse_sse((await resp.aread()).decode())
    assert [frame["id"] for frame in replay] == [frame["id"] for frame in frames[2:]]

    # Last-Event-ID header is honoured identically to ?after=.
    async with api.stream(
        "GET", f"/v1/runs/{run_id}/stream", headers={"Last-Event-ID": second_id}
    ) as resp:
        via_header = _parse_sse((await resp.aread()).decode())
    assert [frame["id"] for frame in via_header] == [frame["id"] for frame in frames[2:]]


async def test_stream_tokens_false_still_replays_lifecycle(api: httpx.AsyncClient) -> None:
    run_id = await _terminal_run(api)
    async with api.stream("GET", f"/v1/runs/{run_id}/stream", params={"tokens": "false"}) as resp:
        frames = _parse_sse((await resp.aread()).decode())
    names = [frame["event"] for frame in frames]
    assert names[0] == "step_start"
    assert names[-1] == "run_complete"
    assert "token" not in names


async def test_stream_unknown_run_404(api: httpx.AsyncClient) -> None:
    response = await api.get(f"/v1/runs/{uuid.uuid4()}/stream")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


# -- key-authed guards (scope + cross-workspace) ------------------------------


@pytest.fixture
def keyed_app(app_engine: AsyncEngine, redis_client: Redis) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),  # decoy — resolves from the key
            object_store=InMemoryObjectStore(),
            events=RedisRunEventStream(redis_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="stream-test-secret-0123456789abcd"),
    )


async def _register(client: httpx.AsyncClient) -> str:
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Stream Owner",
            "email": f"stream-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return str(register.json()["workspace_id"])


async def _mint(client: httpx.AsyncClient, **body: Any) -> str:
    response = await client.post("/api/keys", json={"name": "ci", **body}, headers=CSRF)
    assert response.status_code == 201, response.text
    return str(response.json()["key"])


async def _seed_run(engine: AsyncEngine, workspace_id: str) -> str:
    run_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        flow = (
            await conn.execute(
                text(
                    "INSERT INTO flows"
                    " (workspace_id, name, flow_type, task_queue, draft_definition)"
                    " VALUES (:ws, :name, 'pipeline', :tq, CAST(:d AS jsonb)) RETURNING id"
                ),
                {"ws": workspace_id, "name": "seeded", "tq": TQ_DEFAULT, "d": json.dumps({})},
            )
        ).scalar_one()
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 1, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow},
        )
    return run_id


async def test_stream_requires_read_runs_scope(keyed_app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=keyed_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await _register(client)
        key = await _mint(client, scopes=["write:flows"])  # no read:runs
        response = await client.get(
            f"/v1/runs/{uuid.uuid4()}/stream", headers={"Authorization": f"Bearer {key}"}
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"


async def test_stream_cross_workspace_404(keyed_app: FastAPI, admin_engine: AsyncEngine) -> None:
    transport = httpx.ASGITransport(app=keyed_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ws_a = await _register(client)
        run_in_a = await _seed_run(admin_engine, ws_a)
        # A second workspace's key must not see workspace A's run.
        await _register(client)
        key_b = await _mint(client, scopes=["read:runs"])
        response = await client.get(
            f"/v1/runs/{run_in_a}/stream", headers={"Authorization": f"Bearer {key_b}"}
        )
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
