"""Phase 1 — asset library service layer (`assets` table + object bytes).

The connection-scoped core (`create_asset`/`get_asset`/`resolve_asset`/
`list_assets` + `AssetRecord`/`content_key`/`detect_kind`/`ASSET_KINDS`) now
lives in `tamtree_engine.assets` so the `Save/Load/List Asset` nodes'
`AssetStore` seam (engine role) and this `/api/assets` control plane (app role)
share one implementation. It is re-exported here so `assets_api` and its tests
keep importing from `tamtree_server.workspace_assets.service` unchanged.

`list_asset_groups` is server-side too: it joins `runs`/`flows` for the
workflow name, which is control-plane reading the engine role need not do.
So is `asset_facets` — the library's chip counts are a UI concern.

Mutation stays server-side: `update_asset`, and the trash (`trash_assets`,
`restore_asset`, `purge_assets`, `delete_impact`). A node never edits or
removes a library row; the engine role's only DELETE is the daily trash purge,
fenced by policy to rows already in the trash (migration 1791000000).
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine.assets import (
    _ASSET_COLUMNS,
    ASSET_KINDS,
    ASSET_RETENTION_SETTING,
    KEEP_TAG,
    KNOWLEDGE_FOLDER,
    KNOWLEDGE_TAG,
    KNOWLEDGE_UPLOAD_TTL,
    LIVE,
    RETENTION_CANDIDATES,
    ROOT_FOLDER,
    AssetRecord,
    _row_to_record,
    asset_filter_sql,
    content_key,
    create_asset,
    detect_kind,
    get_asset,
    list_assets,
    resolve_asset,
)

__all__ = [
    "ASSET_KINDS",
    "KNOWLEDGE_FOLDER",
    "KNOWLEDGE_TAG",
    "KNOWLEDGE_UPLOAD_TTL",
    "ROOT_FOLDER",
    "AssetFacets",
    "AssetFolder",
    "AssetGroup",
    "AssetImpact",
    "AssetRecord",
    "asset_facets",
    "content_key",
    "create_asset",
    "delete_asset",
    "delete_impact",
    "deletes_at",
    "detect_kind",
    "get_asset",
    "get_retention_days",
    "list_asset_groups",
    "list_assets",
    "list_folders",
    "purge_assets",
    "resolve_asset",
    "restore_asset",
    "retention_preview",
    "set_retention_days",
    "trash_assets",
    "trash_summary",
    "update_asset",
]


async def update_asset(
    conn: AsyncConnection,
    workspace_id: str,
    asset_id: str,
    *,
    name: str | None = None,
    metadata: dict[str, Any] | None = None,
    set_folder: bool = False,
    folder: str | None = None,
) -> AssetRecord | None:
    """Editable metadata only — the bytes are immutable (a revision is a new
    id). No-op fields are left untouched. With `set_folder`, the asset moves to
    `folder` (None: the top level); its bytes and `storage_key` do not move."""
    sets: list[str] = ["updated_at = now()"]
    params: dict[str, Any] = {"id": asset_id}
    if name is not None:
        sets.append("name = :name")
        params["name"] = name
    if metadata is not None:
        sets.append("metadata = CAST(:meta AS jsonb)")
        params["meta"] = json.dumps(metadata)
    if set_folder:
        sets.append("folder = :folder")
        params["folder"] = folder
    row = (
        await conn.execute(
            text(
                f"UPDATE assets SET {', '.join(sets)} WHERE id = :id AND {LIVE} "
                f"RETURNING {_ASSET_COLUMNS}"
            ),
            params,
        )
    ).first()
    return _row_to_record(row) if row is not None else None


async def delete_asset(
    conn: AsyncConnection,
    workspace_id: str,
    asset_id: str,
) -> str | None:
    """Delete the row and return its `storage_key` prefix so the caller can drop
    the object subtree **after** the transaction commits. Returns None when
    the id does not resolve in this workspace (RLS-scoped).

    Ordering rationale: destroying the bytes inside the row-DELETE transaction
    risked a committed row pointing at already-deleted bytes if the process
    crashed in the window. Committing the row first flips the only residual
    failure to an orphaned *object* (row gone, bytes remain) — invisible to
    users and reclaimed by the daily orphan sweep (`gc_orphan_objects`, which
    drops an `assets/{id}` prefix with no row once it is a day old).
    `DELETE … RETURNING` gets the row's key in one statement (app role holds
    DELETE + SELECT), so the read no longer precedes the delete."""
    # trash-aware: a permanent delete takes the row from the library or the trash.
    row = (
        await conn.execute(
            text("DELETE FROM assets WHERE id = :id RETURNING storage_key"),
            {"id": asset_id},
        )
    ).first()
    return row.storage_key if row is not None else None


async def trash_assets(conn: AsyncConnection, workspace_id: str, ids: Sequence[str]) -> list[str]:
    """Move live assets to the trash; returns the ids that moved (an id
    already in the trash, or not in this workspace, is left out). The bytes
    stay until the purge, so a restore is exact."""
    rows = await conn.execute(
        text(
            f"UPDATE assets SET deleted_at = now() WHERE id = ANY(CAST(:ids AS uuid[])) AND {LIVE} "
            "RETURNING id"
        ),
        {"ids": list(ids)},
    )
    return [str(row.id) for row in rows]


async def restore_asset(
    conn: AsyncConnection, workspace_id: str, asset_id: str
) -> AssetRecord | None:
    """Take an asset out of the trash; None when it is not in the trash.

    A restore also clears `expires_at` — whoever restored an expired file
    chose to keep it, and leaving the time on it would trash it again within
    the hour."""
    row = (
        await conn.execute(
            text(
                "UPDATE assets SET deleted_at = NULL, expires_at = NULL"
                " WHERE id = :id AND deleted_at IS NOT NULL "
                f"RETURNING {_ASSET_COLUMNS}"
            ),
            {"id": asset_id},
        )
    ).first()
    return _row_to_record(row) if row is not None else None


async def purge_assets(
    conn: AsyncConnection, workspace_id: str, ids: Sequence[str] | None = None
) -> list[str]:
    """Delete trashed rows for good — the given ids, or (None) the whole trash —
    and return their `storage_key`s for the caller to drop after commit. A live
    asset is never purged here: it goes to the trash first."""
    where = "deleted_at IS NOT NULL"
    params: dict[str, Any] = {}
    if ids is not None:
        where += " AND id = ANY(CAST(:ids AS uuid[]))"
        params["ids"] = list(ids)
    rows = await conn.execute(
        text(f"DELETE FROM assets WHERE {where} RETURNING storage_key"), params
    )
    return [row.storage_key for row in rows]


async def trash_summary(conn: AsyncConnection, workspace_id: str) -> tuple[int, int]:
    """(files, bytes) in the trash.: trashed bytes still count toward the
    storage meter, and this is what the meter notes beside it."""
    row = (
        await conn.execute(
            text(
                "SELECT count(*) AS n, COALESCE(SUM(size_bytes), 0) AS b FROM assets "
                "WHERE deleted_at IS NOT NULL"
            )
        )
    ).one()
    return int(row.n), int(row.b)


async def get_retention_days(conn: AsyncConnection, workspace_id: str) -> int | None:
    """The workspace's output retention in days, or None when off."""
    raw = (
        await conn.execute(
            text("SELECT settings->>CAST(:key AS text) FROM workspaces WHERE id = :ws"),
            {"key": ASSET_RETENTION_SETTING, "ws": workspace_id},
        )
    ).scalar_one_or_none()
    try:
        days = int(raw) if raw is not None else None
    except ValueError:
        return None
    return days if days and days > 0 else None


async def set_retention_days(conn: AsyncConnection, workspace_id: str, days: int | None) -> None:
    """Turn retention on for `days`, or off (None). The cast stores a JSON
    number, not a string (asyncpg binds a bare number as text)."""
    if days is None:
        await conn.execute(
            text(
                "UPDATE workspaces SET settings = settings - :key, updated_at = now()"
                " WHERE id = :ws"
            ),
            {"key": ASSET_RETENTION_SETTING, "ws": workspace_id},
        )
        return
    await conn.execute(
        text(
            "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
            " to_jsonb(CAST(:value AS int)), true), updated_at = now() WHERE id = :ws"
        ),
        {"path": [ASSET_RETENTION_SETTING], "value": days, "ws": workspace_id},
    )


async def retention_preview(
    conn: AsyncConnection, workspace_id: str, days: int, *, now: datetime
) -> tuple[int, int, int]:
    """(outputs, files, bytes) that retention at `days` would move to the trash
    on its next run — the same clause the sweep uses."""
    row = (
        await conn.execute(
            text(
                "SELECT count(DISTINCT created_by_run_id) AS outputs, count(*) AS files,"
                " COALESCE(SUM(size_bytes), 0) AS bytes"
                f" FROM assets WHERE {RETENTION_CANDIDATES}"
            ),
            {"cutoff": now - timedelta(days=days), "keep": KEEP_TAG},
        )
    ).one()
    return int(row.outputs), int(row.files), int(row.bytes)


@dataclass(frozen=True)
class AssetImpact:
    """What deleting one asset would touch. `run_ids` are every run that
    saved these bytes (dedupe shares a row between runs), up to a cap;
    `flows` name it literally in a `Load Asset` step — a lower bound, since an
    expression or an upstream step can name it too. `load_by_name` says what
    `Load Asset` by this name resolves to afterwards: `unchanged`, `repoints`
    (an older asset of the same name takes over) or `missing`."""

    asset_id: str
    name: str
    size_bytes: int
    run_count: int
    run_ids: list[str]
    flows: list[tuple[str, str]]
    load_by_name: str


_IMPACT_RUN_CAP = 20

# A `Load Asset` step in a definition that names the asset literally.
_NAMES_ASSET = (
    "EXISTS (SELECT 1 FROM jsonb_array_elements("
    "CASE WHEN jsonb_typeof({col} -> 'nodes') = 'array' THEN {col} -> 'nodes' "
    "ELSE '[]'::jsonb END) n "
    "WHERE n ->> 'type' = 'tamtree.load_asset' "
    "AND (n -> 'params' ->> 'asset_id' = :id OR n -> 'params' ->> 'name' = :name))"
)


async def delete_impact(
    conn: AsyncConnection, workspace_id: str, ids: Sequence[str]
) -> list[AssetImpact]:
    """For each live asset in `ids`, the runs that share it, the flows
    that name it, and what `Load Asset` by its name would resolve to once the
    whole selection is gone."""
    records = [
        row
        for row in (
            await conn.execute(
                text(
                    "SELECT id, name, size_bytes, created_at FROM assets "
                    f"WHERE id = ANY(CAST(:ids AS uuid[])) AND {LIVE} ORDER BY name, id"
                ),
                {"ids": list(ids)},
            )
        ).all()
    ]
    selected = [str(row.id) for row in records]
    impacts: list[AssetImpact] = []
    for row in records:
        asset_id = str(row.id)
        runs = (
            await conn.execute(
                text(
                    "SELECT run_id, count(*) OVER () AS n FROM run_assets "
                    "WHERE asset_id = :id ORDER BY created_at DESC LIMIT :cap"
                ),
                {"id": asset_id, "cap": _IMPACT_RUN_CAP},
            )
        ).all()
        flows = (
            await conn.execute(
                text(
                    "SELECT f.id, f.name FROM flows f "
                    "LEFT JOIN flow_versions v ON v.id = f.active_version_id "
                    f"WHERE {_NAMES_ASSET.format(col='f.draft_definition')} "
                    f"OR {_NAMES_ASSET.format(col='v.definition')} ORDER BY f.name"
                ),
                {"id": asset_id, "name": row.name},
            )
        ).all()
        # `Load Asset` by name takes the newest live row of that name.
        survivors = (
            await conn.execute(
                text(
                    "SELECT id, created_at FROM assets WHERE name = :name "
                    f"AND {LIVE} AND NOT (id = ANY(CAST(:ids AS uuid[]))) "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"name": row.name, "ids": selected},
            )
        ).first()
        newer_selected = any(r.name == row.name and r.created_at > row.created_at for r in records)
        if survivors is not None and survivors.created_at > row.created_at:
            load_by_name = "unchanged"
        elif newer_selected:
            load_by_name = "unchanged"  # a newer selected file of this name answers for it
        else:
            load_by_name = "repoints" if survivors is not None else "missing"
        impacts.append(
            AssetImpact(
                asset_id=asset_id,
                name=row.name,
                size_bytes=int(row.size_bytes),
                run_count=int(runs[0].n) if runs else 0,
                run_ids=[str(r.run_id) for r in runs],
                flows=[(str(f.id), f.name) for f in flows],
                load_by_name=load_by_name,
            )
        )
    return impacts


@dataclass(frozen=True)
class AssetGroup:
    """One *output* in the library: every asset a run saved, or a single
    uploaded asset on its own. `key` is the run id, else the asset id."""

    key: str
    run_id: str | None
    flow_id: str | None
    flow_name: str | None
    created_at: datetime
    items: list[AssetRecord]

    @property
    def title(self) -> str:
        """What the user calls the output: the files' shared name stem
        ("The Thriving Plant" for `The Thriving Plant.mp4`, `.srt`, …), else
        the workflow's name, else the first file's name."""
        if len(self.items) == 1:
            return self.items[0].name
        names = [os.path.splitext(item.name)[0] for item in self.items]
        stem = os.path.commonprefix(names).rstrip(" .-_")
        return stem or self.flow_name or self.items[0].name

    @property
    def cover(self) -> AssetRecord | None:
        """The asset that pictures the output: an image named like a cover,
        then one named like a thumbnail, then any image, then a video."""
        images = [item for item in self.items if item.kind in {"image", "logo", "banner"}]
        for hint in ("cover", "thumbnail"):
            for image in images:
                if hint in image.name.lower():
                    return image
        if images:
            return images[0]
        return next((item for item in self.items if item.kind == "video"), None)

    @property
    def size_bytes(self) -> int:
        return sum(item.size_bytes for item in self.items)


async def list_asset_groups(
    conn: AsyncConnection,
    workspace_id: str,
    *,
    kind: str | None = None,
    source: str | None = None,
    tags: Sequence[str] | None = None,
    name_query: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    folder: str | None = None,
    order: str = "newest",
    limit: int = 24,
    offset: int = 0,
) -> tuple[list[AssetGroup], int]:
    """The library grouped by the run that saved it, newest output first, plus
    the total number of groups. Filters apply to the assets *before* grouping,
    so a group holds only its matching files, and paging is by group — a run's
    files never straddle two pages. `order="largest"` puts the outputs that
    hold the most bytes first. A deduped asset sits in the group of the run
    that first wrote it (`created_by_run_id`), not every run that saved it."""
    where, params = asset_filter_sql(
        kind=kind,
        source=source,
        tags=tags,
        name_query=name_query,
        created_after=created_after,
        created_before=created_before,
        folder=folder,
    )
    grouped = (
        "SELECT COALESCE(created_by_run_id, id) AS group_key, max(created_at) AS latest, "
        f"sum(size_bytes) AS bytes FROM assets {where} GROUP BY 1"
    )
    page_order, row_order = (
        ("bytes DESC, latest DESC, group_key", "p.bytes DESC, p.latest DESC")
        if order == "largest"
        else ("latest DESC, group_key", "p.latest DESC")
    )
    total = (await conn.execute(text(f"SELECT count(*) FROM ({grouped}) g"), params)).scalar_one()
    rows = (
        await conn.execute(
            text(
                f"WITH page AS ({grouped} "
                f"ORDER BY {page_order} LIMIT :limit OFFSET :offset) "
                f"SELECT {', '.join('a.' + c.strip() for c in _ASSET_COLUMNS.split(','))}, "
                "p.group_key, p.latest, r.flow_id, f.name AS flow_name "
                f"FROM (SELECT * FROM assets {where}) a "
                "JOIN page p ON p.group_key = COALESCE(a.created_by_run_id, a.id) "
                "LEFT JOIN runs r ON r.id = a.created_by_run_id "
                "LEFT JOIN flows f ON f.id = r.flow_id "
                f"ORDER BY {row_order}, p.group_key, a.name, a.id"
            ),
            {**params, "limit": limit, "offset": offset},
        )
    ).all()
    groups: list[AssetGroup] = []
    for row in rows:
        key = str(row.group_key)
        if not groups or groups[-1].key != key:
            groups.append(
                AssetGroup(
                    key=key,
                    run_id=str(row.created_by_run_id) if row.created_by_run_id else None,
                    flow_id=str(row.flow_id) if row.flow_id else None,
                    flow_name=row.flow_name,
                    created_at=row.latest,
                    items=[],
                )
            )
        groups[-1].items.append(_row_to_record(row))
    return groups, int(total)


@dataclass(frozen=True)
class AssetFacets:
    """How many files each filter value would match, for the library's chips.
    Each dimension is counted with every *other* filter applied but not its
    own, so picking a kind leaves the other kinds' chips visible and counted.
    Tags apply every filter: they combine by containment (AND), so the useful
    counts are the tags that co-occur with the ones already picked."""

    kinds: list[tuple[str, int]]
    sources: dict[str, int]
    tags: list[tuple[str, int]]


async def asset_facets(
    conn: AsyncConnection,
    workspace_id: str,
    *,
    kind: str | None = None,
    source: str | None = None,
    tags: Sequence[str] | None = None,
    name_query: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    folder: str | None = None,
    tag_limit: int = 12,
) -> AssetFacets:
    common: dict[str, Any] = {
        "folder": folder,
        "tags": tags,
        "name_query": name_query,
        "created_after": created_after,
        "created_before": created_before,
    }

    where, params = asset_filter_sql(source=source, **common)
    kinds = (
        await conn.execute(
            text(
                f"SELECT kind, count(*) AS n FROM assets {where} "
                "GROUP BY kind ORDER BY n DESC, kind"
            ),
            params,
        )
    ).all()

    where, params = asset_filter_sql(kind=kind, **common)
    sources = (
        await conn.execute(
            text(
                "SELECT count(*) FILTER (WHERE created_by_run_id IS NULL) AS uploaded, "
                "count(*) FILTER (WHERE created_by_run_id IS NOT NULL) AS generated "
                f"FROM assets {where}"
            ),
            params,
        )
    ).one()

    where, params = asset_filter_sql(kind=kind, source=source, **common)
    array_only = f"{where} AND" if where else "WHERE"
    tag_rows = (
        await conn.execute(
            text(
                "SELECT tag, count(*) AS n FROM assets, "
                "jsonb_array_elements_text(metadata -> 'tags') AS tag "
                f"{array_only} jsonb_typeof(metadata -> 'tags') = 'array' "
                "GROUP BY tag ORDER BY n DESC, tag LIMIT :tag_limit"
            ),
            {**params, "tag_limit": tag_limit},
        )
    ).all()

    return AssetFacets(
        kinds=[(row.kind, int(row.n)) for row in kinds],
        sources={"uploaded": int(sources.uploaded), "generated": int(sources.generated)},
        tags=[(row.tag, int(row.n)) for row in tag_rows],
    )


@dataclass(frozen=True)
class AssetFolder:
    """One folder in the library: a name with live files in it."""

    name: str
    files: int
    size_bytes: int
    updated_at: datetime
    #: The soonest any file in it leaves on its own, or None when none expire.
    next_expiry: datetime | None


async def list_folders(conn: AsyncConnection, workspace_id: str) -> list[AssetFolder]:
    """The library's folders, by name. A folder exists while it holds a
    live file, the way an object-store prefix does — there is no empty folder
    to list, and moving the last file out removes it."""
    rows = (
        await conn.execute(
            text(
                "SELECT folder, count(*) AS n, COALESCE(SUM(size_bytes), 0) AS b,"
                " max(created_at) AS latest, min(expires_at) AS next_expiry"
                f" FROM assets WHERE {LIVE} AND folder IS NOT NULL"
                " GROUP BY folder ORDER BY folder"
            )
        )
    ).all()
    return [
        AssetFolder(
            name=row.folder,
            files=int(row.n),
            size_bytes=int(row.b),
            updated_at=row.latest,
            next_expiry=row.next_expiry,
        )
        for row in rows
    ]


def deletes_at(
    record: AssetRecord, *, retention_days: int | None, trash_days: int
) -> datetime | None:
    """When this asset leaves the library on its own, or None when it stays
    until someone removes it. The answer the Assets page puts on every item.

    - In the trash: purged `trash_days` after it was trashed.
    - With an expiry (a knowledge upload): trashed at `expires_at`.
    - A run output where retention is on and it is not tagged `keep`: trashed
      `retention_days` after its last use — the clause the sweep applies.
    """
    if record.deleted_at is not None:
        return record.deleted_at + timedelta(days=trash_days)
    if record.expires_at is not None:
        return record.expires_at
    if (
        retention_days is not None
        and record.created_by_run_id is not None
        and record.last_used_at is not None
        and KEEP_TAG not in (record.metadata.get("tags") or [])
    ):
        return record.last_used_at + timedelta(days=retention_days)
    return None
