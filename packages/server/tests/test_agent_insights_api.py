"""Tests: `GET /api/agents/{agent_id}/insights` — per-run attribution
against the *exact* flow_version each run executed (`runs.flow_version`), not
just the flow's current active version; RLS-scoped; `days` clamped 1..90."""

import json
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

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
        auth=AuthDeps(db=app_engine, jwt_secret="agent-insights-test-secret-01234"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Insights Tester",
            "email": f"ai-{uuid.uuid4().hex[:10]}@example.com",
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


async def _seed_flow_version(
    admin_engine: AsyncEngine, workspace_id: str, flow_id: str, version: int, definition: str
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:id, :ws, :flow, :version, CAST(:def AS jsonb))"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": workspace_id,
                "flow": flow_id,
                "version": version,
                "def": definition,
            },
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
                    " now(), now() + make_interval(secs => :secs))"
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
    node_id: str,
    tokens_in: int,
    tokens_out: int,
    cost_usd: str,
    provider: str = "anthropic",
    model: str = "claude-test",
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO usage_ledger"
                " (workspace_id, run_id, node_id, provider, model, tokens_in, tokens_out, cost_usd)"
                " VALUES (:ws, :run, :node, :provider, :model, :tin, :tout, :cost)"
            ),
            {
                "ws": workspace_id,
                "run": run_id,
                "node": node_id,
                "provider": provider,
                "model": model,
                "tin": tokens_in,
                "tout": tokens_out,
                "cost": cost_usd,
            },
        )


async def test_insights_empty_agent(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    agent_id = await _create_agent(client)
    resp = await client.get(f"/api/agents/{agent_id}/insights")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body == {
        "window_days": 7,
        "used_by": [],
        "runs": 0,
        "avg_run_ms": None,
        "avg_cost_per_run_usd": None,
        "avg_tokens_in_per_turn": None,
        "avg_tokens_out_per_turn": None,
        "total_tokens_in": 0,
        "total_tokens_out": 0,
        "total_cost_usd": "0",
        "cost_exact": "0",
        "cost_estimated": "0",
        "unpriced_calls": 0,
        "own_cost_usd": "0",
        "unattributed_runs": 0,
        "spend_today_usd": "0",
        "models": [],
    }


async def test_insights_root_agent_reference(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The crew's Agent root node (`params.agent_id`) attributes the run."""
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Support triage")
    await _seed_flow_version(admin_engine, workspace_id, flow_id, 1, _root_definition(agent_id))

    run1 = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1, duration_ms=1000)
    run2 = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1, duration_ms=3000)
    await _seed_usage(
        admin_engine,
        workspace_id,
        run1,
        node_id="crew-usage:0",
        tokens_in=1000,
        tokens_out=200,
        cost_usd="0.010000",
    )
    await _seed_usage(
        admin_engine,
        workspace_id,
        run2,
        node_id="crew-usage:0",
        tokens_in=2000,
        tokens_out=400,
        cost_usd="0.030000",
    )

    resp = await client.get(f"/api/agents/{agent_id}/insights")
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["runs"] == 2
    assert body["avg_run_ms"] == 2000.0
    assert body["total_tokens_in"] == 3000
    assert body["total_tokens_out"] == 600
    # Widened the money columns to numeric(18,10), so the wire scale is
    # ten decimals rather than six. Same number; four more places, which is
    # what lets a sub-micro-dollar call be reported at all.
    assert body["total_cost_usd"] == "0.0400000000"
    assert body["avg_cost_per_run_usd"] == "0.0200000000"
    assert body["avg_tokens_in_per_turn"] == 1500
    assert body["avg_tokens_out_per_turn"] == 300
    assert body["models"] == [{"provider": "anthropic", "model": "claude-test", "calls": 2}]

    assert len(body["used_by"]) == 1
    used = body["used_by"][0]
    assert used["flow_id"] == flow_id
    assert used["name"] == "Support triage"
    assert used["runs"] == 2
    assert used["last_run_at"] is not None


async def test_insights_member_agent_reference(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A crew member's `agent_id` (not the root) also attributes the run."""
    client, workspace_id = api
    agent_id = await _create_agent(client, "Refund helper")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Escalation crew")
    await _seed_flow_version(admin_engine, workspace_id, flow_id, 1, _member_definition(agent_id))
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(
        admin_engine,
        workspace_id,
        run_id,
        node_id="crew-usage:0",
        tokens_in=500,
        tokens_out=100,
        cost_usd="0.005000",
    )

    resp = await client.get(f"/api/agents/{agent_id}/insights")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["runs"] == 1
    assert body["total_tokens_in"] == 500
    assert body["used_by"][0]["flow_id"] == flow_id


async def test_insights_attributes_by_the_exact_version_a_run_executed(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A run pins `flow_version`; a later edit that adds (or removes) this
    agent must not retroactively change what an *already-run* execution
    attributes to. Only the version a run actually executed counts."""
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Refactored crew")
    # v1 never referenced the agent; v2 does.
    await _seed_flow_version(admin_engine, workspace_id, flow_id, 1, json.dumps({"nodes": []}))
    await _seed_flow_version(admin_engine, workspace_id, flow_id, 2, _root_definition(agent_id))

    # This run executed v1 -- it must NOT be attributed, even though v2 (which
    # does reference the agent) now exists for the same flow.
    await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    # This run executed v2 -- it must be attributed.
    await _seed_run(admin_engine, workspace_id, flow_id, flow_version=2)

    resp = await client.get(f"/api/agents/{agent_id}/insights")
    assert resp.status_code == 200, resp.text
    assert resp.json()["runs"] == 1


async def test_insights_spend_today_and_window_scoping(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _create_agent(client)
    flow_id = await _seed_flow(admin_engine, workspace_id, "Daily crew")
    await _seed_flow_version(admin_engine, workspace_id, flow_id, 1, _root_definition(agent_id))
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(
        admin_engine,
        workspace_id,
        run_id,
        node_id="crew-usage:0",
        tokens_in=10,
        tokens_out=5,
        cost_usd="1.230000",
    )

    resp = await client.get(f"/api/agents/{agent_id}/insights")
    assert resp.status_code == 200, resp.text
    assert resp.json()["spend_today_usd"] == "1.2300000000"


async def test_insights_days_clamped(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    agent_id = await _create_agent(client)
    assert (await client.get(f"/api/agents/{agent_id}/insights?days=0")).status_code == 422
    assert (await client.get(f"/api/agents/{agent_id}/insights?days=91")).status_code == 422

    ok = await client.get(f"/api/agents/{agent_id}/insights?days=1")
    assert ok.status_code == 200, ok.text
    assert ok.json()["window_days"] == 1


async def test_insights_unknown_agent_404s(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.get(f"/api/agents/{uuid.uuid4()}/insights")
    assert resp.status_code == 404, resp.text


async def test_insights_rls_isolates_across_workspaces(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """A run and its usage in workspace A must never surface in workspace B's
    view of an agent with the same id (RLS-scoped; the House pattern)."""
    alice, alice_ws = await _register(ws_app)
    bob, bob_ws = await _register(ws_app)
    try:
        agent_id = await _create_agent(alice, "Alice's agent")
        flow_id = await _seed_flow(admin_engine, alice_ws, "Alice's crew")
        await _seed_flow_version(admin_engine, alice_ws, flow_id, 1, _root_definition(agent_id))
        run_id = await _seed_run(admin_engine, alice_ws, flow_id, flow_version=1)
        await _seed_usage(
            admin_engine,
            alice_ws,
            run_id,
            node_id="crew-usage:0",
            tokens_in=999,
            tokens_out=999,
            cost_usd="9.000000",
        )

        # Bob has no such agent at all -- 404, not a cross-tenant leak.
        assert (await bob.get(f"/api/agents/{agent_id}/insights")).status_code == 404

        # Alice's own view is unaffected by Bob's (empty) workspace existing.
        mine = await alice.get(f"/api/agents/{agent_id}/insights")
        assert mine.status_code == 200, mine.text
        assert mine.json()["runs"] == 1
    finally:
        await alice.aclose()
        await bob.aclose()

    assert alice_ws != bob_ws


async def test_own_spend_is_this_agents_rows_not_the_whole_run(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """`total_cost_usd` is whole-run spend for runs referencing this agent
    — two agents in one crew both report it, so it must never be summed.
    `own_cost_usd` is the money keyed to this agent: its `crew-usage:{seq}:
    {member}` rows, and the lead's bare `crew-usage:{seq}` row when it is
    the crew root. The lead's row and the members' are disjoint by
    construction, so the narrow figure *is* summable."""
    client, workspace_id = api
    lead = await _create_agent(client, "Lead")
    helper = await _create_agent(client, "Helper")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Crew")
    await _seed_flow_version(
        admin_engine,
        workspace_id,
        flow_id,
        1,
        json.dumps(
            {
                "nodes": [
                    {
                        "id": "root",
                        "type": "ai_root",
                        "params": {
                            "agent_id": lead,
                            "members": [{"name": "helper", "agent_id": helper}],
                        },
                    }
                ]
            }
        ),
    )
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    # The lead's own turns, then the member's — the two keys kept distinct.
    await _seed_usage(
        admin_engine,
        workspace_id,
        run_id,
        node_id="crew-usage:0",
        tokens_in=100,
        tokens_out=50,
        cost_usd="0.60",
    )
    await _seed_usage(
        admin_engine,
        workspace_id,
        run_id,
        node_id="crew-usage:0:helper",
        tokens_in=40,
        tokens_out=20,
        cost_usd="0.40",
    )

    lead_body = (await client.get(f"/api/agents/{lead}/insights")).json()
    helper_body = (await client.get(f"/api/agents/{helper}/insights")).json()

    # Both see the whole run — which is exactly why it cannot be summed.
    assert Decimal(lead_body["total_cost_usd"]) == Decimal("1.00")
    assert Decimal(helper_body["total_cost_usd"]) == Decimal("1.00")
    # Each sees only its own, and the two add back up to the run.
    assert Decimal(lead_body["own_cost_usd"]) == Decimal("0.60")
    assert Decimal(helper_body["own_cost_usd"]) == Decimal("0.40")
    assert lead_body["unattributed_runs"] == 0
    assert helper_body["unattributed_runs"] == 0


async def test_a_run_with_no_attributable_row_is_counted_not_reported_as_zero(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The honesty valve. A run recorded before per-member metering has a
    lead row and nothing else, so a member agent's own spend really is
    unknown — not zero. Nothing in the data tells "never ran" from "predates
    ", so the run is counted instead of being silently averaged away."""
    client, workspace_id = api
    lead = await _create_agent(client, "Old lead")
    helper = await _create_agent(client, "Old helper")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Legacy crew")
    await _seed_flow_version(
        admin_engine,
        workspace_id,
        flow_id,
        1,
        json.dumps(
            {
                "nodes": [
                    {
                        "id": "root",
                        "type": "ai_root",
                        "params": {
                            "agent_id": lead,
                            "members": [{"name": "helper", "agent_id": helper}],
                        },
                    }
                ]
            }
        ),
    )
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(
        admin_engine,
        workspace_id,
        run_id,
        node_id="crew-usage:0",
        tokens_in=100,
        tokens_out=50,
        cost_usd="1.00",
    )

    body = (await client.get(f"/api/agents/{helper}/insights")).json()
    assert Decimal(body["own_cost_usd"]) == Decimal("0")
    # The zero above is not a measurement, and this is what says so.
    assert body["unattributed_runs"] == 1
    assert Decimal(body["total_cost_usd"]) == Decimal("1.00")


async def test_own_spend_finds_an_agent_step_row_by_its_graph_node(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Not every agent is in a crew. A `tamtree.agent_step` node ledgers under
    its own graph node id, and a nested run prefixes that with the invoking
    path (`c.ask`), so the match is equality-or-suffix — never LIKE, since a
    node id is user-authored and may contain `%` or `_`."""
    client, workspace_id = api
    agent_id = await _create_agent(client, "Solo")
    other = await _create_agent(client, "Someone else")
    flow_id = await _seed_flow(admin_engine, workspace_id, "Pipeline")
    await _seed_flow_version(
        admin_engine,
        workspace_id,
        flow_id,
        1,
        json.dumps(
            {
                "nodes": [
                    {"id": "ask", "type": "tamtree.agent_step", "params": {"agent_id": agent_id}},
                    {"id": "other", "type": "tamtree.agent_step", "params": {"agent_id": other}},
                ]
            }
        ),
    )
    run_id = await _seed_run(admin_engine, workspace_id, flow_id, flow_version=1)
    await _seed_usage(
        admin_engine,
        workspace_id,
        run_id,
        node_id="c.ask",
        tokens_in=10,
        tokens_out=5,
        cost_usd="0.30",
    )
    await _seed_usage(
        admin_engine,
        workspace_id,
        run_id,
        node_id="other",
        tokens_in=10,
        tokens_out=5,
        cost_usd="0.70",
    )

    body = (await client.get(f"/api/agents/{agent_id}/insights")).json()
    assert Decimal(body["own_cost_usd"]) == Decimal("0.30")
    assert Decimal(body["total_cost_usd"]) == Decimal("1.00")
    assert body["unattributed_runs"] == 0
