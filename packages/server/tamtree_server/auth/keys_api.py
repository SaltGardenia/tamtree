"""API-key management: `/api/keys` — mint, list, and
revoke the Bearer keys that authenticate the `/v1` surface.

The plaintext token is returned exactly once, in the create response; the
row stores only the SHA-256 `key_hash` plus the indexed `prefix`. Revocation
is a soft flip (`revoked_at`) so the row survives for the audit trail —
there is no hard DELETE. Both mutations write `audit_log` rows in the
same transaction. Route minimums (admin) live in the authz matrix.

Tamtree MCP: a key records who minted it (`created_by`) and may expire
(`expires_in_days`). Its scopes may not exceed the minter's role — the same
table `api_key_context` narrows by at every use (`key_scopes.py`).
"""

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from tamtree_kernel.ids import uuid7

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import AuthzDep
from tamtree_server.auth.permissions import api_scopes
from tamtree_server.auth.session import WorkspaceDep, generate_api_key, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["keys_router"]

keys_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

# A fresh key gets every capability scope; `admin` (the superset) is opt-in.
DEFAULT_KEY_SCOPES = ["run:flow", "read:runs", "write:flows"]

#: The longest a key may be minted for. Unset (`None`) keeps the historic
#: never-expiring key for CI; the "Claude / MCP" preset asks for 30 days.
MAX_KEY_EXPIRY_DAYS = 365

_KEY_COLUMNS = (
    "id, name, prefix, scopes, rate_limit_rpm, daily_quota, max_concurrency, created_at,"
    " last_used_at, revoked_at, expires_at, created_by"
)


# -- schemas ------------------------------------------------------------------


class KeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[str] = Field(default_factory=lambda: list(DEFAULT_KEY_SCOPES))
    # Per-key limits, enforced at the /v1 gate. None = unlimited.
    rate_limit_rpm: int | None = Field(default=None, ge=1)
    daily_quota: int | None = Field(default=None, ge=1)
    max_concurrency: int | None = Field(default=None, ge=1)
    #: Tamtree MCP: days until the key stops verifying. None = never.
    expires_in_days: int | None = Field(default=None, ge=1, le=MAX_KEY_EXPIRY_DAYS)


class KeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    rate_limit_rpm: int | None = None
    daily_quota: int | None = None
    max_concurrency: int | None = None
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    expires_at: datetime | None = None
    #: The user who minted it (`None` for keys minted before). The key never
    #: does more than this person's current role allows.
    created_by: str | None = None
    #: Deprecated: `/v1/mcp` no longer lists one tool per published flow,
    #: so this is always false. Kept because `/v1` responses are append-only
    #: (removal follows the deprecation policy); run a flow over MCP with `flows_run`.
    mcp_flow_tools: bool = Field(
        default=False,
        deprecated=True,
        description="Deprecated: always false. Per-flow MCP tools were removed; use flows_run.",
    )


def key_out(row: Any) -> KeyOut:
    return KeyOut(
        id=str(row.id),
        name=row.name,
        prefix=row.prefix,
        scopes=list(row.scopes),
        rate_limit_rpm=row.rate_limit_rpm,
        daily_quota=row.daily_quota,
        max_concurrency=row.max_concurrency,
        created_at=row.created_at,
        last_used_at=row.last_used_at,
        revoked_at=row.revoked_at,
        expires_at=row.expires_at,
        created_by=str(row.created_by) if row.created_by is not None else None,
    )


class KeyCreated(KeyOut):
    key: str  # the plaintext token — shown exactly once


class KeyList(BaseModel):
    items: list[KeyOut]


# -- routes -------------------------------------------------------------------


@keys_router.get("/keys")
async def list_keys(deps: DepsDep, ctx: WorkspaceDep) -> KeyList:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(f"SELECT {_KEY_COLUMNS} FROM api_keys ORDER BY created_at DESC")
            )
        ).all()
    return KeyList(items=[key_out(row) for row in rows])


def _session_user_id(ctx: Any) -> str | None:
    kind, _, user_id = str(ctx.principal).partition(":")
    return user_id if kind == "user" and user_id else None


@keys_router.post("/keys", status_code=201)
async def create_key(
    body: KeyCreate, deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep
) -> KeyCreated:
    # The core's scopes and any an application extension registered.
    offered = api_scopes()
    invalid = [s for s in body.scopes if s not in offered]
    if invalid or not body.scopes:
        raise ApiError(
            422,
            "validation_error",
            f"scopes must be a non-empty subset of {list(offered)}",
            detail={"invalid": invalid},
        )
    # A key is never more than its minter. Enforced again at every use
    # against the minter's then-current role; refused here so nobody is handed
    # a key whose scopes silently do nothing.
    above = [scope for scope in body.scopes if not authz.can(scope)]
    if above:
        raise ApiError(
            422,
            "validation_error",
            f"you cannot mint a key with {above}: you do not hold them",
            detail={"above_role": above},
        )
    token, prefix, key_hash = generate_api_key(ctx.workspace_id)
    key_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        created = (
            await conn.execute(
                text(
                    "INSERT INTO api_keys (id, workspace_id, name, key_hash, prefix, scopes,"
                    " rate_limit_rpm, daily_quota, max_concurrency, expires_at, created_by)"
                    " VALUES (:id, :ws, :name, :key_hash, :prefix, :scopes,"
                    " :rate_limit_rpm, :daily_quota, :max_concurrency,"
                    " CASE WHEN CAST(:days AS integer) IS NULL THEN NULL"
                    " ELSE now() + make_interval(days => CAST(:days AS integer)) END,"
                    " :created_by)"
                    f" RETURNING {_KEY_COLUMNS}"
                ),
                {
                    "id": key_id,
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "key_hash": key_hash,
                    "prefix": prefix,
                    "scopes": body.scopes,
                    "rate_limit_rpm": body.rate_limit_rpm,
                    "daily_quota": body.daily_quota,
                    "max_concurrency": body.max_concurrency,
                    "days": body.expires_in_days,
                    "created_by": _session_user_id(ctx),
                },
            )
        ).one()
        await record_audit(
            conn,
            ctx,
            action="api_key.create",
            target_type="api_key",
            target_id=key_id,
            metadata={
                "name": body.name,
                "prefix": prefix,
                "scopes": body.scopes,
                "expires_at": created.expires_at.isoformat() if created.expires_at else None,
            },
        )
    return KeyCreated(**key_out(created).model_dump(), key=token)


@keys_router.delete("/keys/{key_id}", status_code=204)
async def revoke_key(key_id: str, deps: DepsDep, ctx: WorkspaceDep) -> Response:
    """Revoke (soft): the key stops verifying immediately; the row stays for
    the audit trail. Idempotent — revoking a revoked key is a no-op 204."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE api_keys SET revoked_at = now()"
                    " WHERE id = :id AND revoked_at IS NULL RETURNING prefix"
                ),
                {"id": key_id},
            )
        ).first()
        if row is None:
            already = (
                await conn.execute(text("SELECT 1 FROM api_keys WHERE id = :id"), {"id": key_id})
            ).first()
            if already is None:
                raise ApiError(404, "not_found", f"API key {key_id} not found")
            return Response(status_code=204)  # already revoked — no second audit row
        await record_audit(
            conn,
            ctx,
            action="api_key.revoke",
            target_type="api_key",
            target_id=key_id,
            metadata={"prefix": row.prefix},
        )
    return Response(status_code=204)
