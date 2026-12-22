"""Workspace administration (settings): workspace settings,
members, invite links, and the audit read surface.

Route minimums live in the authz matrix (admin for everything but the
workspace GET); the **owner rules** the matrix cannot express are enforced
in-handler with `authz.require` (`grant:admin`, `delete:workspace`):

- only an owner grants, revokes, or removes the `admin`/`owner` roles
  (invites included — an admin cannot mint an owner invite);
- the last owner can neither be demoted nor removed.

A member's session JWT carries its role, so a role change or
removal bumps `users.token_version` — every live session of that user is
revoked and the next request forces a fresh login under the new role.
Invites are single-use expiring tokens (`tti_…`, migration 0033) redeemed at
register/login (`auth.py`); the plaintext link is returned exactly once.
"""

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import Authz, AuthzDep
from tamtree_server.auth.mfa import clear_second_factor
from tamtree_server.auth.profile import AvatarOut, avatar_out
from tamtree_server.auth.session import (
    INVITE_DEFAULT_TTL_HOURS,
    AuthDeps,
    MeOut,
    WorkspaceDep,
    _auth_deps,
    _create_workspace,
    _mint_session,
    _set_session_cookie,
    build_me,
    clear_session_cookie,
    generate_invite_token,
    require_workspace,
)
from tamtree_server.db.tenant import set_app_setting
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.templates.starters import seed_starter_workflows
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["workspace_router"]

_log = logging.getLogger("tamtree.workspace")

workspace_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

# The workspace.delete row must outlive the workspace it records, so it is
# an instance-level event (workspace_id IS NULL — the 0036 instance_events
# INSERT policy) carrying the identifying detail the cascade is about to erase.
_INSTANCE_DELETE_AUDIT = text(
    "INSERT INTO audit_log (workspace_id, actor_user_id, actor_role, action,"
    " target_type, target_id, outcome, metadata)"
    " VALUES (NULL, :actor, :role, 'workspace.delete', 'workspace', :target,"
    " 'success', CAST(:metadata AS jsonb))"
)

#: A membership may also be `none` (authz): no permissions of its
#: own, for a member whose grants come from an application extension's policy
#: (project grants, or an extension's own permissions). Accepted on add,
#: invite and update only while such a policy is registered (`_allow_none`).
MemberRole = Literal["none", "viewer", "editor", "admin", "owner"]
_PRIVILEGED = frozenset({"admin", "owner"})

DEFAULT_AUDIT_LIMIT = 50
MAX_AUDIT_LIMIT = 200


def _allow_none(authz: Authz, role: str) -> None:
    """`none` holds nothing under the fixed-role table, so it is refused
    unless an application extension's policy can grant such a member
    something (`Authz.extended`)."""
    if role == "none" and not authz.extended:
        raise ApiError(
            422,
            "validation_error",
            "The 'none' role needs access granted outside the workspace role, "
            "which this workspace does not have",
        )


def _require_owner_for(authz: Authz, *roles: str | None) -> None:
    """Only a holder of `grant:admin` (an owner, by default) may touch the
    privileged end of the ladder. `roles` are the requested or the target's
    current role: data about the target, not the caller."""
    if any(role in _PRIVILEGED for role in roles if role is not None):
        authz.require("grant:admin")


async def _guard_last_owner(conn: AsyncConnection, workspace_id: str, user_id: str) -> None:
    """409 when `user_id` is the workspace's only owner."""
    owners = [
        str(row.user_id)
        for row in await conn.execute(
            text(
                "SELECT user_id FROM workspace_memberships"
                " WHERE workspace_id = :ws AND role = 'owner'"
            ),
            {"ws": workspace_id},
        )
    ]
    if owners == [user_id]:
        raise ApiError(409, "conflict", "A workspace must keep at least one owner")


async def _revoke_sessions(conn: AsyncConnection, user_id: str) -> None:
    """Single-column revocation: invalidate every live session so the
    next request re-authenticates under the new (or no) membership."""
    await conn.execute(
        text("UPDATE users SET token_version = token_version + 1 WHERE id = :id"),
        {"id": user_id},
    )


async def _land_after_removal(conn: AsyncConnection, user_id: str) -> Any | None:
    """Pick the acting user's next workspace after they lose a
    membership (leave or workspace-delete) — last-used-else-oldest of what
    remains — carrying the MeOut identity columns and the *fresh*
    `token_version` (read after any session revocation), and repoint
    `last_workspace_id` at the choice. Returns None when nothing remains (the
    caller clears the cookie). Reads memberships under the 0003 `app.user_id`
    policy, so the caller must have set it or this sets nothing — set it here."""
    await set_app_setting(conn, "user_id", user_id)
    row = (
        await conn.execute(
            text(
                "SELECT m.workspace_id, m.role, w.name AS workspace_name,"
                " u.email, u.display_name, u.token_version"
                " FROM workspace_memberships m"
                " JOIN workspaces w ON w.id = m.workspace_id"
                " JOIN users u ON u.id = m.user_id"
                " WHERE m.user_id = :user"
                " ORDER BY (m.workspace_id = u.last_workspace_id) DESC NULLS LAST,"
                " m.created_at ASC LIMIT 1"
            ),
            {"user": user_id},
        )
    ).one_or_none()
    await conn.execute(
        text("UPDATE users SET last_workspace_id = :ws WHERE id = :id"),
        {"ws": str(row.workspace_id) if row is not None else None, "id": user_id},
    )
    return row


# -- schemas ------------------------------------------------------------------


class WorkspaceOut(BaseModel):
    id: str
    name: str
    slug: str
    # Concurrent-run quota cap; None = the instance default
    # (`TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS`), 0 = explicitly unlimited.
    max_concurrent_runs: int | None = None
    # The admin's "Agents may run code" switch for the `code_run` built-in.
    # On by default (migration 1793700000); an admin may switch it off.
    agents_may_run_code: bool = True
    created_at: datetime


class WorkspacePatch(BaseModel):
    """Partial update: only the fields present in the request body change
    (`max_concurrent_runs: null` explicitly clears the cap back to the
    instance default)."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    max_concurrent_runs: int | None = Field(default=None, ge=0)
    agents_may_run_code: bool | None = None


class MemberOut(BaseModel):
    user_id: str
    email: str
    name: str
    role: MemberRole
    created_at: datetime
    job_title: str | None = None
    avatar: AvatarOut = AvatarOut()


class MemberList(BaseModel):
    items: list[MemberOut]


class MemberAdd(BaseModel):
    email: str
    role: MemberRole = "editor"


class MemberPatch(BaseModel):
    role: MemberRole


class InviteCreate(BaseModel):
    email: str
    role: MemberRole = "editor"
    expires_in_hours: int = Field(default=INVITE_DEFAULT_TTL_HOURS, ge=1, le=90 * 24)


class InviteOut(BaseModel):
    id: str
    email: str
    role: MemberRole
    expires_at: datetime
    accepted_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class InviteCreated(InviteOut):
    token: str  # the invite link's token — shown exactly once


class InviteList(BaseModel):
    items: list[InviteOut]


class AuditEntryOut(BaseModel):
    id: str
    action: str
    actor_user_id: str | None
    actor_name: str | None
    actor_role: str | None
    target_type: str
    target_id: str | None
    outcome: str
    metadata: dict[str, Any]
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditEntryOut]
    next_before: datetime | None  # pass back as ?before= for the next page


# -- workspace ----------------------------------------------------------------


def _workspace_out(row: Any) -> WorkspaceOut:
    return WorkspaceOut(
        id=str(row.id),
        name=row.name,
        slug=row.slug,
        max_concurrent_runs=row.max_concurrent_runs,
        agents_may_run_code=row.agents_may_run_code,
        created_at=row.created_at,
    )


@workspace_router.get("/workspaces")
async def get_workspace(deps: DepsDep, ctx: WorkspaceDep) -> WorkspaceOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT id, name, slug, max_concurrent_runs, agents_may_run_code, created_at"
                    " FROM workspaces WHERE id = :id"
                ),
                {"id": ctx.workspace_id},
            )
        ).one()
    return _workspace_out(row)


@workspace_router.patch("/workspaces")
async def update_workspace(body: WorkspacePatch, deps: DepsDep, ctx: WorkspaceDep) -> WorkspaceOut:
    sets = ["updated_at = now()"]
    params: dict[str, Any] = {"id": ctx.workspace_id}
    changed: dict[str, Any] = {}
    if body.name is not None:
        sets.append("name = :name")
        params["name"] = body.name
        changed["name"] = body.name
    if "max_concurrent_runs" in body.model_fields_set:
        # Owner/admin-set concurrent-run cap (None clears it back to
        # the instance default; the authz matrix gates PATCH at admin).
        sets.append("max_concurrent_runs = :max_concurrent_runs")
        params["max_concurrent_runs"] = body.max_concurrent_runs
        changed["max_concurrent_runs"] = body.max_concurrent_runs
    if body.agents_may_run_code is not None:
        # Lets agents switch on `code_run`. Admin-only like the rest of
        # this PATCH, and audited below, so the log shows who allowed it.
        sets.append("agents_may_run_code = :agents_may_run_code")
        params["agents_may_run_code"] = body.agents_may_run_code
        changed["agents_may_run_code"] = body.agents_may_run_code
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    f"UPDATE workspaces SET {', '.join(sets)} WHERE id = :id"
                    " RETURNING id, name, slug, max_concurrent_runs, agents_may_run_code,"
                    " created_at"
                ),
                params,
            )
        ).one()
        if changed:
            await record_audit(
                conn,
                ctx,
                action="workspace.update",
                target_type="workspace",
                target_id=ctx.workspace_id,
                metadata=changed,
            )
    return _workspace_out(row)


# -- create / leave ---------------------------------------------------


class WorkspaceCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class LeftWorkspace(BaseModel):
    # 0 → the account has no workspace left; the FE routes to /login.
    workspaces_remaining: int


async def _remint_or_clear(
    request: Request,
    response: Response,
    auth_deps: AuthDeps,
    user_id: str,
    landing: Any | None,
) -> MeOut | LeftWorkspace:
    """Shared tail of leave/delete: re-mint the one session into the landing
    workspace (MeOut), or clear the cookie when the account has none left
    (LeftWorkspace → the FE routes to /login)."""
    if landing is None:
        clear_session_cookie(response, auth_deps)
        return LeftWorkspace(workspaces_remaining=0)
    token = _mint_session(
        auth_deps,
        user_id=user_id,
        ws=str(landing.workspace_id),
        role=str(landing.role),
        tv=int(landing.token_version),
    )
    _set_session_cookie(response, auth_deps, token)
    return await build_me(
        request,
        user_id=user_id,
        email=str(landing.email),
        name=str(landing.display_name or ""),
        workspace_id=str(landing.workspace_id),
        workspace_name=str(landing.workspace_name),
        role=str(landing.role),
    )


@workspace_router.post("/workspaces", status_code=201)
async def create_workspace(
    body: WorkspaceCreate,
    request: Request,
    response: Response,
    deps: DepsDep,
    ctx: WorkspaceDep,
) -> MeOut:
    """Any signed-in member creates a workspace and is switched into it as
    owner. The instance setting — not the caller's current-workspace role — is
    the gate (a viewer in workspace A legitimately becomes owner of their new
    one). Re-mints the one session into the new workspace."""
    settings = getattr(request.app.state, "settings", None) or Settings()
    if not settings.allow_workspace_create:
        raise ApiError(403, "forbidden", "Creating workspaces is disabled on this instance")
    auth_deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    async with deps.db.begin() as conn:
        # _create_workspace writes the workspace.create audit itself.
        workspace_id, _ = await _create_workspace(conn, body.name, user_id)
        user = (
            await conn.execute(
                text("SELECT email, display_name, token_version FROM users WHERE id = :id"),
                {"id": user_id},
            )
        ).one()
    await seed_starter_workflows(request, workspace_id, user_id)  # once committed
    token = _mint_session(
        auth_deps, user_id=user_id, ws=workspace_id, role="owner", tv=int(user.token_version)
    )
    _set_session_cookie(response, auth_deps, token)
    return await build_me(
        request,
        user_id=user_id,
        email=str(user.email),
        name=str(user.display_name or ""),
        workspace_id=workspace_id,
        workspace_name=body.name,
        role="owner",
    )


@workspace_router.post("/workspaces/leave")
async def leave_workspace(
    request: Request, response: Response, deps: DepsDep, ctx: WorkspaceDep
) -> MeOut | LeftWorkspace:
    """The caller removes their own membership (self-service; removing
    *others* stays the admin-gated DELETE members route). The sole owner cannot
    leave — transfer ownership or delete the workspace instead. On success every
    session is revoked and re-minted into the caller's next workspace
    (last-used-else-oldest, excluding this one); if none remain, the cookie is
    cleared and the FE routes to /login."""
    auth_deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    async with _tx(deps, ctx.workspace_id) as conn:
        # Reuse the last-owner guard, never reimplement it.
        await _guard_last_owner(conn, ctx.workspace_id, user_id)
        await conn.execute(
            text("DELETE FROM workspace_memberships WHERE workspace_id = :ws AND user_id = :user"),
            {"ws": ctx.workspace_id, "user": user_id},
        )
        await record_audit(
            conn,
            ctx,
            action="member.leave",
            target_type="workspace_member",
            target_id=user_id,
            metadata={"role": ctx.role},
        )
        await _revoke_sessions(conn, user_id)
        landing = await _land_after_removal(conn, user_id)
    return await _remint_or_clear(request, response, auth_deps, user_id, landing)


class WorkspaceDelete(BaseModel):
    confirm_name: str  # must equal the workspace name exactly


async def _cleanup_deleted_workspace(
    deps: V1Deps, workspace_id: str, conversation_ids: list[str], schedule_ids: list[str]
) -> None:
    """Best-effort, post-commit cleanup of the systems the DB cascade can't
    reach. Failures are logged, never raised — the workspace is already gone
    from the DB, so a leaked blob, thread, or Schedule is a retention-sweep
    problem, not a correctness one (per the inventory). A Schedule
    orphaned in the window before deletion fires against a vanished flow and
    fails closed (the residual race the inventory flags)."""
    if deps.temporal is not None:
        for schedule_id in schedule_ids:
            try:
                await deps.temporal.get_schedule_handle(schedule_id).delete()
            except Exception:
                _log.warning(
                    "workspace delete: schedule %s delete failed", schedule_id, exc_info=True
                )
    if deps.object_store is not None:
        try:
            await deps.object_store.delete_prefix(f"ws/{workspace_id}/")
        except Exception:
            _log.warning(
                "workspace delete: object-store sweep failed for %s", workspace_id, exc_info=True
            )
    if deps.temporal_system is not None and conversation_ids:
        try:
            from tamtree_engine.models import PrivacyEraseInput
            from tamtree_engine.runtime import TQ_HEAVY
            from tamtree_engine.workflows.jobs import PrivacyEraseWorkflow

            await deps.temporal_system.execute_workflow(
                PrivacyEraseWorkflow.run,
                PrivacyEraseInput(workspace_id=workspace_id, conversation_ids=conversation_ids),
                id=f"workspace-delete-erase-{workspace_id}-{uuid7()}",
                task_queue=TQ_HEAVY,
            )
        except Exception:
            _log.warning(
                "workspace delete: thread-erase dispatch failed for %s",
                workspace_id,
                exc_info=True,
            )


@workspace_router.delete("/workspaces")
async def delete_workspace(
    body: WorkspaceDelete,
    request: Request,
    response: Response,
    deps: DepsDep,
    ctx: WorkspaceDep,
    authz: AuthzDep,
) -> MeOut | LeftWorkspace:
    """An owner permanently deletes the workspace (matrix _ADMIN + the
    in-handler owner rule). Irreversible: everything cascades from `workspaces`
    (inventory). Guarded by a typed name confirmation and refused while
    runs are live; the acting owner then lands in their next workspace. Ordering
    follows the reviewed inventory."""
    authz.require("delete:workspace")
    auth_deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    ws = ctx.workspace_id
    async with _tx(deps, ws) as conn:
        # Serialize with run admission on the same runq:{ws} lock, so a
        # run cannot be admitted between the live-run check and the cascade.
        await conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"runq:{ws}"})
        info = (
            await conn.execute(text("SELECT name, slug FROM workspaces WHERE id = :id"), {"id": ws})
        ).one()
        if body.confirm_name != info.name:
            raise ApiError(422, "validation_error", "Type the workspace name exactly to confirm")
        # Scope every read by workspace_id explicitly — the studio DB role can
        # bypass RLS (deployments run the API as a superuser), so these must not
        # lean on the tenant policy the way the NOBYPASSRLS worker roles can.
        # This mirrors the admission count (concurrency.py).
        live = (
            (
                await conn.execute(
                    text(
                        "SELECT count(*) AS n FROM runs"
                        " WHERE workspace_id = :ws AND status IN ('queued', 'running')"
                    ),
                    {"ws": ws},
                )
            )
            .one()
            .n
        )
        if live:
            raise ApiError(409, "conflict", "Runs are still in progress — stop them first")
        # Capture what the cascade will destroy but the cleanup still needs.
        member_ids = [
            str(row.user_id)
            for row in await conn.execute(
                text("SELECT user_id FROM workspace_memberships WHERE workspace_id = :ws"),
                {"ws": ws},
            )
        ]
        conversation_ids = [
            str(row.id)
            for row in await conn.execute(
                text("SELECT id FROM conversations WHERE workspace_id = :ws"), {"ws": ws}
            )
        ]
        # Capture Temporal Schedule ids before the cascade drops their rows.
        # The trigger/webhook *rows* cascade with the workspace; only Temporal —
        # a separate system — needs reaching into, which we do post-commit
        # best-effort. Reading `triggers` is a SELECT the app role holds;
        # deleting those rows is engine-only, so we never write them here.
        schedule_ids = [
            str(row.temporal_schedule_id)
            for row in await conn.execute(
                text(
                    "SELECT temporal_schedule_id FROM triggers"
                    " WHERE workspace_id = :ws AND temporal_schedule_id IS NOT NULL"
                ),
                {"ws": ws},
            )
        ]
        # Every member's sessions die.
        if member_ids:
            await conn.execute(
                text(
                    "UPDATE users SET token_version = token_version + 1"
                    " WHERE id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": member_ids},
            )
        # Instance-level audit written before the cascade removes the actor's
        # membership (the row itself survives — NULL workspace, no cascade).
        await conn.execute(
            _INSTANCE_DELETE_AUDIT,
            {
                "actor": user_id,
                "role": ctx.role,
                "target": ws,
                "metadata": json.dumps(
                    {"name": info.name, "slug": info.slug, "member_count": len(member_ids)}
                ),
            },
        )
        await conn.execute(text("DELETE FROM workspaces WHERE id = :id"), {"id": ws})
        # The FK is ON DELETE SET NULL, so the acting owner's last_workspace_id
        # is already NULL here — the landing picks their oldest remaining.
        landing = await _land_after_removal(conn, user_id)
    await _cleanup_deleted_workspace(deps, ws, conversation_ids, schedule_ids)
    return await _remint_or_clear(request, response, auth_deps, user_id, landing)


# -- members --------------------------------------------------------------------


@workspace_router.get("/workspaces/members")
async def list_members(deps: DepsDep, ctx: WorkspaceDep) -> MemberList:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT m.user_id, m.role, m.created_at, u.email, u.display_name,"
                    " u.job_title, u.avatar_key, u.avatar_preset"
                    " FROM workspace_memberships m JOIN users u ON u.id = m.user_id"
                    " WHERE m.workspace_id = :ws ORDER BY m.created_at"
                ),
                {"ws": ctx.workspace_id},
            )
        ).all()
    return MemberList(
        items=[
            MemberOut(
                user_id=str(row.user_id),
                email=str(row.email),
                name=str(row.display_name or ""),
                role=row.role,
                created_at=row.created_at,
                job_title=row.job_title,
                avatar=avatar_out(str(row.user_id), row.avatar_key, row.avatar_preset),
            )
            for row in rows
        ]
    )


@workspace_router.post("/workspaces/members", status_code=201)
async def add_member(
    body: MemberAdd, deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep
) -> MemberOut:
    """Directly attach an existing account by email (the no-invite path for
    accounts that already exist on this instance)."""
    _allow_none(authz, body.role)
    _require_owner_for(authz, body.role)
    async with _tx(deps, ctx.workspace_id) as conn:
        user = (
            await conn.execute(
                text("SELECT id, email, display_name FROM users WHERE email = :email"),
                {"email": body.email},
            )
        ).one_or_none()
        if user is None:
            raise ApiError(
                404, "not_found", "No account with this email exists — send an invite link instead"
            )
        created = (
            await conn.execute(
                text(
                    "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                    " VALUES (:ws, :user, :role)"
                    " ON CONFLICT DO NOTHING RETURNING created_at"
                ),
                {"ws": ctx.workspace_id, "user": str(user.id), "role": body.role},
            )
        ).first()
        if created is None:
            raise ApiError(409, "conflict", "This account is already a member")
        await record_audit(
            conn,
            ctx,
            action="member.add",
            target_type="workspace_member",
            target_id=str(user.id),
            metadata={"email": body.email, "role": body.role},
        )
    return MemberOut(
        user_id=str(user.id),
        email=str(user.email),
        name=str(user.display_name or ""),
        role=body.role,
        created_at=created.created_at,
    )


@workspace_router.patch("/workspaces/members/{user_id}")
async def change_member_role(
    user_id: str, body: MemberPatch, deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep
) -> MemberOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        current = (
            await conn.execute(
                text(
                    "SELECT m.role, m.created_at, u.email, u.display_name"
                    " FROM workspace_memberships m JOIN users u ON u.id = m.user_id"
                    " WHERE m.workspace_id = :ws AND m.user_id = :user"
                ),
                {"ws": ctx.workspace_id, "user": user_id},
            )
        ).one_or_none()
        if current is None:
            raise ApiError(404, "not_found", "This account is not a member of the workspace")
        _allow_none(authz, body.role)
        _require_owner_for(authz, str(current.role), body.role)
        if str(current.role) == "owner" and body.role != "owner":
            await _guard_last_owner(conn, ctx.workspace_id, user_id)
        if body.role != str(current.role):
            await conn.execute(
                text(
                    "UPDATE workspace_memberships SET role = :role, updated_at = now()"
                    " WHERE workspace_id = :ws AND user_id = :user"
                ),
                {"ws": ctx.workspace_id, "user": user_id, "role": body.role},
            )
            await _revoke_sessions(conn, user_id)
            await record_audit(
                conn,
                ctx,
                action="member.role_change",
                target_type="workspace_member",
                target_id=user_id,
                metadata={"from": str(current.role), "to": body.role},
            )
    return MemberOut(
        user_id=user_id,
        email=str(current.email),
        name=str(current.display_name or ""),
        role=body.role,
        created_at=current.created_at,
    )


@workspace_router.delete("/workspaces/members/{user_id}", status_code=204)
async def remove_member(
    user_id: str, deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep
) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        current = (
            await conn.execute(
                text(
                    "SELECT role FROM workspace_memberships"
                    " WHERE workspace_id = :ws AND user_id = :user"
                ),
                {"ws": ctx.workspace_id, "user": user_id},
            )
        ).one_or_none()
        if current is None:
            raise ApiError(404, "not_found", "This account is not a member of the workspace")
        _require_owner_for(authz, str(current.role))
        if str(current.role) == "owner":
            await _guard_last_owner(conn, ctx.workspace_id, user_id)
        await conn.execute(
            text("DELETE FROM workspace_memberships WHERE workspace_id = :ws AND user_id = :user"),
            {"ws": ctx.workspace_id, "user": user_id},
        )
        await _revoke_sessions(conn, user_id)
        await record_audit(
            conn,
            ctx,
            action="member.remove",
            target_type="workspace_member",
            target_id=user_id,
            metadata={"role": str(current.role)},
        )
    return Response(status_code=204)


@workspace_router.post("/workspaces/members/{user_id}/mfa/reset", status_code=204)
async def reset_member_mfa(user_id: str, deps: DepsDep, ctx: WorkspaceDep) -> Response:
    """Turn off a member's second factor, for one who lost their device and
    their recovery codes. Owner only (`grant:admin`, in the route table): it
    lowers the bar to the account. Their live sessions are revoked, so the
    next sign-in is a password alone, after which they can turn the factor on
    again."""
    async with _tx(deps, ctx.workspace_id) as conn:
        member = (
            await conn.execute(
                text(
                    "SELECT 1 FROM workspace_memberships"
                    " WHERE workspace_id = :ws AND user_id = :user"
                ),
                {"ws": ctx.workspace_id, "user": user_id},
            )
        ).one_or_none()
        if member is None:
            raise ApiError(404, "not_found", "This account is not a member of the workspace")
        if not await clear_second_factor(conn, user_id):
            raise ApiError(409, "conflict", "This member has no second factor turned on")
        await _revoke_sessions(conn, user_id)
        await record_audit(
            conn,
            ctx,
            action="member.mfa_reset",
            target_type="workspace_member",
            target_id=user_id,
        )
    return Response(status_code=204)


# -- invites --------------------------------------------------------------------


def _invite_out(row: Any) -> InviteOut:
    return InviteOut(
        id=str(row.id),
        email=str(row.email),
        role=row.role,
        expires_at=row.expires_at,
        accepted_at=row.accepted_at,
        revoked_at=row.revoked_at,
        created_at=row.created_at,
    )


@workspace_router.get("/workspaces/invites")
async def list_invites(deps: DepsDep, ctx: WorkspaceDep) -> InviteList:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT id, email, role, expires_at, accepted_at, revoked_at, created_at"
                    " FROM workspace_invites ORDER BY created_at DESC"
                )
            )
        ).all()
    return InviteList(items=[_invite_out(row) for row in rows])


@workspace_router.post("/workspaces/invites", status_code=201)
async def create_invite(
    body: InviteCreate, deps: DepsDep, ctx: WorkspaceDep, authz: AuthzDep
) -> InviteCreated:
    _allow_none(authz, body.role)
    _require_owner_for(authz, body.role)
    token, token_hash = generate_invite_token(ctx.workspace_id)
    invite_id = str(uuid7())
    expires_at = datetime.now(UTC) + timedelta(hours=body.expires_in_hours)
    actor_user_id = ctx.principal.removeprefix("user:")
    async with _tx(deps, ctx.workspace_id) as conn:
        created = (
            await conn.execute(
                text(
                    "INSERT INTO workspace_invites"
                    " (id, workspace_id, email, role, token_hash, created_by, expires_at)"
                    " VALUES (:id, :ws, :email, :role, :token_hash, :created_by, :expires_at)"
                    " RETURNING created_at"
                ),
                {
                    "id": invite_id,
                    "ws": ctx.workspace_id,
                    "email": body.email,
                    "role": body.role,
                    "token_hash": token_hash,
                    "created_by": actor_user_id,
                    "expires_at": expires_at,
                },
            )
        ).one()
        await record_audit(
            conn,
            ctx,
            action="invite.create",
            target_type="workspace_invite",
            target_id=invite_id,
            metadata={"email": body.email, "role": body.role},
        )
    return InviteCreated(
        id=invite_id,
        email=body.email,
        role=body.role,
        expires_at=expires_at,
        accepted_at=None,
        revoked_at=None,
        created_at=created.created_at,
        token=token,
    )


@workspace_router.delete("/workspaces/invites/{invite_id}", status_code=204)
async def revoke_invite(invite_id: str, deps: DepsDep, ctx: WorkspaceDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE workspace_invites SET revoked_at = now()"
                    " WHERE id = :id AND accepted_at IS NULL AND revoked_at IS NULL"
                    " RETURNING email"
                ),
                {"id": invite_id},
            )
        ).first()
        if row is None:
            exists = (
                await conn.execute(
                    text("SELECT 1 FROM workspace_invites WHERE id = :id"), {"id": invite_id}
                )
            ).first()
            if exists is None:
                raise ApiError(404, "not_found", f"Invite {invite_id} not found")
            return Response(status_code=204)  # already accepted/revoked — no-op
        await record_audit(
            conn,
            ctx,
            action="invite.revoke",
            target_type="workspace_invite",
            target_id=invite_id,
            metadata={"email": str(row.email)},
        )
    return Response(status_code=204)


# -- Audit read surface (follow-up) --------------------------------


@workspace_router.get("/audit")
async def list_audit(
    deps: DepsDep,
    ctx: WorkspaceDep,
    limit: int = DEFAULT_AUDIT_LIMIT,
    before: datetime | None = None,
    target_type: Annotated[list[str] | None, Query()] = None,
) -> AuditPage:
    """Newest-first `audit_log` page; keyset-paginate with `?before=` (the
    previous page's `next_before`). `target_type` (additive) filters
    server-side — without it, a caller paginating a narrow subset (e.g. the
    Trust page's policy/guardrail preview) would page through a raw window
    that's mostly rows it's about to discard client-side, so a page could
    read as empty even when relevant entries exist further back."""
    limit = max(1, min(limit, MAX_AUDIT_LIMIT))
    clauses = ["a.workspace_id = :ws"]
    params: dict[str, Any] = {"ws": ctx.workspace_id, "limit": limit}
    if before is not None:
        clauses.append("a.created_at < :before")
        params["before"] = before
    if target_type:
        clauses.append("a.target_type = ANY(CAST(:target_types AS text[]))")
        params["target_types"] = target_type
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT a.id, a.action, a.actor_user_id, a.actor_role, a.target_type,"
                    " a.target_id, a.outcome, a.metadata, a.created_at,"
                    " u.display_name AS actor_name"
                    " FROM audit_log a LEFT JOIN users u ON u.id = a.actor_user_id"
                    f" WHERE {' AND '.join(clauses)}"
                    " ORDER BY a.created_at DESC LIMIT :limit"
                ),
                params,
            )
        ).all()
    return AuditPage(
        items=[
            AuditEntryOut(
                id=str(row.id),
                action=row.action,
                actor_user_id=str(row.actor_user_id) if row.actor_user_id is not None else None,
                actor_name=row.actor_name,
                actor_role=row.actor_role,
                target_type=row.target_type,
                target_id=row.target_id,
                outcome=row.outcome,
                metadata=dict(row.metadata),
                created_at=row.created_at,
            )
            for row in rows
        ],
        next_before=rows[-1].created_at if len(rows) == limit else None,
    )
