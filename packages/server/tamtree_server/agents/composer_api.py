"""Workflow-composer surface: `/api/flows/{flow_id}/composer/*`.

Three routes — post a message, tail the turn's SSE stream, create the agents a
turn asked for as its change is applied — behind session auth and the studio
role matrix (`_EDITOR`: a composer turn produces a definition the client
applies to the draft, so it is an editing action).

A composer turn is deliberately *not* a run. It writes no `runs` row,
takes no concurrency slot, and appears in no run history: it is an editing
session that happens to be driven by an agent. That leaves the SSE route with
nothing to join against when it must decide who may tail `turn_id`, which is
what the Redis workspace claim (`events.claim`/`events.owner`) is for.

The definition, transcript and grounding listings never pass through Temporal
history — the message route parks them in the object store under the turn id
and hands the workflow coordinates only (refs-not-payloads).
"""

from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import FlowDefinition
from tamtree_kernel.ids import uuid7

from tamtree_server.agents.crew_member_agents import materialize_new_agents
from tamtree_server.auth.authz import AuthzDep
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.runs.events import run_sse_frames
from tamtree_server.v1.api import ApiError, DepsDep, check_budget

__all__ = ["COMPOSER_INPUT_KEY", "composer_router"]

composer_router = APIRouter(prefix="/api/flows", dependencies=[Depends(require_workspace)])

#: Where the turn's snapshot + context is parked for the worker. The *format
#: string* is the contract with `tamtree_ai.composer.runner` (rule 1
#: makes the two packages siblings — neither may import the other).
COMPOSER_INPUT_KEY = "ws/{workspace_id}/composer/{turn_id}/input.json"

#: Cap on the workspace listings embedded as grounding. Enough for the agent to
#: reference what exists; past this the catalog stops being worth its tokens.
_MAX_FLOWS = 50
_MAX_AGENTS = 50

#: Hard ceiling on one turn, matching `models_api`'s `TestConnectionWorkflow`
#: precedent. Comfortably above the activity's own 10-minute `start_to_close`
#: plus the housekeeping activity behind it, so it never truncates a turn that
#: is genuinely working — it exists for the turn that is *not*: a workflow
#: started onto a task queue nobody polls sits in `WorkflowTaskScheduled`
#: forever, and without this it stays there for days.
_COMPOSER_EXECUTION_TIMEOUT = timedelta(minutes=12)

#: Whole-request cap. The field-level caps bound the message and the transcript,
#: but `definition` is a whole flow and has no natural limit of its own — a
#: pathological draft (thousands of nodes, kilobytes of pinned data) would
#: otherwise be buffered and parsed before anything could object.
_MAX_BODY_BYTES = 1024 * 1024


def _check_body_size(request: Request) -> None:
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > _MAX_BODY_BYTES:
        raise ApiError(
            413,
            "payload_too_large",
            f"the request is too large (the limit is {_MAX_BODY_BYTES} bytes)",
        )


class ComposerChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=16_000)


class ComposerMessageIn(BaseModel):
    """One composer message plus the editor state it was sent against.

    `definition` is the client's *draft* as it stands, parsed but deliberately
    not `validate_flow`'d: a draft mid-edit legitimately carries advisory gaps
    (an unconnected credential, a param the user has not filled in yet), and
    refusing to compose against one would make the panel useless exactly when
    it is most wanted. The structural rules are enforced per edit by
    `ComposerDraft` on the worker instead.

    **Context.** `context_node_ids` names the steps this turn is about —
    what the panel's chips say out loud. `selected_node_id` is the one-node
    shorthand that predates it and is kept because a generated client already
    ships it; `context()` normalizes the two into one list before anything
    downstream reads them, so the worker only ever sees a single concept.
    """

    content: str = Field(min_length=1, max_length=8_000)
    definition: FlowDefinition
    messages: list[ComposerChatTurn] = Field(default_factory=list, max_length=20)
    selected_node_id: str | None = None
    #: Capped rather than unbounded: each context step costs the prompt its
    #: params, its neighbours and a pinned sample, and a picker pointed at a
    #: fifty-step flow would otherwise spend the whole context window saying
    #: "the edit is about everything", which is what `Whole flow` already says.
    context_node_ids: list[str] = Field(default_factory=list, max_length=20)
    model_profile_id: str | None = None  # None → the workspace default profile

    def context(self) -> list[str]:
        """The steps this turn is about, de-duplicated and order-preserving.

        Explicit chips win. `selected_node_id` fills in only when there are
        none, so a client that sends both does not get its selection appended
        to a context the user curated by hand."""
        ids = self.context_node_ids or ([self.selected_node_id] if self.selected_node_id else [])
        return list(dict.fromkeys(ids))


class ComposerTurnAccepted(BaseModel):
    turn_id: str


class ComposerAgentsIn(BaseModel):
    """A turn's proposed definition, about to be applied."""

    definition: FlowDefinition


class ComposerAgentsOut(BaseModel):
    """The same definition with every `new_agent` record replaced by the
    `agent_id` of the agent created for it."""

    definition: FlowDefinition
    agent_ids: list[str]


async def _resolve_profile_name(
    conn: AsyncConnection, workspace_id: str, profile_id: str | None
) -> str:
    """The model profile this turn runs on, by *name* — which is what the
    worker's `ProfileSource` resolves against.

    An explicit id must exist (404). Otherwise the Composer collection's head —
    the workspace's stated answer to "which model composes" — and failing that
    the workspace default, and failing *that* any profile: a workspace with
    exactly one profile has usually never marked it default, and failing there
    would be pedantry. Zero profiles is the one real error, and it gets its own
    code so the panel can say something actionable instead of "something went
    wrong"."""
    if profile_id is not None:
        row = (
            await conn.execute(
                text("SELECT name FROM model_profiles WHERE id = :id AND workspace_id = :ws"),
                {"id": profile_id, "ws": workspace_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"model profile {profile_id} not found")
        return str(row.name)
    row = (
        await conn.execute(
            text(
                "SELECT p.name FROM model_collections c"
                " JOIN model_collection_members m ON m.collection_id = c.id"
                " JOIN model_profiles p ON p.id = m.profile_id"
                " WHERE c.workspace_id = :ws AND c.builtin = 'composer'"
                " ORDER BY m.position LIMIT 1"
            ),
            {"ws": workspace_id},
        )
    ).first()
    if row is not None:
        return str(row.name)
    row = (
        await conn.execute(
            text(
                "SELECT name FROM model_profiles WHERE workspace_id = :ws"
                " ORDER BY is_default DESC, name LIMIT 1"
            ),
            {"ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(409, "no_model_profiles", "Add a model profile to use the Composer.")
    return str(row.name)


async def _grounding(conn: AsyncConnection, workspace_id: str, flow_id: str) -> dict[str, Any]:
    """The workspace listings the agent needs to reference things it cannot
    invent — agent ids, model profile names, other flows to hand off to.

    Listed here rather than on the worker because these are plain tenant rows
    behind RLS, and the worker would need a second DB seam to read them. Kept
    deliberately thin (`instructions` is trimmed to its first line prompt-side)
    — the whole point of the grounding budget is that the catalog costs
    one line per entry."""
    agents = (
        await conn.execute(
            text(
                "SELECT a.id, a.name, COALESCE(v.instructions, '') AS instructions"
                " FROM agents a LEFT JOIN agent_versions v ON v.id = a.active_version_id"
                " WHERE a.workspace_id = :ws ORDER BY a.name LIMIT :limit"
            ),
            {"ws": workspace_id, "limit": _MAX_AGENTS},
        )
    ).all()
    profiles = (
        await conn.execute(
            text(
                "SELECT name, provider, model FROM model_profiles"
                " WHERE workspace_id = :ws ORDER BY is_default DESC, name"
            ),
            {"ws": workspace_id},
        )
    ).all()
    # The flow being composed is excluded: it is already the working copy, and
    # offering it as an error-flow target would invite a self-reference.
    flows = (
        await conn.execute(
            text(
                "SELECT id, name, flow_type FROM flows"
                " WHERE workspace_id = :ws AND id <> :flow_id ORDER BY updated_at DESC LIMIT :limit"
            ),
            {"ws": workspace_id, "flow_id": flow_id, "limit": _MAX_FLOWS},
        )
    ).all()
    return {
        "agents": [
            {"id": str(row.id), "name": row.name, "instructions": row.instructions}
            for row in agents
        ],
        "model_profiles": [
            {"name": row.name, "provider": row.provider, "model": row.model} for row in profiles
        ],
        "flows": [
            {"id": str(row.id), "name": row.name, "flow_type": row.flow_type} for row in flows
        ],
    }


@composer_router.post(
    "/{flow_id}/composer/message", status_code=202, dependencies=[Depends(_check_body_size)]
)
async def post_composer_message(
    flow_id: str, body: ComposerMessageIn, ctx: WorkspaceDep, deps: DepsDep
) -> ComposerTurnAccepted:
    """Start one composer turn. Returns 202 immediately — the panel follows on
    `GET …/composer/turns/{turn_id}/stream`.

    Everything that can be rejected cheaply — including a missing Temporal
    client — is rejected before the object-store write and the claim, so a
    refused turn leaves nothing behind. Only a Temporal *outage* (`RPCError`,
    below) can strand an input document, and that is a real incident rather
    than a routine rejection."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    if deps.events is None:
        raise ApiError(500, "internal", "event stream is unavailable")
    if deps.temporal_system is None:
        raise ApiError(503, "unavailable", "the composer is unavailable — is a worker running?")

    turn_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = (
            await conn.execute(
                text("SELECT id, flow_type FROM flows WHERE id = :id AND workspace_id = :ws"),
                {"id": flow_id, "ws": ctx.workspace_id},
            )
        ).first()
        if flow is None:
            raise ApiError(404, "not_found", f"flow {flow_id} not found")
        profile_name = await _resolve_profile_name(conn, ctx.workspace_id, body.model_profile_id)
        await check_budget(conn, ctx.workspace_id)
        grounding = await _grounding(conn, ctx.workspace_id, flow_id)

    document: dict[str, Any] = {
        "content": body.content,
        "definition": body.definition.model_dump(mode="json"),
        "messages": [turn.model_dump(mode="json") for turn in body.messages],
        # One key, already normalized — the worker never sees the two spellings.
        "context_node_ids": body.context(),
        "model_profile_name": profile_name,
        "flow_type": flow.flow_type,
        **grounding,
    }
    await deps.object_store.put_json(
        COMPOSER_INPUT_KEY.format(workspace_id=ctx.workspace_id, turn_id=turn_id), document
    )
    # Claim *before* the workflow starts: the stream must never be readable in
    # the window between the first event and the claim landing.
    await deps.events.claim(turn_id, ctx.workspace_id)

    from tamtree_engine.models import ComposerTurnInput
    from tamtree_engine.runtime import TQ_CREW
    from tamtree_engine.workflows.jobs import ComposerWorkflow
    from temporalio.service import RPCError

    try:
        await deps.temporal_system.start_workflow(
            ComposerWorkflow.run,
            ComposerTurnInput(turn_id=turn_id, workspace_id=ctx.workspace_id, flow_id=flow_id),
            id=f"composer-{turn_id}",
            task_queue=TQ_CREW,
            execution_timeout=_COMPOSER_EXECUTION_TIMEOUT,
        )
    except RPCError as error:
        raise ApiError(
            503, "unavailable", "the composer is unavailable — is a worker running?"
        ) from error
    return ComposerTurnAccepted(turn_id=turn_id)


@composer_router.post("/{flow_id}/composer/agents", dependencies=[Depends(_check_body_size)])
async def create_composer_agents(
    flow_id: str, body: ComposerAgentsIn, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> ComposerAgentsOut:
    """Create the agents a composer turn asked for, as its change is applied.
    The worker can't write rows, so the turn leaves a `new_agent`
    record where an `agent_id` belongs; the editor sends the proposal here on
    Apply and puts the returned definition on the canvas. A discarded proposal
    never gets here, so it leaves no agent behind. The draft itself isn't
    written: the editor saves it the usual way.

    Agents are shared, so creating them needs `write:agents` on the
    workspace, beyond the route's `draft:flows` on the flow (authz). Every
    fixed role that drafts flows holds it."""
    authz.require("write:agents")
    definition = body.definition.model_dump(mode="json", by_alias=True)
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = (
            await conn.execute(
                text("SELECT name FROM flows WHERE id = :id AND workspace_id = :ws"),
                {"id": flow_id, "ws": ctx.workspace_id},
            )
        ).first()
        if flow is None:
            raise ApiError(404, "not_found", f"flow {flow_id} not found")
        agent_ids = await materialize_new_agents(conn, ctx.workspace_id, definition, flow.name)
    return ComposerAgentsOut(
        definition=FlowDefinition.model_validate(definition), agent_ids=agent_ids
    )


@composer_router.get("/{flow_id}/composer/turns/{turn_id}/stream")
async def stream_composer_turn(
    flow_id: str, turn_id: str, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> Response:
    """The turn's stream as SSE: `act`/`flow_edit` as the agent edits,
    then `composer_done` carrying the finished definition, then the terminal
    `run_complete` (or `run_failed`).

    `Last-Event-ID` (header or `?after=`) replays from exactly that position —
    which is why `flow_edit` rides the replayable Stream rather than the token
    channel (phase 1): a reconnect must be able to reconstruct the whole
    edit sequence, not just whatever arrived after it.

    `terminal_at_connect=False` unconditionally: a turn has no status row to
    consult, and one that has already finished ends on its replayed terminal
    event anyway (or on the grace timer if its stream has expired)."""
    if deps.events is None:
        raise ApiError(500, "internal", "event stream is unavailable")
    # Both guards 404 rather than 403 — an id from another workspace must not
    # be distinguishable from one that never existed.
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text("SELECT 1 FROM flows WHERE id = :id AND workspace_id = :ws"),
                {"id": flow_id, "ws": ctx.workspace_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"flow {flow_id} not found")
    if await deps.events.owner(turn_id) != ctx.workspace_id:
        raise ApiError(404, "not_found", f"composer turn {turn_id} not found")

    last_event_id = request.headers.get("Last-Event-ID") or request.query_params.get("after")
    return StreamingResponse(
        run_sse_frames(
            deps.events, turn_id, last_event_id=last_event_id, terminal_at_connect=False
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
