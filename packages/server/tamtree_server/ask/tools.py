"""Ask's own read-only workspace tools: an overview, what needs attention,
recent runs and one run's details, so the starters ("What needs my attention?") have answers.

They are Ask's alone. Not a public built-in (no `BuiltinToolId`), and not a
catalog row anyone could attach: `build_definition` lists their ids on the
Ask lead, and `AgentResolver.resolve_tools` turns those ids into synthetic
native specs, the way `knowledge_search` is synthetic.

**The runtime is the gate, not the spec.** A flow's JSON is hand-editable, so
any author could list these ids on their own crew. Every call therefore checks
the run it was made in (the harness's idempotency key starts with the run id):
it must be a run of an Ask flow (`flows.owner_kind = 'assistant'`) with no end
user behind it. Anything else, including a call with no key, is refused.

What they show is the workspace view any editor already has in Studio (Ask
needs editor or above), minus Ask's own runs: one person's chats with Ask are
not another's to read. Run errors and approval prompts can carry text from
outside, so the specs are `untrusted_source`: after reading them, an egress
call parks on the usual rule.
"""

from __future__ import annotations

import time
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec

from tamtree_server.db.sql_like import like_contains
from tamtree_server.db.tenant import set_tenant
from tamtree_server.runs.views import APPROVAL_SELECT, _approval_out

__all__ = [
    "ASK_TOOL_IDS",
    "AskWorkspaceRuntime",
    "ask_tool_spec",
    "ask_tool_specs",
]

OVERVIEW, ATTENTION, RECENT_RUNS, RUN_DETAILS = (
    "ask_workspace_overview",
    "ask_needs_attention",
    "ask_recent_runs",
    "ask_run_details",
)
#: The ids `build_definition` lists, also the names the model calls them by.
ASK_TOOL_IDS: tuple[str, ...] = (OVERVIEW, ATTENTION, RECENT_RUNS, RUN_DETAILS)
_ENTRYPOINT = "ask.{}"
#: How far back "failed recently" looks.
FAILED_WINDOW_HOURS = 24
_MAX_ITEMS = 10
_MAX_RECENT = 20
_MAX_STEPS = 30
_RUN_STATUSES = ("queued", "running", "awaiting_human", "succeeded", "failed", "cancelled")

_SPECS: dict[str, tuple[str, dict[str, Any]]] = {
    OVERVIEW: (
        "A snapshot of this workspace: how many workflows and agents there are,"
        " runs in the last 7 days by status, approvals waiting and runs failed in"
        f" the last {FAILED_WINDOW_HOURS} hours. Use it for 'what is in here' or"
        " 'how are things going'.",
        {"type": "object", "properties": {}},
    ),
    ATTENTION: (
        "What needs a person now: runs waiting on an approval or a reply, and runs"
        f" that failed in the last {FAILED_WINDOW_HOURS} hours, newest first, each"
        " with its workflow, when, the error or the question, and a link to its page."
        " Use it for 'what needs my attention' or 'did anything break'.",
        {"type": "object", "properties": {}},
    ),
    RECENT_RUNS: (
        "The latest runs in this workspace, newest first, with workflow, status,"
        " error, cost and a Studio link. Optionally only one status, or only"
        " workflows whose name contains `workflow`.",
        {
            "type": "object",
            "properties": {
                "status": {"type": "string", "enum": list(_RUN_STATUSES)},
                "workflow": {"type": "string", "description": "Part of a workflow's name."},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": _MAX_RECENT,
                    "description": "How many runs. Defaults to 10.",
                },
            },
        },
    ),
    RUN_DETAILS: (
        "One run in full: its workflow, status, trigger, timing, cost, error, and"
        " each step with its status and error. Use it to explain a run or why it"
        " failed. The run id is the last part of a /runs/<id> page path.",
        {
            "type": "object",
            "properties": {"run_id": {"type": "string", "description": "The run's id."}},
            "required": ["run_id"],
        },
    ),
}


def ask_tool_spec(tool_id: str) -> dict[str, Any]:
    """The synthetic `ToolSpec`-shaped dict for one Ask tool id."""
    description, schema = _SPECS[tool_id]
    return {
        "id": tool_id,
        "kind": "native",
        "side_effecting": False,
        "allow_autonomous": False,
        "endpoint": None,
        "entrypoint": _ENTRYPOINT.format(tool_id),
        "mcp_server_id": None,
        "description": description,
        "input_schema": schema,
        "untrusted_source": True,
        "retry": "idempotent",
    }


def ask_tool_specs(tool_ids: list[str]) -> list[dict[str, Any]]:
    """The specs for the Ask ids among `tool_ids`, once each, in order."""
    seen: list[str] = []
    for tool_id in tool_ids:
        if tool_id in _SPECS and tool_id not in seen:
            seen.append(tool_id)
    return [ask_tool_spec(tool_id) for tool_id in seen]


#: Every entrypoint the runtime answers, for `native_runtimes`.
ENTRYPOINTS: tuple[str, ...] = tuple(_ENTRYPOINT.format(tool_id) for tool_id in ASK_TOOL_IDS)

REFUSED = "Only Ask can use this tool, in a chat with a person in this workspace."

# The run the call was made in, and whether it may read the workspace.
_GATE_SQL = text(
    "SELECT f.owner_kind, r.end_user_id, c.end_user_id AS conversation_end_user,"
    " COALESCE(c.preview_untrusted, false) AS preview_untrusted"
    " FROM runs r JOIN flows f ON f.id = r.flow_id"
    " LEFT JOIN conversations c ON c.id = r.conversation_id"
    " WHERE r.id = CAST(:run AS uuid) AND r.workspace_id = :ws"
)

# Runs of Ask's own flows are left out of every answer.
_NOT_ASK = "f.owner_kind IS NULL"


async def allowed(conn: AsyncConnection, workspace_id: str, run_id: str | None) -> bool:
    """True when `run_id` is an Ask run in this workspace with no end user."""
    if run_id is None:
        return False
    row = (await conn.execute(_GATE_SQL, {"run": run_id, "ws": workspace_id})).first()
    return (
        row is not None
        and row.owner_kind == "assistant"
        and row.end_user_id is None
        and row.conversation_end_user is None
        and not row.preview_untrusted
    )


def _link(base: str, run_id: Any) -> str:
    """A run's Studio page as a full URL. Full, because a model given a bare
    path invents a host for it; given a URL, it copies it."""
    return f"{base}/runs/{run_id}"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat(timespec="seconds") if value is not None else None


def _error(raw: Any) -> str | None:
    """A run's error as one line, code first ("E_CARD_DECLINED: The card…"),
    so the code travels with the message a model repeats."""
    if not isinstance(raw, dict):
        return None
    code, message = str(raw.get("code") or ""), str(raw.get("message") or "")[:300]
    return ": ".join(part for part in (code, message) if part) or None


async def _overview(conn: AsyncConnection, workspace_id: str) -> dict[str, Any]:
    params = {"ws": workspace_id, "hours": FAILED_WINDOW_HOURS}
    flows = (
        await conn.execute(
            text(
                "SELECT count(*) AS total, count(active_version_id) AS published"
                f" FROM flows f WHERE f.workspace_id = :ws AND {_NOT_ASK}"
            ),
            params,
        )
    ).one()
    agents = (
        await conn.execute(
            text(
                "SELECT count(*) AS total, count(active_version_id) AS published"
                " FROM agents WHERE workspace_id = :ws"
            ),
            params,
        )
    ).one()
    by_status = (
        await conn.execute(
            text(
                "SELECT r.status::text AS status, count(*) AS n FROM runs r"
                " JOIN flows f ON f.id = r.flow_id"
                f" WHERE r.workspace_id = :ws AND {_NOT_ASK}"
                " AND r.created_at > now() - interval '7 days' GROUP BY r.status"
            ),
            params,
        )
    ).all()
    counts = await _attention_counts(conn, params)
    return {
        "workflows": {"total": flows.total, "published": flows.published},
        "agents": {"total": agents.total, "published": agents.published},
        "runs_last_7_days": {row.status: row.n for row in by_status},
        **counts,
    }


async def _attention_counts(conn: AsyncConnection, params: dict[str, Any]) -> dict[str, int]:
    row = (
        await conn.execute(
            text(
                "SELECT count(*) FILTER (WHERE r.status = 'awaiting_human') AS waiting,"
                " count(*) FILTER (WHERE r.status = 'failed'"
                " AND r.completed_at > now() - make_interval(hours => :hours)) AS failed"
                " FROM runs r JOIN flows f ON f.id = r.flow_id"
                f" WHERE r.workspace_id = :ws AND {_NOT_ASK}"
                " AND (r.status = 'awaiting_human' OR r.status = 'failed')"
            ),
            params,
        )
    ).one()
    return {
        "waiting_on_a_person": row.waiting,
        f"failed_last_{FAILED_WINDOW_HOURS}_hours": row.failed,
    }


async def _attention(conn: AsyncConnection, workspace_id: str, base: str) -> dict[str, Any]:
    params: dict[str, Any] = {"ws": workspace_id, "hours": FAILED_WINDOW_HOURS}
    waiting_rows = (
        await conn.execute(
            text(
                f"{APPROVAL_SELECT} WHERE runs.workspace_id = :ws AND f.owner_kind IS NULL"
                " AND runs.status = 'awaiting_human'"
                f" ORDER BY park.created_at DESC NULLS LAST LIMIT {_MAX_ITEMS}"
            ),
            params,
        )
    ).all()
    waiting = []
    for row in waiting_rows:
        item = _approval_out(row)
        waiting.append(
            {
                "run_id": item.run_id,
                "workflow": item.flow_name,
                "kind": "approval" if item.pending_tool else (item.human_kind or "question"),
                "asks": item.headline or item.context,
                "tool": (item.pending_tool or {}).get("name"),
                "since": _iso(item.parked_at),
                "link": _link(base, item.run_id),
            }
        )
    failed_rows = (
        await conn.execute(
            text(
                "SELECT r.id, f.name AS workflow, r.error, r.completed_at FROM runs r"
                " JOIN flows f ON f.id = r.flow_id"
                f" WHERE r.workspace_id = :ws AND {_NOT_ASK} AND r.status = 'failed'"
                " AND r.completed_at > now() - make_interval(hours => :hours)"
                f" ORDER BY r.completed_at DESC LIMIT {_MAX_ITEMS}"
            ),
            params,
        )
    ).all()
    failed = [
        {
            "run_id": str(row.id),
            "workflow": row.workflow,
            "error": _error(row.error),
            "failed_at": _iso(row.completed_at),
            "link": _link(base, row.id),
        }
        for row in failed_rows
    ]
    counts = await _attention_counts(conn, params)
    return {
        **counts,
        "waiting": waiting,
        "failed": failed,
        "note": (
            "Nothing needs attention right now."
            if not waiting and not failed
            else f"Showing at most {_MAX_ITEMS} of each, newest first."
        ),
    }


async def _recent(
    conn: AsyncConnection, workspace_id: str, args: dict[str, Any], base: str
) -> dict[str, Any]:
    params: dict[str, Any] = {"ws": workspace_id}
    where = [f"r.workspace_id = :ws AND {_NOT_ASK}"]
    status = args.get("status")
    if status is not None:
        if status not in _RUN_STATUSES:
            raise ValueError(f"status must be one of {', '.join(_RUN_STATUSES)}")
        where.append("r.status = CAST(:status AS run_status)")
        params["status"] = status
    workflow = str(args.get("workflow") or "").strip()
    if workflow:
        where.append("f.name ILIKE :workflow")
        params["workflow"] = like_contains(workflow)
    try:
        limit = max(1, min(_MAX_RECENT, int(args.get("limit") or 10)))
    except (TypeError, ValueError):
        limit = 10
    rows = (
        await conn.execute(
            text(
                "SELECT r.id, f.name AS workflow, r.status::text AS status, r.trigger_type::text"
                " AS trigger, r.error, r.created_at, r.completed_at, r.total_cost_usd"
                " FROM runs r JOIN flows f ON f.id = r.flow_id"
                f" WHERE {' AND '.join(where)} ORDER BY r.created_at DESC LIMIT :limit"
            ),
            params | {"limit": limit},
        )
    ).all()
    return {
        "runs": [
            {
                "run_id": str(row.id),
                "workflow": row.workflow,
                "status": row.status,
                "trigger": row.trigger,
                "error": _error(row.error),
                "started": _iso(row.created_at),
                "finished": _iso(row.completed_at),
                "cost_usd": float(row.total_cost_usd or 0),
                "link": _link(base, row.id),
            }
            for row in rows
        ]
    }


async def _run_details(
    conn: AsyncConnection, workspace_id: str, args: dict[str, Any], base: str
) -> dict[str, Any]:
    raw = str(args.get("run_id") or "").strip().rstrip("/").rsplit("/", 1)[-1]
    try:
        run_id = str(uuid.UUID(raw))
    except ValueError:
        raise ValueError("run_id must be a run's id, like the last part of /runs/<id>") from None
    params = {"ws": workspace_id, "run": run_id}
    run = (
        await conn.execute(
            text(
                "SELECT r.id, f.name AS workflow, r.flow_version, r.status::text AS status,"
                " r.trigger_type::text AS trigger, r.error, r.created_at, r.started_at,"
                " r.completed_at, r.total_cost_usd, r.tokens_in, r.tokens_out"
                " FROM runs r JOIN flows f ON f.id = r.flow_id"
                f" WHERE r.workspace_id = :ws AND r.id = CAST(:run AS uuid) AND {_NOT_ASK}"
            ),
            params,
        )
    ).first()
    if run is None:
        raise ValueError(f"no run {run_id} in this workspace")
    steps = (
        await conn.execute(
            text(
                "SELECT step_index, node_id, node_type, status::text AS status, error,"
                " duration_ms, model FROM run_steps"
                " WHERE workspace_id = :ws AND run_id = CAST(:run AS uuid)"
                f" ORDER BY step_index LIMIT {_MAX_STEPS + 1}"
            ),
            params,
        )
    ).all()
    return {
        "run_id": str(run.id),
        "workflow": run.workflow,
        "version": run.flow_version or "draft",
        "status": run.status,
        "trigger": run.trigger,
        "error": _error(run.error),
        "created": _iso(run.created_at),
        "started": _iso(run.started_at),
        "finished": _iso(run.completed_at),
        "cost_usd": float(run.total_cost_usd or 0),
        "tokens": {"in": run.tokens_in, "out": run.tokens_out},
        "steps": [
            {
                "step": row.node_id or row.node_type,
                "type": row.node_type,
                "status": row.status,
                "error": _error(row.error),
                "duration_ms": row.duration_ms,
                **({"model": row.model} if row.model else {}),
            }
            for row in steps[:_MAX_STEPS]
        ],
        **({"more_steps": True} if len(steps) > _MAX_STEPS else {}),
        "link": _link(base, run.id),
    }


class AskWorkspaceRuntime:
    """One runtime for the Ask tools, registered under each entrypoint."""

    def __init__(self, *, engine: AsyncEngine, public_url: str) -> None:
        self._engine = engine
        #: The Studio origin run links point at (`TAMTREE_PUBLIC_URL`).
        self._base = public_url.rstrip("/")

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        start = time.monotonic()
        tool_id = (tool.entrypoint or "").removeprefix("ask.")

        def done(ok: bool, output: Any = None, error: str | None = None) -> ToolResult:
            elapsed = int((time.monotonic() - start) * 1000)
            return ToolResult(ok=ok, output=output, error=error, duration_ms=elapsed)

        if tool_id not in _SPECS:
            return done(False, error=f"unknown Ask tool {tool.entrypoint!r}")
        # Imported here: this module loads when the API boots, which needs no
        # AI package (`test_kernel_boundary`).
        from tamtree_ai.tools.runtime import run_id_from_tool_key

        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            if not await allowed(conn, workspace_id, run_id_from_tool_key(idempotency_key)):
                return done(False, error=REFUSED)
            try:
                if tool_id == OVERVIEW:
                    return done(True, await _overview(conn, workspace_id))
                if tool_id == ATTENTION:
                    return done(True, await _attention(conn, workspace_id, self._base))
                if tool_id == RUN_DETAILS:
                    return done(
                        True, await _run_details(conn, workspace_id, dict(input or {}), self._base)
                    )
                return done(True, await _recent(conn, workspace_id, dict(input or {}), self._base))
            except ValueError as error:
                return done(False, error=str(error))
