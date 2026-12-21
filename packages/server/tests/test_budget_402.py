"""Budget gate integration: 402 `budget_exceeded` on run-entry HTTP
paths; schedule fires skip silently when month-to-date spend exceeds the
workspace's enabled budget (no run row created)."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_CREW, TQ_DEFAULT, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app, create_webhook_app
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_api_v1 import _create_flow, seed_lead_agent
from .test_budgets_api import _insert_usage
from .test_schedule import _activated_flow as _activated_schedule_flow
from .test_studio import DRAFT_DEFINITION
from .test_webhook import CSRF, _path
from .test_webhook import _activated_flow as _activated_webhook_flow

BUDGET_ERROR = {
    "code": "budget_exceeded",
    "message": "the workspace's monthly budget is spent — new runs are rejected",
}


class AgentRootNode:
    # Registered under the real `tamtree.agent` type so crew validation
    # recognizes the crew lead — a minimal Agent stand-in.
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tamtree.agent",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            "params": [{"name": "agent_id", "label": "Agent", "type": "string"}],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


def crew_definition(agent_id: str) -> dict[str, Any]:
    return {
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


async def _seed_budget(
    admin_engine: AsyncEngine, workspace_id: str, *, limit: str = "0.01"
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO budgets (workspace_id, monthly_limit_usd, enabled)"
                " VALUES (:ws, :limit, true)"
            ),
            {"ws": workspace_id, "limit": limit},
        )


async def _seed_over_budget(admin_engine: AsyncEngine, workspace_id: str) -> None:
    await _seed_budget(admin_engine, workspace_id)
    await _insert_usage(admin_engine, workspace_id, tokens_in=10, tokens_out=5, cost_usd="1.000000")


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


@pytest.fixture
async def workspace_id(admin_engine: AsyncEngine) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"budget402-{ws_id[:8]}"},
        )
    return ws_id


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
    root = AgentRootNode()
    reg.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return reg


@pytest.fixture
async def v1_stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    workspace_id: str,
) -> AsyncIterator[tuple[FastAPI, str]]:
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
    async with create_worker(temporal_env.client, worker_ctx, TQ_DEFAULT):
        yield app, workspace_id


@pytest.fixture
async def v1_api(v1_stack: tuple[FastAPI, str]) -> AsyncIterator[httpx.AsyncClient]:
    app, _ = v1_stack
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def studio_stack(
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
        auth=AuthDeps(db=app_engine, jwt_secret="budget-402-test-secret-0123456789abcdef"),
    )
    async with create_worker(temporal_env.client, worker_ctx, TQ_DEFAULT):
        yield app


@pytest.fixture
async def studio_session(
    studio_stack: FastAPI,
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=studio_stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Budget Gate Tester",
                "email": f"budget402-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


async def test_v1_run_flow_rejects_over_budget(
    v1_api: httpx.AsyncClient,
    v1_stack: tuple[FastAPI, str],
    admin_engine: AsyncEngine,
) -> None:
    _, workspace_id = v1_stack
    await _seed_over_budget(admin_engine, workspace_id)
    flow = await _create_flow(v1_api)
    before = await _run_count(admin_engine, workspace_id)

    response = await v1_api.post(f"/v1/flows/{flow['id']}/run")
    assert response.status_code == 402, response.text
    error = response.json()["error"]
    assert error["code"] == BUDGET_ERROR["code"]
    assert error["message"] == BUDGET_ERROR["message"]
    assert await _run_count(admin_engine, workspace_id) == before


async def test_conversation_message_rejects_over_budget(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    admin_engine: AsyncEngine,
) -> None:
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
    )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=workspace_id,
            temporal=temporal_env.client,
        )
    )
    await _seed_over_budget(admin_engine, workspace_id)
    before = await _run_count(admin_engine, workspace_id)

    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="http://test") as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        definition = crew_definition(await seed_lead_agent(admin_engine, workspace_id))
        flow = await api.post("/v1/flows", json={"name": "crew", "definition": definition})
        assert flow.status_code == 201, flow.text
        conversation = await api.post("/v1/conversations", json={"flow_id": flow.json()["id"]})
        assert conversation.status_code == 201, conversation.text
        conversation_id = conversation.json()["id"]

        response = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "hello"}
        )
        assert response.status_code == 402, response.text
        error = response.json()["error"]
        assert error["code"] == BUDGET_ERROR["code"]
        assert error["message"] == BUDGET_ERROR["message"]
        assert await _run_count(admin_engine, workspace_id) == before


async def test_webhook_rejects_over_budget(
    studio_session: tuple[httpx.AsyncClient, str],
    studio_stack: FastAPI,
    admin_engine: AsyncEngine,
) -> None:
    client, workspace_id = studio_session
    await _seed_over_budget(admin_engine, workspace_id)
    path = _path()
    await _activated_webhook_flow(client, path)
    before = await _run_count(admin_engine, workspace_id)

    thin = create_webhook_app(studio_stack.state.v1)
    transport = httpx.ASGITransport(app=thin)
    async with httpx.AsyncClient(transport=transport, base_url="http://ingress") as ingress:
        response = await ingress.post(f"/webhook/{path}", json={"ping": True})

    assert response.status_code == 402, response.text
    error = response.json()["error"]
    assert error["code"] == BUDGET_ERROR["code"]
    assert error["message"] == BUDGET_ERROR["message"]
    assert await _run_count(admin_engine, workspace_id) == before


async def test_studio_test_run_rejects_over_budget(
    studio_session: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    """The draft test-run surface (`POST /api/flows/{id}/test-run`) honours the
    kill-switch — 402 before the definition snapshot is staged, no run row."""
    client, workspace_id = studio_session
    await _seed_over_budget(admin_engine, workspace_id)
    flow = (
        await client.post(
            "/api/flows", json={"name": "draft", "definition": DRAFT_DEFINITION}, headers=CSRF
        )
    ).json()
    before = await _run_count(admin_engine, workspace_id)

    response = await client.post(f"/api/flows/{flow['id']}/test-run", headers=CSRF)
    assert response.status_code == 402, response.text
    error = response.json()["error"]
    assert error["code"] == BUDGET_ERROR["code"]
    assert error["message"] == BUDGET_ERROR["message"]
    assert await _run_count(admin_engine, workspace_id) == before


async def test_schedule_fire_skips_over_budget(
    studio_session: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    temporal_env: WorkflowEnvironment,
) -> None:
    client, workspace_id = studio_session
    await _seed_over_budget(admin_engine, workspace_id)
    flow = await _activated_schedule_flow(client)
    before = await _run_count(admin_engine, workspace_id)

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT temporal_schedule_id FROM triggers"
                    " WHERE flow_id = :id AND type = 'schedule'"
                ),
                {"id": flow["id"]},
            )
        ).first()
    assert row is not None and row.temporal_schedule_id
    schedule_id = str(row.temporal_schedule_id)

    await temporal_env.client.get_schedule_handle(schedule_id).trigger()
    for _ in range(50):
        if await _run_count(admin_engine, workspace_id) > before:
            break
        await asyncio.sleep(0.05)

    assert await _run_count(admin_engine, workspace_id) == before


# A minimal flow with a Code node, for the two editor code surfaces below.
_CODE_FLOW: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "run",
            "type": "tamtree.code",
            "position": [1.0, 0.0],
            "params": {"language": "python", "code": "items = items"},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "run"}],
    "nodes_in_order": ["start", "run"],
}


async def _code_flow_id(client: httpx.AsyncClient) -> str:
    resp = await client.post(
        "/api/flows", json={"name": "code", "definition": _CODE_FLOW}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def test_run_code_rejects_over_budget(
    studio_session: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    """Run Code (`test-code`) gates on the budget before it executes any
    code — the same kill-switch every other run-entry surface honours."""
    client, workspace_id = studio_session
    await _seed_over_budget(admin_engine, workspace_id)
    flow_id = await _code_flow_id(client)

    response = await client.post(
        f"/api/flows/{flow_id}/nodes/run/test-code",
        json={"language": "python", "code": "items = items"},
        headers=CSRF,
    )
    assert response.status_code == 402, response.text
    assert response.json()["error"]["code"] == BUDGET_ERROR["code"]


async def test_generate_code_rejects_over_budget(
    studio_session: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
) -> None:
    """Codegen gates on the budget before the model call — and before it
    even resolves a profile, so an over-budget workspace is refused whether or
    not a model is configured."""
    client, workspace_id = studio_session
    await _seed_over_budget(admin_engine, workspace_id)
    flow_id = await _code_flow_id(client)

    response = await client.post(
        f"/api/flows/{flow_id}/nodes/run/generate-code",
        json={"prompt": "double the amounts", "language": "python", "mode": "write"},
        headers=CSRF,
    )
    assert response.status_code == 402, response.text
    assert response.json()["error"]["code"] == BUDGET_ERROR["code"]
