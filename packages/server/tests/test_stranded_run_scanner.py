"""Which `queued` rows the Postgres scanner
reports as possibly stranded."""

import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.runs.stranded_runs import PgStrandedRunScanner


async def test_only_old_request_started_runs_without_a_conversation(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws, flow, conv = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    ids = {
        name: str(uuid.uuid4())
        for name in ("old_api", "old_hook", "new_api", "sched", "chat", "running")
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"stranded-{ws[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'f')"),
            {"id": flow, "ws": ws},
        )
        await conn.execute(
            text("INSERT INTO conversations (id, workspace_id, flow_id) VALUES (:id, :ws, :flow)"),
            {"id": conv, "ws": ws, "flow": flow},
        )
        rows = [
            ("old_api", "queued", "api", None, 3600),
            ("old_hook", "queued", "webhook", None, 3600),
            ("new_api", "queued", "api", None, 0),
            ("sched", "queued", "schedule", None, 3600),  # a durable fire's to start
            ("chat", "queued", "api", conv, 3600),  # waits behind a turn on purpose
            ("running", "running", "api", None, 3600),
        ]
        for name, status, trigger, conversation, age in rows:
            await conn.execute(
                text(
                    "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type,"
                    " conversation_id, created_at)"
                    " VALUES (:id, :ws, :flow, :status, :trigger, :conv,"
                    " now() - make_interval(secs => :age))"
                ),
                {
                    "id": ids[name],
                    "ws": ws,
                    "flow": flow,
                    "status": status,
                    "trigger": trigger,
                    "conv": conversation,
                    "age": age,
                },
            )

    found = await PgStrandedRunScanner(engine_role_engine).stranded_runs(
        older_than_s=600, limit=1000
    )
    mine = {run.run_id for run in found if run.workspace_id == ws}
    assert mine == {ids["old_api"], ids["old_hook"]}
