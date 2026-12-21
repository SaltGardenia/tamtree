"""Budgets & usage studio API tests: `/api/budgets` CRUD (single
per-workspace row, upsert semantics) and `/api/usage/summary` month-to-date
rollup over `usage_ledger`."""

import uuid
from collections.abc import AsyncIterator
from decimal import Decimal

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def budgets_app(app_engine: AsyncEngine) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="budgets-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(budgets_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A session-authenticated client plus its workspace id."""
    transport = httpx.ASGITransport(app=budgets_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Budgets Tester",
                "email": f"budgets-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


async def _insert_usage(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    tokens_in: int,
    tokens_out: int,
    cost_usd: str | None,
    cost_source: str | None = None,
) -> None:
    """Seed one usage_ledger row for the workspace, straight past RLS as the
    admin role — mirrors what tamtree_engine writes after a run step. The
    flow name carries the flow id's own suffix — flow names are unique per
    workspace now, and a test seeding several usage rows in one workspace
    needs each to get its own."""
    run_id, flow_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": flow_id, "ws": workspace_id, "name": f"usage flow-{flow_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'queued', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
        await conn.execute(
            text(
                "INSERT INTO usage_ledger"
                " (workspace_id, run_id, node_id, provider, model,"
                " tokens_in, tokens_out, cost_usd, cost_source)"
                " VALUES (:ws, :run, 'node-1', 'openai', 'gpt-test',"
                " :tokens_in, :tokens_out, :cost_usd, :cost_source)"
            ),
            {
                "ws": workspace_id,
                "run": run_id,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "cost_usd": cost_usd,
                "cost_source": cost_source,
            },
        )


async def test_get_budget_empty(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    response = await client.get("/api/budgets")
    assert response.status_code == 200
    assert response.json() == {"budget": None}


async def test_put_budget_creates(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    response = await client.put("/api/budgets", json={"monthly_limit_usd": "100.50"}, headers=CSRF)
    assert response.status_code == 200, response.text
    budget = response.json()["budget"]
    assert float(budget["monthly_limit_usd"]) == 100.5
    assert budget["enabled"] is True
    assert budget["created_at"]
    assert budget["updated_at"]

    fetched = await client.get("/api/budgets")
    assert fetched.status_code == 200
    assert float(fetched.json()["budget"]["monthly_limit_usd"]) == 100.5


async def test_put_budget_updates_existing_row(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    first = await client.put(
        "/api/budgets", json={"monthly_limit_usd": "50", "enabled": True}, headers=CSRF
    )
    assert first.status_code == 200, first.text
    created_at = first.json()["budget"]["created_at"]

    second = await client.put(
        "/api/budgets", json={"monthly_limit_usd": "75", "enabled": False}, headers=CSRF
    )
    assert second.status_code == 200, second.text
    budget = second.json()["budget"]
    assert float(budget["monthly_limit_usd"]) == 75
    assert budget["enabled"] is False
    # Same per-workspace row — created_at is stable across the upsert.
    assert budget["created_at"] == created_at

    fetched = await client.get("/api/budgets")
    assert float(fetched.json()["budget"]["monthly_limit_usd"]) == 75


async def test_put_budget_invalid_limit_rejected(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    zero = await client.put("/api/budgets", json={"monthly_limit_usd": "0"}, headers=CSRF)
    assert zero.status_code == 422
    assert zero.json()["error"]["code"] == "validation_error"

    negative = await client.put("/api/budgets", json={"monthly_limit_usd": "-5"}, headers=CSRF)
    assert negative.status_code == 422
    assert negative.json()["error"]["code"] == "validation_error"


async def test_delete_budget_clears_row(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    put = await client.put("/api/budgets", json={"monthly_limit_usd": "10"}, headers=CSRF)
    assert put.status_code == 200, put.text

    deleted = await client.delete("/api/budgets", headers=CSRF)
    assert deleted.status_code == 204

    fetched = await client.get("/api/budgets")
    assert fetched.status_code == 200
    assert fetched.json() == {"budget": None}


async def test_usage_summary_empty(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    response = await client.get("/api/usage/summary")
    assert response.status_code == 200
    body = response.json()
    assert body["tokens_in"] == 0
    assert body["tokens_out"] == 0
    assert float(body["cost_usd"]) == 0
    assert body["budget"] is None
    assert len(body["month"]) == 7  # "YYYY-MM"
    assert body["month"][4] == "-"


async def test_usage_summary_reflects_ledger_and_budget(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    await _insert_usage(
        admin_engine, workspace_id, tokens_in=100, tokens_out=50, cost_usd="1.500000"
    )
    await _insert_usage(
        admin_engine, workspace_id, tokens_in=200, tokens_out=25, cost_usd="2.250000"
    )
    put = await client.put("/api/budgets", json={"monthly_limit_usd": "500"}, headers=CSRF)
    assert put.status_code == 200, put.text

    response = await client.get("/api/usage/summary")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tokens_in"] == 300
    assert body["tokens_out"] == 75
    assert float(body["cost_usd"]) == 3.75
    assert body["budget"] is not None
    assert float(body["budget"]["monthly_limit_usd"]) == 500


async def test_usage_summary_reports_the_band_behind_the_month(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A budget checked against a total that silently omits spend is the
    pricing bug relocated somewhere it costs money. `cost_usd` stays the meter's
    number and equals exact + estimated; the unpriced call is in neither and is
    counted so the workspace can be told to add a price row."""
    client, workspace_id = api
    await _insert_usage(
        admin_engine,
        workspace_id,
        tokens_in=100,
        tokens_out=50,
        cost_usd="1.5000000000",
        cost_source="billed",
    )
    await _insert_usage(
        admin_engine,
        workspace_id,
        tokens_in=200,
        tokens_out=25,
        cost_usd="0.2500000000",
        cost_source="catalog",
    )
    await _insert_usage(
        admin_engine,
        workspace_id,
        tokens_in=900,
        tokens_out=400,
        cost_usd=None,
        cost_source="unpriced",
    )

    body = (await client.get("/api/usage/summary")).json()
    assert Decimal(body["cost_exact"]) == Decimal("1.5")
    assert Decimal(body["cost_estimated"]) == Decimal("0.25")
    assert Decimal(body["cost_usd"]) == Decimal("1.75")
    assert body["unpriced_calls"] == 1
    # The unpriced row's tokens are real and counted — only its money is absent.
    assert body["tokens_in"] == 1200


async def test_new_budget_gets_the_column_defaults(api: tuple[httpx.AsyncClient, str]) -> None:
    """Decision 2's warn tier and decision 1's unpriced allowance are on the
    wire, at the values migrations 0094 and 0097 set: warn at 80% of the cap,
    and do not block on unpriced spend until an operator asks for it."""
    client, _ = api
    budget = (
        await client.put("/api/budgets", json={"monthly_limit_usd": "100"}, headers=CSRF)
    ).json()["budget"]
    assert budget["warn_threshold_pct"] == 80
    assert budget["unpriced_block_count"] == 0

    assert (await client.get("/api/budgets")).json()["budget"]["warn_threshold_pct"] == 80


async def test_put_budget_round_trips_the_two_thresholds(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    response = await client.put(
        "/api/budgets",
        json={
            "monthly_limit_usd": "100",
            "warn_threshold_pct": 55,
            "unpriced_block_count": 25,
        },
        headers=CSRF,
    )
    assert response.status_code == 200, response.text
    budget = response.json()["budget"]
    assert budget["warn_threshold_pct"] == 55
    assert budget["unpriced_block_count"] == 25


async def test_put_budget_omitting_a_threshold_leaves_it_alone(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The contract that makes these fields safe to add to a shipped endpoint:
    absent means "leave as it is", never "reset to the default". A client that
    predates the fields — or the page's own enable/disable toggle, which PUTs
    the limit and the flag and nothing else — must not silently wipe a threshold
    the operator tuned."""
    client, _ = api
    await client.put(
        "/api/budgets",
        json={
            "monthly_limit_usd": "100",
            "warn_threshold_pct": 55,
            "unpriced_block_count": 25,
        },
        headers=CSRF,
    )

    updated = await client.put(
        "/api/budgets", json={"monthly_limit_usd": "200", "enabled": False}, headers=CSRF
    )
    assert updated.status_code == 200, updated.text
    budget = updated.json()["budget"]
    assert float(budget["monthly_limit_usd"]) == 200
    assert budget["enabled"] is False
    assert budget["warn_threshold_pct"] == 55
    assert budget["unpriced_block_count"] == 25


async def test_put_budget_rejects_thresholds_out_of_range(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """422 from the endpoint, not a 500 out of the CHECK constraint underneath."""
    client, _ = api
    for body in (
        {"monthly_limit_usd": "100", "warn_threshold_pct": 0},
        {"monthly_limit_usd": "100", "warn_threshold_pct": 101},
        {"monthly_limit_usd": "100", "unpriced_block_count": -1},
        {"monthly_limit_usd": "100", "unpriced_block_count": 1_000_001},
    ):
        response = await client.put("/api/budgets", json=body, headers=CSRF)
        assert response.status_code == 422, (body, response.text)
        assert response.json()["error"]["code"] == "validation_error"

    # Nothing was written by any of them.
    assert (await client.get("/api/budgets")).json() == {"budget": None}
