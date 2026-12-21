"""Studio conversations (`/api/conversations…`) and a run's human reply and cancel."""

import asyncio
import contextlib
import json
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from tamtree_engine import (
    draft_definition_key,
)
from tamtree_kernel.contract import answer_text, output_schema
from tamtree_kernel.errors import TamtreeRunError

from tamtree_server.auth.authz import (
    AuthzDep,
)
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.runs.api import (
    _STUDIO_RUN_SELECT,
    StudioRunOut,
    _conversation_rollups,
    _studio_deps,
    _studio_run_out,
    _uuid_param,
)
from tamtree_server.v1.api import (
    ApiError,
    ConversationCreate,
    ConversationMessageAccepted,
    ConversationOut,
    DepsDep,
    MessageAccepted,
    MessageIn,
    RunDecisionIn,
    TurnRetryAccepted,
    V1Deps,
    cancel_run,
    create_conversation,
    post_conversation_message,
    post_conversation_turn_retry,
    post_run_decision,
)

conversations_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

_tx = workspace_tx


class StudioTranscriptEntry(BaseModel):
    """One line of a conversation's transcript, tagged with the turn it
    belongs to. `user` is a person's message (`human_message`, so an approval
    verdict sets `decision`); `question` is the crew asking, mid-turn
    (`awaiting_human`, `question_kind` input or approval); `answer` is the
    turn's output; `error` is how a failed turn broke; `notice` is any other
    ending (a cancel). `seq` orders entries within a turn and is null on the
    ending, which always comes last."""

    run_id: str
    turn: int
    kind: Literal["user", "question", "answer", "error", "notice"]
    text: str
    seq: int | None = None
    created_at: datetime | None = None
    decision: str | None = None
    question_kind: str | None = None


class StudioConversationOut(BaseModel):
    """`GET /api/conversations/{id}`: a whole chat to read as one.

    `turns` and `transcript` are one page — the newest `CONVERSATION_PAGE`
    turns before `before_turn`, oldest first — and `next_before_turn` asks
    for the page before it. The totals are over **every** turn. A turn in
    `trimmed_run_ids` has no transcript events left (trace retention, or an
    erasure): its answer may survive in its output, but its messages are gone.
    """

    conversation_id: str
    flow_id: str
    flow_name: str
    created_at: datetime
    last_active_at: datetime
    end_user_id: str | None
    end_user_name: str | None
    # The editor's "Chat as a customer" preview: fixed when the chat is
    # created, so a panel reopening it shows the channel it really runs on.
    preview_untrusted: bool = False
    turn_count: int
    failed_turns: int
    total_cost_usd: float
    tokens_in: int
    tokens_out: int
    # Why `total_cost_usd` is what it is, summed over
    # every turn — the counts `StudioRunOut` carries for one run. A zero with no
    # `metered_steps` ran nothing that reports usage; `unpriced_steps` made calls
    # nobody could price, so the total is a floor.
    pinned_steps: int = 0
    metered_steps: int = 0
    unpriced_steps: int = 0
    # The turns' steps (run_steps rows, as each run's
    # `step_count`) and wall clock (finished turns only), summed.
    step_count: int = 0
    duration_ms: int = 0
    turns: list[StudioRunOut]
    transcript: list[StudioTranscriptEntry]
    trimmed_run_ids: list[str]
    next_before_turn: int | None


# -- Conversations (studio proxy) -----------------------------------------


@conversations_router.post("/conversations", status_code=201)
async def studio_create_conversation(
    body: ConversationCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> ConversationOut:
    return await create_conversation(body, _studio_deps(deps, ctx.workspace_id), authz)


@conversations_router.post("/runs/{run_id}/human", status_code=202)
async def studio_post_run_decision(
    run_id: str, body: RunDecisionIn, ctx: WorkspaceDep, deps: DepsDep
) -> MessageAccepted:
    """Answer a run parked on an approval gate, from the run detail. The
    session context rides along so the audit row names the person who
    approved — the route is HANDLER_OWNED, so the sweep leaves it alone."""
    return await post_run_decision(run_id, body, _studio_deps(deps, ctx.workspace_id), ctx)


@conversations_router.post("/runs/{run_id}/cancel", status_code=202)
async def studio_cancel_run(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> MessageAccepted:
    """The run detail's Stop button — see `cancel_run` (v1.py) for the
    mechanism. The session context rides along for the audit row, same as
    `/human`; the route is HANDLER_OWNED so the sweep leaves it alone."""
    return await cancel_run(run_id, _studio_deps(deps, ctx.workspace_id), ctx)


@conversations_router.post("/conversations/{conversation_id}/message", status_code=202)
async def studio_post_conversation_message(
    conversation_id: str, body: MessageIn, ctx: WorkspaceDep, deps: DepsDep
) -> ConversationMessageAccepted:
    # The session context rides along so a message that starts a run audits
    # `run.trigger` under the real user (the route is HANDLER_OWNED — the
    # sweep skips it; a signal into a live run is not a trigger).
    return await post_conversation_message(
        conversation_id, body, _studio_deps(deps, ctx.workspace_id), ctx
    )


@conversations_router.post("/conversations/{conversation_id}/turns/{run_id}/retry", status_code=202)
async def studio_retry_conversation_turn(
    conversation_id: str, run_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> TurnRetryAccepted:
    """The chat's "Retry from where it failed". The
    session context rides along so the retry audits `run.trigger` under the
    real user, as a message does."""
    return await post_conversation_turn_retry(
        conversation_id, run_id, _studio_deps(deps, ctx.workspace_id), ctx
    )


#: Turns per page of the conversation view. Each costs one object-store
#: read for its answer, so a 200-turn chat costs at most this many per page.
CONVERSATION_PAGE = 20


#: The persisted events a transcript is read from. `token` is never persisted
#: (0056) and the answer is the run's output, so these two are all there is.
_TRANSCRIPT_EVENTS = ["human_message", "awaiting_human"]


def _user_entry(run_id: str, turn: int, row: Any) -> StudioTranscriptEntry:
    """A `human_message`. An approval verdict is published as a JSON object
    (`_publish_human_message`); a plain reply as its text."""
    content = str(row.payload.get("content") or "")
    decision: str | None = None
    if content.startswith("{"):
        with contextlib.suppress(ValueError):
            parsed = json.loads(content)
            if isinstance(parsed, dict) and "decision" in parsed:
                decision = str(parsed["decision"])
                content = str(parsed.get("message") or "")
    return StudioTranscriptEntry(
        run_id=run_id,
        turn=turn,
        kind="user",
        text=content,
        seq=row.seq,
        created_at=row.created_at,
        decision=decision,
    )


def _answer_payload(doc: Any) -> tuple[bool, Any]:
    """A crew turn's output item, if it has one: `{"answer": …}`, or a
    structured object."""
    try:
        return True, doc["main"][0]["json"]
    except (KeyError, IndexError, TypeError):
        return False, None


def _answer_text(payload: Any, schema: dict[str, Any] | None = None) -> str:
    """The chat text of a turn's output. A structured object reads as the
    live chat showed it: its prose field, else JSON."""
    if isinstance(payload, dict) and isinstance(payload.get("answer"), str):
        return str(payload["answer"])
    return answer_text(payload, schema)


async def _turn_answer_schema(
    deps: V1Deps, workspace_id: str, run: StudioRunOut
) -> dict[str, Any] | None:
    """The `output_schema` the turn answered with, from the definition it
    ran: its published version, or a draft chat's snapshot. None when it can
    no longer be read — `answer_text` then picks by length alone."""
    raw: Any = None
    if run.flow_version > 0:
        async with _tx(deps, workspace_id) as conn:
            raw = (
                await conn.execute(
                    text(
                        "SELECT definition FROM flow_versions"
                        " WHERE flow_id = :fid AND version = :ver AND workspace_id = :ws"
                    ),
                    {"fid": run.flow_id, "ver": run.flow_version, "ws": workspace_id},
                )
            ).scalar()
    elif deps.object_store is not None:
        raw = await deps.object_store.get_json(draft_definition_key(workspace_id, run.id))
    nodes = raw.get("nodes") if isinstance(raw, dict) else None
    for node in nodes if isinstance(nodes, list) else ():
        params = node.get("params") if isinstance(node, dict) else None
        if isinstance(params, dict) and params.get("output_schema"):
            with contextlib.suppress(TamtreeRunError):
                return output_schema(params["output_schema"])
    return None


async def _turn_ending(
    deps: V1Deps, workspace_id: str, run: StudioRunOut, row: Any
) -> StudioTranscriptEntry | None:
    """How a turn ended, as its transcript's last line: the answer from its
    output, the error a failed turn broke on, or a notice for a cancel.
    Nothing while the turn is still going — the page streams that one."""
    turn = run.turn or 0
    if run.status == "failed":
        message = (run.error or {}).get("message") or "This turn failed."
        return StudioTranscriptEntry(run_id=run.id, turn=turn, kind="error", text=str(message))
    if run.status == "cancelled":
        return StudioTranscriptEntry(run_id=run.id, turn=turn, kind="notice", text="Cancelled.")
    if run.status != "succeeded" or not row.output_ref or deps.object_store is None:
        return None
    found, payload = _answer_payload(await deps.object_store.get_json(str(row.output_ref)))
    if not found:
        return None
    structured = not (isinstance(payload, dict) and isinstance(payload.get("answer"), str))
    schema = await _turn_answer_schema(deps, workspace_id, run) if structured else None
    text_ = _answer_text(payload, schema)
    return StudioTranscriptEntry(
        run_id=run.id, turn=turn, kind="answer", text=text_, created_at=run.completed_at
    )


@conversations_router.get("/conversations/{conversation_id}")
async def get_studio_conversation(
    conversation_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    before_turn: int | None = None,
) -> StudioConversationOut:
    """One conversation as a transcript — the page a chat is read on,
    where `/runs/{id}` stays the page one turn is debugged on. `/v1` keeps its
    own `GET /v1/conversations/{id}`, untouched.

    The page is the newest `CONVERSATION_PAGE` turns before `before_turn`.
    Their events come from **one** `run_events` read (`run_id = ANY`), bounded
    below by the oldest turn's `created_at` for partition pruning; their
    answers are their outputs, read in parallel. The source is never the
    LangGraph thread: it lives on the ai-worker, where the API cannot read it.
    """
    conversation_id = _uuid_param(conversation_id, "conversation_id")
    if before_turn is not None and before_turn < 1:
        raise ApiError(422, "validation_error", "before_turn must be at least 1")
    async with _tx(deps, ctx.workspace_id) as conn:
        header = (
            await conn.execute(
                text(
                    "SELECT c.id, c.flow_id, f.name AS flow_name, c.created_at,"
                    " c.last_active_at, c.end_user_id, u.display_name AS end_user_name,"
                    " c.preview_untrusted"
                    " FROM conversations c JOIN flows f ON f.id = c.flow_id"
                    " LEFT JOIN end_users u ON u.id = c.end_user_id"
                    " WHERE c.id = :id AND c.workspace_id = :ws"
                ),
                {"id": conversation_id, "ws": ctx.workspace_id},
            )
        ).first()
        if header is None:
            raise ApiError(404, "not_found", f"conversation {conversation_id} not found")
        rollup = (await _conversation_rollups(conn, ctx.workspace_id, [conversation_id])).get(
            conversation_id
        )
        # Every turn's id, in order, is a short index scan even for a long
        # chat; slicing it here keeps `turn` the number the list shows.
        ids = [
            str(row.id)
            for row in (
                await conn.execute(
                    text(
                        "SELECT id FROM runs WHERE workspace_id = :ws"
                        " AND conversation_id = :id ORDER BY id"
                    ),
                    {"ws": ctx.workspace_id, "id": conversation_id},
                )
            ).all()
        ]
        end = len(ids) if before_turn is None else min(before_turn - 1, len(ids))
        start = max(0, end - CONVERSATION_PAGE)
        page_ids = ids[start:end]
        run_rows: Sequence[Any] = ()
        events: Sequence[Any] = ()
        if page_ids:
            run_rows = (
                await conn.execute(
                    text(
                        f"{_STUDIO_RUN_SELECT} WHERE r.workspace_id = :ws"
                        " AND r.id = ANY(CAST(:ids AS uuid[])) ORDER BY r.id"
                    ),
                    {"ws": ctx.workspace_id, "ids": page_ids},
                )
            ).all()
            floor = min(row.created_at for row in run_rows) - timedelta(days=1)
            events = (
                await conn.execute(
                    text(
                        "SELECT run_id, seq, event, created_at, payload FROM run_events"
                        " WHERE workspace_id = :ws AND run_id = ANY(CAST(:ids AS uuid[]))"
                        " AND event = ANY(:events) AND created_at >= :floor"
                        " ORDER BY run_id, seq"
                    ),
                    {
                        "ws": ctx.workspace_id,
                        "ids": page_ids,
                        "events": _TRANSCRIPT_EVENTS,
                        "floor": floor,
                    },
                )
            ).all()
    turns = [_studio_run_out(row) for row in run_rows]
    endings = await asyncio.gather(
        *(
            _turn_ending(deps, ctx.workspace_id, run, row)
            for run, row in zip(turns, run_rows, strict=True)
        )
    )
    by_run: dict[str, list[Any]] = {}
    for event in events:
        by_run.setdefault(str(event.run_id), []).append(event)
    transcript: list[StudioTranscriptEntry] = []
    trimmed: list[str] = []
    for run, ending in zip(turns, endings, strict=True):
        turn = run.turn or 0
        mine = by_run.get(run.id, [])
        # Routing publishes a `human_message` for every message, so a chat
        # turn with none has lost its events — not a turn nobody spoke in.
        if not any(event.event == "human_message" for event in mine):
            trimmed.append(run.id)
        for event in mine:
            if event.event == "human_message":
                transcript.append(_user_entry(run.id, turn, event))
            else:
                transcript.append(
                    StudioTranscriptEntry(
                        run_id=run.id,
                        turn=turn,
                        kind="question",
                        text=str(event.payload.get("prompt") or ""),
                        seq=event.seq,
                        created_at=event.created_at,
                        question_kind=event.payload.get("kind"),
                    )
                )
        if ending is not None:
            transcript.append(ending)
    return StudioConversationOut(
        conversation_id=conversation_id,
        flow_id=str(header.flow_id),
        flow_name=header.flow_name,
        created_at=header.created_at,
        last_active_at=header.last_active_at,
        end_user_id=str(header.end_user_id) if header.end_user_id else None,
        end_user_name=header.end_user_name or None,
        preview_untrusted=bool(header.preview_untrusted),
        turn_count=rollup.turns if rollup else 0,
        failed_turns=rollup.failed_turns if rollup else 0,
        total_cost_usd=float(rollup.total_cost_usd) if rollup else 0.0,
        tokens_in=int(rollup.tokens_in) if rollup else 0,
        tokens_out=int(rollup.tokens_out) if rollup else 0,
        pinned_steps=int(rollup.pinned_steps) if rollup else 0,
        metered_steps=int(rollup.metered_steps) if rollup else 0,
        unpriced_steps=int(rollup.unpriced_steps) if rollup else 0,
        step_count=int(rollup.step_count) if rollup else 0,
        duration_ms=int(rollup.duration_ms) if rollup else 0,
        turns=turns,
        transcript=transcript,
        trimmed_run_ids=trimmed,
        next_before_turn=start + 1 if start > 0 else None,
    )
