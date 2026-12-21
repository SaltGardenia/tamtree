#!/usr/bin/env python3
"""Seed a *large* tool catalog into the dev workspace, and
optionally a spread of agents on top of it (D-AI-phase6).

    uv run python scripts/seed_agent_ui_scale.py            # 40 servers x 15 tools
    uv run python scripts/seed_agent_ui_scale.py --agents 200   # + 200 agents
    uv run python scripts/seed_agent_ui_scale.py --purge    # remove them again

Why this exists: the agent page's attachment picker is built to stay fast when a
workspace has a hundred MCP servers behind it — search runs server-side, browse
groups load lazily. `tamtree seed --dev` produces a handful of tools, which
proves none of that. This fills the same dev workspace with a catalog big enough
that a client-side filter would visibly fall over, so the screenshots and
the search-latency sanity check (p50 < 300 ms) are taken against a realistic
shape rather than a toy one. `--agents N` does the same for the agents listing
— a realistic spread of N agents, so the listing's payload size and
the rollup endpoint's latency can be measured at a plausible scale (~200
agents) rather than the handful `tamtree seed --dev` leaves behind.

Dev/test only: it refuses under `TAMTREE_ENV=prod` before opening a connection
(the boot-refusal pattern), same as `tamtree seed`.

Idempotent, and reversible. Every row it writes is marked — servers/tools by
the URL prefix / name prefix below, agents by a marker comment appended to
`instructions` (invisible in the listing, which never renders instructions),
flows by a name prefix — so a second run converges (no duplicates) and
`--purge` removes exactly what it added and nothing a human made. Names,
descriptions and the side_effecting/review_status/attachment mix come from a
fixed-seed RNG, so two runs on two machines produce byte-identical catalogs —
screenshots are comparable.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
import time

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7
from tamtree_server.tools.dev import DEV_ACTION_ENTRYPOINT

# Every seeded server's URL starts with this; it is the marker `--purge` deletes
# by (tools cascade from mcp_servers). Deliberately a `.invalid` host - nothing
# should ever try to reach one of these.
SCALE_URL_PREFIX = "https://scale-seed.invalid/mcp/"
BUILTIN_NAME_PREFIX = "Scale demo: "
# `agents.name` needs to read as a real agent name for the listing screenshots,
# so it can't carry a visible marker prefix the way tools/servers
# do - the marker instead lives in `instructions`, which the listing never
# renders (only `description` shows on a card). `flows.name` has no unique
# constraint (unlike agents/tools), so its idempotency guard is a SELECT
# before INSERT, not ON CONFLICT - the prefix below is just for `--purge`.
AGENT_INSTRUCTIONS_MARKER = "\n\n<!-- scale-seed -->"
FLOW_NAME_PREFIX = "Scale demo: Flow "
REVIEW_TOOL_NAME = f"{BUILTIN_NAME_PREFIX}Needs review (fixed)"

DEFAULT_SERVERS = 40
DEFAULT_TOOLS_PER_SERVER = 15
DEFAULT_BUILTIN_TOOLS = 12
DEFAULT_AGENTS = 0  # opt-in - existing servers/tools-only behaviour unchanged
RNG_SEED = 20260718  # any fixed value would do
AGENT_RNG_SEED = RNG_SEED + 1  # a separate stream so --agents doesn't perturb
# the tool-seeding RNG sequence tests/screenshots already depend on

# Plausible-looking product names, cycled with a numeric suffix once exhausted,
# so 40 servers read like a real integrations list rather than "Server 37".
_VENDORS = (
    "GitHub",
    "Jira",
    "Slack",
    "Notion",
    "Linear",
    "Zendesk",
    "Salesforce",
    "HubSpot",
    "Stripe",
    "Shopify",
    "Intercom",
    "Asana",
    "Confluence",
    "PagerDuty",
    "Datadog",
    "Sentry",
    "Figma",
    "Airtable",
    "Dropbox",
    "Google Drive",
    "Gmail",
    "Calendar",
    "Twilio",
    "SendGrid",
    "Segment",
    "Snowflake",
    "BigQuery",
    "Looker",
    "Tableau",
    "Miro",
    "Trello",
    "Monday",
    "Freshdesk",
    "Front",
    "Zoom",
    "Box",
    "Okta",
    "Auth0",
    "Cloudflare",
    "Vercel",
)

# (verb, object) pairs -> "Create issue" / "Search issues". The verb decides
# whether the tool is side-effecting, so the amber "Asks for approval" badge
# lands on the rows a reader would expect it on.
_READ_VERBS = ("List", "Search", "Get", "Fetch", "Summarize")
_WRITE_VERBS = ("Create", "Update", "Delete", "Send", "Archive")
_OBJECTS = (
    "issue",
    "ticket",
    "message",
    "document",
    "record",
    "comment",
    "user",
    "project",
    "attachment",
    "report",
    "event",
    "channel",
    "label",
    "milestone",
    "webhook",
    "invoice",
    "contact",
    "deal",
    "board",
    "page",
)


# (domain, role) pairs -> "Support Lead" / "Billing Analyst" - 200 combos
# before any numeric suffix is needed, comfortably past the ~200-agent scale
# target (review).
_AGENT_DOMAINS = (
    "Support",
    "Billing",
    "Onboarding",
    "Content",
    "Sales",
    "Marketing",
    "Recruiting",
    "Compliance",
    "Research",
    "Operations",
    "Legal",
    "Finance",
    "Product",
    "Engineering",
    "Design",
    "Renewals",
    "Procurement",
    "Logistics",
    "Quality",
    "Escalations",
)
_AGENT_ROLES = (
    "Lead",
    "Specialist",
    "Analyst",
    "Assistant",
    "Coordinator",
    "Manager",
    "Advisor",
    "Coach",
    "Planner",
    "Reviewer",
)


def _agent_names(rng: random.Random, count: int) -> list[str]:
    """`count` distinct, plausible-looking agent names - shuffled combos of
    domain+role, cycling with a numeric suffix once exhausted (same idiom as
    `_vendor_name`)."""
    combos = [(domain, role) for domain in _AGENT_DOMAINS for role in _AGENT_ROLES]
    rng.shuffle(combos)
    names: list[str] = []
    seen: set[str] = set()
    cycle = 0
    index = 0
    while len(names) < count:
        if index >= len(combos):
            index = 0
            cycle += 1
        domain, role = combos[index]
        index += 1
        name = f"{domain} {role}" if cycle == 0 else f"{domain} {role} ({cycle + 1})"
        if name in seen:
            continue
        seen.add(name)
        names.append(name)
    return names


def _vendor_name(index: int) -> str:
    base = _VENDORS[index % len(_VENDORS)]
    cycle = index // len(_VENDORS)
    return base if cycle == 0 else f"{base} ({cycle + 1})"


def _tool_names(rng: random.Random, count: int) -> list[tuple[str, bool]]:
    """`count` distinct (name, side_effecting) pairs for one server."""
    pairs: list[tuple[str, bool]] = []
    seen: set[str] = set()
    while len(pairs) < count:
        write = rng.random() < 0.45
        verb = rng.choice(_WRITE_VERBS if write else _READ_VERBS)
        obj = rng.choice(_OBJECTS)
        name = f"{verb} {obj}" if write or verb == "Get" else f"{verb} {obj}s"
        if name in seen:
            continue
        seen.add(name)
        pairs.append((name, write))
    return pairs


def _review_status(rng: random.Random) -> str:
    """Mostly approved - the picker only offers approved tools, and a catalog
    that is 30% suspended would make the picker look emptier than it is."""
    roll = rng.random()
    if roll < 0.06:
        return "suspended"
    if roll < 0.14:
        return "pending_review"
    return "approved"


async def _workspace_id(conn: AsyncConnection, slug: str) -> str:
    row = (
        await conn.execute(text("SELECT id FROM workspaces WHERE slug = :slug"), {"slug": slug})
    ).first()
    if row is None:
        raise SystemExit(f"no workspace with slug {slug!r} - run `uv run tamtree seed --dev` first")
    return str(row.id)


async def _purge(conn: AsyncConnection, workspace_id: str) -> dict[str, int]:
    """Delete everything this script has ever written, by its markers.
    `flows` cascades its `flow_versions`/`runs`/`usage_ledger`; `agents`
    cascades its `agent_versions`/`agent_tools`/`agent_skills`/`agent_knowledge`
    - deleting the two parent rows is enough, no child-table deletes needed."""
    flows = (
        await conn.execute(
            text("DELETE FROM flows WHERE workspace_id = :ws AND name LIKE :prefix"),
            {"ws": workspace_id, "prefix": f"{FLOW_NAME_PREFIX}%"},
        )
    ).rowcount
    # `instructions` lives on `agent_versions`, not `agents` itself - the
    # marker is matched there and joined back by `active_version_id`.
    agents = (
        await conn.execute(
            text(
                "DELETE FROM agents WHERE workspace_id = :ws AND active_version_id IN"
                " (SELECT id FROM agent_versions WHERE workspace_id = :ws"
                " AND instructions LIKE :marker)"
            ),
            {"ws": workspace_id, "marker": f"%{AGENT_INSTRUCTIONS_MARKER}"},
        )
    ).rowcount
    tools = (
        await conn.execute(
            text(
                "DELETE FROM tools WHERE workspace_id = :ws AND (name LIKE :prefix"
                " OR mcp_server_id IN (SELECT id FROM mcp_servers WHERE workspace_id = :ws"
                " AND url LIKE :url))"
            ),
            {
                "ws": workspace_id,
                "prefix": f"{BUILTIN_NAME_PREFIX}%",
                "url": f"{SCALE_URL_PREFIX}%",
            },
        )
    ).rowcount
    servers = (
        await conn.execute(
            text("DELETE FROM mcp_servers WHERE workspace_id = :ws AND url LIKE :url"),
            {"ws": workspace_id, "url": f"{SCALE_URL_PREFIX}%"},
        )
    ).rowcount
    return {"servers": servers, "tools": tools, "agents": agents, "flows": flows}


async def _seed(
    conn: AsyncConnection,
    workspace_id: str,
    *,
    servers: int,
    tools_per_server: int,
    builtin_tools: int,
    agents: int,
) -> tuple[int, int]:
    rng = random.Random(RNG_SEED)
    server_rows = []
    for index in range(servers):
        server_rows.append(
            {
                "id": str(uuid7()),
                "ws": workspace_id,
                "name": f"{_vendor_name(index)} MCP",
                "url": f"{SCALE_URL_PREFIX}{index:03d}",
                # A few unhealthy sources so the browse list's status dots have
                # something to show.
                "status": "error" if index % 13 == 7 else "healthy",
            }
        )
    if server_rows:
        await conn.execute(
            text(
                "INSERT INTO mcp_servers (id, workspace_id, name, url, status)"
                " VALUES (:id, :ws, :name, :url, CAST(:status AS mcp_server_status))"
                " ON CONFLICT (workspace_id, name) DO NOTHING"
            ),
            server_rows,
        )

    # Re-read: a rerun keeps the ids the first run wrote, not the ones just
    # generated, so the tool inserts below hang off the rows that exist.
    existing = {
        row.url: str(row.id)
        for row in (
            await conn.execute(
                text("SELECT id, url FROM mcp_servers WHERE workspace_id = :ws AND url LIKE :url"),
                {"ws": workspace_id, "url": f"{SCALE_URL_PREFIX}%"},
            )
        ).all()
    }

    mcp_rows = []
    for server in server_rows:
        server_id = existing[str(server["url"])]
        for name, side_effecting in _tool_names(rng, tools_per_server):
            action = "Takes an action on your behalf." if side_effecting else "Read-only."
            mcp_rows.append(
                {
                    "id": str(uuid7()),
                    "ws": workspace_id,
                    "name": name,
                    "desc": f"{name} in {server['name']}. {action}",
                    "server": server_id,
                    "mcp_tool_name": name.lower().replace(" ", "_"),
                    "side_effecting": side_effecting,
                    "review_status": _review_status(rng),
                }
            )
    if mcp_rows:
        # Guarded by the table's own UNIQUE (workspace_id, mcp_server_id,
        # mcp_tool_name) - a rerun writes nothing.
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, description, kind, mcp_server_id,"
                " mcp_tool_name, side_effecting, review_status)"
                " VALUES (:id, :ws, :name, :desc, 'mcp_external', CAST(:server AS uuid),"
                " :mcp_tool_name, :side_effecting, CAST(:review_status AS tool_review_status))"
                " ON CONFLICT (workspace_id, mcp_server_id, mcp_tool_name) DO NOTHING"
            ),
            mcp_rows,
        )

    native_rows = []
    for index in range(builtin_tools):
        name, side_effecting = _tool_names(rng, 1)[0]
        action = "Takes an action." if side_effecting else "Read-only."
        native_rows.append(
            {
                "id": str(uuid7()),
                "ws": workspace_id,
                "name": f"{BUILTIN_NAME_PREFIX}{name} {index + 1}",
                "desc": f"Built-in demo tool. {action}",
                "side_effecting": side_effecting,
                "review_status": _review_status(rng),
            }
        )
    if agents > 0:
        # Deterministic, not RNG-rolled - task 6.10 needs at least one agent
        # with a review-needed tool attached, guaranteed regardless of how
        # `_review_status`'s dice happen to land elsewhere, and independent
        # of whether `--servers`/`--builtin-tools` were even passed this run.
        native_rows.append(
            {
                "id": str(uuid7()),
                "ws": workspace_id,
                "name": REVIEW_TOOL_NAME,
                "desc": "Built-in demo tool awaiting review, for the scale-seeded agent listing.",
                "side_effecting": True,
                "review_status": "pending_review",
            }
        )
    if native_rows:
        # That unique index is on a nullable column, so it does not constrain
        # rows with no server - the natives get an explicit name guard instead.
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, description, kind, side_effecting,"
                " review_status, entrypoint)"
                " SELECT :id, :ws, :name, :desc, 'native', :side_effecting,"
                " CAST(:review_status AS tool_review_status), :entrypoint"
                " WHERE NOT EXISTS (SELECT 1 FROM tools WHERE workspace_id = :ws"
                " AND name = :name AND mcp_server_id IS NULL)"
            ),
            [row | {"entrypoint": DEV_ACTION_ENTRYPOINT} for row in native_rows],
        )
    await _seed_agents(conn, workspace_id, count=agents)
    return len(server_rows), len(mcp_rows) + len(native_rows)


async def _attach_tool(
    conn: AsyncConnection, workspace_id: str, agent_version_id: str, tool_id: str, order: int
) -> None:
    """`agent_tools` carries `UNIQUE(agent_version_id, tool_id)` - `ON CONFLICT
    DO NOTHING` is the idiom the rest of this script already uses for that
    shape (mirrors the `mcp_servers`/`tools` inserts above)."""
    await conn.execute(
        text(
            "INSERT INTO agent_tools (id, workspace_id, agent_version_id, tool_id, attach_order)"
            " VALUES (:id, :ws, :avid, :tid, :order)"
            " ON CONFLICT (agent_version_id, tool_id) DO NOTHING"
        ),
        {
            "id": str(uuid7()),
            "ws": workspace_id,
            "avid": agent_version_id,
            "tid": tool_id,
            "order": order,
        },
    )


async def _seed_agent_flow(
    conn: AsyncConnection, workspace_id: str, *, name: str, agent_id: str
) -> str:
    """One crew flow whose lead node's `params.agent_id` references
    `agent_id` - the shape `agents_api.py`'s rollup/insights queries scan for,
    matching `test_agent_insights_api.py`'s seeding helpers and the
    real writer in `seed.py`'s HiL fixture. `flows.name` carries no unique
    constraint (unlike `agents`/`tools`), so idempotency is a SELECT before
    INSERT rather than `ON CONFLICT`."""
    existing = (
        await conn.execute(
            text("SELECT id FROM flows WHERE workspace_id = :ws AND name = :name"),
            {"ws": workspace_id, "name": name},
        )
    ).first()
    if existing is not None:
        return str(existing.id)

    flow_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO flows (id, workspace_id, name, flow_type)"
            " VALUES (:id, :ws, :name, CAST('crew' AS flow_kind))"
        ),
        {"id": flow_id, "ws": workspace_id, "name": name},
    )
    definition = json.dumps(
        {
            "nodes": [
                {
                    "id": "lead",
                    "type": "tamtree.agent",
                    "params": {"agent_id": agent_id, "members": []},
                }
            ]
        }
    )
    version_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
            " VALUES (:id, :ws, :flow, 1, CAST(:def AS jsonb))"
        ),
        {"id": version_id, "ws": workspace_id, "flow": flow_id, "def": definition},
    )
    # The `flows_active_version_published` trigger (0031) requires this to
    # point at a `flow_versions` row with `status = 'published'` - the
    # column's own default, left untouched above.
    await conn.execute(
        text("UPDATE flows SET active_version_id = :vid WHERE id = :id"),
        {"vid": version_id, "id": flow_id},
    )
    return flow_id


async def _seed_flow_run_history(
    conn: AsyncConnection, workspace_id: str, flow_id: str, *, runs: int
) -> None:
    """`runs` + one `usage_ledger` row each, spread over the last few days so
    they land inside the rollup's 7-day window and give the card's
    sparkline more than one bar. Skips if this flow already has run
    history - a rerun's idempotency guard, since `runs` has no natural
    business key to `ON CONFLICT` on."""
    already = (
        await conn.execute(text("SELECT count(*) FROM runs WHERE flow_id = :id"), {"id": flow_id})
    ).scalar_one()
    if already:
        return
    for day in range(1, runs + 1):
        run_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type,"
                " started_at, completed_at)"
                " VALUES (:id, :ws, :flow, 1, CAST('succeeded' AS run_status),"
                " CAST('api' AS trigger_kind), now() - make_interval(days => :day),"
                " now() - make_interval(days => :day) + make_interval(secs => :secs))"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id, "day": day, "secs": 6.0 + day},
        )
        await conn.execute(
            text(
                "INSERT INTO usage_ledger (workspace_id, run_id, node_id, provider, model,"
                " tokens_in, tokens_out, cost_usd)"
                " VALUES (:ws, :run, 'lead', 'anthropic', 'claude-sonnet-4-5', :tin, :tout, :cost)"
            ),
            {
                "ws": workspace_id,
                "run": run_id,
                "tin": 1800 + day * 50,
                "tout": 420 + day * 20,
                "cost": "0.04",
            },
        )


async def _seed_agents(conn: AsyncConnection, workspace_id: str, *, count: int) -> int:
    """`count` agents with a realistic spread: some with
    descriptions and some without, varying tool-attachment counts, plus three
    guaranteed scenarios the phase file names explicitly - one agent with a
    review-needed tool attached, one referenced by a flow with no runs, and
    one with run + usage_ledger history. Marked via `AGENT_INSTRUCTIONS_MARKER`
    (see its module comment for why that, not the name)."""
    if count <= 0:
        return 0

    rng = random.Random(AGENT_RNG_SEED)
    names = _agent_names(rng, count)

    existing_names = {
        row.name
        for row in (
            await conn.execute(
                text(
                    "SELECT a.name FROM agents a"
                    " JOIN agent_versions v ON v.id = a.active_version_id"
                    " WHERE a.workspace_id = :ws AND v.instructions LIKE :marker"
                ),
                {"ws": workspace_id, "marker": f"%{AGENT_INSTRUCTIONS_MARKER}"},
            )
        ).all()
    }

    # Attachment pool: any tool this workspace already holds approved,
    # regardless of whether it came from this run's --servers/--builtin-tools
    # or an earlier one - a rerun of `--agents` alone (catalog already seeded)
    # still gets a real pool to sample from.
    approved_tool_ids = [
        str(row.id)
        for row in (
            await conn.execute(
                text(
                    "SELECT id FROM tools WHERE workspace_id = :ws AND review_status = 'approved'"
                ),
                {"ws": workspace_id},
            )
        ).all()
    ]
    attach_counts = (0, 0, 1, 2, 2, 3, 4, 6)

    created = 0
    for name in names:
        if name in existing_names:
            continue
        domain = name.split(" ", 1)[0].lower()
        agent_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO agents (id, workspace_id, name, description)"
                " VALUES (:id, :ws, :name, :desc)"
            ),
            {
                "id": agent_id,
                "ws": workspace_id,
                "name": name,
                "desc": f"Handles {domain} work for the workspace."
                if rng.random() < 0.55
                else None,
            },
        )
        version_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, :instructions)"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "aid": agent_id,
                "instructions": f"You help with {domain} tasks.{AGENT_INSTRUCTIONS_MARKER}",
            },
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
        if approved_tool_ids:
            attach_count = min(rng.choice(attach_counts), len(approved_tool_ids))
            for order, tool_id in enumerate(rng.sample(approved_tool_ids, attach_count)):
                await _attach_tool(conn, workspace_id, version_id, tool_id, order)
        created += 1

    # Re-read every scale-seeded agent (old + new this run) to wire the three
    # guaranteed scenarios below - needed even when `created` is 0, since a
    # rerun with the same --agents N must keep them wired.
    agent_rows = (
        await conn.execute(
            text(
                "SELECT a.id, a.name, a.active_version_id FROM agents a"
                " JOIN agent_versions v ON v.id = a.active_version_id"
                " WHERE a.workspace_id = :ws AND v.instructions LIKE :marker ORDER BY a.name"
            ),
            {"ws": workspace_id, "marker": f"%{AGENT_INSTRUCTIONS_MARKER}"},
        )
    ).all()
    if not agent_rows:
        return created

    # agent_rows[0] deliberately covers two scenarios at once (the
    # review-needed tool and the never-ran flow reference) rather than
    # spreading them across agents that would only exist when count >= 2.
    first_agent = agent_rows[0]
    active_flow_agent = agent_rows[1] if len(agent_rows) > 1 else agent_rows[0]

    review_tool = (
        await conn.execute(
            text(
                "SELECT id FROM tools WHERE workspace_id = :ws AND name = :name"
                " AND mcp_server_id IS NULL"
            ),
            {"ws": workspace_id, "name": REVIEW_TOOL_NAME},
        )
    ).first()
    if review_tool is not None:
        await _attach_tool(
            conn, workspace_id, str(first_agent.active_version_id), str(review_tool.id), 99
        )

    # Deliberately left with zero `runs` rows - "referenced but never ran" is
    # the scenario this one exists to cover.
    await _seed_agent_flow(
        conn,
        workspace_id,
        name=f"{FLOW_NAME_PREFIX}(referenced, never ran)",
        agent_id=str(first_agent.id),
    )
    active_flow_id = await _seed_agent_flow(
        conn,
        workspace_id,
        name=f"{FLOW_NAME_PREFIX}(with run history)",
        agent_id=str(active_flow_agent.id),
    )
    await _seed_flow_run_history(conn, workspace_id, active_flow_id, runs=3)

    return created


async def _counts(conn: AsyncConnection, workspace_id: str) -> tuple[int, int, int]:
    servers = (
        await conn.execute(
            text("SELECT count(*) FROM mcp_servers WHERE workspace_id = :ws"), {"ws": workspace_id}
        )
    ).scalar_one()
    tools = (
        await conn.execute(
            text("SELECT count(*) FROM tools WHERE workspace_id = :ws"), {"ws": workspace_id}
        )
    ).scalar_one()
    agents = (
        await conn.execute(
            text("SELECT count(*) FROM agents WHERE workspace_id = :ws"), {"ws": workspace_id}
        )
    ).scalar_one()
    return int(servers), int(tools), int(agents)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--servers", type=int, default=DEFAULT_SERVERS)
    parser.add_argument("--tools-per-server", type=int, default=DEFAULT_TOOLS_PER_SERVER)
    parser.add_argument("--builtin-tools", type=int, default=DEFAULT_BUILTIN_TOOLS)
    parser.add_argument(
        "--agents",
        type=int,
        default=DEFAULT_AGENTS,
        help="agents to seed (task 6.10); 0 (default) leaves existing behaviour unchanged",
    )
    parser.add_argument(
        "--workspace-slug",
        default="tamtree-dev",
        help="the workspace to fill (default: the dev seed's)",
    )
    parser.add_argument("--purge", action="store_true", help="delete the seeded rows and exit")
    args = parser.parse_args(argv)

    from tamtree_server.platform.settings import Settings

    settings = Settings()
    if settings.env == "prod":
        print(
            "seed_agent_ui_scale is dev-only - refusing under TAMTREE_ENV=prod",
            file=sys.stderr,
        )
        return 2

    from tamtree_server.db import create_engine

    async def _run() -> None:
        engine = create_engine(settings.database_url)
        started = time.monotonic()
        try:
            async with engine.begin() as conn:
                workspace_id = await _workspace_id(conn, args.workspace_slug)
                # RLS context for every workspace-scoped write below, exactly as
                # `seed_dev` does it.
                await conn.execute(
                    text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
                )
                if args.purge:
                    purged = await _purge(conn, workspace_id)
                    print(
                        f"purged {purged['servers']} seeded MCP servers, {purged['tools']} tools,"
                        f" {purged['agents']} agents, {purged['flows']} flows"
                    )
                else:
                    await _seed(
                        conn,
                        workspace_id,
                        servers=args.servers,
                        tools_per_server=args.tools_per_server,
                        builtin_tools=args.builtin_tools,
                        agents=args.agents,
                    )
                total_servers, total_tools, total_agents = await _counts(conn, workspace_id)
                elapsed = time.monotonic() - started
                print(
                    f"workspace {args.workspace_slug} now holds {total_servers} MCP servers,"
                    f" {total_tools} tools, {total_agents} agents ({elapsed:.1f}s)"
                )
        finally:
            await engine.dispose()

    asyncio.run(_run())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
