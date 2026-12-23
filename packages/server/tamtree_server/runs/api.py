"""Studio run views (`/api/runs…`, session auth): run lists, run detail, steps, events, outputs and
the live stream.
"""

import base64
import binascii
import json
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import (
    TERMINAL_STATUSES,
    ObjectStoreTenantError,
    WorkspaceObjectStore,
    draft_definition_key,
)
from tamtree_kernel import FlowDefinition

from tamtree_server.auth.authz import (
    AuthzDep,
)
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.run_order import by_run_id
from tamtree_server.db.sql_like import like_contains
from tamtree_server.guardrails.trust import TRUST_STATUSES
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.platform.keyset import (
    after_predicate,
    decode_numeric_cursor,
    encode_numeric_cursor,
    keyset,
)
from tamtree_server.platform.telemetry import run_trace_id_hex
from tamtree_server.runs.events import run_sse_frames
from tamtree_server.system_flows.runs import run_filter
from tamtree_server.v1.api import (
    DEFAULT_PAGE_LIMIT,
    EVENTS_DEFAULT_LIMIT,
    EVENTS_MAX_LIMIT,
    MAX_PAGE_LIMIT,
    ApiError,
    DepsDep,
    RunEventOut,
    RunOut,
    RunOutputOut,
    StepOut,
    V1Deps,
    _page_query,
    _run_out,
    read_run_events,
    read_run_output,
    run_list_predicates,
)
from tamtree_server.workspace_assets.api import _content_disposition

runs_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

logger = logging.getLogger(__name__)

_tx = workspace_tx


class StudioStepOut(StepOut):
    """A step as the run-detail timeline needs it.

    Extends the `/v1` `StepOut` rather than widening it: the public contract is
    frozen, and everything added here is studio chrome.

    Two of these fields are derived, because `run_steps` does not store what the
    UI wants:

    * **`started_at`/`finished_at`** — the table keeps `duration_ms` and no
      timestamps of its own (`record_step` writes the row once, after the step
      is over, so `updated_at` *is* the finish). The start is that finish minus
      the duration, and is `None` when the duration is — a bar whose width was
      never measured must not be drawn.
    * **`model`/`provider`** — read from `usage_ledger`, keyed by the same
      `(run_id, node_id)`. It is the only row that carries *both*: `run_steps`
      has a `model` column (written since the Router-poisoning fix; NULL on
      every row recorded before it) and no `provider` column at all. Reading
      the ledger for the pair keeps old runs rendering exactly as they did.

    Four more fields are what the run tree is built from. Each is optional, for
    one reason: a run recorded before they shipped has no value to give, and the
    tree must render it degraded rather than refuse to render it or invent a
    zero. `items_in`/`items_out` are `None` for *unmeasured* and `0` for a
    measured nothing, and the tree draws `—` and `0` differently.

    Note what is deliberately **not** here: a child-run id. A sub-flow, a
    crew-as-node and each loop pass share their parent's `run_id` and namespace
    their rows with a dot-terminated prefix (`RunInput.step_prefix`), so
    `node_id` on those rows is already the qualified path — `enrich.format`,
    `batch:3.send`. A whole run tree, nesting and all, therefore arrives in one
    response from this one endpoint; there is nothing to link out to and no
    second fetch to make.
    """

    tokens_in: int
    tokens_out: int
    #: `None` is *not priced* — the step spent tokens and no rung of the
    #: ladder could put a number on them. It is not the same as `0.0`, which
    #: now means a genuinely free call, and coercing the first to the
    #: second here is the bug this field exists to kill, one layer out.
    cost_usd: float | None
    #: Which rung priced it — `billed`, `listed`, `free`, `catalog`,
    #: `unpriced`, or `None` for a row written before. The UI renders a
    #: catalog price as `~$0.0134` and an unpriced one as `—`.
    cost_source: str | None
    model: str | None
    provider: str | None
    started_at: datetime | None
    finished_at: datetime | None
    iteration: int | None
    items_in: int | None
    items_out: int | None
    ports: dict[str, int] | None
    # The run's `$vars` at the end of this step, as a snapshot. Same
    # optionality rule as the counts above and for the same reason — `None` is
    # *never captured* (an earlier run, or a row still in its opening `running`
    # state) and `{}` is a measured "this flow declares no variables". The pane
    # renders those two differently, so the endpoint must not flatten them.
    variables: dict[str, Any] | None
    # (F): the step's captured stdout, in order — what a Code or App step
    # printed, which until now reached only the worker's log. Same optionality
    # rule as everything above: `None` is never captured (an earlier run, the
    # opening `running` state, or a node with no authored code to print), `[]`
    # is a measured nothing, and the pane renders those differently.
    logs: list[str] | None
    # 2.8.0: what the step found about its input — see `v1.StepOut.findings`.
    findings: list[dict[str, Any]] | None = None
    #: `executed`, or `pinned` when the step replayed pinned data and never
    #: ran — its zero cost then means "not re-run in this run", not "free".
    origin: str = "executed"
    #: A precompleted step's stand-in (`recorded`, `case`,
    #: `pinned`), the run a recording came from, and whether it was reused
    #: although the step or its input had changed. Studio-only, like `origin`.
    source: str | None = None
    source_run_id: str | None = None
    stale: bool = False


class StudioStepPage(BaseModel):
    items: list[StudioStepOut]


class RunEventPage(BaseModel):
    items: list[RunEventOut]
    next_after_seq: int | None


class RunEventPayloadOut(BaseModel):
    """The captured prompt and response behind one `llm_call` event —
    the ground truth when you are debugging why an agent said something
    strange. `truncated` marks a body that exceeded the capture size cap."""

    seq: int
    model: str
    provider: str
    truncated: bool
    messages: list[dict[str, Any]]
    completion: dict[str, Any]


class ErrorDetailsOut(BaseModel):
    """The operator's capture behind a failed run — the exact
    payload the tenant-facing banner replaced with a sentence and a reference.

    Served **only** where `TAMTREE_SHOW_ERROR_DETAILS` is set, and only then
    because the flag's documented meaning is "whoever can open this page is the
    operator". It is a separate model from `RunError` on purpose: nothing here
    is ever part of the run resource, it is a join the deployment opted into.
    """

    ref: str
    captured_at: datetime
    activity: str | None
    attempt: int
    exception_class: str
    #: The *raw* exception text — the sentence on the banner is not this.
    message: str
    traceback: str
    context: dict[str, Any]


class StudioRunOut(RunOut):
    """A run as the executions list sees it: `RunOut` plus the flow's name,
    how the run started, and how many steps have been recorded so far.

    The usage rollup is the run row's own (`record_run_status`, terminal
    transition): server truth, where a client-side sum drifts once steps page.
    It reads zero until the run ends; the header falls back to the step sum.
    """

    flow_name: str
    #: A run of a generated flow (Ask's): it has no editor to link to.
    generated_flow: bool = False
    # Redeclared from `RunOut` as *required*: `/v1` defaults them so earlier
    # clients keep parsing, while the studio has always been guaranteed them.
    trigger_type: str
    step_count: int
    tokens_in: int
    tokens_out: int
    total_cost_usd: float
    # The step cost counts (why a zero cost is zero) are on `RunOut`: an app
    # reading `total_cost_usd == 0` faces the same ambiguity the studio did.
    # The worst thing the guardrails did to this run. On the Studio
    # model, not `RunOut`: `/v1` is append-only ("/v1 is append-only, not
    # frozen"), so anything added there is a promise kept forever — and this
    # is guardrail-internals vocabulary that will still churn.
    trust_status: str
    # The run's OTel trace id, so a vendor deep link can be built
    # without the browser re-deriving sha256(run_id) — one implementation of
    # the id scheme, on the server that mints it. Studio-only on its own
    # merits: an OTel id is nothing a tenant's integration can act on.
    trace_id: str
    # Null everywhere but the run-detail read of a deployment that set
    # `TAMTREE_SHOW_ERROR_DETAILS`. The executions list never fills it — a
    # traceback per row is not triage, and the list is not where anyone reads
    # one. Never on `/v1`: it is a deployment-local debugging affordance, not
    # an integration surface.
    error_details: ErrorDetailsOut | None = None
    # Who stopped a cancelled run: a principal (`user:<id>`, an API key's)
    # or `budget` / `system` for the engine's own stops; null when nobody
    # did, and on runs from before it was recorded. Studio-only for now: `/v1`
    # is append-only, and the vocabulary may still change.
    stopped_by: str | None = None
    #: The person's display name when `stopped_by` is a user.
    stopped_by_name: str | None = None
    # The run this one replays earlier steps from, and how
    # (`step` / `from`, at `replay_step`). Studio-only: lineage vocabulary that
    # may still change, and `/v1` is append-only.
    replay_of_run_id: str | None = None
    replay_scope: str | None = None
    replay_step: str | None = None
    # Chat run grouping: a chat run is one *turn* of its conversation, and
    # `turn` is its 1-based position among **all** that conversation's runs —
    # never among the rows a filter left, or "Turn 3" would renumber whenever
    # someone filtered. A run, not a message: a turn parked on
    # `awaiting_human` takes several messages. Both null on a pipeline run.
    conversation_id: str | None = None
    turn: int | None = None


class StudioRunPage(BaseModel):
    items: list[StudioRunOut]
    next_cursor: str | None


class StudioConversationGroupOut(BaseModel):
    """A conversation's turns folded into one row of the grouped
    list. `matching_turns` is how many turns the list's filters
    matched — the conversation is listed when any one does — and equals
    `turns` when nothing is filtered. `latest` is the latest turn *overall*,
    not the latest match, so its status says how the chat stands now."""

    conversation_id: str
    flow_id: str
    flow_name: str
    turns: int
    matching_turns: int
    failed_turns: int
    first_at: datetime
    last_active_at: datetime
    latest: StudioRunOut
    # The chat's first message, cut to 120 characters: its name in the editor's
    # history picker. None when it has none kept as text (an offloaded payload,
    # or a chat from before `conversation_messages`).
    title: str | None = None
    # The widget visitor the chat belongs to; None for a chat started in the
    # editor (or over the API). The editor's history picker lists only those,
    # whichever version they ran on: a published crew's test chat runs on its
    # published version, not the draft.
    end_user_id: str | None = None
    total_cost_usd: float
    tokens_in: int
    tokens_out: int
    # Conversation debugging. Turns the guardrails acted on (any trust
    # status above `clean`), beside `failed_turns`.
    flagged_turns: int = 0
    # What the lead last said to the person in the latest turn (the `said`
    # think), cut to 120 characters. None while that turn is still going, when
    # it ended without a reply, or for a run from before.
    last_reply: str | None = None
    # Conversation debugging: turns whose newest rating (a builder's or an
    # end user's) is a thumb up (4 or 5) or down (1 or 2).
    rated_up: int = 0
    rated_down: int = 0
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


class StudioRunGroupItem(BaseModel):
    """One row of `GET /api/runs/grouped`: a run that belongs to no
    conversation (`kind = "run"`, `run` set) or a whole conversation
    (`kind = "conversation"`, `conversation` set)."""

    kind: Literal["run", "conversation"]
    run: StudioRunOut | None = None
    conversation: StudioConversationGroupOut | None = None


class StudioRunGroupPage(BaseModel):
    items: list[StudioRunGroupItem]
    next_cursor: str | None


class NodeOutputOut(BaseModel):
    """One node's persisted output: its items grouped by output port."""

    node_id: str
    output_ref: str | None
    ports: dict[str, list[dict[str, Any]]]
    # What the step sent (HTTP request, final LLM message
    # list, email, message), or in a dry run would have sent. Redacted by the
    # engine before it was stored; `None` for a step that reports nothing.
    sent: dict[str, Any] | None = None


class RunDefinitionOut(BaseModel):
    """**The workflow this run actually executed**, whatever it was published as.

    Two things can be true of a run: it came from an immutable `flow_versions`
    row (`flow_version > 0`), or it was a draft test-run whose definition was
    snapshotted into the object store at launch and recorded as `runs.input_ref`
    (`flow_version = 0` — see this module's docstring). Both are frozen records
    of what ran; only the first had a route.

    That gap was visible in the product. `/runs/:id` draws its run map from the
    version that ran, so it withheld the map for every draft test-run — the
    commonest kind of run there is while a workflow is being built — and the
    page said why only in a widget at the bottom of the details fold. The reader
    saw a section quietly change shape with nothing accounting for it.

    `source` is part of the contract rather than an implementation note: a
    caller that falls back to the live draft (as the frontend did for every
    draft run) is showing a workflow that may have been edited since, and it can
    only say so honestly if the server tells it which of the three it got.
    """

    #: `version` — an immutable published version. `snapshot` — the draft as it
    #: stood when this run launched, read from `input_ref`. Both are exact.
    source: Literal["version", "snapshot"]
    #: The published version number, or 0 for a draft test-run's snapshot.
    flow_version: int
    definition: FlowDefinition


_STUDIO_RUN_SELECT = (
    "SELECT r.id, r.flow_id, r.flow_version, r.status, r.error, r.trigger_type,"
    " r.created_at, r.started_at, r.completed_at, r.tokens_in, r.tokens_out,"
    " r.total_cost_usd, r.trust_status, r.output_ref, f.owner_kind IS NOT NULL AS generated_flow,"
    " CASE WHEN f.owner_kind IS NULL THEN f.name ELSE 'Ask' END AS flow_name,"
    " r.metadata, r.replay_of_run_id, r.replay_scope, r.replay_step, r.conversation_id,"
    # The run's place among all its conversation's runs, a range count on
    # `runs_workspace_conversation_idx`. The CASE keeps pipeline runs from
    # paying for it: a branch's subquery runs only when that branch is taken.
    " CASE WHEN r.conversation_id IS NULL THEN NULL ELSE"
    " (SELECT count(*) FROM runs t WHERE t.workspace_id = r.workspace_id"
    " AND t.conversation_id = r.conversation_id AND t.id <= r.id) END AS turn,"
    " COALESCE(r.end_user_id,"
    " (SELECT c.end_user_id FROM conversations c WHERE c.id = r.conversation_id))"
    " AS end_user_id,"
    # (decision 3): a crew run's steps are its step tree's rows, stored on
    # the run when it ends; any other run's are its `run_steps` rows.
    " COALESCE(r.crew_step_count, sc.step_count) AS step_count,"
    # Who stopped a cancelled run, and a person's name for the header. The
    # CASE keeps every other row from paying for the lookup.
    " r.stopped_by,"
    " CASE WHEN r.stopped_by ~ '^user:[0-9a-f-]{36}$' THEN"
    " (SELECT u.display_name FROM users u"
    " WHERE u.id = CAST(substring(r.stopped_by FROM 6) AS uuid)) END AS stopped_by_name,"
    " sc.pinned_steps, sc.metered_steps, sc.unpriced_steps"
    " FROM runs r JOIN flows f ON f.id = r.flow_id"
    # One pass over the run's steps for every count the list needs. The three
    # cost counts are what let a zero total say *why* it is zero — pinned,
    # nothing metered, or genuinely free — instead of always printing `free`.
    " CROSS JOIN LATERAL (SELECT count(*) AS step_count,"
    " count(*) FILTER (WHERE s.origin = 'pinned') AS pinned_steps,"
    " count(*) FILTER (WHERE s.cost_source IS NOT NULL) AS metered_steps,"
    " count(*) FILTER (WHERE s.cost_source = 'unpriced') AS unpriced_steps"
    " FROM run_steps s WHERE s.run_id = r.id) sc"
)


def _studio_run_out(row: Any) -> StudioRunOut:
    return StudioRunOut(
        # `_run_out` fills the usage rollup, `trigger_type`, `output_ref`,
        # the step cost counts, metadata and end user (batch B); only studio
        # chrome is added here.
        **_run_out(row).model_dump(),
        flow_name=row.flow_name,
        generated_flow=bool(getattr(row, "generated_flow", False)),
        step_count=row.step_count,
        trust_status=str(row.trust_status),
        trace_id=run_trace_id_hex(str(row.id)),
        replay_of_run_id=(
            str(row.replay_of_run_id) if getattr(row, "replay_of_run_id", None) else None
        ),
        replay_scope=getattr(row, "replay_scope", None),
        replay_step=getattr(row, "replay_step", None),
        conversation_id=str(row.conversation_id) if row.conversation_id else None,
        turn=row.turn,
        stopped_by=getattr(row, "stopped_by", None),
        stopped_by_name=getattr(row, "stopped_by_name", None),
    )


async def _fetch_run(conn: AsyncConnection, workspace_id: str, run_id: str) -> Any:
    row = (
        await conn.execute(
            text(f"{_STUDIO_RUN_SELECT} WHERE r.id = :id AND r.workspace_id = :ws"),
            {"id": run_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} not found")
    return row


# -- run progress ---------------------------------------------------------------

# Trace reads: a page the panel can render at once, and a ceiling that
# keeps one request from pulling a whole chatty crew run into memory.

_MAX_FILTER_DAYS = 3650


def _clamp_days(value: int, field: str) -> int:
    if value < 0:
        raise ApiError(422, "validation_error", f"{field} must not be negative")
    return min(value, _MAX_FILTER_DAYS)


def _studio_run_filters(
    alias: str,
    *,
    flow_id: str | None,
    status: str | None,
    trust_status: str | None,
    since: int | None,
    until: int | None,
) -> tuple[list[str], dict[str, Any]]:
    """The executions list's filters as predicates over `runs` (`alias` is
    its name in the caller's FROM), shared by the flat list and the grouped
    one so "only the failures" means the same rows in both. Each only narrows;
    the caller ANDs them with the workspace pin."""
    # `flow_id` and `status` are the predicates `/v1` shares.
    where, params = run_list_predicates(
        alias, flow_id=flow_id, statuses=status.split(",") if status is not None else []
    )
    if trust_status is not None:
        # Same comma-list shape as `status` — "show me every run the
        # guardrails acted on" is `blocked,escalated,regenerated,redacted,flagged`,
        # and an unknown rung is a 422 rather than a silently empty list.
        wanted_trust = [value.strip() for value in trust_status.split(",") if value.strip()]
        unknown_trust = sorted(set(wanted_trust) - TRUST_STATUSES)
        if unknown_trust:
            raise ApiError(
                422, "validation_error", f"unknown trust_status: {', '.join(unknown_trust)}"
            )
        if wanted_trust:
            where.append(f"{alias}.trust_status = ANY(CAST(:trust_statuses AS text[]))")
            params["trust_statuses"] = wanted_trust
    if since is not None:
        where.append(f"{alias}.created_at >= now() - make_interval(days => :since)")
        params["since"] = _clamp_days(since, "since")
    if until is not None:
        where.append(f"{alias}.created_at <= now() - make_interval(days => :until)")
        params["until"] = _clamp_days(until, "until")
    # (P2-b): a turn tried on the draft is scratch
    # work, found from its turn's inspector, never listed.
    where.append(f"{alias}.replay_scope IS DISTINCT FROM 'turn'")
    return where, params


# What the executions list can be ordered by. `started`
# is the run id (uuid7, so time order) for a run and `last_active_at` for a
# chat; the two figures are the ones the row shows, null where the row shows
# `—`. A run still going has no duration yet and has not totalled its cost.
_RUN_SORT_KEYS: dict[str, str | None] = {
    "started": None,
    "duration": (
        "CASE WHEN r.started_at IS NULL OR r.completed_at IS NULL THEN NULL ELSE"
        " (EXTRACT(EPOCH FROM (r.completed_at - r.started_at)) * 1000)::bigint END"
    ),
    "cost": ("CASE WHEN r.status IN ('queued', 'running') THEN NULL ELSE r.total_cost_usd END"),
}


#: No index serves an order by cost or duration, so those read a window of
#: `created_at` (on `runs_workspace_id_created_at_idx`) and sort it: this many
#: days when the caller names none.
SORT_WINDOW_DAYS = 30


def runs_page_sql(where: list[str], order: str, *, sort_key: str | None = None) -> str:
    """One page of the executions list: choose the page's run ids first, on
    `runs` alone, then build the full rows for just those.

    `_STUDIO_RUN_SELECT` carries a per-run step-count lateral and two
    correlated lookups. Applied to the filtered set before the limit, the
    planner evaluates them for every matching run of the workspace and only
    then sorts, so a busy workspace paid for its whole history on every poll
    whatever the index. The `MATERIALIZED` page keeps the expensive part to
    the rows actually returned, fetched by primary key (`= ANY(ARRAY(…))`, not
    `IN`, which the planner may turn into a hash join over the whole tenant).
    `order` is the ` ORDER BY … LIMIT …` tail; it applies to both halves so
    the page and its rows agree. With `sort_key` the select also returns that
    figure as `sort_key`, for a keyset cursor. `make perf-check` runs this
    statement."""
    select = _STUDIO_RUN_SELECT
    inner = "r.id"
    if sort_key is not None:
        select = select.replace("SELECT ", f"SELECT {sort_key} AS sort_key, ", 1)
        inner = f"r.id, {sort_key} AS sort_key"
    return (
        f"WITH page AS MATERIALIZED (SELECT {inner} FROM runs r"
        f" WHERE {' AND '.join(where)}{order})"
        f" {select} WHERE r.id = ANY(ARRAY(SELECT id FROM page)){order}"
    )


def _run_order(order: str) -> tuple[str, bool]:
    """`order` as `(key, descending)`: `-cost` is the most expensive first.
    An unknown key is a 422, never a silently unsorted list."""
    descending = order.startswith("-")
    key = order[1:] if descending else order
    if key not in _RUN_SORT_KEYS:
        allowed = ", ".join(f"{name}, -{name}" for name in _RUN_SORT_KEYS)
        raise ApiError(422, "validation_error", f"unknown order: {order} (one of {allowed})")
    return key, descending


@runs_router.get("/runs")
async def list_runs(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    flow_id: str | None = None,
    status: str | None = None,
    trust_status: str | None = None,
    since: int | None = None,
    until: int | None = None,
    conversation_id: str | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    order: str = "-started",
) -> StudioRunPage:
    """The executions list: the workspace's runs newest first (uuid7
    run ids are time-ordered), optionally narrowed.

    The filters are all `AND`ed and all narrowing — none of them can
    widen the query past the tenant, which stays pinned by `workspace_id` plus
    RLS. `status` is a comma list so "only the failures" is one request;
    an unknown value is a 422 rather than a silently unfiltered list.
    `trust_status` has the same shape over a different question —
    what the guardrails did to the run, which is independent of how it ended.

    `since`/`until` are **days ago**, bounding `created_at` — the column
    `runs_workspace_id_created_at_idx` is keyed on, so a date-ranged query
    stays on the index. (`runs` is not partitioned, so there is no pruning
    requirement here, unlike `run_events`.)

    `conversation_id` narrows to one conversation's
    turns, on `runs_workspace_conversation_idx`. Still newest first: the
    caller that wants a transcript order reverses one page, and the cursor
    stays the plain run id every other caller passes.

    `order` is `started`, `duration` or `cost`, `-`
    for largest first; `-started` is the default. A run with no figure (still
    going) sorts last either way. Ordering by `started` keeps the plain run-id
    cursor; the other two page on an opaque `(figure, id)` cursor, valid only
    with the `order` that made it. Without `since` they read the last
    `SORT_WINDOW_DAYS` days, since no index serves them.
    """
    sort_key, descending = _run_order(order)
    sort_sql = _RUN_SORT_KEYS[sort_key]
    if sort_sql is not None and since is None:
        since = SORT_WINDOW_DAYS
    if sort_sql is None:
        limit, cursor = _page_query(limit, cursor)
    else:
        limit = max(1, min(limit, MAX_PAGE_LIMIT))
    shared, params = _studio_run_filters(
        "r", flow_id=flow_id, status=status, trust_status=trust_status, since=since, until=until
    )
    scope, scope_params = run_filter(authz, "r.flow_id")
    where = ["r.workspace_id = :ws", scope, *shared]
    params |= {"ws": ctx.workspace_id, "limit": limit, **scope_params}
    if conversation_id is not None:
        where.append("r.conversation_id = :conversation_id")
        params["conversation_id"] = _uuid_param(conversation_id, "conversation_id")
    direction = "DESC" if descending else "ASC"
    if sort_sql is None:
        if cursor is not None:
            where.append(f"r.id {'<' if descending else '>'} :cursor")
            params["cursor"] = cursor
        async with _tx(deps, ctx.workspace_id) as conn:
            rows = (
                await conn.execute(
                    text(runs_page_sql(where, by_run_id(direction))),
                    params,
                )
            ).all()
        return StudioRunPage(
            items=[_studio_run_out(row) for row in rows],
            next_cursor=str(rows[-1].id) if len(rows) == limit else None,
        )
    ks = keyset(cursor, limit, key=sort_sql, row_id="r.id", descending=descending, numeric_key=True)
    # The figure rides along as `sort_key` so the cursor is the value the
    # database compared, not one recomputed in Python.
    if ks.where:
        where.append(ks.where.removeprefix(" AND "))
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(runs_page_sql(where, ks.order, sort_key=sort_sql)),
                params | ks.params,
            )
        ).all()
    page, next_cursor = ks.page(rows, "sort_key")
    return StudioRunPage(items=[_studio_run_out(row) for row in page], next_cursor=next_cursor)


def _uuid_param(value: str, field: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError as error:
        raise ApiError(422, "validation_error", f"invalid {field}") from error


# Chat run grouping: the grouped list's two streams, and the rank of each
# `kind` at an equal timestamp — the page is ordered `(ts, kind, id)` DESC, so
# at the same instant a run sorts above a conversation.
_GROUP_KINDS = ("conversation", "run")


def _encode_group_cursor(ts: datetime, kind: str, item_id: str) -> str:
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{kind}|{item_id}".encode()).decode()


def _decode_group_cursor(cursor: str) -> tuple[datetime, str, str]:
    """Opaque keyset cursor over the merged `(ts, kind, id)` order. All three:
    a run's `created_at` can equal a conversation's `last_active_at`."""
    try:
        stamp, kind, item_id = base64.urlsafe_b64decode(cursor.encode()).decode().split("|")
        if kind not in _GROUP_KINDS:
            raise ValueError(kind)
        return datetime.fromisoformat(stamp), kind, str(uuid.UUID(item_id))
    except (binascii.Error, UnicodeDecodeError, ValueError) as error:
        raise ApiError(422, "validation_error", "invalid cursor") from error


def _stream_after(
    kind: str,
    ts_col: str,
    id_col: str,
    cursor: tuple[datetime, str, str],
    *,
    descending: bool = True,
) -> str:
    """One stream's half of "after the cursor" in `(ts, kind, id)` order.
    `kind` is constant within a stream, so the triple collapses to a predicate
    on `(ts, id)` that its index can serve — a row comparison with a literal in
    the middle could not."""
    _, cursor_kind, _ = cursor
    op = "<" if descending else ">"
    if kind == cursor_kind:
        return f"({ts_col}, {id_col}) {op} (CAST(:c_ts AS timestamptz), CAST(:c_id AS uuid))"
    # At an equal ts this stream's rows come after the cursor's when its kind
    # is further along the order: below it descending, above it ascending.
    ties_after = (_GROUP_KINDS.index(kind) < _GROUP_KINDS.index(cursor_kind)) == descending
    return f"{ts_col} {op}{'=' if ties_after else ''} CAST(:c_ts AS timestamptz)"


# A conversation's figure under a cost or duration order is its total,
# the one its row shows (`_conversation_rollups` sums the same way).
_CONVERSATION_SORT_TOTALS = {
    "cost": "COALESCE(sum(r2.total_cost_usd), 0)",
    "duration": (
        "COALESCE(sum((EXTRACT(EPOCH FROM (r2.completed_at - r2.started_at)) * 1000)::bigint)"
        " FILTER (WHERE r2.started_at IS NOT NULL AND r2.completed_at IS NOT NULL), 0)"
    ),
}


async def _conversation_rollups(
    conn: AsyncConnection,
    workspace_id: str,
    conversation_ids: list[str],
    *,
    matched: str = "true",
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Each conversation's totals over its runs (and the header): turns,
    how many `matched` (a predicate over `r`), failed turns, the first turn,
    the usage rollup and the latest turn's id. One pass per conversation on
    `runs_workspace_conversation_idx`, only for the ids asked for. A
    conversation with no run is absent from the answer."""
    rows = (
        await conn.execute(
            text(
                "SELECT c.id, c.flow_id, f.name AS flow_name, c.created_at, c.last_active_at,"
                " c.end_user_id, agg.*, first_message.title, last_said.last_reply,"
                " rated.rated_up, rated.rated_down,"
                " turn_steps.step_count, cost_basis.pinned_steps, cost_basis.metered_steps,"
                " cost_basis.unpriced_steps"
                " FROM conversations c JOIN flows f ON f.id = c.flow_id"
                " CROSS JOIN LATERAL (SELECT count(*) AS turns,"
                f" count(*) FILTER (WHERE {matched}) AS matching_turns,"
                " count(*) FILTER (WHERE r.status = 'failed') AS failed_turns,"
                " count(*) FILTER (WHERE r.trust_status <> 'clean') AS flagged_turns,"
                " min(r.created_at) AS first_at,"
                " max(r.created_at) AS latest_at,"
                " COALESCE(sum(r.total_cost_usd), 0) AS total_cost_usd,"
                " COALESCE(sum(r.tokens_in), 0) AS tokens_in,"
                " COALESCE(sum(r.tokens_out), 0) AS tokens_out,"
                # The turns' wall clock, summed over the
                # finished ones — a turn still going adds its time when it ends,
                # the rule the cost above follows. Same span `runDurationMs` draws.
                " COALESCE(sum("
                "(EXTRACT(EPOCH FROM (r.completed_at - r.started_at)) * 1000)::bigint)"
                " FILTER (WHERE r.started_at IS NOT NULL AND r.completed_at IS NOT NULL), 0)"
                " AS duration_ms,"
                # No max(uuid) aggregate; uuid7 ids sort by time.
                " (array_agg(r.id ORDER BY r.id DESC))[1] AS latest_id"
                " FROM runs r WHERE r.workspace_id = c.workspace_id"
                " AND r.conversation_id = c.id) agg"
                # Its name: the first message said in it (UNIQUE (conversation_id, seq)).
                " LEFT JOIN LATERAL (SELECT left(m.payload->>'content', 120) AS title"
                " FROM conversation_messages m WHERE m.conversation_id = c.id"
                " AND m.kind = 'message' AND COALESCE(m.payload->>'content', '') <> ''"
                " ORDER BY m.seq LIMIT 1) first_message ON true"
                # The latest turn's last reply (the `said` think, the lead's
                # own). A run's events are written at or after the run, which is
                # the floor that prunes run_events' partitions.
                " LEFT JOIN LATERAL (SELECT left(e.payload->>'summary', 120) AS last_reply"
                " FROM run_events e WHERE e.workspace_id = c.workspace_id"
                " AND e.run_id = agg.latest_id AND e.created_at >= agg.latest_at"
                " AND e.event = 'think' AND e.member IS NULL"
                " AND e.payload->>'said' = 'true'"
                " ORDER BY e.seq DESC LIMIT 1) last_said ON true"
                # Each turn's newest rating, either source; append-only
                # feedback, so the newest row is the turn's thumb.
                " LEFT JOIN LATERAL (SELECT count(*) FILTER (WHERE latest.rating >= 4) AS rated_up,"
                " count(*) FILTER (WHERE latest.rating <= 2) AS rated_down"
                " FROM (SELECT DISTINCT ON (fb.run_id) fb.rating FROM feedback fb"
                " JOIN runs fr ON fr.id = fb.run_id"
                " WHERE fr.workspace_id = c.workspace_id AND fr.conversation_id = c.id"
                " ORDER BY fb.run_id, fb.created_at DESC, fb.id DESC) latest) rated ON true"
                # The step counts behind the total, over
                # every turn — the same three `_STUDIO_RUN_SELECT` gives one run —
                # so a zero can say "No spend" or "—" rather than always `free`.
                " CROSS JOIN LATERAL (SELECT count(*) AS step_count,"
                " count(*) FILTER (WHERE s.origin = 'pinned') AS pinned_steps,"
                " count(*) FILTER (WHERE s.cost_source IS NOT NULL) AS metered_steps,"
                " count(*) FILTER (WHERE s.cost_source = 'unpriced') AS unpriced_steps"
                " FROM runs sr JOIN run_steps s ON s.run_id = sr.id"
                " WHERE sr.workspace_id = c.workspace_id AND sr.conversation_id = c.id"
                " AND s.workspace_id = c.workspace_id) cost_basis"
                # Each turn's steps as its run row counts them (a crew's
                # stored tree count, else its rows), so the chat's total is the
                # sum of what its turns say.
                " CROSS JOIN LATERAL (SELECT COALESCE(SUM(COALESCE(sr.crew_step_count,"
                " (SELECT count(*) FROM run_steps s WHERE s.run_id = sr.id"
                " AND s.workspace_id = sr.workspace_id))), 0) AS step_count"
                " FROM runs sr WHERE sr.workspace_id = c.workspace_id"
                " AND sr.conversation_id = c.id) turn_steps"
                " WHERE c.workspace_id = :ws AND c.id = ANY(CAST(:ids AS uuid[]))"
                " AND agg.turns > 0"
            ),
            (params or {}) | {"ws": workspace_id, "ids": conversation_ids},
        )
    ).all()
    return {str(row.id): row for row in rows}


@runs_router.get("/runs/grouped")
async def list_runs_grouped(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    flow_id: str | None = None,
    status: str | None = None,
    trust_status: str | None = None,
    since: int | None = None,
    until: int | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    cursor: str | None = None,
    q: str | None = None,
    order: str = "-started",
) -> StudioRunGroupPage:
    """The executions list with each conversation's turns folded into one row.
    A separate route rather than a `group=` flag on
    `/api/runs`: one route answering two shapes would make its response
    model a union for every caller.

    **Two keyset streams, merged.** Runs with no conversation, newest
    `created_at` first, on `runs_workspace_id_created_at_idx`; and
    conversations with at least one matching run, newest `last_active_at`
    first, on `conversations_workspace_id_last_active_at_idx`. Each stream
    yields at most `limit` ids and the outer query keeps the top `limit` of
    both. `GROUP BY COALESCE(conversation_id, id)` would aggregate every run
    in the workspace before the `LIMIT`, with no index able to serve the sort.

    **Filters are the flat list's, and any turn matches.** A conversation
    is listed when one of its runs matches, and `matching_turns` counts those.
    A conversation created but never written to has no run and never appears.

    **Moving rows.** Routing bumps `last_active_at` on every message, so a
    chat written to while someone pages jumps above their cursor: it is out
    of their view until they refresh, and never shown twice.

    Totals, the turn counts and `latest` are computed only for the page's
    conversations, each a pass over its runs on
    `runs_workspace_conversation_idx`.

    **`q` searches what was said.** A
    conversation is listed when a person's message in it, or a reply the lead
    gave in any of its turns, contains `q` (case-insensitive; `%` and `_` are
    literal). A run outside any conversation has neither, so it is left out
    while searching. No index serves the match: each candidate conversation's
    messages and its runs' `said` events are scanned, which the other filters
    (`since` above all) keep small.

    **`order` is the flat list's.** `started` keeps the two indexed
    streams in either direction. `cost` and `duration` rank a run by its own
    figure and a conversation by its totals over every turn — what its row
    shows — so both streams are read whole within the window (`since`,
    `SORT_WINDOW_DAYS` when absent), merged, and paged on `(figure, kind, id)`.
    """
    limit = max(1, min(limit, MAX_PAGE_LIMIT))
    sort_key, descending = _run_order(order)
    sort_sql = _RUN_SORT_KEYS[sort_key]
    if sort_sql is not None and since is None:
        since = SORT_WINDOW_DAYS
    after = _decode_group_cursor(cursor) if cursor is not None and sort_sql is None else None
    filters, params = _studio_run_filters(
        "r", flow_id=flow_id, status=status, trust_status=trust_status, since=since, until=until
    )
    run_scope, scope_params = run_filter(authz, "r.flow_id")
    conversation_scope, _ = run_filter(authz, "c.flow_id")
    params |= {"ws": ctx.workspace_id, "limit": limit, **scope_params}
    run_where = ["r.workspace_id = :ws", "r.conversation_id IS NULL", run_scope, *filters]
    conversation_where = [
        "c.workspace_id = :ws",
        conversation_scope,
        "EXISTS (SELECT 1 FROM runs r WHERE r.workspace_id = c.workspace_id"
        f" AND r.conversation_id = c.id{''.join(f' AND {p}' for p in filters)})",
    ]
    if flow_id is not None:
        # The EXISTS already narrows to the flow; this lets the planner skip a
        # conversation of another flow without probing its runs.
        conversation_where.append("c.flow_id = :flow_id")
    needle = (q or "").strip()
    if needle:
        params["q"] = like_contains(needle)
        run_where.append("false")
        conversation_where.append(
            "(EXISTS (SELECT 1 FROM conversation_messages m WHERE m.conversation_id = c.id"
            " AND m.kind = 'message' AND m.payload->>'content' ILIKE :q)"
            " OR EXISTS (SELECT 1 FROM runs rq JOIN run_events e"
            " ON e.workspace_id = rq.workspace_id AND e.run_id = rq.id"
            " AND e.created_at >= rq.created_at"
            " WHERE rq.workspace_id = c.workspace_id AND rq.conversation_id = c.id"
            " AND e.event = 'think' AND e.member IS NULL AND e.payload->>'said' = 'true'"
            " AND e.payload->>'summary' ILIKE :q))"
        )
    direction = "DESC" if descending else "ASC"
    if after is not None:
        params |= {"c_ts": after[0], "c_id": after[2]}
        run_where.append(_stream_after("run", "r.created_at", "r.id", after, descending=descending))
        conversation_where.append(
            _stream_after("conversation", "c.last_active_at", "c.id", after, descending=descending)
        )
    if sort_sql is None:
        page_sql = (
            "SELECT ts, kind, id FROM ("
            " (SELECT r.created_at AS ts, 'run' AS kind, r.id FROM runs r"
            f" WHERE {' AND '.join(run_where)}"
            f" ORDER BY r.created_at {direction}, r.id {direction} LIMIT :limit)"
            " UNION ALL"
            " (SELECT c.last_active_at AS ts, 'conversation' AS kind, c.id"
            f" FROM conversations c WHERE {' AND '.join(conversation_where)}"
            f" ORDER BY c.last_active_at {direction}, c.id {direction} LIMIT :limit)"
            f") merged ORDER BY ts {direction}, kind {direction}, id {direction} LIMIT :limit"
        )
    else:
        merged_where = "true"
        if cursor is not None:
            number, (after_kind, after_id) = decode_numeric_cursor(cursor, parts=3)
            if after_kind not in _GROUP_KINDS:
                raise ApiError(422, "validation_error", "invalid cursor")
            params |= {"c_kind": after_kind, "c_id": _uuid_param(after_id, "cursor")}
            if number is not None:
                params["c_key"] = number
            merged_where = after_predicate(
                "sort_key",
                [("kind", ":c_kind"), ("id", "CAST(:c_id AS uuid)")],
                key_param="CAST(:c_key AS numeric)",
                key_is_null=number is None,
                descending=descending,
            )
        page_sql = (
            "SELECT sort_key, kind, id FROM ("
            f" SELECT {sort_sql} AS sort_key, 'run' AS kind, r.id FROM runs r"
            f" WHERE {' AND '.join(run_where)}"
            " UNION ALL"
            " SELECT totals.sort_key, 'conversation' AS kind, c.id FROM conversations c"
            f" CROSS JOIN LATERAL (SELECT {_CONVERSATION_SORT_TOTALS[sort_key]} AS sort_key"
            " FROM runs r2 WHERE r2.workspace_id = c.workspace_id"
            " AND r2.conversation_id = c.id) totals"
            f" WHERE {' AND '.join(conversation_where)}"
            f") merged WHERE {merged_where}"
            f" ORDER BY sort_key {direction} NULLS LAST, kind {direction}, id {direction}"
            " LIMIT :limit"
        )
    matched = " AND ".join(filters) or "true"
    async with _tx(deps, ctx.workspace_id) as conn:
        page = (await conn.execute(text(page_sql), params)).all()
        run_ids = [str(row.id) for row in page if row.kind == "run"]
        conversation_ids = [str(row.id) for row in page if row.kind == "conversation"]
        groups: dict[str, Any] = {}
        if conversation_ids:
            group_params = {
                k: v for k, v in params.items() if k not in ("c_ts", "c_id", "c_kind", "c_key")
            }
            groups = await _conversation_rollups(
                conn, ctx.workspace_id, conversation_ids, matched=matched, params=group_params
            )
        wanted = run_ids + [str(row.latest_id) for row in groups.values()]
        runs: dict[str, StudioRunOut] = {}
        if wanted:
            run_rows = (
                await conn.execute(
                    text(
                        f"{_STUDIO_RUN_SELECT} WHERE r.workspace_id = :ws"
                        " AND r.id = ANY(CAST(:ids AS uuid[]))"
                    ),
                    {"ws": ctx.workspace_id, "ids": wanted},
                )
            ).all()
            runs = {str(row.id): _studio_run_out(row) for row in run_rows}
    items: list[StudioRunGroupItem] = []
    for row in page:
        item_id = str(row.id)
        if row.kind == "run":
            items.append(StudioRunGroupItem(kind="run", run=runs[item_id]))
            continue
        group = groups[item_id]
        items.append(
            StudioRunGroupItem(
                kind="conversation",
                conversation=StudioConversationGroupOut(
                    conversation_id=item_id,
                    flow_id=str(group.flow_id),
                    flow_name=group.flow_name,
                    turns=group.turns,
                    matching_turns=group.matching_turns,
                    failed_turns=group.failed_turns,
                    first_at=group.first_at,
                    last_active_at=group.last_active_at,
                    latest=runs[str(group.latest_id)],
                    title=group.title,
                    end_user_id=str(group.end_user_id) if group.end_user_id else None,
                    total_cost_usd=float(group.total_cost_usd),
                    tokens_in=int(group.tokens_in),
                    tokens_out=int(group.tokens_out),
                    flagged_turns=int(group.flagged_turns),
                    last_reply=group.last_reply,
                    rated_up=int(group.rated_up or 0),
                    rated_down=int(group.rated_down or 0),
                    pinned_steps=int(group.pinned_steps),
                    metered_steps=int(group.metered_steps),
                    unpriced_steps=int(group.unpriced_steps),
                    step_count=int(group.step_count),
                    duration_ms=int(group.duration_ms),
                ),
            )
        )
    last = page[-1] if len(page) == limit else None
    next_cursor = None
    if last is not None:
        next_cursor = (
            _encode_group_cursor(last.ts, last.kind, str(last.id))
            if sort_sql is None
            else encode_numeric_cursor(last.sort_key, last.kind, str(last.id))
        )
    return StudioRunGroupPage(items=items, next_cursor=next_cursor)


@runs_router.get("/runs/{run_id}")
async def get_run(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioRunOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_run(conn, ctx.workspace_id, run_id)
    out = _studio_run_out(row)
    return out.model_copy(update={"error_details": await _error_details(deps, row)})


async def _error_details(deps: V1Deps, row: Any) -> ErrorDetailsOut | None:
    """The operator's capture, joined onto the run — or nothing at all.

    Read on a *second* connection, deliberately: `deps.db` is the tenant request
    role, which has no grant on `error_reports` and must keep none. The engine
    used here is the owner's, and it is only in `deps` when the deployment set
    the flag — so the guard below is one `is None`, not a policy every caller
    has to remember.

    Best-effort: an unreadable report must not turn a viewable failed run into a
    500. The banner is the contract; this is the operator's extra.
    """
    if deps.error_details_db is None or row.error is None:
        return None
    from tamtree_server.runs.error_store import PostgresErrorReportReader

    reader = PostgresErrorReportReader(deps.error_details_db)
    try:
        report = await reader.for_run(str(row.id), ref=row.error.get("ref"))
    except Exception as exc:  # deliberately broad — see the docstring
        logger.warning("error-details join failed for run %s: %s", row.id, exc)
        return None
    if report is None:
        return None
    return ErrorDetailsOut(
        ref=report.ref,
        captured_at=report.created_at,
        activity=report.activity,
        attempt=report.attempt,
        exception_class=report.exception_class,
        message=report.message,
        traceback=report.traceback,
        context=report.context,
    )


@runs_router.get("/runs/{run_id}/steps")
async def get_run_steps(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> StudioStepPage:
    """The run's steps with the usage and timings the timeline draws.

    The `usage_ledger` join is a LEFT one on purpose: only steps that spent
    tokens have a ledger row, and a Set node is still a step worth showing.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_run(conn, ctx.workspace_id, run_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT s.step_index, s.node_id, s.node_type, s.status, s.output_ref,"
                    " s.duration_ms, s.error, s.tokens_in, s.tokens_out, s.cost_usd,"
                    " s.cost_source,"
                    " s.iteration, s.items_in, s.items_out, s.ports, s.variables, s.logs,"
                    " s.findings, s.output_preview,"
                    " s.origin, s.source, s.source_run_id, s.stale,"
                    " s.updated_at AS finished_at, u.model, u.provider FROM run_steps s"
                    " LEFT JOIN usage_ledger u"
                    "   ON u.run_id = s.run_id AND u.node_id = s.node_id"
                    " WHERE s.run_id = :id AND s.workspace_id = :ws ORDER BY s.step_index"
                ),
                {"id": run_id, "ws": ctx.workspace_id},
            )
        ).all()
    return StudioStepPage(items=[_studio_step_out(row) for row in rows])


def _studio_step_out(row: Any) -> StudioStepOut:
    finished_at = row.finished_at
    duration_ms = row.duration_ms
    return StudioStepOut(
        step_index=row.step_index,
        node_id=row.node_id,
        node_type=row.node_type,
        status=row.status,
        output_ref=row.output_ref,
        duration_ms=duration_ms,
        error=row.error,
        tokens_in=int(row.tokens_in or 0),
        tokens_out=int(row.tokens_out or 0),
        # Not `or 0`: see `StudioStepOut.cost_usd`.
        cost_usd=None if row.cost_usd is None else float(row.cost_usd),
        cost_source=row.cost_source,
        model=row.model,
        provider=row.provider,
        iteration=row.iteration,
        # Passed through as-is, `None` included. Coercing an unmeasured
        # count to `0` here would be the one place that makes an earlier run
        # indistinguishable from a step that genuinely emitted nothing.
        items_in=row.items_in,
        items_out=row.items_out,
        ports=row.ports,
        variables=row.variables,
        logs=row.logs,
        findings=row.findings,
        output_preview=row.output_preview,
        origin=row.origin,
        source=row.source,
        source_run_id=str(row.source_run_id) if row.source_run_id is not None else None,
        stale=bool(row.stale),
        # Derived, not stored — see `StudioStepOut`. No duration, no window.
        started_at=(
            finished_at - timedelta(milliseconds=duration_ms)
            if finished_at is not None and duration_ms is not None
            else None
        ),
        finished_at=finished_at,
    )


@runs_router.get("/runs/{run_id}/events")
async def get_run_events(
    run_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    after_seq: int = 0,
    types: str | None = None,
    limit: int = EVENTS_DEFAULT_LIMIT,
) -> RunEventPage:
    """The run's persisted trace, in `seq` order. The query is shared
    with `/v1/runs/{id}/events` — see `v1.read_run_events`."""
    limit = max(1, min(limit, EVENTS_MAX_LIMIT))
    items = await read_run_events(
        _studio_deps(deps, ctx.workspace_id),
        run_id,
        after_seq=after_seq,
        types=types,
        limit=limit,
    )
    return RunEventPage(
        items=items,
        next_after_seq=items[-1].seq if len(items) == limit else None,
    )


@runs_router.get("/runs/{run_id}/events/{seq}/payload")
async def get_run_event_payload(
    run_id: str, seq: int, ctx: WorkspaceDep, deps: DepsDep
) -> RunEventPayloadOut:
    """The captured prompt and response behind one `llm_call` event —
    or the whole tool result behind an `observe` event whose summary was
    cut.

    Addressed by `(run_id, seq)` — never by a client-supplied object key. The
    stored event row is what resolves the key, so a caller cannot walk out of
    this run's prefix into another run's (or another tenant's) objects; RLS
    scopes the row lookup to the caller's workspace on top of that.

    Visibility equals step-output visibility: anyone who can read this
    run's outputs can read its prompts, which is exactly what turning capture
    on means for a workspace.
    """
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        run = await _fetch_run(conn, ctx.workspace_id, run_id)
        row = (
            await conn.execute(
                text(
                    "SELECT payload FROM run_events"
                    " WHERE run_id = :id AND workspace_id = :ws AND seq = :seq"
                    " AND created_at >= :floor"
                ),
                {
                    "id": run_id,
                    "ws": ctx.workspace_id,
                    "seq": seq,
                    "floor": run.created_at - timedelta(days=1),
                },
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} has no trace event {seq}")
    payload = row.payload if isinstance(row.payload, dict) else {}
    # Conversation debugging: an `observe` row's whole tool result, when
    # its summary was cut, is served here too — as one `tool` message.
    result_ref = payload.get("result_ref")
    ref = payload.get("payload_ref") or result_ref
    if not isinstance(ref, str) or not ref:
        raise ApiError(404, "not_found", f"trace event {seq} captured no payload")
    body = await deps.object_store.get_bytes(ref)
    if body is None:
        # Retention or a GDPR erase reclaimed the body while the slim event row
        # is still inside its own window — a gap, not an error.
        raise ApiError(404, "not_found", "the captured payload is no longer stored")
    document = json.loads(body)
    if ref == result_ref:
        return RunEventPayloadOut(
            seq=seq,
            model="",
            provider="",
            truncated=bool(document.get("truncated", False)),
            messages=[
                {
                    "role": "tool",
                    "tool_call_id": payload.get("call_id"),
                    "content": document.get("content", ""),
                }
            ],
            completion={},
        )
    return RunEventPayloadOut(
        seq=seq,
        model=str(payload.get("model") or ""),
        provider=str(payload.get("provider") or ""),
        truncated=bool(document.get("truncated", False)),
        messages=document.get("messages") or [],
        completion=document.get("completion") or {},
    )


@runs_router.get("/runs/{run_id}/approval-attachments/{binary_id}")
async def get_approval_attachment(
    run_id: str, binary_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> Response:
    """The bytes of one attachment an approval gate showed its reviewer.

    Addressed by `(run_id, binary_id)` and resolved through the run's own
    `awaiting_human` events — the same rule as `…/events/{seq}/payload`: the
    stored event names the key, never the client. A binary the gate did not
    list is a 404 even when it exists, so this route cannot become a way to
    fetch arbitrary run data; `WorkspaceObjectStore` refuses a key outside the
    caller's workspace on top of RLS scoping the event lookup.

    Every past gate of the run is searched, not just the latest, so a
    decision's audit row stays inspectable after the run has moved on.
    Attachment-only: `<video>`/`<audio>`/`<img>` ignore
    `Content-Disposition` and play inline; a navigation downloads.
    """
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        run = await _fetch_run(conn, ctx.workspace_id, run_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT payload FROM run_events"
                    " WHERE run_id = :id AND workspace_id = :ws AND event = 'awaiting_human'"
                    " AND created_at >= :floor ORDER BY seq DESC"
                ),
                {
                    "id": run_id,
                    "ws": ctx.workspace_id,
                    "floor": run.created_at - timedelta(days=1),
                },
            )
        ).all()
    entry = _listed_attachment([row.payload for row in rows], binary_id)
    if entry is None:
        raise ApiError(404, "not_found", f"run {run_id} showed no attachment {binary_id}")
    store = WorkspaceObjectStore(deps.object_store, ctx.workspace_id)
    try:
        stream = store.stream_bytes(str(entry["storage_key"])).__aiter__()
        first_chunk = await stream.__anext__()
    except (StopAsyncIteration, ObjectStoreTenantError):
        raise ApiError(404, "not_found", f"attachment {binary_id} has no stored content") from None

    async def _body() -> AsyncIterator[bytes]:
        yield first_chunk
        async for chunk in stream:
            yield chunk

    return StreamingResponse(
        _body(),
        media_type=str(entry.get("mime_type") or "application/octet-stream"),
        headers={
            "Content-Disposition": _content_disposition(
                str(entry.get("file_name") or entry.get("attachment") or binary_id)
            )
        },
    )


def _listed_attachment(payloads: list[Any], binary_id: str) -> dict[str, Any] | None:
    """The attachment entry with `binary_id` from any of the run's approval
    parks, or None. Accepts the stored event whether its detail sits under
    `payload` (the envelope) or at the top level."""
    for payload in payloads:
        if not isinstance(payload, dict):
            continue
        detail = payload.get("payload")
        detail = detail if isinstance(detail, dict) else payload
        for entry in detail.get("attachments") or []:
            if (
                isinstance(entry, dict)
                and entry.get("binary_id") == binary_id
                and isinstance(entry.get("storage_key"), str)
            ):
                return entry
    return None


@runs_router.get("/runs/{run_id}/nodes/{node_id}/output")
async def get_node_output(
    run_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> NodeOutputOut:
    """The output drawer's payload: the node's persisted `{port: [items]}`."""
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_run(conn, ctx.workspace_id, run_id)
        row = (
            await conn.execute(
                text(
                    "SELECT output_ref, sent FROM run_steps"
                    " WHERE run_id = :run AND workspace_id = :ws AND node_id = :node"
                ),
                {"run": run_id, "ws": ctx.workspace_id, "node": node_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"run {run_id} has no step for node {node_id}")
    ports: dict[str, list[dict[str, Any]]] = {}
    if row.output_ref:
        payload = await deps.object_store.get_json(str(row.output_ref))
        if isinstance(payload, dict):
            ports = payload
    return NodeOutputOut(
        node_id=node_id,
        output_ref=row.output_ref,
        ports=ports,
        sent=row.sent if isinstance(row.sent, dict) else None,
    )


@runs_router.get("/runs/{run_id}/definition")
async def get_run_definition(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> RunDefinitionOut:
    """The workflow this run executed — the published version, or the draft
    snapshot a test-run froze at launch.

    One route for both, because "which workflow did this run" is one question
    and the caller should not have to know that the answer lives in two places.
    The frontend asked it in two halves and could only answer one, so every
    draft test-run fell back to the *live* draft — a workflow that may have been
    edited a dozen times since — and the run map refused to draw rather than
    draw something that did not happen. It can now draw, because the thing that
    happened is available.

    A pre-snapshot draft run (no `input_ref`) is a 404: there is genuinely no
    record of what it ran, and saying so is the honest answer. Callers that want
    to approximate with the live draft can still do it, knowing that is what
    they are doing.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT flow_id, flow_version, input_ref FROM runs"
                    " WHERE id = :run AND workspace_id = :ws"
                ),
                {"run": run_id, "ws": ctx.workspace_id},
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")
        version = int(row.flow_version or 0)
        if version > 0:
            found = (
                await conn.execute(
                    text(
                        "SELECT definition FROM flow_versions"
                        " WHERE flow_id = :fid AND version = :ver AND workspace_id = :ws"
                    ),
                    {"fid": str(row.flow_id), "ver": version, "ws": ctx.workspace_id},
                )
            ).first()
            if found is None:
                # A pruned version. The run is still readable; its workflow is not.
                raise ApiError(
                    404, "not_found", f"run {run_id} ran version {version}, which is gone"
                )
            return RunDefinitionOut(
                source="version",
                flow_version=version,
                definition=FlowDefinition.model_validate(found.definition),
            )

    # A draft run: the snapshot staged at `draft_definition_key` before it
    # started, which is exactly what the worker executed — written there by
    # `create_test_run` (whose `input_ref` names it), by the eval gateway for a
    # draft eval case run (whose `input_ref` is its trigger input), and by a
    # Studio chat that starts a draft crew (which sets no `input_ref` at all).
    # So the key is the only test: gating on `input_ref` told every crew chat
    # run "can't be drawn" while its snapshot sat there. A pre-snapshot run has
    # no object at the key, and is still the 404 below. Read outside the
    # transaction — it is an object-store fetch, not a query.
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    payload = await deps.object_store.get_json(draft_definition_key(ctx.workspace_id, run_id))
    try:
        definition = FlowDefinition.model_validate(payload)
    except ValidationError:
        definition = None
    if definition is None:
        raise ApiError(404, "not_found", f"run {run_id} has no readable definition snapshot")
    return RunDefinitionOut(source="snapshot", flow_version=0, definition=definition)


@runs_router.get("/runs/{run_id}/output")
async def get_run_output(run_id: str, ctx: WorkspaceDep, deps: DepsDep) -> RunOutputOut:
    """The run detail's Output section: the run's own assembled output
    (`runs.output_ref`, populated on a `succeeded` terminal transition).
    Shared with `/v1/runs/{id}/output` — see `v1.read_run_output`."""
    return await read_run_output(_studio_deps(deps, ctx.workspace_id), run_id)


# -- SSE ------------------------------------------------------------------------


@runs_router.get("/runs/{run_id}/stream")
async def stream_run(run_id: str, request: Request, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Lifecycle stream as SSE. `Last-Event-ID` (header or `?after=`)
    replays from exactly that stream position; the stream ends after the
    terminal event. Finished runs whose stream has expired end after a short
    grace instead of hanging (fall back to `GET …/steps`)."""
    if deps.events is None:
        raise ApiError(500, "internal", "event stream is unavailable")
    async with _tx(deps, ctx.workspace_id) as conn:
        run = await _fetch_run(conn, ctx.workspace_id, run_id)
    last_event_id = request.headers.get("Last-Event-ID") or request.query_params.get("after")
    return StreamingResponse(
        run_sse_frames(
            deps.events,
            run_id,
            last_event_id=last_event_id,
            terminal_at_connect=str(run.status) in TERMINAL_STATUSES,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _studio_deps(deps: V1Deps, workspace_id: str) -> V1Deps:
    """Session workspace scopes studio calls; `/v1` stays bootstrap-fixed."""
    return replace(deps, workspace_id=workspace_id)
