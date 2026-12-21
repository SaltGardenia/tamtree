"""The global search index's kind registry and maintenance.

`search_documents` (migration 1795100000) is filled by Postgres triggers, not
by Python: the server writes with SQLAlchemy Core from many modules, and only
the database sees every one of them. This module holds what Python still owns:

- **The kind registry.** Every searchable kind, the table its rows come from,
  and every table whose trigger keeps it current. `test_search_index` fails if
  a listed table has no `search_*` trigger, so a kind can't be half-wired.
- **The safety net.** `reindex` rebuilds a workspace from scratch (the
  `tamtree search reindex` CLI); `reconcile` inserts missing rows and deletes
  orphans (the nightly `SearchReconcileWorkflow`, through
  `PgSearchIndexMaintainer`).

Both call SECURITY DEFINER functions that filter on the workspace they are
given, and both set `app.workspace_id` first, so they work whether or not the
connecting role bypasses RLS.
"""

import logging
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from tamtree_server.db.tenant import set_tenant

__all__ = [
    "SEARCH_KINDS",
    "PgSearchIndexMaintainer",
    "ReconcileCount",
    "SearchKind",
    "reconcile",
    "register_kind",
    "reindex",
    "reindex_all",
]

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SearchKind:
    """One searchable kind.

    `key` is the value in `search_documents.kind` and in `?kinds=`.
    `table` is where its rows come from (the entity id is that table's `id`).
    `trigger_tables` is every table whose writes can change the row's text;
    each must carry a `search_*` trigger.
    `permission` is what a caller must hold to see the kind at all (the
    kind's own list route rule); flows are narrowed further by project."""

    key: str
    label: str
    plural: str
    table: str
    trigger_tables: tuple[str, ...]
    permission: str = "read:workspace"


SEARCH_KINDS: dict[str, SearchKind] = {}


def register_kind(kind: SearchKind) -> SearchKind:
    """Add a kind to the registry. Internal for now: a plugin kind cannot
    add triggers, so it will need a host-services upsert plus the reconcile
    before this is offered through the plugin SDK."""
    if kind.key in SEARCH_KINDS:
        raise ValueError(f"search kind {kind.key!r} is already registered")
    SEARCH_KINDS[kind.key] = kind
    return kind


register_kind(
    SearchKind(
        key="flow",
        label="Workflow",
        plural="Workflows",
        table="flows",
        trigger_tables=("flows", "flow_tags", "tags", "folders", "projects"),
    )
)
register_kind(
    SearchKind(
        key="agent",
        label="Agent",
        plural="Agents",
        table="agents",
        trigger_tables=("agents", "agent_skills", "skills"),
    )
)
register_kind(
    SearchKind(
        key="skill",
        label="Skill",
        plural="Skills",
        table="skills",
        trigger_tables=("skills",),
    )
)
register_kind(
    SearchKind(
        key="template",
        label="Template",
        plural="Templates",
        table="templates",
        trigger_tables=("templates",),
    )
)

# The remaining kinds (migration 1795300000, `search/v2/`).
for _kind in (
    SearchKind(
        "knowledge",
        "Knowledge base",
        "Knowledge",
        "knowledge_bases",
        ("knowledge_bases", "kb_documents"),
    ),
    SearchKind("persona", "Persona", "Personas", "personas", ("personas",)),
    # Name and provider type only: the secret columns are never read.
    SearchKind("credential", "Credential", "Credentials", "credentials", ("credentials",)),
    SearchKind("model", "Model", "Models", "model_profiles", ("model_profiles",)),
    SearchKind(
        "model_collection",
        "Model collection",
        "Model collections",
        "model_collections",
        ("model_collections",),
    ),
    SearchKind("asset", "Asset", "Assets", "assets", ("assets",), permission="read:assets"),
    SearchKind("eval", "Eval suite", "Eval suites", "eval_suites", ("eval_suites",)),
    SearchKind("policy", "Policy", "Policies", "policies", ("policies",)),
):
    register_kind(_kind)


@dataclass(frozen=True)
class ReconcileCount:
    kind: str
    inserted: int
    deleted: int


async def _scope(conn: AsyncConnection, workspace_id: str) -> None:
    await set_tenant(conn, workspace_id)


async def reindex(conn: AsyncConnection, workspace_id: str, kind: str | None = None) -> int:
    """Rebuild one workspace's search rows, for one kind or all. Returns the
    number of rows written. Runs in the caller's transaction."""
    if kind is not None and kind not in SEARCH_KINDS:
        raise ValueError(f"unknown search kind {kind!r}")
    await _scope(conn, workspace_id)
    written = await conn.scalar(
        text("SELECT search_reindex(CAST(:ws AS uuid), :kind)"),
        {"ws": workspace_id, "kind": kind},
    )
    return int(written or 0)


async def reconcile(conn: AsyncConnection, workspace_id: str) -> list[ReconcileCount]:
    """Insert rows a trigger never wrote and delete rows whose entity is gone,
    for one workspace. Runs in the caller's transaction."""
    await _scope(conn, workspace_id)
    rows = await conn.execute(
        text("SELECT kind, inserted, deleted FROM search_reconcile(CAST(:ws AS uuid))"),
        {"ws": workspace_id},
    )
    return [ReconcileCount(row.kind, row.inserted, row.deleted) for row in rows]


async def _workspace_ids(engine: AsyncEngine) -> list[str]:
    async with engine.connect() as conn:
        rows = await conn.execute(text("SELECT id::text FROM workspaces ORDER BY id"))
        return [row[0] for row in rows]


class PgSearchIndexMaintainer:
    """`SearchIndexMaintainer` seam, on the worker's `tamtree_engine` login.

    One transaction per workspace, so one tenant's failure does not undo the
    repairs already made for the others; the activity retries the whole pass
    and every workspace converges."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def reconcile_all(self) -> tuple[int, int, int]:
        workspaces = await _workspace_ids(self._engine)
        inserted = deleted = 0
        for workspace_id in workspaces:
            async with self._engine.begin() as conn:
                counts = await reconcile(conn, workspace_id)
            for count in counts:
                if count.inserted or count.deleted:
                    logger.warning(
                        "search reconcile: workspace %s kind %s: %d missing, %d orphaned",
                        workspace_id,
                        count.kind,
                        count.inserted,
                        count.deleted,
                    )
                inserted += count.inserted
                deleted += count.deleted
        return len(workspaces), inserted, deleted


async def reindex_all(engine: AsyncEngine, kind: str | None = None) -> dict[str, int]:
    """Rebuild every workspace (the CLI). Returns rows written per workspace."""
    written: dict[str, int] = {}
    for workspace_id in await _workspace_ids(engine):
        async with engine.begin() as conn:
            written[workspace_id] = await reindex(conn, workspace_id, kind)
    return written
