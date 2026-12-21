"""`GET /api/flows/rollup` tests — the batched query set the `/flows` listing
needs for its stat strip, sparklines and "most run"/"highest spend" sorts.
Simpler than the agents rollup (`test_agent_rollup_api.py`): `runs.flow_id` is
a direct FK, so attribution is a plain `GROUP BY`, not a LATERAL scan through
a flow definition's JSON nodes. RLS-scoped; `days` clamped 1..90."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="flow-rollup-test-secret-01234"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Rollup Tester",
            "email": f"fr-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _register(ws_app)
    yield client, workspace_id
    await client.aclose()


async def _create_flow(client: httpx.AsyncClient, name: str = "Support triage") -> str:
    resp = await client.post(
        "/api/flows",
        json={
            "name": name,
            "definition": {
                "flow_type": "pipeline",
                "nodes": [],
                "connections": [],
                "nodes_in_order": [],
            },
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _seed_run(
    admin_engine: AsyncEngine,
    workspace_id: str,
    flow_id: str,
    *,
    status: str = "succeeded",
    duration_ms: int | None = None,
) -> str:
    """`duration_ms` backdates `started_at` so `completed_at` (now) is that
    many ms later — without it, the run has no timestamps (still parked, or a
    status set by hand for a test that isn't about duration)."""
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        if duration_ms is None:
            await conn.execute(
                text(
                    "INSERT INTO runs"
                    " (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                    " VALUES (:id, :ws, :flow, 1, :status, 'api')"
                ),
                {"id": run_id, "ws": workspace_id, "flow": flow_id, "status": status},
            )
        else:
            await conn.execute(
                text(
                    "INSERT INTO runs"
                    " (id, workspace_id, flow_id, flow_version, status, trigger_type,"
                    " started_at, completed_at)"
                    " VALUES (:id, :ws, :flow, 1, :status, 'api',"
                    " now() - make_interval(secs => :secs), now())"
                ),
                {
                    "id": run_id,
                    "ws": workspace_id,
                    "flow": flow_id,
                    "status": status,
                    "secs": duration_ms / 1000.0,
                },
            )
    return run_id


async def _seed_usage(
    admin_engine: AsyncEngine, workspace_id: str, run_id: str, *, cost_usd: str
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO usage_ledger"
                " (workspace_id, run_id, node_id, provider, model, tokens_in, tokens_out, cost_usd)"
                " VALUES (:ws, :run, 'node:0', 'anthropic', 'claude-test', 10, 5, :cost)"
            ),
            {"ws": workspace_id, "run": run_id, "cost": cost_usd},
        )


async def _backdate_flow(admin_engine: AsyncEngine, workspace_id: str, flow_id: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE flows SET created_at = date_trunc('month', now()) - interval '1 day'"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {"id": flow_id, "ws": workspace_id},
        )


async def test_rollup_empty_workspace(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.get("/api/flows/rollup")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["window_days"] == 7
    assert body["items"] == []
    assert body["totals"] == {
        "flows_total": 0,
        "added_this_month": 0,
        "runs": 0,
        "runs_prev": 0,
        "avg_run_ms": None,
        "spend_usd": 0,
        "spend_prev": 0,
    }


async def test_rollup_flow_with_no_runs_still_gets_a_row(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """LEFT JOIN from the full `flows` set: a never-run flow is a row of
    zeros/nulls, never dropped from `items`."""
    client, _ = api
    flow_id = await _create_flow(client, "Unused flow")

    resp = await client.get("/api/flows/rollup")
    assert resp.status_code == 200, resp.text
    entry = {e["flow_id"]: e for e in resp.json()["items"]}[flow_id]
    assert entry["runs"] == 0
    assert entry["failed_runs"] == 0
    assert entry["last_run_at"] is None
    assert entry["spend_usd"] == 0
    assert entry["runs_by_day"] == [0] * 7


async def test_rollup_runs_spend_and_failures(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    flow_id = await _create_flow(client)
    ok_run = await _seed_run(admin_engine, workspace_id, flow_id, status="succeeded")
    await _seed_run(admin_engine, workspace_id, flow_id, status="failed")
    await _seed_usage(admin_engine, workspace_id, ok_run, cost_usd="1.250000")

    resp = await client.get("/api/flows/rollup")
    assert resp.status_code == 200, resp.text
    entry = {e["flow_id"]: e for e in resp.json()["items"]}[flow_id]
    assert entry["runs"] == 2
    assert entry["failed_runs"] == 1
    assert entry["last_run_at"] is not None
    assert entry["spend_usd"] == 1.25
    assert len(entry["runs_by_day"]) == 7
    assert sum(entry["runs_by_day"]) == 2
    assert entry["runs_by_day"][-1] == 2  # seeded "now" -> today's bucket

    totals = resp.json()["totals"]
    assert totals["runs"] == 2
    assert totals["spend_usd"] == 1.25


async def test_rollup_avg_run_time_tracks_only_succeeded_runs(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """`avg_run_ms` used to be a plain mean over every
    terminal run, so one slow failure or a run left parked on human-in-the-
    loop approval (no `completed_at` at all, in this case) could dominate the
    figure. It's now the median duration of succeeded runs only."""
    client, workspace_id = api
    flow_id = await _create_flow(client)
    await _seed_run(admin_engine, workspace_id, flow_id, status="succeeded", duration_ms=1000)
    await _seed_run(admin_engine, workspace_id, flow_id, status="succeeded", duration_ms=3000)
    # A slow failure would drag a plain mean up; the median of succeeded runs
    # ignores it entirely.
    await _seed_run(admin_engine, workspace_id, flow_id, status="failed", duration_ms=100_000)
    # Still parked (no started_at/completed_at) — the old query's "has both
    # timestamps" filter let this kind of run through the moment it finished;
    # this one hasn't, and still must not count.
    await _seed_run(admin_engine, workspace_id, flow_id, status="running")

    resp = await client.get("/api/flows/rollup")
    assert resp.status_code == 200, resp.text
    totals = resp.json()["totals"]
    assert totals["runs"] == 4
    assert totals["avg_run_ms"] == pytest.approx(2000, rel=0.05)


async def test_rollup_added_this_month(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    this_month = await _create_flow(client, "This month")
    last_month = await _create_flow(client, "Last month")
    await _backdate_flow(admin_engine, workspace_id, last_month)

    resp = await client.get("/api/flows/rollup")
    assert resp.status_code == 200, resp.text
    totals = resp.json()["totals"]
    assert totals["flows_total"] == 2
    assert totals["added_this_month"] == 1
    flow_ids = {e["flow_id"] for e in resp.json()["items"]}
    assert flow_ids == {this_month, last_month}


async def test_rollup_days_clamped(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    assert (await client.get("/api/flows/rollup?days=0")).status_code == 422
    assert (await client.get("/api/flows/rollup?days=91")).status_code == 422

    ok = await client.get("/api/flows/rollup?days=1")
    assert ok.status_code == 200, ok.text
    assert ok.json()["window_days"] == 1


async def test_rollup_registered_ahead_of_flow_id_route(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """`/flows/rollup` must not be swallowed by `/flows/{flow_id}` as
    flow_id="rollup" — the same Starlette-ordering trap `agents_api.py`
    documents."""
    client, _ = api
    resp = await client.get("/api/flows/rollup")
    assert resp.status_code == 200, resp.text
    assert "window_days" in resp.json()


async def test_rollup_rls_isolates_across_workspaces(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    alice, alice_ws = await _register(ws_app)
    bob, bob_ws = await _register(ws_app)
    try:
        alice_flow = await _create_flow(alice, "Alice's flow")
        run_id = await _seed_run(admin_engine, alice_ws, alice_flow)
        await _seed_usage(admin_engine, alice_ws, run_id, cost_usd="9.000000")

        bob_flow = await _create_flow(bob, "Bob's flow")

        bob_resp = await bob.get("/api/flows/rollup")
        assert bob_resp.status_code == 200, bob_resp.text
        bob_body = bob_resp.json()
        assert {e["flow_id"] for e in bob_body["items"]} == {bob_flow}
        assert bob_body["totals"]["flows_total"] == 1
        assert bob_body["totals"]["runs"] == 0
        assert bob_body["totals"]["spend_usd"] == 0

        alice_resp = await alice.get("/api/flows/rollup")
        assert alice_resp.status_code == 200, alice_resp.text
        alice_entry = {e["flow_id"]: e for e in alice_resp.json()["items"]}[alice_flow]
        assert alice_entry["runs"] == 1
        assert alice_entry["spend_usd"] == 9.0
    finally:
        await alice.aclose()
        await bob.aclose()

    assert alice_ws != bob_ws
