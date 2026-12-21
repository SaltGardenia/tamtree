"""`POST /v1/runs/{id}/replay` (`tamtree replay --from`).

Replay re-runs a flow from one node, feeding the original run's recorded
upstream outputs in so they do not re-execute. The endpoint builds a fresh
draft-shaped run (`flow_version = 0`) carrying the definition snapshot and a
`RunOptions` doc naming the start step and the source run
— the exact inputs the engine's scoped-run path consumes — so this asserts that
request-building without standing up a live worker (a spy `temporal` records
the dispatch).

Injected mode resolves the workspace from `V1Deps.workspace_id`; the object
store is shared with the test so it can seed the boundary output and read back
the snapshot the endpoint writes.
"""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import (
    WorkspaceObjectStore,
    draft_definition_key,
    run_options_key,
    run_scratch_key,
    step_output_key,
)
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

# t (trigger) -> a (set) -> b (set). Replaying from "b" makes "a" the boundary:
# it feeds "b" but is outside the {b} subgraph, so its output must be pinned.
DEF: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "t", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "a",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hi"}},
        },
        {
            "id": "b",
            "type": "tamtree.set",
            "position": [2.0, 0.0],
            "params": {"fields": {"done": "yes"}},
        },
    ],
    "connections": [
        {"from_node": "t", "to_node": "a"},
        {"from_node": "a", "to_node": "b"},
    ],
    "nodes_in_order": ["t", "a", "b"],
}


class _SpyTemporal:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(self, run_fn: Any, arg: Any, *, id: str, task_queue: str) -> None:
        self.started.append({"arg": arg, "id": id, "task_queue": task_queue})


@pytest.fixture
def workspace_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def spy_temporal() -> _SpyTemporal:
    return _SpyTemporal()


@pytest.fixture
async def app(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    workspace_id: str,
    object_store: InMemoryObjectStore,
    spy_temporal: _SpyTemporal,
) -> FastAPI:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": workspace_id, "slug": f"rp-{workspace_id[:8]}"},
        )
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=workspace_id,
            object_store=object_store,
            temporal=cast(TemporalClient, spy_temporal),
        )
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _seed_flow_and_run(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    flow_type: str = "pipeline",
) -> tuple[str, str]:
    """A published v1 flow and a finished run against it. Returns (flow_id,
    run_id)."""
    flow_id, version_id, run_id = str(uuid7()), str(uuid7()), str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue)"
                " VALUES (:id, :ws, :name, :ft, 'tq-default')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": f"f-{flow_id[-8:]}", "ft": flow_type},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:vid, :ws, :fid, 1, CAST(:definition AS jsonb))"
            ),
            {"vid": version_id, "ws": workspace_id, "fid": flow_id, "definition": json.dumps(DEF)},
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :fid"),
            {"vid": version_id, "fid": flow_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :fid, 1, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "fid": flow_id},
        )
    return flow_id, run_id


async def test_replay_pins_boundary_and_dispatches(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    workspace_id: str,
    object_store: InMemoryObjectStore,
    spy_temporal: _SpyTemporal,
) -> None:
    _flow_id, run_id = await _seed_flow_and_run(admin_engine, workspace_id)
    # The original run recorded node "a"'s output — the boundary feeding "b".
    await object_store.put_json(
        step_output_key(workspace_id, run_id, "a"),
        {"main": [{"json": {"greeting": "hi"}}]},
    )

    resp = await api.post(f"/v1/runs/{run_id}/replay", json={"from_step": "b"})
    assert resp.status_code == 202, resp.text
    new_run_id = resp.json()["run"]["id"]
    assert new_run_id != run_id

    # The snapshot is the original definition, unchanged;
    # the options doc names the run whose recorded outputs stand in for "a"
    # (the engine copies them with every port intact) and narrows to "b".
    snapshot = await object_store.get_json(draft_definition_key(workspace_id, new_run_id))
    assert snapshot is not None
    assert snapshot["pinned_data"] == {}
    options = await object_store.get_json(run_options_key(workspace_id, new_run_id))
    assert options == {"start_node_id": "b", "scope": "from", "source_run_id": run_id}

    # The new run row is a draft-shaped run (flow_version 0) that records its
    # lineage, and a PipelineWorkflow was dispatched for it.
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT flow_version, status, replay_of_run_id, replay_scope, replay_step"
                    " FROM runs WHERE id = :id"
                ),
                {"id": new_run_id},
            )
        ).first()
    assert row is not None and int(row.flow_version) == 0
    assert (str(row.replay_of_run_id), row.replay_scope, row.replay_step) == (run_id, "from", "b")
    assert len(spy_temporal.started) == 1
    dispatch = spy_temporal.started[0]
    assert dispatch["id"] == f"run-{new_run_id}"
    assert dispatch["arg"].flow_version == 0


async def test_replay_reads_recorded_attachments_from_the_original_run(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    workspace_id: str,
    object_store: InMemoryObjectStore,
) -> None:
    """A boundary output that carries `binary` attachments is replayed from the
    original run's doc, never rewritten: the engine copies that doc verbatim,
    so the attachment's `storage_key` (`ws/{ws}/runs/{run}/binary/{id}`, the
    original run's) survives, and the object store fences keys by workspace,
    not by run, so the brand-new replay run reads the original run's bytes."""
    _flow_id, run_id = await _seed_flow_and_run(admin_engine, workspace_id)
    binary_id = str(uuid7())
    attachment: dict[str, Any] = {
        "id": binary_id,
        "file_name": "clip.mp4",
        "mime_type": "video/mp4",
        "size_bytes": 1234,
        "storage_key": run_scratch_key(workspace_id, run_id, binary_id),
    }
    recorded = {"main": [{"json": {"greeting": "hi"}, "binary": {"clip": attachment}}]}
    await object_store.put_json(step_output_key(workspace_id, run_id, "a"), recorded)

    resp = await api.post(f"/v1/runs/{run_id}/replay", json={"from_step": "b"})
    assert resp.status_code == 202, resp.text
    new_run_id = resp.json()["run"]["id"]

    options = await object_store.get_json(run_options_key(workspace_id, new_run_id))
    assert options is not None and options["source_run_id"] == run_id
    assert await object_store.get_json(step_output_key(workspace_id, run_id, "a")) == recorded
    storage_key = attachment["storage_key"]
    WorkspaceObjectStore(object_store, workspace_id).guard(storage_key)
    assert new_run_id not in storage_key


async def test_replay_unknown_step_is_422(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str
) -> None:
    _flow_id, run_id = await _seed_flow_and_run(admin_engine, workspace_id)
    resp = await api.post(f"/v1/runs/{run_id}/replay", json={"from_step": "nope"})
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "validation_error"


async def test_replay_missing_boundary_output_is_422(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str
) -> None:
    # No output seeded for "a" -> the pin can't be built, so replay refuses.
    _flow_id, run_id = await _seed_flow_and_run(admin_engine, workspace_id)
    resp = await api.post(f"/v1/runs/{run_id}/replay", json={"from_step": "b"})
    assert resp.status_code == 422
    assert "recorded output" in resp.json()["error"]["message"]


async def test_replay_unknown_run_is_404(api: httpx.AsyncClient, workspace_id: str) -> None:
    resp = await api.post(f"/v1/runs/{uuid7()}/replay", json={"from_step": "b"})
    assert resp.status_code == 404


async def test_replay_crew_run_is_409(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str
) -> None:
    _flow_id, run_id = await _seed_flow_and_run(admin_engine, workspace_id, flow_type="crew")
    resp = await api.post(f"/v1/runs/{run_id}/replay", json={"from_step": "b"})
    assert resp.status_code == 409
