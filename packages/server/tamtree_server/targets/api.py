"""Verified targets: `/api/targets`.

Every member sees the workspace's Targets and their state; admins add,
verify, change and delete them (`write:targets`). Adding, deleting and
turning the intrusive-scans flag on or off are audited. The rules, checks
and SQL live in `tamtree_engine.targets`, which the daily re-check shares.

A check reaches out from the API process to a host the member named. The
HTTP check goes through the egress policy (private ranges refused where the
deployment refuses them) and follows no redirect; the DNS check only reads a
TXT record.
"""

import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from tamtree_engine.targets.rules import (
    TOKEN_PREFIX,
    WELL_KNOWN_PATH,
    TargetError,
    apply_check,
    new_token,
    normalize_value,
)
from tamtree_engine.targets.store import (
    TargetRow,
    delete_target,
    get_target,
    insert_target,
    list_targets,
    record_check,
    set_options,
)
from tamtree_engine.targets.verify import default_verifiers, verify_target

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import V1Deps, base_deps
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings

__all__ = ["targets_router"]

DepsDep = Annotated[V1Deps, Depends(base_deps)]

targets_router = APIRouter(prefix="/api/targets", dependencies=[Depends(require_workspace)])


class TargetCreate(BaseModel):
    kind: Literal["domain", "url"]
    value: str = Field(min_length=1, max_length=2048)
    method: Literal["dns", "http"]
    #: Cover every subdomain too. DNS on a domain only: a file on one host
    #: proves nothing about its siblings.
    include_subdomains: bool = False


class TargetUpdate(BaseModel):
    intrusive: bool | None = None
    pacing: Literal["gentle", "standard"] | None = None


class TargetInstructions(BaseModel):
    """What the member puts in place to verify, worded for the method."""

    #: DNS: the TXT record's name and value. HTTP: the file's URL and content.
    location: str
    content: str


class TargetOut(BaseModel):
    id: str
    kind: Literal["domain", "url"]
    value: str
    include_subdomains: bool
    method: Literal["dns", "http"]
    state: Literal["pending", "verified", "lapsed"]
    failures: int
    last_error: str | None
    verified_at: datetime | None
    last_checked_at: datetime | None
    intrusive: bool
    pacing: Literal["gentle", "standard"]
    instructions: TargetInstructions
    created_at: datetime
    updated_at: datetime


class TargetPage(BaseModel):
    items: list[TargetOut]


def _instructions(row: TargetRow) -> TargetInstructions:
    url = urlsplit(row.value) if row.kind == "url" else None
    if row.method == "dns":
        host = row.value if url is None else str(url.hostname)
        return TargetInstructions(location=host, content=f"{TOKEN_PREFIX}{row.token}")
    origin = f"https://{row.value}" if url is None else f"{url.scheme}://{url.netloc}"
    return TargetInstructions(location=origin + WELL_KNOWN_PATH, content=row.token)


def _out(row: TargetRow) -> TargetOut:
    return TargetOut(
        id=row.id,
        kind=row.kind,
        value=row.value,
        include_subdomains=row.include_subdomains,
        method=row.method,
        state=row.state,
        failures=row.failures,
        last_error=row.last_error,
        verified_at=row.verified_at,
        last_checked_at=row.last_checked_at,
        intrusive=row.intrusive,
        pacing=row.pacing,  # type: ignore[arg-type]
        instructions=_instructions(row),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _check_id(target_id: str) -> None:
    try:
        uuid.UUID(target_id)
    except ValueError as error:
        raise ApiError(404, "not_found", "target not found") from error


def _user_id(principal: str) -> str | None:
    kind, _, rest = principal.partition(":")
    if kind != "user":
        return None
    try:
        return str(uuid.UUID(rest))
    except ValueError:
        return None


@targets_router.get("")
async def list_workspace_targets(ctx: WorkspaceDep, deps: DepsDep) -> TargetPage:
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = await list_targets(conn)
    return TargetPage(items=[_out(row) for row in rows])


@targets_router.post("", status_code=201)
async def create_target(body: TargetCreate, ctx: WorkspaceDep, deps: DepsDep) -> TargetOut:
    try:
        value = normalize_value(body.kind, body.value)
    except TargetError as error:
        raise ApiError(422, "validation_error", str(error)) from None
    if body.include_subdomains and not (body.kind == "domain" and body.method == "dns"):
        raise ApiError(
            422,
            "validation_error",
            "Subdomains can be included only for a domain verified by DNS.",
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await insert_target(
            conn,
            workspace_id=ctx.workspace_id,
            kind=body.kind,
            value=value,
            method=body.method,
            include_subdomains=body.include_subdomains,
            token=new_token(),
            created_by=_user_id(ctx.principal),
        )
        if row is None:
            raise ApiError(409, "conflict", f"{value} is already a target in this workspace.")
        await record_audit(
            conn,
            ctx,
            action="target.create",
            target_type="target",
            target_id=row.id,
            metadata={"kind": row.kind, "value": row.value, "method": row.method},
        )
    return _out(row)


@targets_router.get("/{target_id}")
async def read_target(target_id: str, ctx: WorkspaceDep, deps: DepsDep) -> TargetOut:
    _check_id(target_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await get_target(conn, target_id)
    if row is None:
        raise ApiError(404, "not_found", "target not found")
    return _out(row)


@targets_router.post("/{target_id}/verify")
async def verify_workspace_target(
    target_id: str, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> TargetOut:
    """Check now. Verifies a pending or lapsed Target when the token is in
    place; on a verified one it is a re-check, and a failure counts toward
    lapsing it just as the daily one does. The check runs outside any
    transaction."""
    _check_id(target_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await get_target(conn, target_id)
    if row is None:
        raise ApiError(404, "not_found", "target not found")
    settings = getattr(request.app.state, "settings", None) or Settings()
    result = await verify_target(
        default_verifiers(block_private=settings.egress_block_private_effective()),
        kind=row.kind,
        value=row.value,
        method=row.method,
        token=row.token,
    )
    now = datetime.now(UTC)
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await get_target(conn, target_id)
        if current is None:
            raise ApiError(404, "not_found", "target not found")
        outcome = apply_check(
            current.state,
            current.failures,
            current.verified_at,
            ok=result.ok,
            error=result.error,
            now=now,
        )
        updated = await record_check(conn, target_id, outcome, now)
    if updated is None:
        raise ApiError(404, "not_found", "target not found")
    return _out(updated)


@targets_router.patch("/{target_id}")
async def update_target(
    target_id: str, body: TargetUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> TargetOut:
    _check_id(target_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        before = await get_target(conn, target_id)
        if before is None:
            raise ApiError(404, "not_found", "target not found")
        row = await set_options(
            conn,
            target_id,
            intrusive=body.intrusive,
            pacing=body.pacing,
            now=datetime.now(UTC),
        )
        if row is None:
            raise ApiError(404, "not_found", "target not found")
        if row.intrusive != before.intrusive:
            action = "target.intrusive_on" if row.intrusive else "target.intrusive_off"
        elif row.pacing != before.pacing:
            action = "target.update"
        else:
            action = None
        if action is not None:
            await record_audit(
                conn,
                ctx,
                action=action,
                target_type="target",
                target_id=row.id,
                metadata={"value": row.value, "intrusive": row.intrusive, "pacing": row.pacing},
            )
    return _out(row)


@targets_router.delete("/{target_id}", status_code=204)
async def remove_target(target_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    _check_id(target_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await get_target(conn, target_id)
        if row is None or not await delete_target(conn, target_id):
            raise ApiError(404, "not_found", "target not found")
        await record_audit(
            conn,
            ctx,
            action="target.delete",
            target_type="target",
            target_id=target_id,
            metadata={"kind": row.kind, "value": row.value},
        )
    return Response(status_code=204)
