"""The engine's `FlowProvider` backed by `flow_versions`: the worker
loads the immutable published snapshot for (flow, version) under the RLS
tenant context — never the mutable draft."""

import json
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import PublishedFlow
from tamtree_kernel import FlowDefinition

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.bounded_cache import BoundedTTLCache

__all__ = ["PostgresFlowProvider"]


def _as_flow_uuid(flow_id: str) -> str | None:
    """Return a canonical UUID string, or None when `flow_id` is not a UUID.

    `flow_id` reaches this provider from model output (pipeline-as-tool passes
    the `run_pipeline` argument straight through), and `flows.id` /
    `flow_versions.flow_id` are `uuid` columns. Binding a hallucinated business
    id like ```` therefore raised `asyncpg.DataError` — an unclassified
    escape the boundary called `platform.unexpected`, failing the whole run for
    what treats as a `resource` miss the agent is supposed to be handed
    back. `InMemoryFlowProvider` never had the fault (its lookup is a dict), so
    normalizing here is what restores parity with the `FlowProvider` contract
    rather than a new rule for callers to remember."""
    try:
        return str(UUID(str(flow_id).strip()))
    except ValueError:
        return None


# Published definitions kept per worker process. A definition is tens of KB at
# most, so this bounds the cache to a few tens of MB.
DEFINITION_CACHE_SIZE = 512


class PostgresFlowProvider:
    """Every step of a run loads its definition, so a run of N steps used to
    read the same row N times. A published `(flow_id, version)` never changes
    (an update trigger refuses it) and its number is never handed out again
    (version cleanup keeps the newest), so a loaded one is kept, by workspace,
    flow and version, for the life of the process.

    What is kept is the definition's JSON text, validated afresh on each load:
    every caller gets its own `FlowDefinition`, so none can change another's.
    Validation is cheap next to the database round trip the cache saves."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._definitions: BoundedTTLCache[tuple[str, str, int], str] = BoundedTTLCache(
            DEFINITION_CACHE_SIZE, clock=None
        )

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition:
        flow_uuid = _as_flow_uuid(flow_id)
        if flow_uuid is None:
            raise LookupError(f"no flow {flow_id!r} version {flow_version}")
        key = (workspace_id, flow_uuid, flow_version)
        cached = self._definitions.get(key)
        if cached is not None:
            return FlowDefinition.model_validate_json(cached[1])
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT definition FROM flow_versions"
                        " WHERE flow_id = :flow_id AND version = :version"
                    ),
                    {"flow_id": flow_uuid, "version": flow_version},
                )
            ).first()
        if row is None:
            raise LookupError(f"no flow {flow_id!r} version {flow_version}")
        raw = row.definition if isinstance(row.definition, str) else json.dumps(row.definition)
        definition = FlowDefinition.model_validate_json(raw)
        self._definitions[key] = (0.0, raw)
        return definition

    async def resolve_published(self, workspace_id: str, flow_id: str) -> PublishedFlow | None:
        """Nesting: the flow's active published version and its routing
        queue, joined from `flows.active_version_id`. None when the flow was
        never published (crew-as-node / pipeline-as-tool then fails loudly)."""
        flow_uuid = _as_flow_uuid(flow_id)
        if flow_uuid is None:
            return None
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT v.version, f.task_queue FROM flows f"
                        " JOIN flow_versions v ON v.id = f.active_version_id"
                        " WHERE f.id = :flow_id"
                    ),
                    {"flow_id": flow_uuid},
                )
            ).first()
        if row is None:
            return None
        return PublishedFlow(version=int(row.version), task_queue=str(row.task_queue))
