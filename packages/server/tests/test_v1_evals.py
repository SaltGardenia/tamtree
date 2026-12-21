"""The headless `/v1/eval-suites` surface (`tamtree eval run`).

Injected mode (no `AuthDeps`): `/v1` resolves the workspace from
`V1Deps.workspace_id`, so a suite/case/flow seeded into that workspace is
reachable without a session or an API key. A spy `temporal_system` records the
`EvalRunWorkflow` dispatch the trigger makes, exactly like the studio surface's
own test — this asserts the wiring, not eval scoring (the gateway owns that).
"""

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
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient


class _SpyTemporal:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(self, run_fn: Any, arg: Any, *, id: str, task_queue: str) -> None:
        self.started.append({"arg": arg, "id": id, "task_queue": task_queue})


@pytest.fixture
def workspace_id() -> str:
    return str(uuid.uuid4())


@pytest.fixture
def spy_temporal() -> _SpyTemporal:
    return _SpyTemporal()


@pytest.fixture
async def app(
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    workspace_id: str,
    spy_temporal: _SpyTemporal,
) -> FastAPI:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": workspace_id, "slug": f"ev-{workspace_id[:8]}"},
        )
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=workspace_id,
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, spy_temporal),
        )
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def _seed_suite(admin_engine: AsyncEngine, workspace_id: str, name: str) -> str:
    suite_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_suites (id, workspace_id, name, description)"
                " VALUES (:id, :ws, :name, '')"
            ),
            {"id": suite_id, "ws": workspace_id, "name": name},
        )
    return suite_id


async def _seed_case(admin_engine: AsyncEngine, workspace_id: str, suite_id: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_cases"
                " (id, workspace_id, suite_id, name, input, assertions, weight, source)"
                " VALUES (:id, :ws, :suite, 'c', CAST('{}' AS jsonb),"
                " CAST('[]' AS jsonb), 1, 'manual')"
            ),
            {"id": str(uuid7()), "ws": workspace_id, "suite": suite_id},
        )


async def _seed_published_flow(admin_engine: AsyncEngine, workspace_id: str) -> str:
    flow_id, version_id = str(uuid7()), str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'pipeline')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": f"t-{flow_id[-8:]}"},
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


async def test_list_suites_for_name_resolution(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str
) -> None:
    suite_id = await _seed_suite(admin_engine, workspace_id, "triage")
    listed = await api.get("/v1/eval-suites")
    assert listed.status_code == 200, listed.text
    names = {item["name"]: item["id"] for item in listed.json()["items"]}
    assert names["triage"] == suite_id


async def test_trigger_gates_and_dispatches(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    workspace_id: str,
    spy_temporal: _SpyTemporal,
) -> None:
    suite_id = await _seed_suite(admin_engine, workspace_id, "runnable")
    flow_id = await _seed_published_flow(admin_engine, workspace_id)

    # No cases yet -> 422 (nothing to score).
    empty = await api.post(f"/v1/eval-suites/{suite_id}/run", json={"flow_id": flow_id})
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "suite_has_no_cases"

    await _seed_case(admin_engine, workspace_id, suite_id)

    # Unknown suite -> 404; unknown flow -> 404.
    assert (
        await api.post(f"/v1/eval-suites/{uuid7()}/run", json={"flow_id": flow_id})
    ).status_code == 404
    assert (
        await api.post(f"/v1/eval-suites/{suite_id}/run", json={"flow_id": str(uuid7())})
    ).status_code == 404

    # Unpublished flow -> 409.
    unpublished = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, 'draft', 'pipeline')"
            ),
            {"id": unpublished, "ws": workspace_id},
        )
    assert (
        await api.post(f"/v1/eval-suites/{suite_id}/run", json={"flow_id": unpublished})
    ).status_code == 409

    # Happy path: 202, queued row pinned to v1, one EvalRunWorkflow dispatched.
    accepted = await api.post(f"/v1/eval-suites/{suite_id}/run", json={"flow_id": flow_id})
    assert accepted.status_code == 202, accepted.text
    body = accepted.json()
    assert body["status"] == "queued"
    assert body["flow_version"] == 1
    assert body["score"] is None
    assert len(spy_temporal.started) == 1
    assert spy_temporal.started[0]["id"] == f"eval-run-{body['id']}"

    # Poll surface: list + detail (results empty until the gateway writes them).
    listed = await api.get(f"/v1/eval-suites/{suite_id}/runs")
    assert [item["id"] for item in listed.json()["items"]] == [body["id"]]
    detail = await api.get(f"/v1/eval-suites/{suite_id}/runs/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["results"] == []
    assert (await api.get(f"/v1/eval-suites/{suite_id}/runs/{uuid7()}")).status_code == 404


async def test_trigger_a_chosen_version(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    workspace_id: str,
    spy_temporal: _SpyTemporal,
) -> None:
    """On `/v1` (additive): `flow_version` runs a chosen
    published version — the CI case of gating a specific release."""
    suite_id = await _seed_suite(admin_engine, workspace_id, "by-version")
    await _seed_case(admin_engine, workspace_id, suite_id)
    flow_id = await _seed_published_flow(admin_engine, workspace_id)  # v1, live
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions"
                " (id, workspace_id, flow_id, version, definition, status)"
                " VALUES (:vid, :ws, :fid, 2, CAST('{}' AS jsonb), 'blocked')"
            ),
            {"vid": str(uuid7()), "ws": workspace_id, "fid": flow_id},
        )
    run = f"/v1/eval-suites/{suite_id}/run"
    pinned = await api.post(run, json={"flow_id": flow_id, "flow_version": 1})
    assert pinned.status_code == 202, pinned.text
    assert pinned.json()["flow_version"] == 1
    assert (await api.post(run, json={"flow_id": flow_id, "flow_version": 2})).status_code == 409
    assert (await api.post(run, json={"flow_id": flow_id, "flow_version": 7})).status_code == 404
    assert len(spy_temporal.started) == 1


async def test_trigger_requires_temporal(
    app_engine: AsyncEngine, admin_engine: AsyncEngine, workspace_id: str
) -> None:
    """No `temporal_system` wired (kernel-shaped boot) -> 500, never a silent
    no-op that reports a run nobody will execute."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": workspace_id, "slug": f"nt-{workspace_id[:8]}"},
        )
    registry = PluginRegistry()
    registry.discover()
    no_temporal = create_app(V1Deps(db=app_engine, registry=registry, workspace_id=workspace_id))
    suite_id = await _seed_suite(admin_engine, workspace_id, "runnable")
    await _seed_case(admin_engine, workspace_id, suite_id)
    flow_id = await _seed_published_flow(admin_engine, workspace_id)
    transport = httpx.ASGITransport(app=no_temporal)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(f"/v1/eval-suites/{suite_id}/run", json={"flow_id": flow_id})
    assert resp.status_code == 500
