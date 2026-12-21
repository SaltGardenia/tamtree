"""Workspace egress-policy admin surface for Code nodes.

The bound that `code_egress.py` enforces has existed for a while, but nothing let
an admin *set* it — the row had to be written by hand. This is that surface:
read the current policy, tighten it, or clear it back to unrestricted.

Admin-only (the authz matrix gates every route at `_ADMIN`): the policy is a
security control, so widening it — turning `full` back on, or dropping a host
bound — must be an owner/admin act, and every change is audited.

Writes go through the app control-plane connection (`deps.db`), which owns the
table (migration 0046); the engine role only reads it, so a worker
enforces the same bound the editor enforced at save time.
"""

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from tamtree_kernel.egress_hosts import non_public_host_reason

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["code_egress_router"]

code_egress_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

#: A single hostname can't be longer than this (RFC 1035), and a sane allowlist
#: is short; the caps stop an oversized payload becoming a stored policy.
_MAX_HOST_LEN = 253
_MAX_HOSTS = 100


def _principal_user_id(principal: str) -> str | None:
    """The acting user's id when the principal is a user, else None (an API key
    or visitor). `updated_by` is nullable precisely for the non-user case."""
    return principal[len("user:") :] if principal.startswith("user:") else None


def _clean_hosts(raw: list[str]) -> list[str]:
    """Normalise an allowlist the same way a node's own hosts are normalised, so
    a host the policy permits is written in the exact form the enforcement
    compares against. Reuses the node helper rather than a second parser."""
    # server → nodes is allowed by the layer contract; studio.py imports the
    # same helper for exactly this reason (one normalisation, two call sites).
    from tamtree_nodes.code import build_hosts

    try:
        hosts = build_hosts(raw)
    except ValueError as error:
        raise ApiError(422, "validation_error", str(error)) from error
    for host in hosts:
        if len(host) > _MAX_HOST_LEN or " " in host or "*" in host:
            # A wildcard would read as "trust `*.example.com`", but the bound is
            # already a suffix match — listing `example.com` covers subdomains.
            raise ApiError(
                422,
                "validation_error",
                f"{host!r} is not a plain hostname — list a domain like 'api.example.com'.",
            )
        # The list is rendered into the shared gateway, which sits in the
        # control-plane namespace, so a name that only means something inside
        # our network would make that gateway a proxy onto it.
        reason = non_public_host_reason(host)
        if reason is not None:
            raise ApiError(
                422,
                "validation_error",
                f"{host!r} is {reason}. Only public websites can be allowed.",
            )
    if len(hosts) > _MAX_HOSTS:
        raise ApiError(422, "validation_error", f"list at most {_MAX_HOSTS} websites.")
    return hosts


class EgressPolicyBody(BaseModel):
    allowed_hosts: list[str] = []
    allow_full: bool = True


class EgressPolicyOut(BaseModel):
    #: False when no row exists — the pre-policy default, where any host may be
    #: listed and `full` is available. The UI shows this as "not restricted yet".
    restricted: bool
    allowed_hosts: list[str]
    allow_full: bool
    updated_at: datetime | None = None
    updated_by: str | None = None


@code_egress_router.get("/code-egress-policy")
async def get_code_egress_policy(ctx: WorkspaceDep, deps: DepsDep) -> EgressPolicyOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT allowed_hosts, allow_full, updated_at, updated_by"
                    " FROM code_egress_policies"
                )
            )
        ).first()
    if row is None:
        return EgressPolicyOut(restricted=False, allowed_hosts=[], allow_full=True)
    return EgressPolicyOut(
        restricted=True,
        allowed_hosts=list(row.allowed_hosts or []),
        allow_full=bool(row.allow_full),
        updated_at=row.updated_at,
        updated_by=str(row.updated_by) if row.updated_by else None,
    )


@code_egress_router.put("/code-egress-policy")
async def set_code_egress_policy(
    body: EgressPolicyBody, ctx: WorkspaceDep, deps: DepsDep
) -> EgressPolicyOut:
    """Set the workspace bound. Upsert: one row per workspace, always replaced
    whole so the stored policy is exactly what the admin last confirmed."""
    hosts = _clean_hosts(body.allowed_hosts)
    updated_by = _principal_user_id(ctx.principal)
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO code_egress_policies"
                " (workspace_id, allowed_hosts, allow_full, updated_by, updated_at)"
                " VALUES (:ws, :hosts, :full, :by, now())"
                " ON CONFLICT (workspace_id) DO UPDATE SET"
                " allowed_hosts = EXCLUDED.allowed_hosts,"
                " allow_full = EXCLUDED.allow_full,"
                " updated_by = EXCLUDED.updated_by,"
                " updated_at = now()"
            ),
            {"ws": ctx.workspace_id, "hosts": hosts, "full": body.allow_full, "by": updated_by},
        )
        await record_audit(
            conn,
            ctx,
            action="code.egress_policy_changed",
            target_type="workspace",
            target_id=ctx.workspace_id,
            metadata={"allowed_hosts": hosts, "allow_full": body.allow_full},
        )
    return EgressPolicyOut(
        restricted=True, allowed_hosts=hosts, allow_full=body.allow_full, updated_by=updated_by
    )


@code_egress_router.delete("/code-egress-policy", status_code=204)
async def clear_code_egress_policy(ctx: WorkspaceDep, deps: DepsDep) -> None:
    """Remove the bound entirely — back to the pre-policy default. Widening, so
    admin-only and audited like any other loosening of the control."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(text("DELETE FROM code_egress_policies"))
        await record_audit(
            conn,
            ctx,
            action="code.egress_policy_cleared",
            target_type="workspace",
            target_id=ctx.workspace_id,
        )
