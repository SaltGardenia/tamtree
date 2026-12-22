#!/usr/bin/env python3
"""Check the plan shape of the hot queries against the `make perf-seed` data.

    make perf-check                   # fails on a regression
    make perf-check PERF_STRICT=1     # also fails on a known, not yet fixed issue

Each check runs one statement the product issues, taken from the code's own
SQL constants rather than copied, as the role and tenant the product uses
(`tamtree_app` under Row-Level Security). It reads the plan with
`EXPLAIN (ANALYZE, BUFFERS)` and fails when:

- the plan sequentially scans a relation of `LARGE_PAGES` pages or more
  (judged by size, so a partition counts and an empty one does not), or
- the statement touches more shared buffers than its budget.

Both hold across hardware, where milliseconds do not, so the times are
printed but never judged.

A check marked `known` describes a problem that is understood and not yet
fixed. It is reported as KNOWN and does not fail the run, until the fix
lands; then it reports "now passes" and the marker should be removed, so the
check guards the fix from then on.

Statements that change data (`DELETE`) are planned with plain `EXPLAIN`, never
executed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine

DEFAULT_ADMIN_URL = "postgresql+asyncpg://tamtree:tamtree@localhost:5432/tamtree"
DEFAULT_DB = "tamtree_perf"

# A sequential scan of a relation this size (8 KB pages) or larger is a
# finding: 1,000 pages is 8 MB, which every table that grows with use passes
# at the seeded scale, and no lookup table reaches.
LARGE_PAGES = 1_000

# Mirrors perf_seed's id scheme.
OLD_TENANT = 1
BUSY_TENANT = 2  # the most runs; has flow versions and ledger rows


def ws(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012x}"


def flow(w: int, k: int) -> str:
    return f"00000000-0000-4000-9000-{w * 16 + k:012x}"


def end_user(n: int) -> str:
    return f"00000000-0000-4000-a000-{n:012x}"


@dataclass(frozen=True)
class Check:
    name: str
    sql: Callable[[], str]
    params: Callable[[Ctx], dict[str, Any]]
    workspace: Callable[[Ctx], str]
    max_buffers: int
    known: str | None = None
    execute: bool = True  # False for statements that change data
    why: str = ""
    # The role the product runs the statement as. None means the owner, with
    # no Row-Level Security: what a foreign-key cascade runs as.
    role: str | None = "tamtree_app"


@dataclass
class Ctx:
    tenants: int
    end_users: int
    small_run_id: str = ""

    @property
    def small(self) -> int:
        return self.tenants


@dataclass
class Result:
    check: Check
    ms: float | None
    buffers: int | None
    seq_scans: list[str] = field(default_factory=list)
    verdict: str = ""
    reasons: list[str] = field(default_factory=list)


def _studio_runs_page() -> str:
    from tamtree_server.auth.authz import flow_filter
    from tamtree_server.db.run_order import by_run_id
    from tamtree_server.runs.api import runs_page_sql

    scope, _ = flow_filter(None, "read:runs", "r.flow_id")
    return runs_page_sql(["r.workspace_id = :ws", scope], by_run_id("DESC"))


def _run_detail() -> str:
    from tamtree_server.runs.api import _STUDIO_RUN_SELECT

    return f"{_STUDIO_RUN_SELECT} WHERE r.id = :id AND r.workspace_id = :ws"


def _end_users_page() -> str:
    from tamtree_server.platform.keyset import keyset
    from tamtree_server.workspaces.endusers_api import _END_USER_SELECT

    ks = keyset(None, 50, key="u.created_at", row_id="u.id", descending=True)
    return f"{_END_USER_SELECT} WHERE TRUE{ks.where}{ks.order}".replace(":ks_limit", "51")


def _widget_open() -> str:
    from tamtree_server.webhooks.widget_runtime import LATEST_CONVERSATION_SQL

    return LATEST_CONVERSATION_SQL


def _agents_own_spend() -> str:
    from tamtree_server.agents.api import _ROLLUP_OWN_SPEND

    return _ROLLUP_OWN_SPEND


def _flow_list() -> str:
    from tamtree_server.flows.studio import _FLOW_LIST_SELECT

    return f"{_FLOW_LIST_SELECT} WHERE f.workspace_id = :ws ORDER BY f.updated_at DESC LIMIT 50"


# A page of 50 runs is fetched row by row by primary key, with each row's flow
# and step counts: about seven buffers a row, whatever the table's size. The
# budget is there to catch a page that grows with the tenant's history.
RUNS_PAGE_BUFFERS = 500
# The agents page's own-spend rollup over 90 days of the busiest tenant: one
# pass over the window's runs and ledger rows (~40K buffers). Expanding each
# run's flow definition instead read every definition once per run (~1.85M).
AGENTS_OWN_SPEND_BUFFERS = 60_000

CHECKS: list[Check] = [
    Check(
        "runs page, quiet tenant with old history",
        _studio_runs_page,
        lambda c: {"ws": ws(OLD_TENANT), "limit": 50},
        lambda c: ws(OLD_TENANT),
        max_buffers=RUNS_PAGE_BUFFERS,
    ),
    Check(
        "runs page, small recent tenant",
        _studio_runs_page,
        lambda c: {"ws": ws(c.small), "limit": 50},
        lambda c: ws(c.small),
        max_buffers=RUNS_PAGE_BUFFERS,
    ),
    Check(
        "run detail",
        _run_detail,
        lambda c: {"ws": ws(c.small), "id": c.small_run_id},
        lambda c: ws(c.small),
        max_buffers=200,
    ),
    Check(
        "flow list",
        _flow_list,
        lambda c: {"ws": ws(OLD_TENANT)},
        lambda c: ws(OLD_TENANT),
        max_buffers=500,
    ),
    Check(
        "agents page: own spend, busiest tenant, 90 days",
        _agents_own_spend,
        lambda c: {"ws": ws(BUSY_TENANT), "days": 90},
        lambda c: ws(BUSY_TENANT),
        max_buffers=AGENTS_OWN_SPEND_BUFFERS,
    ),
    Check(
        "widget open: visitor's latest conversation",
        _widget_open,
        # End user 1 lives in workspace 2, on that workspace's crew flow (k = 0).
        lambda c: {"flow": flow(2, 0), "eu": end_user(1)},
        lambda c: ws(2),
        max_buffers=50,
    ),
    Check(
        "end-users page with conversation counts",
        _end_users_page,
        lambda c: {},
        lambda c: ws(2),
        max_buffers=1_000,
    ),
    Check(
        "flow delete: runs cascade",
        # The statement Postgres's cascade issues when a flow is deleted.
        lambda: "DELETE FROM ONLY runs WHERE flow_id = :flow",
        lambda c: {"flow": flow(OLD_TENANT, 1)},
        lambda c: ws(OLD_TENANT),
        max_buffers=0,
        execute=False,
        role=None,
    ),
    Check(
        "flow delete: conversations cascade",
        lambda: "DELETE FROM ONLY conversations WHERE flow_id = :flow",
        lambda c: {"flow": flow(2, 0)},
        lambda c: ws(2),
        max_buffers=0,
        execute=False,
        role=None,
    ),
]


def _walk(plan: dict[str, Any]) -> Iterator[dict[str, Any]]:
    yield plan
    for child in plan.get("Plans", []):
        yield from _walk(child)


def seq_scanned(plan_json: list[dict[str, Any]]) -> set[str]:
    return {
        n["Relation Name"]
        for n in _walk(plan_json[0]["Plan"])
        if n.get("Node Type") == "Seq Scan" and "Relation Name" in n
    }


def judge(
    check: Check, plan_json: list[dict[str, Any]], pages: dict[str, int], *, strict: bool
) -> Result:
    """`pages` is each sequentially scanned relation's size in pages."""
    top = plan_json[0]
    plan = top["Plan"]
    seq = sorted(r for r in seq_scanned(plan_json) if pages.get(r, 0) >= LARGE_PAGES)
    buffers = None
    ms = None
    if check.execute:
        buffers = int(plan.get("Shared Hit Blocks", 0)) + int(plan.get("Shared Read Blocks", 0))
        ms = float(top.get("Execution Time", 0.0))
    result = Result(check, ms, buffers, seq)
    if seq:
        result.reasons.append(f"seq scan of {', '.join(seq)}")
    if buffers is not None and buffers > check.max_buffers:
        result.reasons.append(f"{buffers} buffers > budget {check.max_buffers}")
    if not result.reasons:
        result.verdict = "NOW PASSES" if check.known else "PASS"
    elif check.known and not strict:
        result.verdict = f"KNOWN {check.known}"
    else:
        result.verdict = "FAIL"
    return result


async def _explain(conn: AsyncConnection, check: Check, ctx: Ctx) -> list[dict[str, Any]]:
    options = "ANALYZE, BUFFERS, FORMAT JSON" if check.execute else "FORMAT JSON"
    async with conn.begin():
        if check.role is not None:
            await conn.execute(text(f"SET LOCAL ROLE {check.role}"))
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": check.workspace(ctx)}
        )
        raw = (
            await conn.execute(text(f"EXPLAIN ({options}) {check.sql()}"), check.params(ctx))
        ).scalar_one()
        await conn.rollback()
    plan: list[dict[str, Any]] = json.loads(raw) if isinstance(raw, str) else raw
    return plan


async def _pages(conn: AsyncConnection, relations: set[str]) -> dict[str, int]:
    if not relations:
        return {}
    rows = (
        await conn.execute(
            text(
                "SELECT relname, relpages FROM pg_class"
                " WHERE relnamespace = 'public'::regnamespace AND relname = ANY(:names)"
            ),
            {"names": sorted(relations)},
        )
    ).all()
    await conn.commit()
    return {r.relname: int(r.relpages) for r in rows}


async def _context(conn: AsyncConnection) -> Ctx:
    tenants = (
        await conn.execute(text("SELECT count(*) FROM workspaces WHERE slug LIKE 'perf-%'"))
    ).scalar_one()
    if not tenants:
        raise SystemExit("no perf data: run `make perf-seed` first")
    users = (await conn.execute(text("SELECT count(*) FROM end_users"))).scalar_one()
    ctx = Ctx(tenants=int(tenants), end_users=int(users))
    run_id = (
        await conn.execute(
            text("SELECT id FROM runs WHERE workspace_id = :ws LIMIT 1"), {"ws": ws(ctx.small)}
        )
    ).scalar_one()
    ctx.small_run_id = str(run_id)
    return ctx


async def run(url: str, *, strict: bool, only: str | None) -> list[Result]:
    engine = create_async_engine(url)
    results = []
    try:
        async with engine.connect() as conn:
            ctx = await _context(conn)
            await conn.commit()
            for check in CHECKS:
                if only and only.lower() not in check.name.lower():
                    continue
                plan = await _explain(conn, check, ctx)
                pages = await _pages(conn, seq_scanned(plan))
                results.append(judge(check, plan, pages, strict=strict))
    finally:
        await engine.dispose()
    return results


def report(results: list[Result]) -> int:
    width = max(len(r.check.name) for r in results)
    failed = 0
    for r in results:
        ms = f"{r.ms:9.2f} ms" if r.ms is not None else "   (plan only)"
        buf = f"{r.buffers:>8} buf" if r.buffers is not None else "            "
        print(f"{r.verdict:<24} {r.check.name:<{width}} {ms} {buf}  {'; '.join(r.reasons)}")
        if r.verdict == "FAIL":
            failed += 1
        if r.verdict.startswith("KNOWN") and r.check.why:
            print(f"{'':<25}{r.check.why}")
        if r.verdict == "NOW PASSES":
            print(f"{'':<25}fixed: remove known={r.check.known!r} from this check")
    print(f"\n{len(results)} checks, {failed} failed")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--admin-url",
        default=os.environ.get("TAMTREE_DATABASE_URL", DEFAULT_ADMIN_URL),
        help="owner URL of the server holding the scratch database",
    )
    parser.add_argument("--db", default=DEFAULT_DB)
    parser.add_argument("--strict", action="store_true", help="fail on known issues too")
    parser.add_argument("--only", help="run the checks whose name contains this")
    parser.add_argument("--json", help="also write the results to this file")
    args = parser.parse_args()
    url = make_url(args.admin_url).set(database=args.db).render_as_string(hide_password=False)
    results = asyncio.run(run(url, strict=args.strict, only=args.only))
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(
                [
                    {
                        "name": r.check.name,
                        "verdict": r.verdict,
                        "ms": r.ms,
                        "buffers": r.buffers,
                        "seq_scans": r.seq_scans,
                    }
                    for r in results
                ],
                fh,
                indent=2,
            )
    return report(results)


if __name__ == "__main__":
    sys.exit(main())
