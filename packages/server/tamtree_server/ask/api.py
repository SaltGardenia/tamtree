"""Workspace Assistant: Ask's main agent and its topic sessions (`/api/assistant`).

Each user has one assistant per workspace. It runs as a crew flow of its own,
marked `flows.owner_kind = 'assistant'` so the Workflows list, search and Git
sync leave it out. The flow's draft is generated from the `assistants` row on
every message (`_sync_definition`):

- the lead is the main agent: short instructions, plus the roster as a
  catalog (one line per agent and flow);
- each published workspace agent the user may use is a member, by `agent_id`,
  addressed by a handle (`@billing-specialist`);
- each published flow tool is a lead tool (pipeline-as-tool);
- members keep one thread each (`member_threads: persistent`), so a member
  picks up its own earlier work across turns and sessions.

A session is one topic: a conversation on that flow. A message goes through
the conversation routing every chat uses (`post_conversation_message`), on the
`studio` surface: the same channel and trust as the editor's Try-it chat. A
signed-in member talking to their own assistant in Studio; no new trusted
trigger. Its runs are ordinary runs: they show in Runs, count against budgets,
and park on approvals like any crew's.

Code, not the model, reads the message first. An `@handle` becomes a routing
line, and the page the person is on becomes a context line, both appended in
an `<ask-context>` block that the drawer strips from the transcript.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import TQ_CREW, HumanDecision
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7

from tamtree_server.ask.crew import (
    PageHint,
    RosterAgent,
    RosterFlow,
    build_definition,
    case_definition_ref,
    handle_for,
    mentioned,
    with_context,
)
from tamtree_server.ask.readiness import AskReadiness, ask_readiness
from tamtree_server.auth.authz import Authz, AuthzDep, resolve_ref
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.sql_like import like_contains
from tamtree_server.evals.runs import (
    EvalRunOut,
    insert_eval_run,
    require_runnable_cases,
    start_eval_run,
    store_definition,
)
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import V1Deps, base_deps
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.keyset import keyset

#: The session's workspace is applied per call (`_scoped`), as the studio
#: routes do.
DepsDep = Annotated[V1Deps, Depends(base_deps)]


class MessagePoster(Protocol):
    """Hands a message to the conversation routing every chat uses. The
    composition root (`app.py`) puts one on `app.state.assistant_message_poster`,
    so this module imports neither route module (`test_studio_v1_importers`)."""

    async def __call__(
        self,
        conversation_id: str,
        *,
        content: str,
        decision: HumanDecision | None,
        edited_args: dict[str, Any] | None,
        client_message_id: str | None,
        deps: V1Deps,
        ctx: WorkspaceContext,
    ) -> Any: ...


assistant_router = APIRouter(prefix="/api/assistant", dependencies=[Depends(require_workspace)])

#: A session's title, from its first message.
TITLE_CHARS = 60

# -- models -------------------------------------------------------------------


class AssistantOut(BaseModel):
    id: str
    flow_id: str
    instructions: str
    model_profile: str | None
    model_tier: str | None
    #: None: every published agent (or flow tool) this person may use.
    agent_ids: list[str] | None
    tool_ids: list[str] | None
    agents: list[RosterAgent]
    flows: list[RosterFlow]


class AssistantPatch(BaseModel):
    instructions: str | None = Field(default=None, max_length=8000)
    model_profile: str | None = None
    model_tier: str | None = None
    agent_ids: list[str] | None = None
    tool_ids: list[str] | None = None
    #: Explicit "back to everything", since `None` above means "unchanged".
    all_agents: bool = False
    all_flows: bool = False


class AssistantSessionOut(BaseModel):
    id: str
    conversation_id: str
    title: str
    status: Literal["open", "closed"]
    created_at: datetime
    last_active_at: datetime


class AssistantSessionPage(BaseModel):
    items: list[AssistantSessionOut]
    #: Pass back as `cursor` for the next page; `None` at the end.
    next_cursor: str | None = None


class AssistantSessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal["open", "closed"] | None = None


class AssistantMessageIn(BaseModel):
    content: str = Field(default="", max_length=20_000)
    decision: HumanDecision | None = None
    edited_args: dict[str, Any] | None = None
    client_message_id: str | None = Field(default=None, min_length=1, max_length=200)
    page: PageHint | None = None


class AssistantMessageAccepted(BaseModel):
    """`/api/conversations/{id}/message`'s answer, plus the topic."""

    run_id: str
    message_id: str | None = None
    disposition: str | None = None
    session: AssistantSessionOut


class AssistantResetIn(BaseModel):
    #: Also delete every topic. Off: topics stay, and carry on with the reset Ask.
    clear_topics: bool = False


class AssistantResetOut(BaseModel):
    assistant: AssistantOut
    topics_deleted: int


class AssistantEvalRunIn(BaseModel):
    suite_id: str
    #: Run only these cases; absent: every case in the suite.
    case_ids: list[str] | None = None


# -- pure helpers ---------------------------------------------------------------


def title_from(content: str) -> str:
    words = " ".join(content.split())
    if len(words) <= TITLE_CHARS:
        return words or "New topic"
    return words[: TITLE_CHARS - 1].rstrip() + "…"


# -- data access ----------------------------------------------------------------


def _user_id(ctx: WorkspaceContext) -> str:
    if not ctx.principal.startswith("user:"):
        raise ApiError(403, "forbidden", "Ask is for signed-in members")
    return ctx.principal.removeprefix("user:")


_ASSISTANT_COLUMNS = (
    "id, workspace_id, flow_id, instructions, model_profile, model_tier, agent_ids, tool_ids"
)


async def _ensure_assistant(conn: AsyncConnection, workspace_id: str, user_id: str) -> Any:
    """The caller's assistant, created with its flow on first use."""
    select = text(
        f"SELECT {_ASSISTANT_COLUMNS} FROM assistants WHERE user_id = :user AND scope = 'user'"
    )
    row = (await conn.execute(select, {"user": user_id})).first()
    if row is not None:
        return row
    flow_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
            " draft_definition, description, owner_kind)"
            " VALUES (:id, :ws, :name, 'crew', :queue, CAST(:definition AS jsonb),"
            " :description, 'assistant')"
        ),
        {
            "id": flow_id,
            "ws": workspace_id,
            # Unique per workspace, and never shown: the lists leave it out.
            "name": f"Ask assistant {user_id}",
            "queue": TQ_CREW,
            "definition": json.dumps(build_definition(_Blank(), [], [])),
            "description": "Generated by Ask. Edit it from the Ask panel, not the canvas.",
        },
    )
    await conn.execute(
        text(
            "INSERT INTO assistants (workspace_id, user_id, flow_id)"
            " VALUES (:ws, :user, :flow) ON CONFLICT (workspace_id, user_id, scope) DO NOTHING"
        ),
        {"ws": workspace_id, "user": user_id, "flow": flow_id},
    )
    row = (await conn.execute(select, {"user": user_id})).first()
    assert row is not None
    return row


class _Blank:
    instructions = ""
    model_profile = None
    model_tier = None


async def _roster(
    conn: AsyncConnection, assistant: Any, authz: Authz
) -> tuple[list[RosterAgent], list[RosterFlow]]:
    """Published agents and flow tools this person may use, narrowed to the
    assistant's picks when it has any. A flow the person may not run is left
    out, so the assistant can never run it for them."""
    agent_rows = (
        await conn.execute(
            text(
                "SELECT id, name, COALESCE(description, '') AS description FROM agents"
                " WHERE active_version_id IS NOT NULL"
                " AND (CAST(:ids AS uuid[]) IS NULL OR id = ANY(CAST(:ids AS uuid[])))"
                " ORDER BY name"
            ),
            {"ids": _uuid_list(assistant.agent_ids)},
        )
    ).all()
    taken: set[str] = set()
    agents = [
        RosterAgent(
            id=str(r.id), name=r.name, handle=handle_for(r.name, taken), description=r.description
        )
        for r in agent_rows
    ]
    flow_rows = (
        await conn.execute(
            text(
                "SELECT t.id, t.flow_id, t.name, t.description FROM tools t"
                " JOIN flows f ON f.id = t.flow_id"
                " WHERE f.active_version_id IS NOT NULL AND f.owner_kind IS NULL"
                " AND t.review_status = 'approved'"
                " AND (CAST(:ids AS uuid[]) IS NULL OR t.id = ANY(CAST(:ids AS uuid[])))"
                " ORDER BY t.name"
            ),
            {"ids": _uuid_list(assistant.tool_ids)},
        )
    ).all()
    flows: list[RosterFlow] = []
    for r in flow_rows:
        scoped = authz.resource_scoped and not authz.wide("run:flow")
        if scoped and not authz.can_on("run:flow", await resolve_ref(conn, "flow", str(r.flow_id))):
            continue
        flows.append(
            RosterFlow(
                tool_id=str(r.id), flow_id=str(r.flow_id), name=r.name, description=r.description
            )
        )
    return agents, flows


def _uuid_list(ids: Any) -> list[str] | None:
    return None if ids is None else [str(i) for i in ids]


async def _sync_definition(
    conn: AsyncConnection, assistant: Any, authz: Authz
) -> tuple[list[RosterAgent], list[RosterFlow]]:
    """Regenerate the assistant's flow draft from its row and roster, so a
    newly published agent or a changed pick counts from the next message."""
    agents, flows = await _roster(conn, assistant, authz)
    await conn.execute(
        text(
            "UPDATE flows SET draft_definition = CAST(:d AS jsonb)"
            " WHERE id = :id AND workspace_id = :ws"
        ),
        {
            "d": json.dumps(build_definition(assistant, agents, flows)),
            "id": assistant.flow_id,
            "ws": assistant.workspace_id,
        },
    )
    return agents, flows


def _assistant_out(row: Any, agents: list[RosterAgent], flows: list[RosterFlow]) -> AssistantOut:
    return AssistantOut(
        id=str(row.id),
        flow_id=str(row.flow_id),
        instructions=row.instructions,
        model_profile=row.model_profile,
        model_tier=row.model_tier,
        agent_ids=_uuid_list(row.agent_ids),
        tool_ids=_uuid_list(row.tool_ids),
        agents=agents,
        flows=flows,
    )


_SESSION_COLUMNS = "id, conversation_id, title, status, created_at, last_active_at"


def _session_out(row: Any) -> AssistantSessionOut:
    return AssistantSessionOut(
        id=str(row.id),
        conversation_id=str(row.conversation_id),
        title=row.title,
        status=row.status,
        created_at=row.created_at,
        last_active_at=row.last_active_at,
    )


async def _own_session(conn: AsyncConnection, session_id: str, user_id: str) -> Any:
    try:
        session_id = str(uuid.UUID(session_id))
    except ValueError:
        raise ApiError(404, "not_found", f"session {session_id} not found") from None
    row = (
        await conn.execute(
            text(
                "SELECT s.id, s.conversation_id, s.title, s.status, s.created_at,"
                " s.last_active_at, a.flow_id"
                " FROM assistant_sessions s JOIN assistants a ON a.id = s.assistant_id"
                " WHERE s.id = :id AND a.user_id = :user"
            ),
            {"id": session_id, "user": user_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"session {session_id} not found")
    return row


async def _new_session(conn: AsyncConnection, workspace_id: str, assistant: Any) -> Any:
    conversation_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO conversations (id, workspace_id, flow_id, preview_untrusted)"
            " VALUES (:id, :ws, :flow, false)"
        ),
        {"id": conversation_id, "ws": workspace_id, "flow": assistant.flow_id},
    )
    return (
        await conn.execute(
            text(
                "INSERT INTO assistant_sessions (workspace_id, assistant_id, conversation_id)"
                f" VALUES (:ws, :assistant, :conversation) RETURNING {_SESSION_COLUMNS}"
            ),
            {"ws": workspace_id, "assistant": assistant.id, "conversation": conversation_id},
        )
    ).first()


# -- routes ---------------------------------------------------------------------


@assistant_router.get("")
async def get_assistant(ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep) -> AssistantOut:
    """The caller's assistant and who it can hand work to; created on first
    use."""
    user_id = _user_id(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        agents, flows = await _roster(conn, row, authz)
    return _assistant_out(row, agents, flows)


@assistant_router.get("/readiness")
async def get_assistant_readiness(ctx: WorkspaceDep, deps: DepsDep) -> AskReadiness:
    """Whether Ask can answer now, asked when it opens (`ask/readiness.py`):
    the model it would use, the moderation judge, and the chat models that
    would work instead."""
    user_id = _user_id(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        assistant = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        return await ask_readiness(conn, ctx.workspace_id, assistant)


@assistant_router.patch("")
async def patch_assistant(
    body: AssistantPatch, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> AssistantOut:
    """Change the assistant's own instructions, model, or who it may use.
    `agent_ids`/`tool_ids` pick; `all_agents`/`all_flows` go back to
    everything published."""
    user_id = _user_id(ctx)
    sets: dict[str, Any] = {}
    for field in ("instructions", "model_profile", "model_tier"):
        if field in body.model_fields_set:
            value = getattr(body, field)
            sets[field] = value if field == "instructions" else (value or None)
    if sets.get("instructions") is None:
        sets.pop("instructions", None)
    if body.all_agents:
        sets["agent_ids"] = None
    elif body.agent_ids is not None:
        sets["agent_ids"] = _checked_uuids(body.agent_ids, "agent_ids")
    if body.all_flows:
        sets["tool_ids"] = None
    elif body.tool_ids is not None:
        sets["tool_ids"] = _checked_uuids(body.tool_ids, "tool_ids")
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        if sets:
            assignments = ", ".join(
                f"{key} = CAST(:{key} AS uuid[])" if key.endswith("_ids") else f"{key} = :{key}"
                for key in sets
            )
            await conn.execute(
                text(
                    f"UPDATE assistants SET {assignments}, updated_at = now()"
                    " WHERE id = :id AND workspace_id = :ws"
                ),
                {**sets, "id": row.id, "ws": ctx.workspace_id},
            )
            row = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        agents, flows = await _sync_definition(conn, row, authz)
    return _assistant_out(row, agents, flows)


def _checked_uuids(ids: list[str], field: str) -> list[str]:
    try:
        return [str(uuid.UUID(i)) for i in ids]
    except ValueError:
        raise ApiError(422, "validation_error", f"{field} must be ids") from None


@assistant_router.get("/sessions")
async def list_sessions(
    ctx: WorkspaceDep,
    deps: DepsDep,
    q: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    cursor: str | None = None,
) -> AssistantSessionPage:
    """The caller's topics, most recent first. `q` finds topics whose title
    contains it (any case); `cursor` is the last page's `next_cursor`."""
    user_id = _user_id(ctx)
    ks = keyset(cursor, limit, key="last_active_at", row_id="id", descending=True)
    params: dict[str, Any] = dict(ks.params)
    where = "assistant_id = :a"
    needle = (q or "").strip()
    if needle:
        where += " AND title ILIKE :q"
        params["q"] = like_contains(needle)
    async with _tx(deps, ctx.workspace_id) as conn:
        assistant = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        params["a"] = assistant.id
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_SESSION_COLUMNS} FROM assistant_sessions"
                    f" WHERE {where}{ks.where}{ks.order}"
                ),
                params,
            )
        ).all()
    rows, next_cursor = ks.page(rows, "last_active_at")
    return AssistantSessionPage(items=[_session_out(r) for r in rows], next_cursor=next_cursor)


@assistant_router.post("/sessions", status_code=201)
async def create_session(ctx: WorkspaceDep, deps: DepsDep) -> AssistantSessionOut:
    """A new topic: a fresh conversation, so the main agent starts with an
    empty thread. Members keep theirs."""
    user_id = _user_id(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        assistant = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        row = await _new_session(conn, ctx.workspace_id, assistant)
    return _session_out(row)


@assistant_router.patch("/sessions/{session_id}")
async def patch_session(
    session_id: str, body: AssistantSessionPatch, ctx: WorkspaceDep, deps: DepsDep
) -> AssistantSessionOut:
    """Rename a topic, or close it (archive) and reopen it."""
    user_id = _user_id(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _own_session(conn, session_id, user_id)
        updated = (
            await conn.execute(
                text(
                    "UPDATE assistant_sessions SET title = COALESCE(CAST(:title AS text), title),"
                    " status = COALESCE(CAST(:status AS text), status)"
                    " WHERE id = :id AND workspace_id = :ws"
                    f" RETURNING {_SESSION_COLUMNS}"
                ),
                {"title": body.title, "status": body.status, "id": row.id, "ws": ctx.workspace_id},
            )
        ).first()
    return _session_out(updated)


@assistant_router.post("/sessions/{session_id}/message", status_code=202)
async def post_session_message(
    session_id: str,
    body: AssistantMessageIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
) -> AssistantMessageAccepted:
    """Send a message in a topic. The roster is refreshed into the flow
    first, `@handles` and the page become context lines, then the message
    goes through the conversation routing every chat uses."""
    user_id = _user_id(ctx)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _own_session(conn, session_id, user_id)
        assistant = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        agents, _ = await _sync_definition(conn, assistant, authz)
        first = row.title == "New topic" and body.decision is None and body.content.strip()
        await conn.execute(
            text(
                "UPDATE assistant_sessions SET last_active_at = now(), status = 'open',"
                " title = COALESCE(CAST(:title AS text), title)"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {
                "title": title_from(body.content) if first else None,
                "id": row.id,
                "ws": ctx.workspace_id,
            },
        )
    content = body.content
    if body.decision is None and content.strip():
        handles = mentioned(content, {a.handle for a in agents})
        content = with_context(content, handles=handles, page=body.page)
    poster: MessagePoster = request.app.state.assistant_message_poster
    accepted = await poster(
        str(row.conversation_id),
        content=content,
        decision=body.decision,
        edited_args=body.edited_args,
        client_message_id=body.client_message_id,
        deps=_scoped(deps, ctx.workspace_id),
        ctx=ctx,
    )
    async with _tx(deps, ctx.workspace_id) as conn:
        session = (
            await conn.execute(
                text(f"SELECT {_SESSION_COLUMNS} FROM assistant_sessions WHERE id = :id"),
                {"id": row.id},
            )
        ).first()
    return AssistantMessageAccepted(
        run_id=accepted.run_id,
        message_id=accepted.message_id,
        disposition=accepted.disposition,
        session=_session_out(session),
    )


@assistant_router.post("/reset")
async def reset_assistant(
    body: AssistantResetIn, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> AssistantResetOut:
    """Start Ask over, in place of deleting it (the flow routes cannot reach
    an Ask flow). Settings go back to the defaults, and every agent forgets
    its earlier work with this person: their member threads sit under the
    flow id (`member_thread_id`), so the worker-only thread erase takes them
    by that prefix. `clear_topics` also deletes the topics, whose threads go in
    the same erase; their runs stay in Runs. The flow itself is kept, so no
    run loses the flow it ran on. Refused while a turn is live."""
    user_id = _user_id(ctx)
    if deps.temporal_system is None:
        raise ApiError(500, "internal", "resetting Ask is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        assistant = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        live = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM assistant_sessions s"
                    " JOIN conversations c ON c.id = s.conversation_id"
                    " WHERE s.assistant_id = :a AND c.current_workflow_id IS NOT NULL"
                ),
                {"a": assistant.id},
            )
        ).scalar_one()
        if live:
            raise ApiError(409, "conflict", "Ask is still working in a topic. Stop it, then reset.")
        await conn.execute(
            text(
                "UPDATE assistants SET instructions = '', model_profile = NULL,"
                " model_tier = NULL, agent_ids = NULL, tool_ids = NULL, updated_at = now()"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {"id": assistant.id, "ws": ctx.workspace_id},
        )
        deleted: list[str] = []
        if body.clear_topics:
            deleted = [
                str(r.conversation_id)
                for r in await conn.execute(
                    text(
                        "DELETE FROM conversations c USING assistant_sessions s"
                        " WHERE s.conversation_id = c.id AND s.assistant_id = :a"
                        " RETURNING c.id AS conversation_id"
                    ),
                    {"a": assistant.id},
                )
            ]
        assistant = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        agents, flows = await _sync_definition(conn, assistant, authz)
        # Started inside the transaction: if Temporal refuses, nothing changed.
        await _erase_threads(deps, ctx.workspace_id, [str(assistant.flow_id), *deleted])
    return AssistantResetOut(
        assistant=_assistant_out(assistant, agents, flows), topics_deleted=len(deleted)
    )


async def _erase_threads(deps: V1Deps, workspace_id: str, prefixes: list[str]) -> None:
    """The privacy erase's worker-only slice, started and not awaited: it
    deletes each thread named `prefix` and every one under `prefix/`, and
    Temporal retries it until it has."""
    from tamtree_engine.models import PrivacyEraseInput
    from tamtree_engine.runtime import TQ_HEAVY
    from tamtree_engine.workflows.jobs import PrivacyEraseWorkflow

    assert deps.temporal_system is not None
    await deps.temporal_system.start_workflow(
        PrivacyEraseWorkflow.run,
        PrivacyEraseInput(workspace_id=workspace_id, conversation_ids=prefixes),
        id=f"ask-reset-{prefixes[0]}-{uuid7()}",
        task_queue=TQ_HEAVY,
    )


@assistant_router.post("/evals/run", status_code=202)
async def run_assistant_evals(
    body: AssistantEvalRunIn, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> EvalRunOut:
    """Run an eval suite against the caller's own assistant, as it is now.

    The roster is refreshed into the flow first, as before a message, and the
    run uses a snapshot of that draft (an assistant is never published). Cases
    run like any eval: simulate mode, the trusted `eval` trigger, and members'
    memory kept apart per case, so the person's real topics are not read or
    changed. A suite that belongs to another flow (its own tests) is refused."""
    user_id = _user_id(ctx)
    if deps.temporal_system is None or deps.object_store is None:
        raise ApiError(500, "internal", "eval runs are unavailable")
    case_ids = None if body.case_ids is None else _checked_uuids(body.case_ids, "case_ids")
    suite_id = _checked_uuids([body.suite_id], "suite_id")[0]
    eval_run_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        await require_runnable_cases(conn, suite_id, case_ids)
        assistant = await _ensure_assistant(conn, ctx.workspace_id, user_id)
        owner = (
            await conn.execute(
                text("SELECT flow_id FROM eval_suites WHERE id = :id"), {"id": suite_id}
            )
        ).scalar_one()
        if owner is not None and str(owner) != str(assistant.flow_id):
            raise ApiError(
                422, "validation_error", "this suite holds another flow's tests; pick a shared one"
            )
        agents, flows = await _sync_definition(conn, assistant, authz)
        definition_ref = await store_definition(
            deps, ctx.workspace_id, eval_run_id, build_definition(assistant, agents, flows)
        )
        rosters = await _case_rosters(conn, suite_id, case_ids)
        published = (
            (await _roster(conn, _EveryAgent(assistant.tool_ids), authz))[0] if rosters else []
        )
        by_handle = {a.handle: a for a in published}
        for case_id, handles in rosters.items():
            unknown = [h for h in handles if h not in by_handle]
            if unknown:
                raise ApiError(
                    422,
                    "validation_error",
                    f"case {case_id} names agents not published here: "
                    + ", ".join(f"@{h}" for h in unknown),
                )
            assert deps.object_store is not None
            await deps.object_store.put_json(
                case_definition_ref(definition_ref, case_id),
                build_definition(assistant, [by_handle[h] for h in handles], flows),
            )
        row = await insert_eval_run(
            conn,
            ctx.workspace_id,
            eval_run_id,
            suite_id=suite_id,
            flow_id=str(assistant.flow_id),
            version=0,
            definition_ref=definition_ref,
            case_ids=case_ids,
        )
    await start_eval_run(deps, ctx.workspace_id, eval_run_id)
    return row


async def _case_rosters(
    conn: AsyncConnection, suite_id: str, case_ids: list[str] | None
) -> dict[str, list[str]]:
    """The cases that fix their own roster (`ask.agents`), by id. A case
    saved before its input was checked is refused here, not mid-run."""
    from tamtree_evals import case_input  # not at import: see `run_assistant_evals`

    rows = (
        await conn.execute(
            text(
                "SELECT id, input FROM eval_cases WHERE suite_id = :id"
                " AND (CAST(:ids AS uuid[]) IS NULL OR id = ANY(CAST(:ids AS uuid[])))"
            ),
            {"id": suite_id, "ids": case_ids},
        )
    ).all()
    rosters: dict[str, list[str]] = {}
    for row in rows:
        raw = json.loads(row.input) if isinstance(row.input, str) else row.input
        if not isinstance(raw, dict) or "ask" not in raw:
            continue
        try:
            ask = case_input(raw).ask
        except ValidationError as exc:
            raise ApiError(
                422, "invalid_input", f"case {row.id}: {exc.errors()[0].get('msg', exc)}"
            ) from exc
        if ask is not None and ask.agents is not None:
            rosters[str(row.id)] = list(dict.fromkeys(ask.agents))
    return rosters


class _EveryAgent:
    """An assistant row that picks every published agent: a case's roster
    is chosen from all of them, not from the person's own picks."""

    agent_ids = None

    def __init__(self, tool_ids: Any) -> None:
        self.tool_ids = tool_ids


def _scoped(deps: V1Deps, workspace_id: str) -> V1Deps:
    """Session workspace scopes the call; `/v1` stays bootstrap-fixed."""
    return replace(deps, workspace_id=workspace_id)
