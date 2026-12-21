"""Which adapter a knowledge base's vectors live in, without the router.

Split out of `vector_store_connections`. The router imports FastAPI, auth
and `/v1`, and `v1` brings the MCP server and uvicorn with it, so every worker
that searched or ingested a knowledge base paid ~80 MB for an HTTP surface it
never serves. The worker needs only what is here: read a connection row and bind
its adapter. `vector_store_connections` re-exports both names.
"""

import json
from typing import Any

from sqlalchemy import text
from tamtree_plugin_sdk.vectorstore import ConnectionConfigurable, VectorStoreAdapter

from tamtree_server.knowledge.vector_stores import UnknownVectorStoreError, resolve_adapter

__all__ = ["CONNECTION_SELECT", "adapter_for_connection", "connection_params", "resolve_kb_adapter"]

CONNECTION_SELECT = (
    "SELECT id, name, provider, credential_id, params, created_at, updated_at"
    " FROM vector_store_connections"
)


def connection_params(row: Any) -> dict[str, Any]:
    """A connection row's `params`, which a driver may hand back as JSON text."""
    params = row.params
    if isinstance(params, str):
        params = json.loads(params or "{}")
    return dict(params or {})


async def adapter_for_connection(
    deps_registry: Any,
    *,
    provider: str,
    params: dict[str, Any],
    credential: dict[str, str],
) -> VectorStoreAdapter:
    """The adapter instance bound to one connection's configuration.

    Split from `validate_connection` because they run in different places and at
    different times: validation is a write-path concern in the API, this is a
    read/ingest-path concern in the worker, and the worker must not re-refuse a
    connection that was valid when it was saved — a plugin uninstalled since is
    an operational failure, not a validation error.
    """
    adapter = resolve_adapter(deps_registry, provider)
    if not isinstance(adapter, ConnectionConfigurable):
        raise UnknownVectorStoreError(provider, sorted(deps_registry.vector_stores()))
    return adapter.for_connection(params=params, credential=credential)


async def resolve_kb_adapter(
    conn: Any,
    registry: Any,
    *,
    workspace_id: str,
    vector_store: str,
    connection_id: str | None,
) -> VectorStoreAdapter:
    """The adapter a knowledge base's vectors live in: its connection's.

    Every vector-store KB names a connection, which
    the `knowledge_bases_backing_complete` CHECK enforces, so there is no
    fallback to the `vector_store` column or an instance-wide store. A KB with no
    connection here is unbound, and is refused rather than written somewhere
    nobody chose.

    The credential is decrypted through `registry.host`, which is the only place
    that may (BC-D). A host that is absent — an ephemeral registry in a test —
    gives an empty credential rather than failing: an adapter that needs one
    will say so far more clearly than a `NoneType` here would.

    Takes an open connection rather than an engine because both call sites
    already hold one with the tenant GUC set, and opening a second would read
    the row outside the transaction that decided to.
    """
    if not connection_id:
        raise UnknownVectorStoreError(vector_store or "(none)", sorted(registry.vector_stores()))
    row = (
        await conn.execute(text(f"{CONNECTION_SELECT} WHERE id = :id"), {"id": connection_id})
    ).first()
    if row is None:
        # The FK makes this unreachable through the API; it is reachable through
        # a hand-edited row, and a clear error beats an AttributeError.
        raise UnknownVectorStoreError(vector_store, sorted(registry.vector_stores()))
    credential: dict[str, str] = {}
    if row.credential_id is not None and getattr(registry, "host", None) is not None:
        credential = await registry.host.credential(workspace_id, str(row.credential_id))
    return await adapter_for_connection(
        registry,
        provider=str(row.provider),
        params=connection_params(row),
        credential=credential,
    )
