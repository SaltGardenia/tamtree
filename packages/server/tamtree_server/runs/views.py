"""How a run and a parked approval read on `/v1`, without the router.

The models, the row builders and the SELECTs they read, split out of `v1` so
the worker's `HttpOutputDeliverer` can build the body `/v1` would show without
importing the `/v1` surface (and, through it, the MCP server and uvicorn). One
definition still serves both: a callback receiver gets exactly the item
`GET /v1/runs/{id}` and `GET /v1/approvals` return. `v1` re-exports every name,
and the OpenAPI schema is unchanged: it names models by class, not module.
"""

from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel

__all__ = [
    "APPROVAL_SELECT",
    "_RUN_SELECT",
    "ApprovalOut",
    "RunOut",
    "_approval_out",
    "_park_detail",
    "_park_str",
    "_run_out",
]


class RunOut(BaseModel):
    id: str
    flow_id: str
    flow_version: int
    status: str
    error: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    # ("/v1 is append-only"): the run's usage rollup and
    # output pointer. Additive and defaulted, so a client written against the
    # earlier shape parses unchanged. The rollup is written by
    # `record_run_status` on the terminal transition and reads **zero until the
    # run ends** — a partial number presented as a total is worse than a zero;
    # a live total is the sum of `GET …/steps`.
    tokens_in: int = 0
    tokens_out: int = 0
    total_cost_usd: float = 0.0
    #: How the run started — the `trigger_kind` enum (api, webhook, schedule,
    #: chat, manual, error, eval, …). Always set on a served run.
    trigger_type: str | None = None
    #: The run's assembled output (`GET …/output` reads it); null until a
    #: terminal transition wrote one, and on a run that produced none.
    output_ref: str | None = None
    #: Why `total_cost_usd` is what it is (metered-spend contract; on `/v1`
    #: since engine API batch B). A zero with `pinned_steps` replayed work paid
    #: for elsewhere; a zero with no `metered_steps` ran nothing that reports
    #: usage; `unpriced_steps` made calls nobody could price, so the total is a
    #: floor, not the bill. Unlike the rollup these count live.
    pinned_steps: int = 0
    metered_steps: int = 0
    unpriced_steps: int = 0
    #: The caller's own correlation keys, exactly as given at
    #: `POST /v1/flows/{id}/run` (null on a run started any other way).
    metadata: dict[str, str] | None = None
    #: The `end_users` row the run was started for — from an
    #: API caller's `end_user_ref`, or a chat run's conversation.
    end_user_id: str | None = None


def _run_out(row: Any) -> RunOut:
    return RunOut(
        id=str(row.id),
        flow_id=str(row.flow_id),
        flow_version=row.flow_version,
        status=row.status,
        error=row.error,
        created_at=row.created_at,
        started_at=row.started_at,
        completed_at=row.completed_at,
        tokens_in=int(row.tokens_in or 0),
        tokens_out=int(row.tokens_out or 0),
        total_cost_usd=float(row.total_cost_usd or 0),
        trigger_type=row.trigger_type,
        output_ref=str(row.output_ref) if row.output_ref else None,
        pinned_steps=row.pinned_steps,
        metered_steps=row.metered_steps,
        unpriced_steps=row.unpriced_steps,
        metadata=row.metadata,
        end_user_id=str(row.end_user_id) if row.end_user_id is not None else None,
    )


_RUN_SELECT = (
    "SELECT id, flow_id, flow_version, status, error, created_at, started_at, completed_at,"
    " tokens_in, tokens_out, total_cost_usd, trigger_type, output_ref,"
    " sc.pinned_steps, sc.metered_steps, sc.unpriced_steps,"
    " runs.metadata,"
    # A chat run's end user still hangs off its conversation; an API run
    # carries its own.
    " COALESCE(runs.end_user_id,"
    " (SELECT c.end_user_id FROM conversations c WHERE c.id = runs.conversation_id))"
    " AS end_user_id"
    " FROM runs"
    # The studio's one-pass step counts (`_STUDIO_RUN_SELECT`), minus its
    # chrome: why a zero cost is zero.
    " CROSS JOIN LATERAL (SELECT"
    " count(*) FILTER (WHERE s.origin = 'pinned') AS pinned_steps,"
    " count(*) FILTER (WHERE s.cost_source IS NOT NULL) AS metered_steps,"
    " count(*) FILTER (WHERE s.cost_source = 'unpriced') AS unpriced_steps"
    " FROM run_steps s WHERE s.run_id = runs.id) sc"
)


def _park_detail(stored: dict[str, Any]) -> dict[str, Any]:
    """The park's own detail from a persisted `awaiting_human` row. The row
    holds the whole event (`kind`, `prompt`, `ts`, …), so what the park said —
    `node_id`, `workflow_id`, `subject`, `pending_tool`, its deadline — is
    under `payload`. A flat dict is accepted too, for rows seeded that way."""
    detail = stored.get("payload")
    return detail if isinstance(detail, dict) else stored


class ApprovalOut(BaseModel):
    """One run waiting on a person: what it asks, where it
    asks it, and what silence will do. Read from the run's latest
    `awaiting_human` park. There is no approvals table, so the queue cannot
    drift from the runs it describes."""

    run_id: str
    flow_id: str
    flow_name: str
    #: The gate's node: what a decision names (`POST …/human` `node_id`).
    node_id: str | None
    #: `approval` (approve / reject) or `input` (a free-text reply).
    human_kind: str | None
    headline: str | None
    context: str | None
    #: What is being approved, in the reviewer's own words (a digest,
    #: an amount); the decision's audit row records it.
    subject: str | None
    #: The tool call awaiting sign-off, when an agent's gate parked the run.
    pending_tool: dict[str, Any] | None
    parked_at: datetime | None
    #: When silence decides. Null with `on_timeout` set: the gate waits
    #: forever. Both null: the park did not say (a crew gate, or one parked
    #: before the engine recorded its deadline).
    expires_at: datetime | None
    #: What silence will do: `approve` or `reject`. An inbox that hides which
    #: way silence falls is misleading, since a timeout is a decision.
    on_timeout: str | None
    metadata: dict[str, str] | None
    end_user_id: str | None
    #: Set on a chat run: its park is answered on the conversation
    #: (`POST /v1/conversations/{id}/message`), not on `…/human`.
    conversation_id: str | None


def _park_str(detail: dict[str, Any], key: str) -> str | None:
    value = detail.get(key)
    return value if isinstance(value, str) and value else None


def _approval_out(row: Any) -> ApprovalOut:
    stored = row.park if isinstance(row.park, dict) else {}
    detail = _park_detail(stored) if stored else {}
    timeout_s = detail.get("timeout_s")
    on_timeout = _park_str(detail, "on_timeout")
    expires_at = (
        row.parked_at + timedelta(seconds=float(timeout_s))
        if isinstance(timeout_s, int | float) and timeout_s > 0 and row.parked_at is not None
        else None
    )
    pending_tool = detail.get("pending_tool")
    return ApprovalOut(
        run_id=str(row.id),
        flow_id=str(row.flow_id),
        flow_name=row.flow_name,
        node_id=_park_str(detail, "node_id"),
        human_kind=_park_str(stored, "kind"),
        headline=_park_str(stored, "prompt"),
        context=_park_str(detail, "message"),
        subject=_park_str(detail, "subject"),
        pending_tool=pending_tool if isinstance(pending_tool, dict) else None,
        parked_at=row.parked_at,
        expires_at=expires_at,
        on_timeout=on_timeout,
        metadata=row.metadata,
        end_user_id=str(row.end_user_id) if row.end_user_id is not None else None,
        conversation_id=str(row.conversation_id) if row.conversation_id is not None else None,
    )


# The run plus its latest park. Shared by the inbox and the callback, so a
# receiver gets exactly the item `GET /v1/approvals` lists.
APPROVAL_SELECT = (
    "SELECT runs.id, runs.flow_id, f.name AS flow_name, runs.metadata,"
    " runs.conversation_id,"
    " COALESCE(runs.end_user_id,"
    " (SELECT c.end_user_id FROM conversations c"
    "  WHERE c.id = runs.conversation_id)) AS end_user_id,"
    " park.payload AS park, park.created_at AS parked_at"
    " FROM runs JOIN flows f ON f.id = runs.flow_id"
    # LEFT, so a parked run whose event is missing still shows: the queue must
    # be the same set `?status=awaiting_human` lists, never a subset of it.
    " LEFT JOIN LATERAL (SELECT e.payload, e.created_at FROM run_events e"
    "  WHERE e.run_id = runs.id AND e.event = 'awaiting_human'"
    "  ORDER BY e.seq DESC LIMIT 1) park ON true"
)
