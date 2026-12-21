"""The DB half of the scheduled re-sync sweep.

`KbSyncSweepWorkflow` ticks every 30 minutes, this module answers "which
knowledge bases are due, and which of their documents can be re-fetched", and
the workflow starts one `KbIngestWorkflow` per document. The seam is
deliberately only a *query*: it reads rows and stamps rows, and never needs a
Temporal client of its own.

**Re-syncability is read, not enumerated.** A document is worth re-fetching
when its registered `KnowledgeSource` can re-read the origin. That is a
property of the source, so it is asked of the source — `re_syncable`, read
reflectively off the resolved implementation with a default of `True`. The
alternative the plan warned against is a list of kinds
(`url/crawl/s3/gdrive/...`) in core, which would need editing every time a
`connectors/` sub-project adds one, i.e. the failure mode with a different
name. Defaulting to `True` is the half that makes it work: a new source is
swept the day it installs, and only a source that genuinely has no origin to
re-read — `upload`, whose bytes came from the user — opts out.

**Reading across workspaces.** Every `kb_*` table carries `workspace_id` +
FORCE RLS (0013), so there is no global scan to make: the sweep runs in
`tamtree-system` with no tenant in scope, and reads per workspace off the
`workspaces` root exactly as the trace-retention and online-eval sweeps do.
That is one small indexed query per workspace per tick. Due KBs are then
ordered globally before the cap is applied, so a busy workspace cannot starve
a quiet one by sorting first.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.models import KbSyncDueKb
from tamtree_kernel import PluginRegistry

from tamtree_server.db.tenant import set_tenant
from tamtree_server.declarative_extensions import resolve_knowledge_source

__all__ = [
    "RE_SYNCABLE_ATTR",
    "SYNC_INTERVALS",
    "PgKbSyncScanner",
    "is_re_syncable",
    "kind_is_re_syncable",
]

logger = logging.getLogger("tamtree.kb_sync")

# Sort stand-in for a NULL `last_synced_at`. A KB that has never synced is more
# overdue than one that synced at any real time, so it takes the earliest
# timestamp there is rather than a separate branch in the sort key.
_NEVER_SYNCED = datetime.min.replace(tzinfo=UTC)

#: The class attribute a `KnowledgeSource` sets to opt *out* of the sweep.
#: Read reflectively rather than declared on the Protocol: family Protocols are
#: `runtime_checkable`, so an annotated member becomes mandatory and would
#: refuse every source written before this existed — the same reason
#: `ExtensionManifest` is read with `extension_manifest_of` and not declared.
RE_SYNCABLE_ATTR = "re_syncable"

#: `sync_frequency` value -> Postgres interval literal. `manual` is deliberately
#: absent: it is the *absence* of a period, and giving it one would make it
#: expressible in the due predicate, which is exactly what must not happen.
#: Closed, platform-owned and vendor-free — matched by 0077's CHECK and the
#: API's pattern, and the source of the `CASE` below so the three cannot drift.
SYNC_INTERVALS: dict[str, str] = {
    "6h": "6 hours",
    "daily": "1 day",
    "weekly": "7 days",
}

# Interpolated, not bound: an interval literal is not a value Postgres will
# accept as a parameter, and every string here is a module constant this file
# owns — no caller input reaches it.
_DUE_INTERVAL_CASE = " ".join(
    f"WHEN '{frequency}' THEN interval '{interval}'"
    for frequency, interval in SYNC_INTERVALS.items()
)

# `:now` is cast explicitly: left bare, Postgres infers its type from the
# `$2 - interval` context and picks `interval`, which then fails to compare
# against a timestamptz column.
_DUE_KBS = (
    "SELECT k.id, k.last_synced_at FROM knowledge_bases k"
    " WHERE k.workspace_id = :ws AND k.sync_frequency <> 'manual'"
    " AND (k.last_synced_at IS NULL OR k.last_synced_at < CAST(:now AS timestamptz) - ("
    f"   CASE k.sync_frequency {_DUE_INTERVAL_CASE} END))"
)

# `status <> 'ingesting'` keeps the sweep off a document something else is
# already working on — a manual re-ingest, or a previous tick's child that has
# not finished. Two concurrent ingests of one document would both rewrite its
# chunks, and the loser's write would be the one that stuck.
_SYNCABLE_DOCS = (
    "SELECT d.id, d.source_kind FROM kb_documents d"
    " WHERE d.kb_id = :kb AND d.workspace_id = :ws AND d.status <> 'ingesting'"
    " ORDER BY d.created_at"
)


def is_re_syncable(source: object) -> bool:
    """Whether this resolved `KnowledgeSource` can re-read its origin.

    Undeclared means yes. A source that fetches from somewhere can be fetched
    from again, which is true of every source there is except one — so the
    default is the common case and the declaration is the exception.
    """
    return bool(getattr(source, RE_SYNCABLE_ATTR, True))


async def kind_is_re_syncable(
    registry: PluginRegistry, *, workspace_id: str, kind: str, engine: AsyncEngine
) -> bool:
    """Resolve a `source_kind` and ask whether it can re-read its origin.

    Shared by the sweep and's "Sync now", so the button and the schedule
    can never disagree about which documents are worth re-fetching.

    A kind that no longer resolves — a plugin removed while its documents remain
    — is *not* re-syncable rather than an error: one uninstalled source must not
    stop the sweep for every other workspace, and the document is already
    visibly stuck without anything here touching it.
    """
    try:
        resolved = await resolve_knowledge_source(
            registry, workspace_id=workspace_id, kind=kind, engine=engine
        )
    except KeyError:
        logger.warning("kb sync: no knowledge source for kind %r, skipping", kind)
        return False
    return is_re_syncable(resolved.source)


class PgKbSyncScanner:
    """`KbSyncScanner` seam, on the worker's engine login."""

    def __init__(self, engine: AsyncEngine, registry: PluginRegistry) -> None:
        self._engine = engine
        self._registry = registry

    async def scan_due(self, *, now: datetime, limit: int) -> list[KbSyncDueKb]:
        """Due knowledge bases, most overdue first, each with its re-fetchable
        documents. KBs whose documents are all uploads are dropped rather than
        returned empty — enqueuing nothing and then stamping `last_synced_at`
        would report a sync that did not happen."""
        due: list[tuple[datetime | None, KbSyncDueKb]] = []
        for workspace_id in await self._workspaces():
            # One resolution cache per workspace: the declarative tier is
            # workspace-scoped, so a kind resolved for one tenant says nothing
            # about the same kind in another.
            syncable: dict[str, bool] = {}
            for kb_id, last_synced_at in await self._due_kbs(workspace_id, now):
                document_ids = await self._syncable_documents(workspace_id, kb_id, syncable)
                if document_ids:
                    due.append(
                        (
                            last_synced_at,
                            KbSyncDueKb(
                                workspace_id=workspace_id,
                                kb_id=kb_id,
                                document_ids=document_ids,
                            ),
                        )
                    )
        # NULL (never synced) is the most overdue there is, so it sorts first.
        due.sort(key=lambda item: item[0] or _NEVER_SYNCED)
        return [kb for _, kb in due[:limit]]

    async def mark_synced(self, *, now: datetime, kbs: Sequence[KbSyncDueKb]) -> int:
        """Stamp `last_synced_at` on the KBs this tick enqueued."""
        stamped = 0
        for kb in kbs:
            async with self._engine.begin() as conn:
                await set_tenant(conn, kb.workspace_id)
                result = await conn.execute(
                    text(
                        "UPDATE knowledge_bases SET last_synced_at = :now, updated_at = now()"
                        " WHERE id = :kb AND workspace_id = :ws"
                    ),
                    {"now": now, "kb": kb.kb_id, "ws": kb.workspace_id},
                )
                stamped += result.rowcount or 0
        return stamped

    async def _workspaces(self) -> list[str]:
        """Every workspace id. `workspaces` is the tenant root and carries no
        RLS — the policy column *is* its id — which is what makes this the one
        cross-workspace read the sweep is allowed."""
        async with self._engine.begin() as conn:
            rows = (await conn.execute(text("SELECT id FROM workspaces"))).all()
        return [str(row.id) for row in rows]

    async def _due_kbs(self, workspace_id: str, now: datetime) -> list[tuple[str, datetime | None]]:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            rows = (await conn.execute(text(_DUE_KBS), {"ws": workspace_id, "now": now})).all()
        return [(str(row.id), row.last_synced_at) for row in rows]

    async def _syncable_documents(
        self, workspace_id: str, kb_id: str, syncable: dict[str, bool]
    ) -> list[str]:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            rows = (
                await conn.execute(text(_SYNCABLE_DOCS), {"kb": kb_id, "ws": workspace_id})
            ).all()
        document_ids: list[str] = []
        for row in rows:
            kind = str(row.source_kind)
            if kind not in syncable:
                syncable[kind] = await self._resolve_syncable(workspace_id, kind)
            if syncable[kind]:
                document_ids.append(str(row.id))
        return document_ids

    async def _resolve_syncable(self, workspace_id: str, kind: str) -> bool:
        return await kind_is_re_syncable(
            self._registry, workspace_id=workspace_id, kind=kind, engine=self._engine
        )
