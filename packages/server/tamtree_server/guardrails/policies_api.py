"""Policies CRUD (`/api/policies`) — versioned governance markdown.

 governance: any change that creates, edits, deletes, downgrades, or
switches off a **mandatory** policy is owner/admin-only, and every such attempt
— allowed or denied — writes an `audit_log` row. Advisory-only changes
keep the original any-editor behavior, unaudited.

`enabled` (0073) is the per-rule on/off Voice & brand shows on `/trust`: off
keeps the document and its version history and only takes the policy off the
enforcement path. Because a switched-off mandatory policy stops pinning
`policy_compliance` on, disabling one is governed exactly like downgrading it.
"""

import logging
from datetime import datetime
from typing import Any, Literal, Protocol

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import GuardrailContext

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.authz import AuthzDep
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.versioning import lock_parent, next_version
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

logger = logging.getLogger(__name__)

__all__ = ["policies_router"]

policies_router = APIRouter(prefix="/api/policies", dependencies=[Depends(require_workspace)])

PolicyEnforcement = Literal["advisory", "mandatory"]

# Governance: touching a mandatory policy needs `enforce:policies`
# (admin and owner by default); the route rows need only `write:policies`.
_ENFORCE = "enforce:policies"


async def _rescan_workspace_skills(deps: V1Deps, workspace_id: str) -> None:
    """A policy change re-scans every non-quarantined skill version in the
    workspace (a policy edit can change what a scan should reject). Best-effort —
    a boot without the tamtree-system client is a no-op; an already-quarantined
    version stays quarantined and is skipped."""
    if deps.temporal_system is None:
        return
    from tamtree_engine import TQ_DEFAULT, SkillScanInput
    from tamtree_engine.workflows.jobs import SkillScanWorkflow

    async with _tx(deps, workspace_id) as conn:
        rows = (
            await conn.execute(
                text("SELECT id FROM skill_versions WHERE scan_status <> 'quarantined'")
            )
        ).all()
    for row in rows:
        version_id = str(row.id)
        await deps.temporal_system.start_workflow(
            SkillScanWorkflow.run,
            SkillScanInput(workspace_id=workspace_id, skill_version_id=version_id),
            id=f"skill-scan-{version_id}-{uuid7()}",
            task_queue=TQ_DEFAULT,
        )


async def _deny_mandatory_change(
    deps: V1Deps,
    ctx: WorkspaceContext,
    *,
    action: str,
    target_id: str | None,
    metadata: dict[str, Any],
) -> None:
    """Audit the denied attempt in its own short transaction, then 403.

    Callers may hold an open transaction of their own; this one uses a second
    pooled connection so the denied row commits even though the caller's
    transaction rolls back when the 403 raises.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action=action,
            target_type="policy",
            target_id=target_id,
            outcome="denied",
            metadata=metadata,
        )
    raise ApiError(403, "forbidden", "Only an owner or admin can change a mandatory policy")


class PolicyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    content_md: str = ""
    enforcement: PolicyEnforcement = "advisory"


class PolicyUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    content_md: str | None = None
    enforcement: PolicyEnforcement | None = None
    #: Switching a rule off keeps the document and its whole version history —
    #: it only takes the policy off the enforcement path (see migration 0073).
    enabled: bool | None = None


class PolicyOut(BaseModel):
    id: str
    name: str
    content_md: str
    enforcement: PolicyEnforcement
    enabled: bool
    version: int
    created_at: datetime
    updated_at: datetime


class PolicyPage(BaseModel):
    items: list[PolicyOut]


class PolicyPreviewIn(BaseModel):
    """The policy wizard's "test it" step — a dry run of
    `policy_compliance` against a pasted reply, before the rule is saved."""

    name: str = Field(min_length=1, max_length=200)
    content_md: str = Field(min_length=1, max_length=20_000)
    enforcement: PolicyEnforcement = "advisory"
    sample_reply: str = Field(min_length=1, max_length=4_000)


class PolicyPreviewOut(BaseModel):
    violated: bool
    action: str  # the canonical action vocabulary, as the detector returned it
    reason: str | None  # the detector's own detail, clipped
    confidence: float


class PolicyVersionOut(BaseModel):
    """One row of a policy's history. `content_md` is carried only by the
    single-version read — a history list is a table of contents, and policy
    bodies are unbounded markdown."""

    id: str
    version: int
    created_at: datetime
    is_active: bool
    content_md: str | None = None


class PolicyVersionPage(BaseModel):
    items: list[PolicyVersionOut]


class PolicyRow(Protocol):
    id: object
    name: str
    content_md: str
    enforcement: str
    enabled: bool
    version: int
    created_at: datetime
    updated_at: datetime


def _policy_out(row: PolicyRow) -> PolicyOut:
    enforcement: PolicyEnforcement = "mandatory" if row.enforcement == "mandatory" else "advisory"
    return PolicyOut(
        id=str(row.id),
        name=str(row.name),
        content_md=str(row.content_md or ""),
        enforcement=enforcement,
        enabled=bool(row.enabled),
        version=int(row.version),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@policies_router.get("")
async def list_policies(ctx: WorkspaceDep, deps: DepsDep) -> PolicyPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT p.id, p.name, p.enforcement, p.enabled, p.updated_at, p.created_at,"
                    " COALESCE(v.content_md, '') AS content_md,"
                    " COALESCE(v.version, 0) AS version"
                    " FROM policies p"
                    " LEFT JOIN policy_versions v ON v.id = p.active_version_id"
                    " ORDER BY p.name"
                )
            )
        ).all()
    return PolicyPage(items=[_policy_out(row) for row in rows])


@policies_router.post("", status_code=201)
async def create_policy(
    body: PolicyCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> PolicyOut:
    if body.enforcement == "mandatory" and not authz.can(_ENFORCE):
        await _deny_mandatory_change(
            deps,
            ctx,
            action="policy.create",
            target_id=None,
            metadata={"name": body.name, "enforcement": "mandatory"},
        )
    policy_id = str(uuid7())
    version_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text(
                "INSERT INTO policies (id, workspace_id, name, enforcement)"
                " VALUES (:id, :workspace_id, :name, :enforcement)"
            ),
            {
                "id": policy_id,
                "workspace_id": ctx.workspace_id,
                "name": body.name,
                "enforcement": body.enforcement,
            },
        )
        await conn.execute(
            text(
                "INSERT INTO policy_versions"
                " (id, workspace_id, policy_id, version, content_md)"
                " VALUES (:id, :workspace_id, :policy_id, 1, :content_md)"
            ),
            {
                "id": version_id,
                "workspace_id": ctx.workspace_id,
                "policy_id": policy_id,
                "content_md": body.content_md,
            },
        )
        await conn.execute(
            text(
                "UPDATE policies SET active_version_id = :version_id, updated_at = now()"
                " WHERE id = :id"
            ),
            {"version_id": version_id, "id": policy_id},
        )
        if body.enforcement == "mandatory":
            await record_audit(
                conn,
                ctx,
                action="policy.create",
                target_type="policy",
                target_id=policy_id,
                metadata={"name": body.name, "enforcement": "mandatory"},
            )
        row = (
            await conn.execute(
                text(
                    "SELECT p.id, p.name, p.enforcement, p.enabled, p.created_at, p.updated_at,"
                    " v.content_md, v.version"
                    " FROM policies p"
                    " JOIN policy_versions v ON v.id = p.active_version_id"
                    " WHERE p.id = :id"
                ),
                {"id": policy_id},
            )
        ).first()
    if row is None:
        raise ApiError(500, "internal", "policy create failed")
    await _rescan_workspace_skills(deps, ctx.workspace_id)
    return _policy_out(row)


@policies_router.post("/preview")
async def preview_policy(
    body: PolicyPreviewIn, ctx: WorkspaceDep, deps: DepsDep
) -> PolicyPreviewOut:
    """Run the real `policy_compliance` detector against a pasted reply
    before the rule is saved. No `guardrail_event` is recorded —
    this is a preview, never a decision.

    Reaches the detector through the plugin registry (`deps.registry`),
    the same seam `GET /api/guardrails` uses, rather than importing
    `tamtree_guardrails` — the registry is the one path core packages resolve
    an extension family through, so a check here is never a concrete import.
    """
    detector = deps.registry.guardrails().get("policy_compliance")
    if detector is None:
        raise ApiError(
            503, "unavailable", "the policy compliance check isn't available on this deployment"
        )
    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI checks aren't configured on this deployment.")
    from tamtree_server.guardrails.gateway import PgGuardrailGateway
    from tamtree_server.models.resolver import PostgresModelResolver

    gateway = PgGuardrailGateway(deps.db, models=PostgresModelResolver(deps.db, deps.crypto))
    judge = await gateway.judge(ctx.workspace_id)
    if judge is None:
        raise ApiError(409, "judge_not_configured", "Set up a judge model to test a rule.")
    guardrail_ctx = GuardrailContext(
        workspace_id=ctx.workspace_id,
        direction="out",
        config={
            "policies": [
                {"name": body.name, "content": body.content_md, "enforcement": body.enforcement}
            ]
        },
        judge=judge,
    )
    try:
        verdict = await detector.check(body.sample_reply, guardrail_ctx)
    except Exception as error:  # A provider error must not carry its payload
        logger.warning("policy preview judge call failed", exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error
    return PolicyPreviewOut(
        violated=verdict.action != "allow",
        action=verdict.action,
        reason=verdict.detail,
        confidence=verdict.confidence,
    )


@policies_router.patch("/{policy_id}")
async def update_policy(
    policy_id: str, body: PolicyUpdate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> PolicyOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        # Locked first, so an overlapping save waits for this one (and two
        # content saves never take the same version number).
        await lock_parent(conn, "policies", policy_id)
        current = (
            await conn.execute(
                text("SELECT id, name, enforcement, enabled FROM policies WHERE id = :id"),
                {"id": policy_id},
            )
        ).first()
        if current is None:
            raise ApiError(404, "not_found", f"policy {policy_id} not found")
        # Any update touching a mandatory policy (currently mandatory,
        # or the patch promotes to mandatory) is owner/admin-only + audited.
        was_mandatory = current.enforcement == "mandatory"
        touches_mandatory = was_mandatory or body.enforcement == "mandatory"
        downgrades = was_mandatory and body.enforcement == "advisory"
        # Switching a rule off takes it off the enforcement path just as surely
        # as downgrading it does — a mandatory policy that is off stops pinning
        # `policy_compliance` on (0073). So it travels the same governance path
        # rather than being a one-click way around it, and gets its own audit
        # action so the log says which of the two happened.
        was_enabled = bool(current.enabled)
        toggles = body.enabled is not None and body.enabled != was_enabled
        if downgrades:
            action = "policy.downgrade"
        elif toggles:
            action = "policy.enable" if body.enabled else "policy.disable"
        else:
            action = "policy.update"
        audit_metadata = {
            "name": body.name or str(current.name),
            "old_enforcement": str(current.enforcement),
            "new_enforcement": body.enforcement or str(current.enforcement),
            "old_enabled": was_enabled,
            "new_enabled": was_enabled if body.enabled is None else body.enabled,
        }
        if touches_mandatory and not authz.can(_ENFORCE):
            # The denied row commits in its own transaction (this one rolls
            # back empty when the 403 raises).
            await _deny_mandatory_change(
                deps, ctx, action=action, target_id=policy_id, metadata=audit_metadata
            )
        if body.name is not None or body.enforcement is not None or body.enabled is not None:
            await conn.execute(
                text(
                    "UPDATE policies SET"
                    " name = COALESCE(:name, name),"
                    " enforcement = COALESCE(:enforcement, enforcement),"
                    " enabled = COALESCE(:enabled, enabled),"
                    " updated_at = now()"
                    " WHERE id = :id"
                ),
                {
                    "name": body.name,
                    "enforcement": body.enforcement,
                    "enabled": body.enabled,
                    "id": policy_id,
                },
            )
        if body.content_md is not None:
            version = await next_version(conn, "policies", policy_id)
            version_id = str(uuid7())
            await conn.execute(
                text(
                    "INSERT INTO policy_versions"
                    " (id, workspace_id, policy_id, version, content_md)"
                    " VALUES (:id, :workspace_id, :policy_id, :version, :content_md)"
                ),
                {
                    "id": version_id,
                    "workspace_id": ctx.workspace_id,
                    "policy_id": policy_id,
                    "version": version,
                    "content_md": body.content_md,
                },
            )
            await conn.execute(
                text(
                    "UPDATE policies SET active_version_id = :version_id, updated_at = now()"
                    " WHERE id = :id"
                ),
                {"version_id": version_id, "id": policy_id},
            )
        if touches_mandatory:
            await record_audit(
                conn,
                ctx,
                action=action,
                target_type="policy",
                target_id=policy_id,
                metadata=audit_metadata,
            )
        row = (
            await conn.execute(
                text(
                    "SELECT p.id, p.name, p.enforcement, p.enabled, p.created_at, p.updated_at,"
                    " v.content_md, v.version"
                    " FROM policies p"
                    " LEFT JOIN policy_versions v ON v.id = p.active_version_id"
                    " WHERE p.id = :id"
                ),
                {"id": policy_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"policy {policy_id} not found")
    await _rescan_workspace_skills(deps, ctx.workspace_id)
    return _policy_out(row)


@policies_router.delete("/{policy_id}", status_code=204, response_class=Response)
async def delete_policy(
    policy_id: str, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        current = (
            await conn.execute(
                text("SELECT name, enforcement FROM policies WHERE id = :id"),
                {"id": policy_id},
            )
        ).first()
        if current is None:
            raise ApiError(404, "not_found", f"policy {policy_id} not found")
        is_mandatory = current.enforcement == "mandatory"
        if is_mandatory and not authz.can(_ENFORCE):
            await _deny_mandatory_change(
                deps,
                ctx,
                action="policy.delete",
                target_id=policy_id,
                metadata={"name": str(current.name), "enforcement": "mandatory"},
            )
        await conn.execute(text("DELETE FROM policies WHERE id = :id"), {"id": policy_id})
        if is_mandatory:
            await record_audit(
                conn,
                ctx,
                action="policy.delete",
                target_type="policy",
                target_id=policy_id,
                metadata={"name": str(current.name), "enforcement": "mandatory"},
            )
    await _rescan_workspace_skills(deps, ctx.workspace_id)
    return Response(status_code=204)


async def _require_policy(conn: AsyncConnection, policy_id: str) -> None:
    """404 for both "no such policy" and "not this workspace's" — RLS turns
    the latter into a no-row, so they are indistinguishable by design."""
    exists = (
        await conn.execute(text("SELECT 1 FROM policies WHERE id = :id"), {"id": policy_id})
    ).first()
    if exists is None:
        raise ApiError(404, "not_found", f"policy {policy_id} not found")


@policies_router.get("/{policy_id}/versions")
async def list_policy_versions(
    policy_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> PolicyVersionPage:
    """The policy's history, newest first. Versions are append-only: an edit
    writes a new row, it never rewrites an old one."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_policy(conn, policy_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT v.id, v.version, v.created_at,"
                    " (v.id = p.active_version_id) AS is_active"
                    " FROM policy_versions v JOIN policies p ON p.id = v.policy_id"
                    " WHERE v.policy_id = :policy_id"
                    " ORDER BY v.version DESC"
                ),
                {"policy_id": policy_id},
            )
        ).all()
    return PolicyVersionPage(
        items=[
            PolicyVersionOut(
                id=str(row.id),
                version=int(row.version),
                created_at=row.created_at,
                is_active=bool(row.is_active),
            )
            for row in rows
        ]
    )


@policies_router.get("/{policy_id}/versions/{version}")
async def get_policy_version(
    policy_id: str, version: int, ctx: WorkspaceDep, deps: DepsDep
) -> PolicyVersionOut:
    """One historical version, with its content — what "Restore" reads."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_policy(conn, policy_id)
        row = (
            await conn.execute(
                text(
                    "SELECT v.id, v.version, v.created_at, v.content_md,"
                    " (v.id = p.active_version_id) AS is_active"
                    " FROM policy_versions v JOIN policies p ON p.id = v.policy_id"
                    " WHERE v.policy_id = :policy_id AND v.version = :version"
                ),
                {"policy_id": policy_id, "version": version},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"policy {policy_id} has no version {version}")
    return PolicyVersionOut(
        id=str(row.id),
        version=int(row.version),
        created_at=row.created_at,
        is_active=bool(row.is_active),
        content_md=str(row.content_md or ""),
    )
