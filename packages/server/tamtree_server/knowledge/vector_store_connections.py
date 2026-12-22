"""`/api/vector-store-connections` — bring your own vector store.

Remote storage was configured by process-wide environment variables, so an
operator picked one endpoint for every tenant and a workspace could not bring its
own. A connection is that configuration made per-workspace and per-store: a name,
a registered provider, an optional credential, and whatever `params` the
adapter's own manifest declares.

**Nothing here knows a vendor.** The provider is checked against the registry,
the params are validated against the adapter's `ExtensionManifest`, and the
credential requirement comes from the same manifest. Core knows how to validate a
`ParamField` list — it already does for every node — and knows nothing about
regions, index names or collection prefixes. That is the property that lets a
`connectors/` sub-project add a store without touching `packages/*`, and
the test for it registers a fake adapter with a novel manifest and creates a
connection against it with no production code changed.

**There is no probe route here.** The
`POST /api/extensions/vector_stores/{name}/probe` validates a config *before* it
is saved, which is what the UX needs; a second probe on a saved row would test
the wrong thing at the wrong time.
"""

import json
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from tamtree_kernel.breaker import BreakerStatus
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.extension_manifest import extension_manifest_of
from tamtree_plugin_sdk.manifest import ParamField
from tamtree_plugin_sdk.vectorstore import ConnectionConfigurable

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.sql_parts import set_clause
from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge.vector_store_resolution import (
    CONNECTION_SELECT,
    adapter_for_connection,
    connection_params,
    resolve_kb_adapter,
)
from tamtree_server.knowledge.vector_stores import UnknownVectorStoreError, resolve_adapter
from tamtree_server.platform.store_health import (
    StoreHealthOut,
    check_store_health,
    host_breakers,
    host_budget,
)
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

# `adapter_for_connection` and `resolve_kb_adapter` live in
# `vector_store_resolution` so the workers can reach them without this router;
# they stay importable from here.
__all__ = [
    "adapter_for_connection",
    "resolve_kb_adapter",
    "validate_connection",
    "vector_store_connections_router",
]

connections_router = APIRouter(
    prefix="/api/vector-store-connections", dependencies=[Depends(require_workspace)]
)
vector_store_connections_router = connections_router

_UPDATE_COLUMNS = ("params", "credential_id", "name")


class ConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    #: Validated against the registry, never against a list in this file — the
    #: whole reason the column has no CHECK constraint.
    provider: str = Field(min_length=1, max_length=100)
    credential_id: str | None = None
    #: Vendor-shaped, and opaque here: validated against the adapter's declared
    #: `manifest.params` rather than against anything core understands.
    params: dict[str, Any] = Field(default_factory=dict)


class ConnectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    credential_id: str | None = None
    params: dict[str, Any] | None = None


class ConnectionOut(BaseModel):
    id: str
    name: str
    provider: str
    credential_id: str | None
    #: Echoed as stored. Secrets never live here — they are in the credential —
    #: so there is nothing to mask, and masking would break the edit form.
    params: dict[str, Any]
    created_at: datetime
    updated_at: datetime
    #: This API process's breaker for the connection —
    #: `healthy`, `degraded` (recent failures, or one probe in flight) or
    #: `open` (searches refused until the cooldown passes). A worker keeps its
    #: own; this is the view from where the request landed.
    health: Literal["healthy", "degraded", "open"] = "healthy"


def connection_health(registry: Any, workspace_id: str, connection_id: str) -> BreakerStatus:
    """The breaker state retrieval keeps for a connection (`connection:<id>`)."""
    board = getattr(getattr(registry, "host", None), "breakers", None)
    if board is None:
        return "healthy"
    status: BreakerStatus = board.status(workspace_id, f"connection:{connection_id}")
    return status


class ConnectionPage(BaseModel):
    items: list[ConnectionOut]


def _out(row: Any) -> ConnectionOut:
    return ConnectionOut(
        id=str(row.id),
        name=str(row.name),
        provider=str(row.provider),
        credential_id=str(row.credential_id) if row.credential_id is not None else None,
        params=connection_params(row),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _validate_params(fields: list[ParamField], params: dict[str, Any]) -> dict[str, Any]:
    """Check a connection's `params` against the adapter's declared fields.

    Three refusals, each naming the field, because each is a mistake a person
    makes while filling in a form and can fix from the message alone: a missing
    required field, a key the adapter never declared (almost always a typo for
    one it did), and a value of the wrong shape.

    Unknown keys are refused rather than dropped. Storing a key the adapter will
    never read is how a connection ends up looking configured and behaving as
    though it is not — the user sets `api_key` on a store that declares
    `apiKey`, sees it saved, and gets an auth error they cannot connect to
    anything they typed.
    """
    declared = {field.name: field for field in fields}
    unknown = sorted(set(params) - set(declared))
    if unknown:
        raise ApiError(
            422,
            "validation_error",
            f"this store does not accept {', '.join(unknown)}"
            + (f" (it accepts: {', '.join(sorted(declared))})" if declared else ""),
        )
    resolved: dict[str, Any] = {}
    for name, field in declared.items():
        if name not in params or params[name] in (None, ""):
            # A required field with a default is satisfied by it. The form shows
            # the default as already chosen and posts only what the user
            # touched, so refusing here failed a save the probe had just passed.
            if field.default is not None:
                resolved[name] = field.default
            elif field.required:
                raise ApiError(422, "validation_error", f"{field.label} is required")
            continue
        resolved[name] = _coerce(field, params[name])
    return resolved


def _coerce(field: ParamField, value: Any) -> Any:
    """One declared field's value, in the type it was declared as.

    Coerced rather than merely checked because a form posts strings: `"8080"`
    for a number field is the browser being a browser, not the user being wrong.
    A value that cannot be coerced is refused by name.
    """
    if field.type == "number":
        try:
            return int(value) if str(value).strip().lstrip("-").isdigit() else float(value)
        except (TypeError, ValueError):
            raise ApiError(422, "validation_error", f"{field.label} must be a number") from None
    if field.type == "boolean":
        if isinstance(value, bool):
            return value
        if str(value).strip().lower() in ("true", "false"):
            return str(value).strip().lower() == "true"
        raise ApiError(422, "validation_error", f"{field.label} must be true or false")
    if field.type in ("json", "collection"):
        return value
    return str(value)


def validate_connection(
    deps: V1Deps, provider: str, params: dict[str, Any], credential_id: str | None
) -> dict[str, Any]:
    """Resolve the provider and validate a candidate connection against it.

    Returns the normalized params. Every refusal is a 422 the user can act on,
    and the provider one lists what *is* registered — "unknown store" alone
    leaves a reader unable to tell a typo from a plugin they never installed.
    """
    try:
        adapter = resolve_adapter(deps.registry, provider)
    except UnknownVectorStoreError as error:
        raise ApiError(422, "validation_error", str(error)) from error
    if not isinstance(adapter, ConnectionConfigurable):
        # The built-in store is the case: it is configured by the deployment,
        # not per workspace, and a connection row pointing at it would be a
        # setting with nowhere to apply.
        raise ApiError(
            422,
            "validation_error",
            f"the {provider} store is configured by this deployment and cannot take"
            " a per-workspace connection",
        )
    manifest = extension_manifest_of(adapter)
    fields = list(manifest.params) if manifest is not None else []
    required_credentials = [c for c in (manifest.credentials if manifest else []) if c.required]
    if required_credentials and not credential_id:
        # Named by *type*, which is what the user then goes and creates — an
        # error saying "a credential is required" leaves them guessing which.
        types = ", ".join(sorted({c.type for c in required_credentials}))
        raise ApiError(422, "validation_error", f"this store needs a {types} credential")
    return _validate_params(fields, params)


@connections_router.get("")
async def list_connections(ctx: WorkspaceDep, deps: DepsDep) -> ConnectionPage:
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        rows = (await conn.execute(text(f"{CONNECTION_SELECT} ORDER BY name"))).all()
    items = [_out(row) for row in rows]
    for item in items:
        item.health = connection_health(deps.registry, ctx.workspace_id, item.id)
    return ConnectionPage(items=items)


@connections_router.post("", status_code=201)
async def create_connection(
    body: ConnectionCreate, ctx: WorkspaceDep, deps: DepsDep
) -> ConnectionOut:
    params = validate_connection(deps, body.provider, body.params, body.credential_id)
    connection_id = str(uuid7())
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        try:
            await conn.execute(
                text(
                    "INSERT INTO vector_store_connections"
                    " (id, workspace_id, name, provider, credential_id, params)"
                    " VALUES (:id, :ws, :name, :provider, :cred, CAST(:params AS jsonb))"
                ),
                {
                    "id": connection_id,
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "provider": body.provider,
                    "cred": body.credential_id,
                    "params": json.dumps(params),
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409, "conflict", f"a connection named {body.name!r} already exists"
            ) from error
        row = (
            await conn.execute(text(f"{CONNECTION_SELECT} WHERE id = :id"), {"id": connection_id})
        ).first()
    if row is None:
        raise ApiError(500, "internal", "connection create failed")
    return _out(row)


@connections_router.patch("/{connection_id}")
async def update_connection(
    connection_id: str, body: ConnectionUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> ConnectionOut:
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        existing = (
            await conn.execute(text(f"{CONNECTION_SELECT} WHERE id = :id"), {"id": connection_id})
        ).first()
        if existing is None:
            raise ApiError(404, "not_found", f"connection {connection_id} not found")
        current = _out(existing)
        # Params are re-validated as a whole against the provider that is
        # already stored: a connection's provider is not editable, because
        # changing it would leave params from one adapter's manifest bound to
        # another's, and there is no sensible partial answer to that.
        params = current.params if body.params is None else body.params
        credential_id = (
            current.credential_id
            if "credential_id" not in body.model_fields_set
            else body.credential_id
        )
        validated = validate_connection(deps, current.provider, params, credential_id)
        fields: dict[str, Any] = {"params": json.dumps(validated), "credential_id": credential_id}
        if body.name is not None:
            fields["name"] = body.name
        assignments = set_clause(fields, _UPDATE_COLUMNS, jsonb=("params",))
        try:
            await conn.execute(
                text(
                    f"UPDATE vector_store_connections SET {assignments}, updated_at = now()"
                    " WHERE id = :id"
                ),
                {**fields, "id": connection_id},
            )
        except IntegrityError as error:
            raise ApiError(409, "conflict", "a connection with that name already exists") from error
        row = (
            await conn.execute(text(f"{CONNECTION_SELECT} WHERE id = :id"), {"id": connection_id})
        ).first()
    if row is None:
        raise ApiError(500, "internal", "connection update failed")
    return _out(row)


@connections_router.delete("/{connection_id}", status_code=204)
async def delete_connection(connection_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Refuse while a knowledge base is using it, naming which.

    The FK is `ON DELETE RESTRICT`, so the database would refuse anyway — this
    turns that into an answer the user can act on. Silently repointing those KBs
    at the built-in store would leave them searching an empty collection while
    reporting success.
    """
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        in_use = (
            await conn.execute(
                text(
                    "SELECT name FROM knowledge_bases"
                    " WHERE vector_store_connection_id = :id ORDER BY name"
                ),
                {"id": connection_id},
            )
        ).all()
        if in_use:
            names = ", ".join(str(row.name) for row in in_use)
            raise ApiError(
                409,
                "conflict",
                f"this connection is in use by {names} — point them elsewhere first",
            )
        deleted = (
            await conn.execute(
                text("DELETE FROM vector_store_connections WHERE id = :id RETURNING id"),
                {"id": connection_id},
            )
        ).first()
    if deleted is None:
        raise ApiError(404, "not_found", f"connection {connection_id} not found")
    return Response(status_code=204)


@connections_router.post("/{connection_id}/health")
async def connection_health_check(
    connection_id: str, ctx: WorkspaceDep, deps: DepsDep, refresh: bool = False
) -> StoreHealthOut:
    """Probe this connection's store, cached for a short while.

    The adapter's own `health()` when it has one (`HealthCheckable`), and this
    process's breaker either way. Separate from the extensions probe, which
    validates a configuration *before* it is saved; this asks whether a saved
    one is reachable now.
    """
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        row = (
            await conn.execute(text(f"{CONNECTION_SELECT} WHERE id = :id"), {"id": connection_id})
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"connection {connection_id} not found")
        try:
            adapter = await resolve_kb_adapter(
                conn,
                deps.registry,
                workspace_id=ctx.workspace_id,
                vector_store=str(row.provider),
                connection_id=connection_id,
            )
        except UnknownVectorStoreError as error:
            raise ApiError(422, "validation_error", str(error)) from error
    return await check_store_health(
        adapter,
        workspace_id=ctx.workspace_id,
        key=f"connection:{connection_id}",
        breakers=host_breakers(deps.registry),
        budget=host_budget(deps.registry),
        refresh=refresh,
    )
