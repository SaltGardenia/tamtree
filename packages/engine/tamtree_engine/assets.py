"""Phase 1 — Asset Library core (the `assets` table) + the node-facing
`DbAssetStore`.

Lives in the engine (not the server) so both the `/api/assets` control plane
(app role) and the `Save/Load/List Asset` nodes' `AssetStore` seam (engine
role, via `ctx.assets`) share one implementation of the write-time dedupe,
immutability, and key discipline. Server → engine imports are allowed, so
`tamtree_server.workspace_assets.service` re-exports these; nodes reach them only
through the SDK `AssetStore` Protocol (nodes never import the engine).

`update_asset`/`delete_asset` stay server-side: the engine DB role is granted
INSERT + SELECT only (migration 0044), and asset immutability means a node
never edits or removes a library row.

Storage layout: `assets.storage_key` holds the per-asset object *prefix*
`ws/{ws}/assets/{asset_id}`; the bytes live one segment deeper at
`{storage_key}/content` (`content_key`). That keeps the DDL's `storage_key`
verbatim while staying delete-correct on every backend — a leaf object at
exactly `storage_key` would survive `delete_prefix`, but a per-asset subtree
is reclaimed cleanly by one `delete_prefix(storage_key)`.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.assets import ASSET_KINDS, AssetInfo, AssetSource, content_key, detect_kind
from tamtree_plugin_sdk.items import BinaryRef

from tamtree_engine.stores import ObjectStore, WorkspaceObjectStore

__all__ = [
    "ASSET_KINDS",
    "ASSET_RETENTION_SETTING",
    "KEEP_TAG",
    "KNOWLEDGE_FOLDER",
    "KNOWLEDGE_TAG",
    "KNOWLEDGE_UPLOAD_TTL",
    "RETENTION_CANDIDATES",
    "ROOT_FOLDER",
    "AssetRecord",
    "AssetTxFactory",
    "DbAssetStore",
    "InMemoryAssetStore",
    "asset_filter_sql",
    "content_key",
    "create_asset",
    "detect_kind",
    "expire_assets",
    "finished_run_ids",
    "get_asset",
    "list_assets",
    "live_asset_keys",
    "resolve_asset",
    "sweep_asset_trash",
]

_ASSET_COLUMNS = (
    "id, workspace_id, name, kind, mime_type, size_bytes, storage_key, "
    "metadata, collection_id, created_by_run_id, content_hash, created_at, updated_at, "
    "deleted_at, last_used_at, folder, expires_at"
)

# The clause every read of the library carries. A trashed row is gone as
# far as any reader is concerned — the dedupe lookup above all, or a new run is
# handed a row the trash purge is about to drop. `test_asset_reads_skip_trash`
# fails on a `FROM assets` that neither carries it nor says why not.
LIVE = "deleted_at IS NULL"

# A worker-boot seam: opens a transaction bound to the engine DB role (RLS
# `app.workspace_id` is set *inside* it by `DbAssetStore`). `AsyncEngine.begin`
# satisfies it, so the server threads the DB handle by passing `db_engine.begin`.
AssetTxFactory = Callable[[], AbstractAsyncContextManager[AsyncConnection]]


@dataclass(frozen=True)
class AssetRecord:
    """One `assets` row as plain data (the engine never sees server types)."""

    id: str
    workspace_id: str
    name: str
    kind: str
    mime_type: str
    size_bytes: int
    storage_key: str
    metadata: dict[str, Any]
    collection_id: str | None
    created_by_run_id: str | None
    content_hash: str | None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None  # set while the asset is in the trash
    last_used_at: datetime | None = None  # last save or dedupe hit by a run
    folder: str | None = None  # The folder it sits in; None is the top level
    expires_at: datetime | None = None  # When the expiry sweep trashes it
    # Transient per-call outcome (see `AssetInfo.deduped`): True only when
    # `create_asset` returned an existing row via content-hash dedupe.
    deduped: bool = False

    @property
    def source(self) -> str:
        """Provenance is derived, not stored: an uploaded asset has no creating
        run, a generated one does (proposal 1)."""
        return "generated" if self.created_by_run_id else "uploaded"

    @property
    def content_storage_key(self) -> str:
        """The dereferenceable object key for the bytes (a `BinaryRef` uses
        this, not the row's `storage_key` prefix)."""
        return content_key(self.storage_key)


def _tags_of(metadata: dict[str, Any] | None) -> list[str]:
    """The string tags in a `metadata.tags` list (ignoring non-list/non-string
    junk), the vocabulary the dedupe tag-merge and List-by-tag both key on."""
    if not metadata:
        return []
    tags = metadata.get("tags")
    return [t for t in tags if isinstance(t, str)] if isinstance(tags, list) else []


def _merge_tags(existing: dict[str, Any], new_tags: Sequence[str]) -> dict[str, Any] | None:
    """Set-union `new_tags` into `existing['tags']`, preserving order (existing
    first, then any genuinely new tag). Returns the updated metadata dict, or
    None when nothing new was added (so a dedupe hit skips a needless UPDATE)."""
    if not new_tags:
        return None
    current = existing.get("tags")
    merged = list(current) if isinstance(current, list) else []
    added = False
    for tag in new_tags:
        if tag not in merged:
            merged.append(tag)
            added = True
    if not added:
        return None
    updated = dict(existing)
    updated["tags"] = merged
    return updated


def _row_to_record(row: Any) -> AssetRecord:
    metadata = row.metadata
    if isinstance(metadata, str):  # some drivers hand jsonb back as text
        metadata = json.loads(metadata)
    return AssetRecord(
        id=str(row.id),
        workspace_id=str(row.workspace_id),
        name=row.name,
        kind=row.kind,
        mime_type=row.mime_type,
        size_bytes=int(row.size_bytes),
        storage_key=row.storage_key,
        metadata=dict(metadata or {}),
        collection_id=str(row.collection_id) if row.collection_id else None,
        created_by_run_id=str(row.created_by_run_id) if row.created_by_run_id else None,
        content_hash=row.content_hash,
        created_at=row.created_at,
        updated_at=row.updated_at,
        deleted_at=getattr(row, "deleted_at", None),
        last_used_at=getattr(row, "last_used_at", None),
        folder=getattr(row, "folder", None),
        expires_at=getattr(row, "expires_at", None),
    )


async def create_asset(
    conn: AsyncConnection,
    store: WorkspaceObjectStore,
    workspace_id: str,
    *,
    data: bytes,
    name: str,
    kind: str,
    mime_type: str,
    metadata: dict[str, Any] | None = None,
    created_by_run_id: str | None = None,
    dedupe: bool = True,
    folder: str | None = None,
    expires_at: datetime | None = None,
) -> AssetRecord:
    """Persist bytes + row, immutably. When `dedupe` (the default), a prior
    asset in this workspace with the same `content_hash` is returned as-is
    instead of storing a duplicate object/row (generation retries produce
    identical bytes). Pass `dedupe=False` to force a fresh id for identical
    bytes (explicit override).

    The store must already be a `WorkspaceObjectStore` bound to `workspace_id`
    — the key it writes is validated against the tenant before any backend
    call.

    Write ordering: the row is INSERTed first, then the bytes are stored,
    inside the caller's transaction. If `put_bytes` fails the exception
    propagates and the transaction rolls back, so a failed write leaves no row
    (never a row pointing at absent bytes). The only residual window — a crash
    between `put_bytes` and COMMIT — leaves orphaned bytes with no row, which is
    invisible to users and reclaimed by the GC sweep.

    Dedupe: a prior asset with the same `content_hash` is returned instead
    of storing a duplicate, and any new `metadata.tags` are set-unioned into
    that existing row (name/kind stay put — the bytes are immutable) so a
    re-save that adds a tag is still findable by that tag. The returned record
    carries `deduped=True`.

    `folder` places the new row in a folder, and `expires_at` makes it
    leave the library on its own. An expiring upload never dedupes — handing
    back an existing row would put someone else's file on a clock, or return
    one whose clock is someone else's — and no dedupe ever lands on an
    expiring row, for the same reason."""
    if kind not in ASSET_KINDS:
        raise ValueError(f"unknown asset kind {kind!r}")
    content_hash = hashlib.sha256(data).hexdigest()

    if dedupe and expires_at is None:
        existing = (
            await conn.execute(
                text(
                    f"SELECT {_ASSET_COLUMNS} FROM assets "
                    f"WHERE workspace_id = :ws AND content_hash = :hash AND {LIVE} "
                    "AND expires_at IS NULL "
                    "ORDER BY created_at ASC LIMIT 1"
                ),
                {"ws": workspace_id, "hash": content_hash},
            )
        ).first()
        if existing is not None:
            record = _row_to_record(existing)
            merged = _merge_tags(record.metadata, _tags_of(metadata))
            # A dedupe hit is a use — retention ages an output from its
            # last use, not its first save.
            sets = "last_used_at = now()"
            params: dict[str, Any] = {"id": record.id}
            if merged is not None:
                sets += ", metadata = CAST(:meta AS jsonb), updated_at = now()"
                params["meta"] = json.dumps(merged)
            # trash-aware: the row was just read live, by id.
            updated = (
                await conn.execute(
                    text(f"UPDATE assets SET {sets} WHERE id = :id RETURNING {_ASSET_COLUMNS}"),
                    params,
                )
            ).one()
            return replace(_row_to_record(updated), deduped=True)

    asset_id = str(uuid7())
    storage_key = f"ws/{workspace_id}/assets/{asset_id}"
    row = (
        await conn.execute(
            text(
                "INSERT INTO assets "
                "(id, workspace_id, name, kind, mime_type, size_bytes, storage_key, "
                " metadata, created_by_run_id, content_hash, folder, expires_at) "
                "VALUES (:id, :ws, :name, :kind, :mime, :size, :key, "
                " CAST(:meta AS jsonb), :run, :hash, :folder, :expires_at) "
                f"RETURNING {_ASSET_COLUMNS}"
            ),
            {
                "id": asset_id,
                "ws": workspace_id,
                "name": name,
                "kind": kind,
                "mime": mime_type,
                "size": len(data),
                "key": storage_key,
                "meta": json.dumps(metadata or {}),
                "run": created_by_run_id,
                "hash": content_hash,
                "folder": folder,
                "expires_at": expires_at,
            },
        )
    ).one()
    # Bytes after the row: a `put_bytes` failure rolls the row back with the
    # transaction, so we never commit a row whose bytes are missing.
    await store.put_bytes(content_key(storage_key), data)
    return _row_to_record(row)


async def get_asset(
    conn: AsyncConnection,
    workspace_id: str,
    asset_id: str,
    *,
    include_trashed: bool = False,
) -> AssetRecord | None:
    """One asset by id; a trashed one only when `include_trashed` (restore,
    permanent delete, the trash's own preview)."""
    live = "" if include_trashed else f" AND {LIVE}"
    row = (
        await conn.execute(
            text(f"SELECT {_ASSET_COLUMNS} FROM assets WHERE id = :id{live}"),
            {"id": asset_id},
        )
    ).first()
    return _row_to_record(row) if row is not None else None


async def resolve_asset(
    conn: AsyncConnection,
    workspace_id: str,
    *,
    asset_id: str | None = None,
    name: str | None = None,
) -> AssetRecord | None:
    """`Load Asset` lookup: by id, else by exact name (the most recent, so a
    `metadata.supersedes` revision chain resolves to the latest)."""
    if asset_id:
        return await get_asset(conn, workspace_id, asset_id)
    if name:
        row = (
            await conn.execute(
                text(
                    f"SELECT {_ASSET_COLUMNS} FROM assets WHERE name = :name AND {LIVE} "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"name": name},
            )
        ).first()
        return _row_to_record(row) if row is not None else None
    return None


def asset_filter_sql(
    *,
    kind: str | None = None,
    source: str | None = None,
    tags: Sequence[str] | None = None,
    name_query: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    run_id: str | None = None,
    trashed: bool = False,
    folder: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """The library filters as a `WHERE` clause (empty when unfiltered) plus its
    bind params — shared by the flat list here and the server's grouped list,
    so the two can never disagree on what a filter matches. `source` is derived
    from `created_by_run_id` null-ness (uploaded vs generated); `tags` match
    `metadata.tags` containment (all supplied tags must be present). The clause
    is never empty: it keeps to live assets, or with `trashed` to the trash."""
    clauses: list[str] = ["deleted_at IS NOT NULL" if trashed else LIVE]
    params: dict[str, Any] = {}
    if kind:
        clauses.append("kind = :kind")
        params["kind"] = kind
    if source == "uploaded":
        clauses.append("created_by_run_id IS NULL")
    elif source == "generated":
        clauses.append("created_by_run_id IS NOT NULL")
    if tags:
        clauses.append("metadata -> 'tags' @> CAST(:tags AS jsonb)")
        params["tags"] = json.dumps(list(tags))
    if name_query:
        clauses.append("name ILIKE :name_query")
        params["name_query"] = f"%{name_query}%"
    if created_after:
        clauses.append("created_at >= :created_after")
        params["created_after"] = created_after
    if created_before:
        clauses.append("created_at <= :created_before")
        params["created_before"] = created_before
    if run_id:
        clauses.append("created_by_run_id = CAST(:run_id AS uuid)")
        params["run_id"] = run_id
    # `ROOT_FOLDER` is the top level (no folder); any other value is a
    # folder by name. None leaves folders unfiltered.
    if folder == ROOT_FOLDER:
        clauses.append("folder IS NULL")
    elif folder:
        clauses.append("folder = :folder")
        params["folder"] = folder
    return f"WHERE {' AND '.join(clauses)}", params


# The list orders a caller may ask for, as SQL (never interpolate user input).
_ORDER_BY = {
    "newest": "created_at DESC, id",
    "largest": "size_bytes DESC, created_at DESC, id",
    "trash": "deleted_at DESC, id",
}


async def list_assets(
    conn: AsyncConnection,
    workspace_id: str,
    *,
    kind: str | None = None,
    source: str | None = None,
    tags: Sequence[str] | None = None,
    name_query: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    run_id: str | None = None,
    trashed: bool = False,
    folder: str | None = None,
    order: str = "newest",
    limit: int = 100,
    offset: int = 0,
) -> list[AssetRecord]:
    """List with the Phase 1 filters (see `asset_filter_sql`), newest first —
    or largest first (`order="largest"`), or, in the trash, most recently
    trashed first."""
    where, params = asset_filter_sql(
        kind=kind,
        source=source,
        tags=tags,
        name_query=name_query,
        created_after=created_after,
        created_before=created_before,
        run_id=run_id,
        trashed=trashed,
        folder=folder,
    )
    order_by = _ORDER_BY["trash" if trashed and order == "newest" else order]
    rows = (
        await conn.execute(
            text(
                f"SELECT {_ASSET_COLUMNS} FROM assets {where} "
                f"ORDER BY {order_by} LIMIT :limit OFFSET :offset"
            ),
            {**params, "limit": limit, "offset": offset},
        )
    ).all()
    return [_row_to_record(row) for row in rows]


async def live_asset_keys(
    connect: AssetTxFactory, workspace_id: str, storage_keys: Sequence[str]
) -> set[str]:
    """Which of `storage_keys` (`ws/{ws}/assets/{id}` prefixes) still have
    an `assets` row in `workspace_id`. The orphan sweep deletes the rest, so the
    lookup runs under that workspace's RLS like every other engine-role read —
    the sweep is cross-workspace, but each question it asks is not."""
    if not storage_keys:
        return set()
    async with connect() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        # trash-aware: deliberately unfiltered — a trashed row still owns its
        # bytes until the purge drops both.
        rows = await conn.execute(
            text("SELECT storage_key FROM assets WHERE storage_key = ANY(:keys)"),
            {"keys": list(storage_keys)},
        )
        return {row.storage_key for row in rows}


async def finished_run_ids(
    connect: AssetTxFactory,
    workspace_id: str,
    run_ids: Sequence[str],
    finished_before: datetime,
) -> set[str]:
    """Which of `run_ids` may lose their run-scoped scratch — finished
    (succeeded, failed, cancelled) before `finished_before`, or with no row at
    all (a run removed without its folder). A queued, running or parked run is
    never returned, however old. Read under `workspace_id`'s RLS, like
    `live_asset_keys`; ids that are not uuids are left alone."""
    ids = [run_id for run_id in run_ids if _is_uuid(run_id)]
    if not ids:
        return set()
    async with connect() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        rows = await conn.execute(
            text(
                "SELECT id::text AS id, status::text AS status, completed_at, created_at"
                " FROM runs WHERE id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": ids},
        )
        present: dict[str, bool] = {}
        for row in rows:
            ended = row.completed_at or row.created_at
            present[row.id] = row.status in _FINISHED_RUN_STATES and ended < finished_before
    return {run_id for run_id in ids if present.get(run_id, True)}


_FINISHED_RUN_STATES = frozenset({"succeeded", "failed", "cancelled"})


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


# The workspace setting that turns on output retention. Absent or
# not a positive number = off.
ASSET_RETENTION_SETTING = "asset_retention_days"

# The tag that exempts an output from retention.
KEEP_TAG = "keep"

# The `folder` filter value that means "the top level" — rows in no folder.
# Not a valid folder name (the CHECK wants a leading letter or digit), so it
# can never collide with a real one.
ROOT_FOLDER = "/"

# Where knowledge uploads wait to be indexed, carrying this tag too so the
# tag filter finds them, and how long they stay before the expiry sweep trashes
# them (as amended by H: the original is not kept once indexed).
KNOWLEDGE_FOLDER = "knowledge"
KNOWLEDGE_TAG = "knowledge"
KNOWLEDGE_UPLOAD_TTL = timedelta(hours=24)

# What retention moves to the trash: live run outputs not used
# since `:cutoff`, never uploads, never `keep`-tagged. Binds `:cutoff` and
# `:keep`; shared by the sweep and the server's preview so the two agree. The
# COALESCE matters: a file with no tags makes the keep test NULL, and NOT NULL
# would leave it out.
RETENTION_CANDIDATES = (
    f"{LIVE} AND created_by_run_id IS NOT NULL AND last_used_at < :cutoff"
    " AND NOT COALESCE(jsonb_typeof(metadata -> 'tags') = 'array'"
    " AND metadata -> 'tags' ? :keep, false)"
)


@dataclass(frozen=True)
class AssetTrashSweep:
    trashed: int = 0  # outputs retention moved to the trash this tick
    purged: int = 0  # trashed rows (and their bytes) deleted for good


async def sweep_asset_trash(
    connect: AssetTxFactory,
    store: ObjectStore,
    *,
    now: datetime,
    trash_window: timedelta,
    max_per_workspace: int = 500,
) -> AssetTrashSweep:
    """The daily trash sweep, workspace by workspace.

    1. Retention (only where `settings.asset_retention_days` is set): run
       outputs not used for that many days move to the trash. Uploads and
       `keep`-tagged assets are exempt.
    2. Purge: rows trashed more than `trash_window` ago are deleted, then their
       bytes. The only path that drops asset bytes — a row goes before its
       bytes, so a failure leaves an orphaned prefix, which the orphan sweep
       reclaims, never a row with no bytes.

    Runs on the engine role, whose DELETE is fenced to trashed rows by policy.
    `store` is the raw object store (a maintenance context)."""
    async with connect() as conn:
        # `workspaces` is the tenant root: no RLS, a deliberate cross-workspace read.
        targets = (
            await conn.execute(
                text(
                    "SELECT id::text AS id, settings->>CAST(:key AS text) AS days FROM workspaces"
                ),
                {"key": ASSET_RETENTION_SETTING},
            )
        ).all()
    trashed = purged = 0
    for target in targets:
        retention_days = _positive_int(target.days)
        async with connect() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": target.id}
            )
            if retention_days is not None:
                moved = await conn.execute(
                    text(
                        "UPDATE assets SET deleted_at = :now WHERE id IN ("
                        f" SELECT id FROM assets WHERE {RETENTION_CANDIDATES}"
                        " ORDER BY last_used_at LIMIT :limit) RETURNING id"
                    ),
                    {
                        "now": now,
                        "cutoff": now - timedelta(days=retention_days),
                        "keep": KEEP_TAG,
                        "limit": max_per_workspace,
                    },
                )
                trashed += len(moved.all())
            keys = [
                row.storage_key
                for row in await conn.execute(
                    text(
                        "DELETE FROM assets WHERE id IN ("
                        " SELECT id FROM assets WHERE deleted_at < :cutoff"
                        " ORDER BY deleted_at LIMIT :limit) RETURNING storage_key"
                    ),
                    {"cutoff": now - trash_window, "limit": max_per_workspace},
                )
            ]
        for key in keys:
            await store.delete_prefix(key + "/")
        purged += len(keys)
    return AssetTrashSweep(trashed=trashed, purged=purged)


async def expire_assets(
    connect: AssetTxFactory, *, now: datetime, max_per_workspace: int = 500
) -> int:
    """The hourly expiry sweep — live assets whose `expires_at` has passed
    move to the trash, which purges them after its usual window. Hourly rather
    than on the daily trash tick, so a 24-hour upload is gone within the hour
    after its time, not up to a day later.

    Trashing, not deleting: an expired file is recoverable from the trash like
    any other until the purge. Restoring one clears its expiry (the person who
    restored it chose to keep it). Runs on the engine role, whose UPDATE on
    `deleted_at` the trash sweep already uses."""
    async with connect() as conn:
        # `workspaces` is the tenant root: no RLS, a deliberate cross-workspace read.
        targets = (await conn.execute(text("SELECT id::text AS id FROM workspaces"))).all()
    expired = 0
    for target in targets:
        async with connect() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": target.id}
            )
            moved = await conn.execute(
                text(
                    "UPDATE assets SET deleted_at = :now WHERE id IN ("
                    f" SELECT id FROM assets WHERE {LIVE}"
                    " AND expires_at IS NOT NULL AND expires_at <= :now"
                    " ORDER BY expires_at LIMIT :limit) RETURNING id"
                ),
                {"now": now, "limit": max_per_workspace},
            )
            expired += len(moved.all())
    return expired


def _positive_int(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _to_info(record: AssetRecord) -> AssetInfo:
    return AssetInfo(
        id=record.id,
        workspace_id=record.workspace_id,
        name=record.name,
        kind=record.kind,
        mime_type=record.mime_type,
        size_bytes=record.size_bytes,
        storage_key=record.storage_key,
        content_hash=record.content_hash,
        created_by_run_id=record.created_by_run_id,
        created_at=record.created_at,
        updated_at=record.updated_at,
        metadata=record.metadata,
        collection_id=record.collection_id,
        deduped=record.deduped,
    )


class DbAssetStore:
    """The SDK `AssetStore` backed by the `assets` table — what
    `ctx.assets` hands a node. Bound to one workspace (and, for `save`, one
    run): every operation opens a transaction and sets the RLS
    `app.workspace_id` before touching the table, so a node can never read or
    write another workspace's library (`resolve`/`list` by name never filter
    `workspace_id` explicitly — they lean on RLS, so the `set_config`
    discipline is load-bearing).

    Bytes always move through a `WorkspaceObjectStore` bound to the same
    workspace, so a forged key can never dereference outside the
    tenant."""

    def __init__(
        self,
        *,
        connect: AssetTxFactory,
        object_store: WorkspaceObjectStore,
        workspace_id: str,
        run_id: str | None,
    ) -> None:
        self._connect = connect
        self._object_store = object_store
        self._workspace_id = workspace_id
        self._run_id = run_id

    async def _tx(self, conn: AsyncConnection) -> None:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"),
            {"ws": self._workspace_id},
        )

    async def save(
        self,
        *,
        data: bytes | BinaryRef,
        name: str,
        mime_type: str,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AssetInfo:
        if isinstance(data, BinaryRef):
            raw = await self._object_store.get_bytes(data.storage_key)
            if raw is None:
                raise KeyError(f"no binary at {data.storage_key!r}")
        else:
            raw = data
        resolved_kind = kind or detect_kind(mime_type)
        async with self._connect() as conn:
            await self._tx(conn)
            record = await create_asset(
                conn,
                self._object_store,
                self._workspace_id,
                data=raw,
                name=name,
                kind=resolved_kind,
                mime_type=mime_type,
                metadata=metadata,
                created_by_run_id=self._run_id,
            )
            # Link the run to whatever row the save resolved
            # to. A deduped save returns an older run's row, and
            # `created_by_run_id` alone would leave this run with no assets.
            if self._run_id is not None:
                await conn.execute(
                    text(
                        "INSERT INTO run_assets (workspace_id, run_id, asset_id)"
                        " VALUES (:ws, :run, :asset) ON CONFLICT DO NOTHING"
                    ),
                    {"ws": self._workspace_id, "run": self._run_id, "asset": record.id},
                )
        return _to_info(record)

    async def resolve(
        self, *, asset_id: str | None = None, name: str | None = None
    ) -> AssetInfo | None:
        async with self._connect() as conn:
            await self._tx(conn)
            record = await resolve_asset(conn, self._workspace_id, asset_id=asset_id, name=name)
        return _to_info(record) if record is not None else None

    async def list(
        self,
        *,
        kind: str | None = None,
        source: AssetSource | None = None,
        tags: Sequence[str] | None = None,
        name_query: str | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AssetInfo]:
        async with self._connect() as conn:
            await self._tx(conn)
            records = await list_assets(
                conn,
                self._workspace_id,
                kind=kind,
                source=source,
                tags=tags,
                name_query=name_query,
                created_after=created_after,
                created_before=created_before,
                limit=limit,
                offset=offset,
            )
        return [_to_info(r) for r in records]


class InMemoryAssetStore:
    """DB-less `AssetStore` for the CLI local runner and the golden
    corpus (`local.py`) — the real worker always binds a `DbAssetStore`. Bytes
    move through the run's `WorkspaceObjectStore` (so a `Load Asset` `BinaryRef`
    dereferences the same object store), while rows live in a shared in-memory
    list so a `save` is visible to a later node in the same run. Mirrors the
    dedupe (tag-merge, `deduped`), immutability, and filter semantics of
    `DbAssetStore`.

    A minimal in-engine copy on purpose: production engine code must not import
    `tamtree_kernel.testing` (the sdk `FakeAssetStore` is the same shape, test-only).
    """

    def __init__(
        self,
        *,
        object_store: WorkspaceObjectStore,
        workspace_id: str,
        run_id: str | None,
        rows: list[AssetInfo] | None = None,
    ) -> None:
        self._object_store = object_store
        self._workspace_id = workspace_id
        self._run_id = run_id
        self._rows: list[AssetInfo] = rows if rows is not None else []

    async def save(
        self,
        *,
        data: bytes | BinaryRef,
        name: str,
        mime_type: str,
        kind: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AssetInfo:
        if isinstance(data, BinaryRef):
            raw = await self._object_store.get_bytes(data.storage_key)
            if raw is None:
                raise KeyError(f"no binary at {data.storage_key!r}")
        else:
            raw = data
        content_hash = hashlib.sha256(raw).hexdigest()
        # Validate the kind before the dedupe check (as `create_asset`
        # does), so a bad kind errors whether or not the bytes already exist.
        resolved_kind = kind or detect_kind(mime_type)
        if resolved_kind not in ASSET_KINDS:
            raise ValueError(f"unknown asset kind {resolved_kind!r}")
        for index, existing in enumerate(self._rows):
            if existing.content_hash == content_hash:
                merged = _merge_tags(existing.metadata, _tags_of(metadata))
                if merged is not None:
                    existing = replace(existing, metadata=merged, updated_at=datetime.now(UTC))
                    self._rows[index] = existing
                return replace(existing, deduped=True)
        asset_id = str(uuid7())
        storage_key = f"ws/{self._workspace_id}/assets/{asset_id}"
        await self._object_store.put_bytes(content_key(storage_key), raw)
        now = datetime.now(UTC)
        info = AssetInfo(
            id=asset_id,
            workspace_id=self._workspace_id,
            name=name,
            kind=resolved_kind,
            mime_type=mime_type,
            size_bytes=len(raw),
            storage_key=storage_key,
            content_hash=content_hash,
            created_by_run_id=self._run_id,
            created_at=now,
            updated_at=now,
            metadata=dict(metadata or {}),
        )
        self._rows.append(info)
        return info

    async def resolve(
        self, *, asset_id: str | None = None, name: str | None = None
    ) -> AssetInfo | None:
        if asset_id:
            return next((a for a in self._rows if a.id == asset_id), None)
        if name:
            matches = [a for a in self._rows if a.name == name]
            return matches[-1] if matches else None
        return None

    async def list(
        self,
        *,
        kind: str | None = None,
        source: AssetSource | None = None,
        tags: Sequence[str] | None = None,
        name_query: str | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AssetInfo]:
        results = list(reversed(self._rows))  # newest first
        if kind:
            results = [a for a in results if a.kind == kind]
        if source:
            results = [a for a in results if a.source == source]
        if tags:
            wanted = set(tags)
            results = [a for a in results if wanted <= set(_tags_of(a.metadata))]
        if name_query:
            results = [a for a in results if name_query.lower() in a.name.lower()]
        if created_after:
            results = [a for a in results if a.created_at >= created_after]
        if created_before:
            results = [a for a in results if a.created_at <= created_before]
        return results[offset : offset + limit]
