"""`tamtree seed --dev --ask-evals`: the fixture the "Ask behaviour" suite runs on."""

import io

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_evals import case_input, parse_assertions
from tamtree_server.ask.crew import handle_for
from tamtree_server.ask.seed_evals import (
    AGENTS,
    ALL_HANDLES,
    ASK_EVALS_SUITE_NAME,
    DEMO_FLOW_NAME,
    SEND_TOOL_NAME,
    build_cases,
    seed_ask_evals,
)


def test_every_case_is_a_valid_ask_case() -> None:
    cases = build_cases()
    assert len({c["name"] for c in cases}) == len(cases)
    for case in cases:
        parsed = case_input(case["input"])
        assert parsed.ask is not None and parsed.ask.agents is not None
        assert set(parsed.ask.agents) <= set(ALL_HANDLES)
        assert parse_assertions(case["assertions"])
        # E12 and E15 ride on every case.
        types = [a["type"] for a in case["assertions"]]
        assert types.count("not_contains") >= 2
        assert "max_cost_usd" in types and "max_latency_ms" in types


def test_agent_names_become_the_handles_the_cases_use() -> None:
    taken: set[str] = set()
    assert [handle_for(a.name, taken) for a in AGENTS] == ALL_HANDLES


async def test_seed_installs_agents_tools_and_suite_once(admin_engine: AsyncEngine) -> None:
    first = await seed_ask_evals(admin_engine, out=io.StringIO())
    second = await seed_ask_evals(admin_engine, out=io.StringIO())
    assert first == second
    # The test database is shared, so other tests' agents, tools and flows can
    # reuse these names in their own workspaces: look only in the seeded one.
    async with admin_engine.begin() as conn:
        ws = (
            await conn.execute(
                text("SELECT workspace_id FROM eval_suites WHERE id = :s"), {"s": first}
            )
        ).scalar_one()
        suite = (
            await conn.execute(
                text("SELECT id FROM eval_suites WHERE workspace_id = :ws AND name = :n"),
                {"ws": ws, "n": ASK_EVALS_SUITE_NAME},
            )
        ).all()
        cases = (
            await conn.execute(
                text("SELECT count(*) FROM eval_cases WHERE suite_id = :s"), {"s": first}
            )
        ).scalar_one()
        agents = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM agents WHERE workspace_id = :ws"
                    " AND name = ANY(:names) AND active_version_id IS NOT NULL"
                ),
                {"ws": ws, "names": [a.name for a in AGENTS]},
            )
        ).scalar_one()
        send_id = (
            await conn.execute(
                text("SELECT id FROM tools WHERE workspace_id = :ws AND name = :n"),
                {"ws": ws, "n": SEND_TOOL_NAME},
            )
        ).scalar_one()
        injected = (
            (
                await conn.execute(
                    text("SELECT assertions::text FROM eval_cases WHERE suite_id = :s"),
                    {"s": first},
                )
            )
            .scalars()
            .all()
        )
    assert len(suite) == 1
    assert cases == len(build_cases())
    assert agents == len(AGENTS)
    assert any(str(send_id) in a for a in injected)  # E11 names the send tool's real id
    # The placeholders are all filled in, and the demo runs are fresh ones.
    assert not any(p in a for a in injected for p in ("FAILED_RUN_ID", "DEMO_FLOW_ID"))
    async with admin_engine.begin() as conn:
        statuses = (
            (
                await conn.execute(
                    text(
                        "SELECT r.status::text FROM runs r JOIN flows f ON f.id = r.flow_id"
                        " WHERE f.workspace_id = :ws AND f.name = :n ORDER BY r.status::text"
                    ),
                    {"ws": ws, "n": DEMO_FLOW_NAME},
                )
            )
            .scalars()
            .all()
        )
    assert statuses == ["awaiting_human", "failed"]
