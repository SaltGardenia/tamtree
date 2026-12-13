"""P8.1 (D-K12) `/api/vector-store-connections` — bring your own vector store.

Remote storage was configured by process-wide environment variables, so an
operator picked one endpoint for every tenant and a workspace could not bring its
own. A connection is that configuration made per-workspace and per-store: a name,
a registered provider, an optional §7 credential, and whatever `params` the
adapter's own manifest declares.

**Nothing here knows a vendor.** The provider is checked against the registry,
the params are validated against the adapter's `ExtensionManifest`, and the
credential requirement comes from the same manifest. Core knows how to validate a
`ParamField` list — it already does for every node — and knows nothing about
regions, index names or collection prefixes. That is the property that lets a
`connectors/` sub-project add a store without touching `packages/*` (BC5), and
the test for it registers a fake adapter with a novel manifest and creates a
connection against it with no production code changed.

**There is no probe route here.** G9's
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
from tamtree_plugin_sdk.vectorstore import DEFAULT_DISTANCE_METRIC, ConnectionConfigurable

from tamtree_server.auth import WorkspaceDep, require_workspace
from tamtree_server.db.tenant import set_tenant
from tamtree_server.store_egress import EgressPolicyError, guard_store_params
from tamtree_server.store_health import (
    StoreHealthOut,
    check_store_health,
    host_breakers,
    host_budget,
)
from tamtree_server.v1 import ApiError, DepsDep, V1Deps
from tamtree_server.vector_store_resolution import (
    CONNECTION_SELECT,
    ConnectionMisconfiguredError,
    adapter_for_connection,
    connection_params,
    resolve_kb_adapter,
)
from tamtree_server.vectorstores import UnknownVectorStoreError, resolve_adapter

# `adapter_for_connection` and `resolve_kb_adapter` live in
# `vector_store_resolution` so the workers can reach them without this router
# (MO7); they stay importable from here (D7).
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

_SELECT = CONNECTION_SELECT


class ConnectionCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    #: Validated against the registry, never against a list in this file — the
    #: whole reason the column has no CHECK constraint (D-K12).
    provider: str = Field(min_length=1, max_length=100)
    credential_id: str | None = None
    #: Vendor-shaped, and opaque here: validated against the adapter's declared
    #: `manifest.params` rather than against anything core understands.
    params: dict[str, Any] = Field(default_factory=dict)


class ConnectionUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    credential_id: str | None = None
    params: dict[str, Any] | None = None


class ConnectionUserOut(BaseModel):
    """A knowledge base that keeps something in a connection."""

    id: str
    name: str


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
    #: knowledge-plugins B1: this API process's breaker for the connection —
    #: `healthy`, `degraded` (recent failures, or one probe in flight) or
    #: `open` (searches refused until the cooldown passes). A worker keeps its
    #: own; this is the view from where the request landed.
    health: Literal["healthy", "degraded", "open"] = "healthy"
    #: 3.4: the knowledge bases that live here, or have an index generation
    #: here (a store move's old or new copy). Each one keeps it from deletion.
    used_by: list[ConnectionUserOut] = Field(default_factory=list)
    #: 3.4/2.4: collections here that a drop failed to remove, still retried.
    pending_drops: int = 0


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


async def _guard_hosts(params: dict[str, Any]) -> None:
    """3.1: refuse a connection that points where this deployment must not go."""
    try:
        await guard_store_params(params)
    except EgressPolicyError as error:
        raise ApiError(422, "egress_blocked", str(error)) from error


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
        rows = (await conn.execute(text(f"{_SELECT} ORDER BY name"))).all()
        users = await _users(conn)
        drops = await _drop_counts(conn)
    items = [_out(row) for row in rows]
    for item in items:
        item.health = connection_health(deps.registry, ctx.workspace_id, item.id)
        item.used_by = users.get(item.id, [])
        item.pending_drops = drops.get(item.id, 0)
    return ConnectionPage(items=items)


async def _users(conn: Any, connection_id: str | None = None) -> dict[str, list[ConnectionUserOut]]:
    """Each connection's knowledge bases: the ones that name it, and the ones
    with an index generation in it (2.2). By connection id, names in order."""
    rows = (
        await conn.execute(
            text(
                "SELECT DISTINCT used.connection_id, k.id, k.name FROM ("
                " SELECT vector_store_connection_id AS connection_id, id AS kb_id"
                "  FROM knowledge_bases WHERE vector_store_connection_id IS NOT NULL"
                " UNION SELECT connection_id, kb_id FROM kb_index_generations"
                "  WHERE connection_id IS NOT NULL"
                ") used JOIN knowledge_bases k ON k.id = used.kb_id"
                " WHERE CAST(:id AS uuid) IS NULL OR used.connection_id = CAST(:id AS uuid)"
                " ORDER BY k.name"
            ),
            {"id": connection_id},
        )
    ).all()
    found: dict[str, list[ConnectionUserOut]] = {}
    for row in rows:
        found.setdefault(str(row.connection_id), []).append(
            ConnectionUserOut(id=str(row.id), name=str(row.name))
        )
    return found


async def _drop_counts(conn: Any) -> dict[str, int]:
    rows = (
        await conn.execute(
            text(
                "SELECT connection_id, count(*) AS n FROM kb_store_tombstones"
                " WHERE connection_id IS NOT NULL GROUP BY connection_id"
            )
        )
    ).all()
    return {str(row.connection_id): int(row.n) for row in rows}


async def _check_credential(
    conn: Any, deps: V1Deps, provider: str, credential_id: str | None
) -> None:
    """3.6: the credential exists in this workspace (RLS makes another's
    invisible) and is a type the store accepts, said before the database's
    foreign key says it as "a connection with that name already exists"."""
    if not credential_id:
        return
    row = (
        await conn.execute(
            text("SELECT type FROM credentials WHERE id = CAST(:id AS uuid)"),
            {"id": credential_id},
        )
    ).first()
    if row is None:
        raise ApiError(422, "validation_error", "that credential does not exist in this workspace")
    manifest = extension_manifest_of(resolve_adapter(deps.registry, provider))
    accepted = sorted({c.type for c in (manifest.credentials if manifest else [])})
    if accepted and str(row.type) not in accepted:
        raise ApiError(
            422,
            "validation_error",
            f"this store takes a {' or '.join(accepted)} credential, not {row.type}",
        )


def _integrity(error: IntegrityError, name: str | None) -> ApiError:
    """3.6: a unique violation is a taken name; anything else (a credential
    deleted between the check and the write) is not, and says so."""
    if "unique" in str(error.orig).lower() or "duplicate" in str(error.orig).lower():
        return ApiError(409, "conflict", f"a connection named {name!r} already exists")
    return ApiError(422, "validation_error", "that credential does not exist in this workspace")


@connections_router.post("", status_code=201)
async def create_connection(
    body: ConnectionCreate, ctx: WorkspaceDep, deps: DepsDep
) -> ConnectionOut:
    params = validate_connection(deps, body.provider, body.params, body.credential_id)
    await _guard_hosts(params)
    connection_id = str(uuid7())
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        await _check_credential(conn, deps, body.provider, body.credential_id)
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
            raise _integrity(error, body.name) from error
        row = (await conn.execute(text(f"{_SELECT} WHERE id = :id"), {"id": connection_id})).first()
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
            await conn.execute(text(f"{_SELECT} WHERE id = :id"), {"id": connection_id})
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
        await _guard_hosts(validated)
        await _check_credential(conn, deps, current.provider, credential_id)
        fields: dict[str, Any] = {"params": json.dumps(validated), "credential_id": credential_id}
        if body.name is not None:
            fields["name"] = body.name
        assignments = ", ".join(
            f"{key} = CAST(:{key} AS jsonb)" if key == "params" else f"{key} = :{key}"
            for key in fields
        )
        try:
            await conn.execute(
                text(
                    f"UPDATE vector_store_connections SET {assignments}, updated_at = now()"
                    " WHERE id = :id"
                ),
                {**fields, "id": connection_id},
            )
        except IntegrityError as error:
            raise _integrity(error, body.name) from error
        row = (await conn.execute(text(f"{_SELECT} WHERE id = :id"), {"id": connection_id})).first()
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
        # 2.2: a KB with an index generation here counts too (the old copy
        # of a store move waiting to retire, or a rebuild's new one).
        in_use = (await _users(conn, connection_id)).get(connection_id, [])
        if in_use:
            names = ", ".join(user.name for user in in_use)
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


class PendingDropOut(BaseModel):
    """2.4: a collection a drop failed to remove. Retried every few minutes
    while its connection exists; one whose connection is gone waits for
    someone to remove it by hand and say so."""

    id: str
    connection_id: str | None
    #: `None` once the connection is deleted.
    connection_name: str | None
    vector_store: str
    index_key: str
    reason: str
    attempts: int
    last_error: str
    created_at: datetime
    last_attempt_at: datetime


class PendingDropPage(BaseModel):
    items: list[PendingDropOut]


@connections_router.get("/pending-drops")
async def list_pending_drops(ctx: WorkspaceDep, deps: DepsDep) -> PendingDropPage:
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT t.id, t.connection_id, c.name AS connection_name, t.vector_store,"
                    " t.index_key, t.reason, t.attempts, t.last_error, t.created_at,"
                    " t.last_attempt_at FROM kb_store_tombstones t"
                    " LEFT JOIN vector_store_connections c ON c.id = t.connection_id"
                    " ORDER BY t.created_at"
                )
            )
        ).all()
    return PendingDropPage(
        items=[
            PendingDropOut(
                id=str(row.id),
                connection_id=str(row.connection_id) if row.connection_id is not None else None,
                connection_name=(
                    str(row.connection_name) if row.connection_name is not None else None
                ),
                vector_store=str(row.vector_store or ""),
                index_key=str(row.index_key),
                reason=str(row.reason),
                attempts=int(row.attempts),
                last_error=str(row.last_error or ""),
                created_at=row.created_at,
                last_attempt_at=row.last_attempt_at,
            )
            for row in rows
        ]
    )


@connections_router.delete("/pending-drops/{drop_id}", status_code=204)
async def forget_pending_drop(drop_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Stop retrying: someone removed the collection themselves, or it no
    longer matters. Tamtree never deletes anything for this."""
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        gone = (
            await conn.execute(
                text("DELETE FROM kb_store_tombstones WHERE id = :id RETURNING id"),
                {"id": drop_id},
            )
        ).first()
    if gone is None:
        raise ApiError(404, "not_found", f"pending drop {drop_id} not found")
    return Response(status_code=204)


@connections_router.post("/{connection_id}/health")
async def connection_health_check(
    connection_id: str, ctx: WorkspaceDep, deps: DepsDep, refresh: bool = False
) -> StoreHealthOut:
    """B5: probe this connection's store, cached for a short while.

    The adapter's own `health()` when it has one (`HealthCheckable`), and this
    process's breaker either way. Separate from the extensions probe, which
    validates a configuration *before* it is saved; this asks whether a saved
    one is reachable now.
    """
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        row = (await conn.execute(text(f"{_SELECT} WHERE id = :id"), {"id": connection_id})).first()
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
        except (UnknownVectorStoreError, ConnectionMisconfiguredError) as error:
            raise ApiError(422, "validation_error", str(error)) from error
    return await check_store_health(
        adapter,
        workspace_id=ctx.workspace_id,
        key=f"connection:{connection_id}",
        breakers=host_breakers(deps.registry),
        budget=host_budget(deps.registry),
        refresh=refresh,
    )


# -- 4.8 (3.3): does an embedding model fit this store? ------------------------


class FitCheckIn(BaseModel):
    #: The embedding profile's name; empty is the workspace default.
    embed_profile: str = ""
    distance_metric: str = DEFAULT_DISTANCE_METRIC


class FitCheckOut(BaseModel):
    """Whether vectors from `embed_profile` fit this connection's store.

    `ok` is `None` when a side could not be read (no embedding model, or a
    store that offers no probe): then `message` says what is unknown, and
    nothing is refused on a guess."""

    ok: bool | None
    dim: int | None = None
    max_dims: int | None = None
    metric: str
    metrics: list[str] = Field(default_factory=list)
    connection_name: str
    message: str


#: What the embedding model is asked to embed to learn its width. A few tokens.
_FIT_PROBE_TEXT = "dimension check"


@connections_router.post("/{connection_id}/fit")
async def connection_fit_check(
    connection_id: str, body: FitCheckIn, ctx: WorkspaceDep, deps: DepsDep
) -> FitCheckOut:
    """4.8 (3.3): "Ready to index: 1536-d cosine into *Qdrant prod*", or why
    not. The width comes from embedding one short text with the profile (the
    only way to know it for a remote model); the store's limits come from its
    probe, run with the saved configuration."""
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        row = (await conn.execute(text(f"{_SELECT} WHERE id = :id"), {"id": connection_id})).first()
    if row is None:
        raise ApiError(404, "not_found", f"connection {connection_id} not found")
    name = str(row.name)
    metric = body.distance_metric or DEFAULT_DISTANCE_METRIC

    dim, dim_problem = await embedding_width(deps, ctx.workspace_id, body.embed_profile)
    max_dims, metrics, store_problem = await _store_limits(deps, ctx.workspace_id, row)

    def out(ok: bool | None, message: str) -> FitCheckOut:
        return FitCheckOut(
            ok=ok,
            dim=dim,
            max_dims=max_dims,
            metric=metric,
            metrics=metrics,
            connection_name=name,
            message=message,
        )

    if dim is not None and max_dims is not None and dim > max_dims:
        return out(
            False,
            f"This embedding model makes {dim}-dimension vectors, and {name} holds at most "
            f"{max_dims}. Choose a smaller model or another store.",
        )
    if metrics and metric not in metrics:
        return out(
            False,
            f"{name} doesn't support the {metric} distance metric; it offers {', '.join(metrics)}.",
        )
    if dim is None:
        return out(None, dim_problem or "Couldn't tell how wide this model's vectors are.")
    if store_problem:
        return out(None, f"Ready to index {dim}-d {metric}; {store_problem}")
    return out(True, f"Ready to index: {dim}-d {metric} into {name}.")


async def embedding_width(
    deps: V1Deps, workspace_id: str, embed_profile: str
) -> tuple[int | None, str]:
    """The profile's vector width, by embedding one short text."""
    from tamtree_ai.embeddings import embed_texts

    from tamtree_server.modelresolver import PostgresModelResolver

    if deps.crypto is None:
        return None, "This instance cannot read model credentials."
    models = PostgresModelResolver(deps.db, deps.crypto)
    profile = (
        await models.resolve_profile(workspace_id, embed_profile)
        if embed_profile
        else await models.resolve_builtin(workspace_id, "embedding")
    )
    if profile is None:
        return None, (
            f"The embedding model {embed_profile!r} was not found."
            if embed_profile
            else "No embedding model is set up yet. Add one under Models."
        )
    try:
        batch = await embed_texts(
            profile, [_FIT_PROBE_TEXT], registry=deps.registry, timeout=20.0, num_retries=0
        )
    except Exception as error:  # the model's own failure, said plainly
        return None, f"The embedding model didn't answer: {error}"
    vectors = getattr(batch, "vectors", None) or []
    return (len(vectors[0]), "") if vectors else (None, "The embedding model returned nothing.")


async def _store_limits(
    deps: V1Deps, workspace_id: str, row: Any
) -> tuple[int | None, list[str], str]:
    """The store's widest vectors and its metrics, from its probe."""
    implementation = deps.registry.vector_stores().get(str(row.provider))
    manifest = extension_manifest_of(implementation) if implementation is not None else None
    probe = getattr(implementation, "probe", None)
    if manifest is None or not manifest.supports_probe or not callable(probe):
        return None, [], "this store can't report its limits, so they were not checked."
    credential: dict[str, str] | None = None
    host = deps.registry.host
    if row.credential_id is not None and host is not None:
        credential = await host.credential(workspace_id, str(row.credential_id))
    try:
        params = connection_params(row)
        await guard_store_params(params)
        result = await probe(params, credential=credential)
    except Exception as error:
        return None, [], f"the store's limits couldn't be read ({error})."
    data = result if isinstance(result, dict) else {}
    raw_max = data.get("max_dims")
    raw_metrics = data.get("metrics")
    return (
        int(raw_max) if isinstance(raw_max, int) else None,
        [str(m) for m in raw_metrics] if isinstance(raw_metrics, list) else [],
        "" if data.get("ok", True) else f"the store's probe failed: {data.get('detail') or ''}",
    )


# -- Phase 6 (ADR D3): the collections a connection can attach ------------------


class CollectionListOut(BaseModel):
    items: list[str]


class CollectionOut(BaseModel):
    """What an existing collection holds, for the attach form to map."""

    name: str
    dim: int
    metric: str | None
    count: int
    fields: list[str]
    vectors: list[str]


async def _attachable(deps: V1Deps, workspace_id: str, connection_id: str) -> Any:
    from tamtree_plugin_sdk.vectorstore import AttachableCollections

    async with deps.db.begin() as conn:
        await set_tenant(conn, workspace_id)
        row = (await conn.execute(text(f"{_SELECT} WHERE id = :id"), {"id": connection_id})).first()
        if row is None:
            raise ApiError(404, "not_found", f"connection {connection_id} not found")
        try:
            adapter = await resolve_kb_adapter(
                conn,
                deps.registry,
                workspace_id=workspace_id,
                vector_store=str(row.provider),
                connection_id=connection_id,
            )
        except (UnknownVectorStoreError, ConnectionMisconfiguredError) as error:
            raise ApiError(422, "validation_error", str(error)) from error
    if not isinstance(adapter, AttachableCollections):
        raise ApiError(
            422, "validation_error", f"the {row.provider!r} store can't attach a collection"
        )
    return adapter


@connections_router.get("/{connection_id}/collections")
async def list_connection_collections(
    connection_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> CollectionListOut:
    """ADR D3: the collections this connection's credential can see."""
    adapter = await _attachable(deps, ctx.workspace_id, connection_id)
    return CollectionListOut(items=await adapter.list_collections(ctx.workspace_id))


@connections_router.get("/{connection_id}/collections/{collection}")
async def describe_connection_collection(
    connection_id: str, collection: str, ctx: WorkspaceDep, deps: DepsDep
) -> CollectionOut:
    """ADR D3: one collection's width, metric, size, fields and vectors."""
    adapter = await _attachable(deps, ctx.workspace_id, connection_id)
    info = await adapter.describe_collection(ctx.workspace_id, collection)
    if info is None:
        raise ApiError(404, "not_found", f"there is no collection {collection!r} there")
    return CollectionOut(name=collection, **info.model_dump())
