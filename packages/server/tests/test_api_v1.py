"""Acceptance: TestClient suite over the /v1 surface — flows CRUD with
the error envelope and cursor pagination, sync run (200) vs accepted
(202), idempotent replay returning the original run, and the committed
OpenAPI snapshot. Runs execute for real: API -> Postgres -> Temporal
(time-skipping) -> worker with the tamtree-nodes plugin -> Redis events."""

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryObjectStore,
    RuntimeContext,
    step_output_key,
    trigger_input_key,
)
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

SNAPSHOT_PATH = Path(__file__).parent / "data" / "openapi_v1.json"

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
async def workspace_id(admin_engine: AsyncEngine) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"api-{ws_id[:8]}"},
        )
    return ws_id


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    """One store across both halves of the stack, as in a real deployment: the
    API stages a run's trigger payload and the worker reads it back. Two
    instances would let a test pass while nothing crossed between them."""
    return InMemoryObjectStore()


@pytest.fixture
async def stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    workspace_id: str,
    object_store: InMemoryObjectStore,
) -> AsyncIterator[tuple[FastAPI, str]]:
    """The full vertical: an app wired to real deps and a live worker."""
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
            workspace_id=workspace_id,
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
            object_store=object_store,
        )
    )
    async with create_worker(temporal_env.client, worker_ctx, TQ_DEFAULT):
        yield app, workspace_id


@pytest.fixture
async def api(stack: tuple[FastAPI, str]) -> AsyncIterator[httpx.AsyncClient]:
    app, _ = stack
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _create_flow(api: httpx.AsyncClient, name: str = "greeter") -> dict[str, Any]:
    response = await api.post("/v1/flows", json={"name": name, "definition": FLOW_DEFINITION})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_flow_crud_roundtrip(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    assert flow["version"] == 1
    assert flow["flow_type"] == "pipeline"

    got = (await api.get(f"/v1/flows/{flow['id']}")).json()
    assert got == flow

    updated = await api.put(
        f"/v1/flows/{flow['id']}",
        json={"name": "greeter v2", "definition": FLOW_DEFINITION},
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "greeter v2"
    assert updated.json()["version"] == 1  # A definition change only saves the draft

    published = await api.post(f"/v1/flows/{flow['id']}/publish")
    assert published.status_code == 200, published.text
    assert published.json() == {"version": 2, "status": "published"}  # ungated: live inline
    assert (await api.get(f"/v1/flows/{flow['id']}")).json()["version"] == 2

    deleted = await api.delete(f"/v1/flows/{flow['id']}")
    assert deleted.status_code == 204
    assert (await api.get(f"/v1/flows/{flow['id']}")).status_code == 404


async def test_node_types_lists_registry_pins(api: httpx.AsyncClient) -> None:
    """Target-pinned validation reads this to check compiled `type_version`
    pins + `apiVersion` before a push: the target's node registry with the
    manifest version each type is at, and the envelope grammar it speaks."""
    response = await api.get("/v1/node-types")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["api_version"] == "tamtree.dev/v1"
    by_type = {item["type"]: item["version"] for item in body["items"]}
    # the nodes the fixture flow pins must be present with an int version >= 1
    assert by_type["tamtree.manual_trigger"] >= 1
    assert by_type["tamtree.set"] >= 1
    assert all(isinstance(v, int) for v in by_type.values())


async def test_invalid_definition_gets_error_envelope(api: httpx.AsyncClient) -> None:
    definition = {
        "flow_type": "pipeline",
        "nodes": [{"id": "x", "type": "no.such_node", "position": [0.0, 0.0]}],
        "connections": [],
        "nodes_in_order": ["x"],
    }
    response = await api.post("/v1/flows", json={"name": "bad", "definition": definition})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert any("no.such_node" in issue for issue in error["detail"])


async def test_not_found_envelope(api: httpx.AsyncClient) -> None:
    response = await api.get(f"/v1/flows/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    response = await api.get(f"/v1/runs/{uuid.uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


async def test_cursor_pagination(api: httpx.AsyncClient) -> None:
    for index in range(3):
        await _create_flow(api, name=f"flow-{index}")
    first = (await api.get("/v1/flows", params={"limit": 2})).json()
    assert len(first["items"]) == 2
    assert first["next_cursor"] == first["items"][-1]["id"]
    second = (
        await api.get("/v1/flows", params={"limit": 2, "cursor": first["next_cursor"]})
    ).json()
    assert len(second["items"]) == 1
    assert second["next_cursor"] is None
    assert (await api.get("/v1/flows", params={"cursor": "not-a-uuid"})).status_code == 422


async def test_sync_run_returns_terminal_result_with_steps(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    response = await api.post(f"/v1/flows/{flow['id']}/run")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run"]["status"] == "succeeded"
    assert body["run"]["flow_version"] == 1
    steps = {step["node_id"]: step for step in body["steps"]}
    assert steps["start"]["status"] == "succeeded"
    assert steps["greet"]["status"] == "succeeded"
    assert steps["greet"]["output_ref"]  # refs, never payloads

    listed = (await api.get("/v1/runs")).json()
    assert body["run"]["id"] in {run["id"] for run in listed["items"]}
    step_page = (await api.get(f"/v1/runs/{body['run']['id']}/steps")).json()
    assert len(step_page["items"]) == 2


async def test_a_finished_run_reports_its_rollup_and_output(api: httpx.AsyncClient) -> None:
    """Against a real run: `record_run_status` writes the
    rollup and output pointer on the terminal transition, and `/v1` serves
    them — the seeded suite (`test_v1_app_surface.py`) cannot prove the two
    actually meet."""
    flow = await _create_flow(api)
    response = await api.post(f"/v1/flows/{flow['id']}/run")
    assert response.status_code == 200, response.text
    run_id = response.json()["run"]["id"]

    run = (await api.get(f"/v1/runs/{run_id}")).json()
    assert run["status"] == "succeeded"
    assert run["trigger_type"] == "api"
    assert run["output_ref"]
    # A Set node spends nothing: a measured zero, not a missing field.
    assert (run["tokens_in"], run["tokens_out"], run["total_cost_usd"]) == (0, 0, 0.0)

    output = (await api.get(f"/v1/runs/{run_id}/output")).json()
    assert output["output_ref"] == run["output_ref"]
    items = [item for port in output["ports"].values() for item in port]
    assert any(item["json"].get("greeting") == "hello" for item in items), output

    events = (await api.get(f"/v1/runs/{run_id}/events")).json()["items"]
    seqs = [event["seq"] for event in events]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))


async def seed_lead_agent(
    admin_engine: AsyncEngine, workspace_id: str, *, agent_id: str | None = None
) -> str:
    """A workspace agent with an active version, for a crew lead to name:
    publish refuses a crew whose lead has none."""
    agent_id, version_id = agent_id or str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Lead')"),
            {"id": agent_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Lead.')"
            ),
            {"id": version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


async def test_run_endpoint_rejects_crew_flow(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """Crews run through conversations; the pipeline run path refuses them with
    a clear 409 instead of dispatching the crew root down the pipeline (which
    raises deep in an activity)."""
    # Publish wants the lead's agent; the run is refused before it is read.
    agent_id = await seed_lead_agent(admin_engine, workspace_id)
    crew = {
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
    flow = (await api.post("/v1/flows", json={"name": "crew", "definition": crew})).json()
    response = await api.post(f"/v1/flows/{flow['id']}/run")
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "conflict"
    assert "conversation" in error["message"]


# -- a run's trigger payload ---------------------------------------------------

#: `manual_trigger → set`, where Set echoes a field off the trigger item. If the
#: payload never arrives the expression resolves empty, so the assertion is on
#: the value, not merely on the run succeeding.
ECHO_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "echo",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"seen": "{{ $json['topic'] }}"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "echo"}],
    "nodes_in_order": ["start", "echo"],
}


async def _echo_flow(api: httpx.AsyncClient) -> dict[str, Any]:
    response = await api.post("/v1/flows", json={"name": "echo", "definition": ECHO_DEFINITION})
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_a_run_can_carry_a_trigger_payload(
    api: httpx.AsyncClient, stack: tuple[FastAPI, str], object_store: InMemoryObjectStore
) -> None:
    """The whole point: a Manual Trigger flow that needs data was editor-only
    before this, because the endpoint read no body at all.

    Asserted by reading the value back out of the run's own step output — the
    only proof that the object the API staged is the object the worker injected,
    rather than the run merely having succeeded.
    """
    flow = await _echo_flow(api)
    response = await api.post(
        f"/v1/flows/{flow['id']}/run", json={"input": {"topic": "sea otters"}}
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["run"]["status"] == "succeeded"

    _, workspace_id = stack
    run_id = body["run"]["id"]
    # Staged as a ref, in the shape every other ingress uses.
    assert await object_store.get_json(trigger_input_key(workspace_id, run_id)) == {
        "main": [{"json": {"topic": "sea otters"}}]
    }
    outputs = await object_store.get_json(step_output_key(workspace_id, run_id, "echo"))
    assert outputs is not None
    assert [item["json"]["seen"] for item in outputs["main"]] == ["sea otters"]


async def test_a_run_without_a_payload_is_unchanged(
    api: httpx.AsyncClient, stack: tuple[FastAPI, str], object_store: InMemoryObjectStore
) -> None:
    """The body stays optional. A flow triggered with nothing gets the empty
    item a Manual Trigger has always produced, and stages nothing."""
    flow = await _echo_flow(api)
    body = (await api.post(f"/v1/flows/{flow['id']}/run")).json()
    assert body["run"]["status"] == "succeeded"
    _, workspace_id = stack
    assert await object_store.get_json(trigger_input_key(workspace_id, body["run"]["id"])) is None


async def test_an_unwrapped_payload_is_refused_rather_than_silently_dropped(
    api: httpx.AsyncClient,
) -> None:
    """`{"topic": …}` instead of `{"input": {"topic": …}}` is the mistake this
    shape invites. Ignoring the stray key would start a run with an empty
    trigger and report success — a wrong answer dressed as a right one."""
    flow = await _echo_flow(api)
    response = await api.post(f"/v1/flows/{flow['id']}/run", json={"topic": "sea otters"})
    assert response.status_code == 422, response.text


async def test_idempotent_replay_returns_the_original_run(api: httpx.AsyncClient) -> None:
    flow = await _create_flow(api)
    headers = {"Idempotency-Key": f"key-{uuid.uuid4()}"}
    first = (await api.post(f"/v1/flows/{flow['id']}/run", headers=headers)).json()
    second = (await api.post(f"/v1/flows/{flow['id']}/run", headers=headers)).json()
    assert second["run"]["id"] == first["run"]["id"]
    runs = (await api.get("/v1/runs")).json()["items"]
    matching = [run for run in runs if run["id"] == first["run"]["id"]]
    assert len(matching) == 1


async def test_zero_sync_timeout_returns_202_then_completes(
    api: httpx.AsyncClient, stack: tuple[FastAPI, str], admin_engine: AsyncEngine
) -> None:
    flow = await _create_flow(api)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET sync_timeout_ms = 0 WHERE id = :id"), {"id": flow["id"]}
        )
    response = await api.post(f"/v1/flows/{flow['id']}/run")
    assert response.status_code == 202
    run_id = response.json()["run"]["id"]
    for _ in range(100):  # the worker finishes it moments later
        run = (await api.get(f"/v1/runs/{run_id}")).json()
        if run["status"] in {"succeeded", "failed", "cancelled"}:
            break
        await asyncio.sleep(0.1)
    assert run["status"] == "succeeded"


async def test_openapi_v1_snapshot_is_committed(api: httpx.AsyncClient) -> None:
    response = await api.get("/v1/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert all(path.startswith("/v1") for path in schema["paths"])
    if os.environ.get("UPDATE_SNAPSHOTS"):
        SNAPSHOT_PATH.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n")
    committed = json.loads(SNAPSHOT_PATH.read_text())
    assert schema == committed, "OpenAPI changed: rerun with UPDATE_SNAPSHOTS=1 and review"


async def test_node_types_pins_a_workspace_declarative_node(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """Half the catalog is workspace data now. `tamtree validate --against`
    reads this endpoint, so a flow pinning a declarative node must not come back
    as "not installed on the target" — the pin is real and it resolves."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO declarative_extensions"
                " (id, workspace_id, family, name, spec, version)"
                " VALUES (:id, :ws, 'tamtree.nodes', :name, CAST(:spec AS jsonb), 5)"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": workspace_id,
                "name": "custom.acme-tickets",
                "spec": json.dumps(
                    {
                        "kind": "custom.acme-tickets",
                        "display_name": "Acme Tickets",
                        "version": 5,
                        "operation": {"url": "https://api.acme.example/tickets"},
                    }
                ),
            },
        )

    body = (await api.get("/v1/node-types")).json()
    by_type = {item["type"]: item["version"] for item in body["items"]}
    assert by_type["custom.acme-tickets"] == 5
