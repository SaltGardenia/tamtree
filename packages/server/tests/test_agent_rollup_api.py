"""Tests: `GET /api/agents/rollup` — one batched query set for the
whole agents listing (never N calls to `/agents/{id}/insights`). Two
attributions on purpose: `referenced_by_flows` is an ACTIVE-graph
scan, runs-independent; `runs`/`runs_by_day`/`spend_usd`/`last_run_at` follow
the exact `flow_version` each run executed. RLS-scoped; `days` clamped
1..90."""

import json
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, text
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
        auth=AuthDeps(db=app_engine, jwt_secret="agent-rollup-test-secret-01234"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Rollup Tester",
            "email": f"ar-{uuid.uuid4().hex[:10]}@example.com",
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


async def _create_agent(client: httpx.AsyncClient, name: str = "Support agent") -> str:
    resp = await client.post("/api/agents", json={"name": name}, headers=CSRF)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _seed_flow(admin_engine: AsyncEngine, workspace_id: str, name: str) -> str:
    flow_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'crew')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": name},
        )
    return flow_id


def _root_definition(agent_id: str) -> str:
    node = {"id": "root", "type": "ai_root", "params": {"agent_id": agent_id}}
    return json.dumps({"nodes": [node]})


def _member_definition(agent_id: str) -> str:
    return json.dumps(
        {
            "nodes": [
                {
                    "id": "root",
                    "type": "ai_root",
                    "params": {"members": [{"name": "helper", "agent_id": agent_id}]},
                }
            ]
        }
    )


def _crew_definition(root_agent_id: str, member_agent_id: str, member_name: str) -> str:
    """A lead and one other member — the shape where whole-run spend and this
    agent's own spend genuinely differ."""
    return json.dumps(
        {
            "nodes": [
                {
                    "id": "root",
                    "type": "ai_root",
                    "params": {
                        "agent_id": root_agent_id,
                        "members": [{"name": member_name, "agent_id": member_agent_id}],
                    },
                }
            ]
        }
    )


def _empty_definition() -> str:
    return json.dumps({"nodes": []})


async def _seed_flow_version(
    admin_engine: AsyncEngine, workspace_id: str, flow_id: str, version: int, definition: str
) -> str:
    version_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:id, :ws, :flow, :version, CAST(:def AS jsonb))"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "flow": flow_id,
                "version": version,
                "def": definition,
            },
        )
    return version_id


async def _activate_flow_version(admin_engine: AsyncEngine, flow_id: str, version_id: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET active_version_id = :v WHERE id = :id"),
            {"v": version_id, "id": flow_id},
        )


async def _seed_run(
    admin_engine: AsyncEngine,
    workspace_id: str,
    flow_id: str,
    *,
    flow_version: int,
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
                    " VALUES (:id, :ws, :flow, :fv, :status, 'api')"
                ),
                {
                    "id": run_id,
                    "ws": workspace_id,
                    "flow": flow_id,
                    "fv": flow_version,
                    "status": status,
                },
            )
        else:
            await conn.execute(
                text(
                    "INSERT INTO runs"
                    " (id, workspace_id, flow_id, flow_version, status, trigger_type,"
                    " started_at, completed_at)"
                    " VALUES (:id, :ws, :flow, :fv, :status, 'api',"
                    " now() - make_interval(secs => :secs), now())"
                ),
                {
                    "id": run_id,
                    "ws": workspace_id,
                    "flow": flow_id,
                    "fv": flow_version,
                    "status": status,
                    "secs": duration_ms / 1000.0,
                },
            )
    return run_id


async def _seed_usage(
    admin_engine: AsyncEngine,
    workspace_id: str,
    run_id: str,
    *,
    cost_usd: str,
    node_id: str = "crew-usage:0",
    tokens_in: int = 10,
    tokens_out: int = 5,
) -> None:
    """`node_id` is the ledger key, and it is what attribution turns on: a bare
    `crew-usage:{seq}` row is the lead's turns, `crew-usage:{seq}:{member}` is
    that member's, and anything else is a graph node id."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO usage_ledger"
                " (workspace_id, run_id, node_id, provider, model, tokens_in, tokens_out, cost_usd)"
                " VALUES"
                " (:ws, :run, :node, 'anthropic', 'claude-test', :tin, :tout, :cost)"
            ),
            {
                "ws": workspace_id,
                "run": run_id,
                "node": node_id,
                "tin": tokens_in,
                "tout": tokens_out,
                "cost": cost_usd,
            },
        )


async def _backdate_agent(admin_engine: AsyncEngine, workspace_id: str, agent_id: str) -> None:
    """Push an agent's `created_at` to before this calendar month started."""
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE agents SET created_at = date_trunc('month', now()) - interval '1 day'"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {"id": agent_id, "ws": workspace_id},
        )


async def test_rollup_empty_workspace(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["window_days"] == 7
    assert body["agents"] == []
    assert body["totals"] == {
        "agents_total": 0,
        "added_this_month": 0,
        "runs": 0,
        "runs_prev": 0,
        "avg_run_ms": None,
        "spend_usd": "0",
        "spend_prev": "0",
        "distinct_flows": 0,
    }


async def test_rollup_root_agent_reference(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Support triage")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, flow_id, 1, _root_definition(agent_id)
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(admin_engine, workspace_id, run_id, cost_usd="0.500000")

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    entries = {e["agent_id"]: e for e in resp.json()["agents"]}
    entry = entries[agent_id]
    assert entry["referenced_by_flows"] == 1
    assert entry["runs"] == 1
    assert entry["last_run_at"] is not None
    # Numeric(18,10) on the money columns — same number, ten decimals.
    assert entry["spend_usd"] == "0.5000000000"
    assert len(entry["runs_by_day"]) == 7
    assert sum(entry["runs_by_day"]) == 1
    assert entry["runs_by_day"][-1] == 1  # seeded "now" -> today's bucket


async def test_rollup_avg_run_time_tracks_only_succeeded_runs(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Mirrors the same fix in the flows rollup
    (`test_flow_rollup_api.test_rollup_avg_run_time_tracks_only_succeeded_runs`)
    — `avg_run_ms` is the median duration of succeeded runs, not a mean over
    every terminal run regardless of outcome or how long it sat parked."""
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Support triage")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, flow_id, 1, _root_definition(agent_id)
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)
    await _seed_run(
        admin_engine, workspace_id, flow_id, flow_version=1, status="succeeded", duration_ms=1000
    )
    await _seed_run(
        admin_engine, workspace_id, flow_id, flow_version=1, status="succeeded", duration_ms=3000
    )
    await _seed_run(
        admin_engine,
        workspace_id,
        flow_id,
        flow_version=1,
        status="failed",
        duration_ms=100_000,
    )
    await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1, status="running")

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    assert resp.json()["totals"]["avg_run_ms"] == pytest.approx(2000, rel=0.05)


async def test_rollup_member_agent_reference(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _create_agent(client, "Refund helper")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Escalation crew")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, flow_id, 1, _member_definition(agent_id)
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)
    await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    entries = {e["agent_id"]: e for e in resp.json()["agents"]}
    entry = entries[agent_id]
    assert entry["referenced_by_flows"] == 1
    assert entry["runs"] == 1


async def test_rollup_referenced_but_never_run(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The case that proves the two attributions are genuinely different
    queries: an active graph references the agent, but no run has executed
    it yet."""
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Unused crew")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, flow_id, 1, _root_definition(agent_id)
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    entry = {e["agent_id"]: e for e in resp.json()["agents"]}[agent_id]
    assert entry["referenced_by_flows"] == 1
    assert entry["runs"] == 0
    assert entry["last_run_at"] is None
    assert entry["spend_usd"] == "0"
    assert entry["runs_by_day"] == [0] * 7


async def test_rollup_runs_use_exact_executed_version_not_active(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Mirror of the above: a run's attribution follows the exact version it
    executed, even when that version is no longer (or never was) active."""
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Refactored crew")
    # v1 (never active) references the agent; v2 (active) does not.
    await _seed_flow_version(admin_engine, workspace_id, flow_id, 1, _root_definition(agent_id))
    v2 = await _seed_flow_version(admin_engine, workspace_id, flow_id, 2, _empty_definition())
    await _activate_flow_version(admin_engine, flow_id, v2)
    await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    entry = {e["agent_id"]: e for e in resp.json()["agents"]}[agent_id]
    assert entry["referenced_by_flows"] == 0
    assert entry["runs"] == 1


async def test_rollup_added_this_month(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    this_month = await _create_agent(client, "This month")
    last_month = await _create_agent(client, "Last month")
    await _backdate_agent(admin_engine, workspace_id, last_month)

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    totals = resp.json()["totals"]
    assert totals["agents_total"] == 2
    assert totals["added_this_month"] == 1
    agent_ids = {e["agent_id"] for e in resp.json()["agents"]}
    assert agent_ids == {this_month, last_month}


async def test_rollup_days_clamped(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    assert (await client.get("/api/agents/rollup?days=0")).status_code == 422
    assert (await client.get("/api/agents/rollup?days=91")).status_code == 422

    ok = await client.get("/api/agents/rollup?days=1")
    assert ok.status_code == 200, ok.text
    assert ok.json()["window_days"] == 1


async def test_rollup_query_count_is_bounded_not_per_agent(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """The whole point of one `/rollup` endpoint over N `/insights` calls:
    the query count must not grow with the number of agents."""
    client, _ = api
    counts: list[int] = []
    for batch_size in (1, 5):
        for _ in range(batch_size):
            await _create_agent(client, f"Agent {uuid.uuid4().hex[:8]}")

        count = 0

        def _before_cursor_execute(*args: object, **kwargs: object) -> None:
            nonlocal count
            count += 1

        event.listen(app_engine.sync_engine, "before_cursor_execute", _before_cursor_execute)
        try:
            resp = await client.get("/api/agents/rollup")
            assert resp.status_code == 200, resp.text
        finally:
            event.remove(app_engine.sync_engine, "before_cursor_execute", _before_cursor_execute)
        counts.append(count)

    assert counts[0] == counts[1], f"query count grew with agent count: {counts}"


async def test_rollup_rls_isolates_across_workspaces(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """A run and its usage in workspace A must never surface in workspace
    B's rollup (RLS-scoped; the House pattern)."""
    alice, alice_ws = await _register(ws_app)
    bob, bob_ws = await _register(ws_app)
    try:
        alice_agent = await _create_agent(alice, "Alice's agent")
        flow_id = await _seed_flow(admin_engine, alice_ws, "Alice's crew")
        version_id = await _seed_flow_version(
            admin_engine, alice_ws, flow_id, 1, _root_definition(alice_agent)
        )
        await _activate_flow_version(admin_engine, flow_id, version_id)
        run_id = await _seed_run(admin_engine, alice_ws, flow_id, flow_version=1)
        await _seed_usage(admin_engine, alice_ws, run_id, cost_usd="9.000000")

        bob_agent = await _create_agent(bob, "Bob's agent")

        bob_resp = await bob.get("/api/agents/rollup")
        assert bob_resp.status_code == 200, bob_resp.text
        bob_body = bob_resp.json()
        assert {e["agent_id"] for e in bob_body["agents"]} == {bob_agent}
        assert bob_body["totals"]["agents_total"] == 1
        assert bob_body["totals"]["runs"] == 0
        assert bob_body["totals"]["spend_usd"] == "0"

        alice_resp = await alice.get("/api/agents/rollup")
        assert alice_resp.status_code == 200, alice_resp.text
        alice_entry = {e["agent_id"]: e for e in alice_resp.json()["agents"]}[alice_agent]
        assert alice_entry["runs"] == 1
        assert alice_entry["spend_usd"] == "9.0000000000"
    finally:
        await alice.aclose()
        await bob.aclose()

    assert alice_ws != bob_ws


async def test_rollup_own_spend_splits_lead_from_member(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The reason the listing needed its own attribution: two agents in one
    flow both carry the run's whole spend, so `spend_usd` cannot be summed.
    `own_spend_usd` can — the lead's bare `crew-usage:0` row is the lead's, the
    `crew-usage:0:helper` row is the member's, and they add up to the run."""
    client, workspace_id = api
    lead_id = await _create_agent(client, "Lead")
    member_id = await _create_agent(client, "Helper")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Escalation crew")
    version_id = await _seed_flow_version(
        admin_engine,
        workspace_id,
        flow_id,
        1,
        _crew_definition(lead_id, member_id, "helper"),
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(admin_engine, workspace_id, run_id, cost_usd="0.600000")
    await _seed_usage(
        admin_engine, workspace_id, run_id, cost_usd="0.400000", node_id="crew-usage:0:helper"
    )

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    entries = {e["agent_id"]: e for e in resp.json()["agents"]}

    # Both see the whole run; only one of them spent each half.
    assert entries[lead_id]["spend_usd"] == "1.0000000000"
    assert entries[member_id]["spend_usd"] == "1.0000000000"
    assert entries[lead_id]["own_spend_usd"] == "0.6000000000"
    assert entries[member_id]["own_spend_usd"] == "0.4000000000"
    assert entries[lead_id]["unattributed_runs"] == 0
    assert entries[member_id]["unattributed_runs"] == 0


async def test_rollup_pre_member_metering_run_is_counted_not_zeroed(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A run recorded before per-member metering has only a bare
    `crew-usage:0` row, which belongs to the lead. A member of that crew must
    not read as a confident zero — it reads as one unattributed run."""
    client, workspace_id = api
    member_id = await _create_agent(client, "Refund helper")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Legacy crew")
    version_id = await _seed_flow_version(
        admin_engine, workspace_id, flow_id, 1, _member_definition(member_id)
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(admin_engine, workspace_id, run_id, cost_usd="0.900000")

    resp = await client.get("/api/agents/rollup")
    assert resp.status_code == 200, resp.text
    entry = {e["agent_id"]: e for e in resp.json()["agents"]}[member_id]
    assert entry["spend_usd"] == "0.9000000000"
    assert entry["own_spend_usd"] == "0"
    assert entry["unattributed_runs"] == 1


async def test_rollup_own_spend_matches_agent_insights(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The listing and the detail page compute the same figure two different
    ways (a join versus a correlated ARRAY per agent). They must agree, or the
    spend column and the agent's own page tell the user different stories."""
    client, workspace_id = api
    lead_id = await _create_agent(client, "Lead")
    member_id = await _create_agent(client, "Helper")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Escalation crew")
    version_id = await _seed_flow_version(
        admin_engine,
        workspace_id,
        flow_id,
        1,
        _crew_definition(lead_id, member_id, "helper"),
    )
    await _activate_flow_version(admin_engine, flow_id, version_id)
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(admin_engine, workspace_id, run_id, cost_usd="0.600000")
    await _seed_usage(
        admin_engine, workspace_id, run_id, cost_usd="0.400000", node_id="crew-usage:0:helper"
    )

    rollup = await client.get("/api/agents/rollup")
    entries = {e["agent_id"]: e for e in rollup.json()["agents"]}
    for agent_id in (lead_id, member_id):
        insights = await client.get(f"/api/agents/{agent_id}/insights")
        assert insights.status_code == 200, insights.text
        assert entries[agent_id]["own_spend_usd"] == insights.json()["own_cost_usd"]
        assert entries[agent_id]["unattributed_runs"] == insights.json()["unattributed_runs"]
