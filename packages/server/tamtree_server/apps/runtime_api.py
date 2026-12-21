"""App Runtime admin surface — `/api/app-runtime` (batch 3).

The one screen that answers "can this workspace's App steps run, and where?".
Only App steps: Code steps and `code_run` are built-in code execution and
always run in the app's own sandbox, whatever this screen says.

**Desired state here, observed state from the reconciler.** A `POST` records
that this workspace wants a runtime; a `DELETE` records that it no longer does.
Neither touches a cluster: the reconciler (the next task in this batch) watches
these rows and makes the world match, then writes back what it saw. So `status`
never reads `ready` because someone asked nicely — it reads `ready` because a
pod answered a health check, which is the only claim worth showing an admin.

**Reading is a viewer act, changing it is an admin one.** The status is
operational transparency — an editor whose Code step just failed should be able
to see that the runtime is `provisioning` without asking anyone. Provisioning
one spends money and moves a tenant onto a different execution substrate, so it
sits with the other governance acts at `admin`, and both mutations are audited.

The endpoint is reported as a **host, never a full target**: an in-cluster
address is not a secret, but it is not a workspace admin's business either, and
the connectors surface set the precedent (host only, never credential material).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy import text

from tamtree_server.apps.runtime import (
    APP_RUNTIME_FEATURE,
    CHANNEL_CANARY,
    CHANNEL_STABLE,
    STATUS_DEPROVISIONING,
    STATUS_FAILED,
    STATUS_REQUESTED,
    LiftDecision,
    WorkspaceRuntime,
    evaluate_lift,
    load_runtime,
)
from tamtree_server.apps.runtime_egress import load_workspace_allowlist
from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

logger = logging.getLogger(__name__)

__all__ = ["app_runtime_router"]

app_runtime_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])


class AppRuntimeOut(BaseModel):
    """What this workspace's compute looks like, in the order an admin asks it.

    `tier` is where this workspace's App steps run: `app_runtime` (its pod
    can take them) or `unavailable` (no usable runtime, so App steps cannot
    run). It says nothing about Code steps, which always run in the app's own
    sandbox.
    """

    tier: str
    entitled: bool
    available: bool
    reason: str | None = None
    status: str | None = None
    status_reason: str | None = None
    endpoint_host: str | None = None
    contract_version: int | None = None
    agent_version: str | None = None
    image_digest: str | None = None
    isolation: dict[str, Any] = {}
    cpu_millis: int | None = None
    memory_mb: int | None = None
    max_timeout_s: int | None = None
    idle_gc_seconds: int | None = None
    #: `stable` or `canary` — which agent build this workspace rolls onto first.
    release_channel: str | None = None
    #: This workspace's listener port on the shared egress gateway (batch 5).
    #: Not a secret and not a credential — the gateway authenticates nobody, and
    #: what makes the port a tenant boundary is the CNI rule on the pod's own
    #: side. Shown because "which port is my runtime allowed out on" is the
    #: first question of any egress support ticket.
    egress_port: int | None = None
    #: The hosts this workspace's Code steps can reach *in the App Runtime* —
    #: its `code_egress_policies` bound, which the reconciler renders into the
    #: gateway. Empty is a real answer and the surface says so below.
    egress_allowlist: list[str] = []
    #: Written for an admin looking at an empty allowlist and wondering whether
    #: that means "everything" or "nothing". In this tier it means nothing.
    egress_note: str | None = None
    last_health_at: datetime | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


def _principal_user_id(principal: str) -> str | None:
    """The acting user's id when the principal is a user, else None — the same
    helper the other admin surfaces carry, for the same nullable column."""
    return principal[len("user:") :] if principal.startswith("user:") else None


def _endpoint_host(endpoint: str | None) -> str | None:
    """`dns:///runtime-abc.tenants:8443` → `runtime-abc.tenants`. Deliberately
    string surgery rather than a URL parse: a gRPC target is not a URL, and the
    only thing being shown is the part before the port."""
    if not endpoint:
        return None
    target = endpoint.rsplit("/", 1)[-1]
    host, _, _port = target.rpartition(":")
    return host or target


#: What an admin needs to know when their workspace has no host bound. The
#: subprocess tier reads an unset policy as "unrestricted"; the App Runtime
#: cannot — its egress is a gateway, and a gateway is an allowlist. Rather than
#: let that be discovered as a step timing out, the panel states it.
_NO_EGRESS_NOTE = (
    "No websites are allowed yet, so Code steps running in the App Runtime "
    "cannot reach any. Set the workspace's allowed websites to change that."
)

#: And when there is one: the same list governs both tiers, but only this tier
#: has two hard ceilings — there is no 'full internet access' behind the gateway,
#: and the one route out of the pod is an HTTP proxy. The protocol sentence is
#: here rather than only in the docs because the failure it prevents is silent
#: from the author's side: a step that opens a raw socket to a website the
#: allowlist permits gets a connection error naming nothing, on a host the panel
#: right above it lists as allowed.
_EGRESS_NOTE = (
    "Code steps running in the App Runtime can reach these websites and no "
    "others; 'Full internet access' is not available in this tier. Connections "
    "go over HTTP or HTTPS — code that opens a raw socket to an allowed website "
    "will not connect."
)


def _out(
    runtime: WorkspaceRuntime | None,
    *,
    tier: str,
    lift: LiftDecision,
    allowlist: tuple[str, ...] = (),
) -> AppRuntimeOut:
    if runtime is None:
        return AppRuntimeOut(
            tier=tier, entitled=lift.entitled, available=lift.lifted, reason=lift.reason
        )
    return AppRuntimeOut(
        tier=tier,
        entitled=lift.entitled,
        available=lift.lifted,
        reason=lift.reason,
        status=runtime.status,
        status_reason=runtime.status_reason,
        endpoint_host=_endpoint_host(runtime.endpoint),
        contract_version=runtime.contract_version,
        agent_version=runtime.agent_version,
        image_digest=runtime.image_digest,
        isolation=runtime.isolation,
        cpu_millis=runtime.cpu_millis,
        memory_mb=runtime.memory_mb,
        max_timeout_s=runtime.max_timeout_s,
        idle_gc_seconds=runtime.idle_gc_seconds,
        release_channel=runtime.release_channel,
        egress_port=runtime.egress_port,
        egress_allowlist=list(allowlist),
        egress_note=_EGRESS_NOTE if allowlist else _NO_EGRESS_NOTE,
        last_health_at=runtime.last_health_at,
        created_at=runtime.created_at,
        updated_at=runtime.updated_at,
    )


def _tier(lifted: bool) -> str:
    return "app_runtime" if lifted else "unavailable"


@app_runtime_router.get("/app-runtime")
async def get_app_runtime(ctx: WorkspaceDep, deps: DepsDep) -> AppRuntimeOut:
    """This workspace's runtime and the tier it puts it on. The lift is
    evaluated here the same way admission evaluates it, so what this screen says
    and what a publish does cannot disagree."""
    lift = await evaluate_lift(deps.db, deps.registry.entitlement_gate(), ctx.workspace_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        runtime = await load_runtime(conn, ctx.workspace_id)
        allowlist = await load_workspace_allowlist(conn, ctx.workspace_id)
    return _out(runtime, tier=_tier(lift.lifted), lift=lift, allowlist=allowlist)


@app_runtime_router.post("/app-runtime", status_code=201)
async def request_app_runtime(ctx: WorkspaceDep, deps: DepsDep) -> AppRuntimeOut:
    """Ask for a runtime. Writes the row the reconciler acts on and nothing else.

    A workspace that is already deprovisioning or has failed gets its existing
    row reset to `requested` rather than a 409: "ask again" is the intent in
    both cases, and making the caller delete a failed row first would be
    ceremony. A live row (`requested` through `ready`) is a 409, because a
    second request for a runtime that exists is a mistake worth naming.
    """
    gate = deps.registry.entitlement_gate()
    if not await gate.check(ctx.workspace_id, APP_RUNTIME_FEATURE):
        # 402, not 403: the feature exists and is being withheld by plan, which
        # is the distinction the connectors surface draws for the same reason.
        raise ApiError(
            402, "entitlement_denied", "this workspace's plan does not include the App Runtime"
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        existing = await load_runtime(conn, ctx.workspace_id)
        if existing is not None and existing.status not in (
            STATUS_DEPROVISIONING,
            STATUS_FAILED,
        ):
            raise ApiError(409, "conflict", "this workspace already has an App Runtime")
        await conn.execute(
            text(
                "INSERT INTO workspace_runtimes (workspace_id, status, requested_by)"
                " VALUES (:ws, :status, :by)"
                " ON CONFLICT (workspace_id) DO UPDATE SET"
                "  status = EXCLUDED.status, status_reason = NULL,"
                "  requested_by = EXCLUDED.requested_by, updated_at = now(),"
                # The clock the reconciler's provisioning timeout runs on starts
                # when the status changes, and asking again is a status change.
                "  status_since = now()"
            ),
            {
                "ws": ctx.workspace_id,
                "status": STATUS_REQUESTED,
                "by": _principal_user_id(ctx.principal),
            },
        )
        runtime = await load_runtime(conn, ctx.workspace_id)
        allowlist = await load_workspace_allowlist(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="app_runtime.requested",
            target_type="app_runtime",
            target_id=ctx.workspace_id,
            metadata={"previous_status": existing.status if existing else None},
        )
    await _ensure_reconcile(deps)
    # Nothing is provisioned yet, so nothing is lifted yet — say so rather than
    # implying the tier changed the moment the row was written.
    lift = await evaluate_lift(deps.db, deps.registry.entitlement_gate(), ctx.workspace_id)
    return _out(runtime, tier=_tier(lift.lifted), lift=lift, allowlist=allowlist)


async def _ensure_reconcile(deps: V1Deps) -> None:
    """The row just written is the reconciler's to act on, and on a self-host box
    with no chart or endpoint the api's boot may have removed its Schedule.
    Best-effort, like the boot's own: if Temporal is unreachable now, the
    next boot sees the row and installs it."""
    if deps.temporal_system is None:
        return
    from tamtree_server.runs.system_schedules import ensure_app_runtime_schedule

    try:
        await ensure_app_runtime_schedule(
            deps.temporal_system, interval_s=Settings().app_runtime_health_interval_s
        )
    except Exception as exc:
        logger.warning("app-runtime schedule ensure after a request failed: %s", exc)


class AppRuntimeChannelIn(BaseModel):
    """The one thing about a runtime an admin can change today.

    Limits (`cpu_millis`, `memory_mb`, `max_timeout_s`, `idle_gc_seconds`) land
    with a later product review and deliberately have no surface yet:
    the columns exist with defaults, and a knob shipped before the decision is a
    knob shipped without a maximum.
    """

    release_channel: str


@app_runtime_router.patch("/app-runtime")
async def set_app_runtime_channel(
    body: AppRuntimeChannelIn, ctx: WorkspaceDep, deps: DepsDep
) -> AppRuntimeOut:
    """Move this workspace between release channels (Pipeline A stage 8).

    `canary` means this workspace takes a new agent build as soon as a release
    names one, ahead of everyone else; `stable` means it waits until that build
    has been healthy on the canary fleet for the soak window. Internal
    workspaces are the intended canaries — that is the plan's "labeled set" —
    but it is offered to customers too, because a tenant who wants to see the
    next agent before their peers is asking for something reasonable and the
    alternative is them finding out at the same moment as production.

    Desired state, like the row itself: nothing here touches a cluster. The next
    reconcile picks the digest the channel implies, and the pod rolls then.
    Moving *out* of canary does not roll anything back — the workspace keeps the
    build it has until stable catches up, because a downgrade is a bigger event
    than a channel change and should be an explicit one.
    """
    channel = body.release_channel.strip().lower()
    if channel not in (CHANNEL_STABLE, CHANNEL_CANARY):
        raise ApiError(
            422,
            "invalid_channel",
            f"release_channel must be '{CHANNEL_STABLE}' or '{CHANNEL_CANARY}'",
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        existing = await load_runtime(conn, ctx.workspace_id)
        if existing is None:
            raise ApiError(404, "not_found", "this workspace has no App Runtime")
        await conn.execute(
            text(
                "UPDATE workspace_runtimes SET release_channel = :channel, updated_at = now()"
                " WHERE workspace_id = :ws"
            ),
            {"ws": ctx.workspace_id, "channel": channel},
        )
        runtime = await load_runtime(conn, ctx.workspace_id)
        allowlist = await load_workspace_allowlist(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="app_runtime.channel_changed",
            target_type="app_runtime",
            target_id=ctx.workspace_id,
            metadata={"from": existing.release_channel, "to": channel},
        )
    lift = await evaluate_lift(deps.db, deps.registry.entitlement_gate(), ctx.workspace_id)
    return _out(runtime, tier=_tier(lift.lifted), lift=lift, allowlist=allowlist)


@app_runtime_router.delete("/app-runtime", status_code=204)
async def release_app_runtime(ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Give the runtime back. Marks the row `deprovisioning`; the reconciler
    deletes it once the pod is gone, which is what makes "no row" mean "nothing
    is running for this tenant" rather than "nobody has written a row yet".

    Code steps stop being admitted immediately — the lift reads `status` — while
    in-flight work finishes against the pod that is still up. That ordering is
    deliberate: admission failing closed is the control, killing a running step
    is not.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        existing = await load_runtime(conn, ctx.workspace_id)
        if existing is None:
            raise ApiError(404, "not_found", "this workspace has no App Runtime")
        await conn.execute(
            text(
                "UPDATE workspace_runtimes SET status = :status, updated_at = now(),"
                " status_since = now() WHERE workspace_id = :ws"
            ),
            {"ws": ctx.workspace_id, "status": STATUS_DEPROVISIONING},
        )
        await record_audit(
            conn,
            ctx,
            action="app_runtime.released",
            target_type="app_runtime",
            target_id=ctx.workspace_id,
            metadata={"previous_status": existing.status},
        )
    return Response(status_code=204)
