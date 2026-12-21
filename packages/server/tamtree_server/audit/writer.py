"""Governance audit writer — one append-only `audit_log` row
(migration 0024) per mandatory-affecting control-plane mutation, denied
attempts included.

The caller passes its own workspace-scoped connection: a `success` row
commits atomically with the mutation it records; a `denied` row is written
in its own short transaction *before* the 403/409 raises, so the row
survives the aborted request. Append-only means no update/delete surface
here — just the INSERT.
"""

import contextvars
import json
import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.hooks import WorkspaceContext

__all__ = ["KEY_AUDIT_EXTRAS", "current_surface", "record_audit"]

#: Tamtree MCP: who stands behind an API-key request, for its audit rows.
#: Set per request by the `/v1` key gate (`surface: "v1"`) and the `/v1/mcp`
#: mount (`surface: "mcp"`), with the key's `created_by`. `record_audit` adds
#: both to every row an `api_key:` principal writes — including rows written by
#: studio code the `/v1` twins delegate to — so a mutation an agent made over
#: MCP reads as exactly that, and names the person whose key it was.
KEY_AUDIT_EXTRAS: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "key_audit_extras", default=None
)


def current_surface() -> str:
    """`mcp` inside a `/v1/mcp` tool call, `v1` everywhere else."""
    extras = KEY_AUDIT_EXTRAS.get()
    return str(extras.get("surface", "v1")) if extras else "v1"


_INSERT = text(
    "INSERT INTO audit_log"
    " (workspace_id, actor_user_id, actor_role, action, target_type, target_id,"
    "  outcome, metadata)"
    " VALUES (:workspace_id, :actor_user_id, :actor_role, :action, :target_type,"
    "  :target_id, :outcome, CAST(:metadata AS jsonb))"
)


def _actor_user_id(principal: str) -> str | None:
    """`"user:{uuid}"` → the uuid; api-key/visitor principals → None."""
    kind, _, raw = principal.partition(":")
    if kind != "user":
        return None
    try:
        return str(uuid.UUID(raw))
    except ValueError:
        return None


async def record_audit(
    conn: AsyncConnection,
    ctx: WorkspaceContext,
    *,
    action: str,
    target_type: str,
    target_id: str | None = None,
    outcome: str = "success",
    metadata: dict[str, Any] | None = None,
) -> None:
    """Write one audit row inside the caller's transaction.

    `action` is a dotted verb (`policy.downgrade`, `guardrail.disable`);
    `outcome` is `success | denied` (the table CHECK rejects anything else).
    """
    # TODO: also fan out to registry.audit_sink() (external-sink seam,
    # tamtree_kernel.hooks.AuditSink) once the SIEM forwarder lands.
    actor_user_id = _actor_user_id(ctx.principal)
    payload = dict(metadata or {})
    if actor_user_id is None and ctx.principal:
        # Non-user actors (api keys, webhooks, system) have no users row —
        # keep the principal itself so the row stays attributable.
        payload.setdefault("principal", ctx.principal)
    extras = KEY_AUDIT_EXTRAS.get()
    if extras and ctx.principal.startswith("api_key:"):
        for key, value in extras.items():
            payload.setdefault(key, value)
    await conn.execute(
        _INSERT,
        {
            "workspace_id": ctx.workspace_id,
            "actor_user_id": actor_user_id,
            "actor_role": ctx.role,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "outcome": outcome,
            "metadata": json.dumps(payload),
        },
    )
