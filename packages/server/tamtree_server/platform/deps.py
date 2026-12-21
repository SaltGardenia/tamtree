"""The dependencies every HTTP surface reads off `app.state.v1`.

Split out of `v1` so the webhook can take its engine, Temporal client, event
stream and object store without importing the `/v1` surface (and, through it,
the MCP server and uvicorn). `v1` and `studio` re-export what used to live in
them: `V1Deps`, and `studio._tx` as `workspace_tx`.
"""

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import ObjectStore
from tamtree_kernel import PluginRegistry
from temporalio.client import Client as TemporalClient

from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.db.tenant import tenant_tx
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.runs.events import RunEventStream

__all__ = ["IngressDepsDep", "V1Deps", "base_deps", "workspace_tx"]


@dataclass
class V1Deps:
    """Composed at boot (lifespan) or injected by tests. `db` must connect
    as a role holding the grants these routes need (flows/runs)."""

    db: AsyncEngine
    registry: PluginRegistry
    workspace_id: str
    temporal: TemporalClient | None = None
    # The shape, not the Redis class: the `PersistentRunEventSink`
    # wraps the transport to also persist, and drops in here unchanged.
    events: RunEventStream | None = None
    object_store: ObjectStore | None = None  # draft-run snapshots + output reads
    crypto: EnvelopeCrypto | None = None  # credential envelope crypto
    temporal_system: TemporalClient | None = None  # tamtree-system ns (KB ingest)
    # The owner connection, and *only* when the deployment set
    # `TAMTREE_SHOW_ERROR_DETAILS` — the one path by which a request can reach
    # an `error_reports` traceback. `db` never can (no runtime role holds SELECT
    # on that table), so with the flag off this stays `None` and "the API
    # cannot serve a traceback" is a property of the wiring rather than of
    # every route remembering not to.
    error_details_db: AsyncEngine | None = None


def base_deps(request: Request) -> V1Deps:
    deps = getattr(request.app.state, "v1", None)
    if not isinstance(deps, V1Deps):
        raise ApiError(500, "internal", "v1 API dependencies are not initialized")
    return deps


#: The deps of an unauthenticated ingress route (a webhook, a resume URL), with
#: no `/v1` key gate: its credential is a signature or a token in the URL. On
#: such a route `v1.DepsDep` resolves to exactly this (its key gate yields
#: nothing off `/v1`), so the webhook app can serve these routes without `v1`.
IngressDepsDep = Annotated[V1Deps, Depends(base_deps)]


def workspace_tx(deps: V1Deps, workspace_id: str) -> AbstractAsyncContextManager[AsyncConnection]:
    """One transaction carrying the session workspace's RLS context. Each API
    module imports this as its `_tx`; the statement itself lives in
    `db.tenant`."""
    return tenant_tx(deps.db, workspace_id)
