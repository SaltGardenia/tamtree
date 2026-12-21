"""Phase 1 — the workspace Asset Library API (`/api/assets`, WS-scoped).

The single home for a workspace's binary content: uploaded brand assets (logos,
banners, fonts, intro/outro clips) and workflow-generated assets (everything
`Save Asset` persists). Provenance is derived — `created_by_run_id IS NULL` ⇒
uploaded, else generated — so uploaded and generated assets are one table, one
API, one page.

This is a studio `/api` surface: it authenticates with the session gate
(`require_workspace` + the authz matrix), like every other `/api/*`
resource module (knowledge, credentials, widgets), not the `/v1` API-key
scopes. Bytes move through a Phase-0 `WorkspaceObjectStore`, so a key can never
resolve outside the request's workspace; downloads are served attachment-only,
never inline.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Form, Query, Request, Response, UploadFile
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from tamtree_engine import WorkspaceObjectStore
from tamtree_engine.assets import KEEP_TAG, LIVE

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import (
    DEFAULT_PAGE_LIMIT,
    ApiError,
    DepsDep,
    V1Deps,
    _page_query,
    scope,
)
from tamtree_server.workspace_assets import service as assets_service
from tamtree_server.workspace_assets.service import AssetRecord

__all__ = ["assets_router", "assets_v1_router"]

assets_router = APIRouter(prefix="/api/assets", dependencies=[Depends(require_workspace)])
# A run's assets for API keys (`read:assets`). Lives here, not in
# `v1.py`, because this module already imports `v1` (the `usage_v1_router`
# precedent).
assets_v1_router = APIRouter(prefix="/v1")


# 500 MB per asset — generous for reusable media (intro/outro clips, music
# beds) while keeping a single whole-object read bounded.
MAX_ASSET_BYTES = 500 * 1024 * 1024


def _content_disposition(name: str) -> str:
    """An attachment `Content-Disposition` that survives arbitrary Unicode asset
    names. All control chars (incl. CR/LF, so no header injection) and
    DEL are stripped; an ASCII `filename="…"` fallback covers legacy clients,
    and RFC 5987 `filename*=UTF-8''…` carries the full percent-encoded name for
    everyone else (RFC 6266)."""
    cleaned = "".join(ch for ch in name if ch >= " " and ch != "\x7f").strip() or "download"
    ascii_fallback = (
        "".join(ch for ch in cleaned if 0x20 <= ord(ch) < 0x7F and ch not in '"\\') or "download"
    )
    encoded = quote(cleaned, safe="")
    return f"attachment; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded}"


class AssetOut(BaseModel):
    id: str
    name: str
    kind: str
    mime_type: str
    size_bytes: int
    metadata: dict[str, Any]
    source: Literal["uploaded", "generated"]
    created_by_run_id: str | None
    content_hash: str | None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None  # set while the asset is in the trash
    last_used_at: datetime | None = None  # last save or dedupe hit by a run
    #: The folder it sits in; None is the library's top level.
    folder: str | None = None
    #: When it leaves the library on its own (a knowledge upload's 24 hours).
    expires_at: datetime | None = None
    #: When it is next deleted without anyone asking — moved to the trash by
    #: its expiry or by retention, or purged from the trash. None: it stays.
    deletes_at: datetime | None = None


class AssetPage(BaseModel):
    items: list[AssetOut]


class AssetTrashPage(BaseModel):
    """The trash, most recently deleted first. `total_files`/`total_bytes`
    cover the whole trash, not the page; the bytes still count toward the
    storage meter until the purge."""

    items: list[AssetOut]
    total_files: int
    total_bytes: int
    purge_after_days: int


class AssetIds(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


class TrashedOut(BaseModel):
    trashed: list[str]


class PurgedOut(BaseModel):
    purged: int


class FlowRef(BaseModel):
    id: str
    name: str


class AssetImpactOut(BaseModel):
    """What deleting one asset touches. `run_ids` is capped (`run_count` is
    the true total); `flows` is a lower bound — only literal `Load Asset`
    references are found. `load_by_name`: `unchanged`, `repoints` (an older
    file of the same name takes over) or `missing`."""

    asset_id: str
    name: str
    size_bytes: int
    run_count: int
    run_ids: list[str]
    flows: list[FlowRef]
    load_by_name: Literal["unchanged", "repoints", "missing"]


class AssetDeleteImpactOut(BaseModel):
    items: list[AssetImpactOut]


class RetentionPreview(BaseModel):
    """What retention at `days` would move to the trash on its next run."""

    days: int
    outputs: int
    files: int
    bytes: int


class AssetRetentionOut(BaseModel):
    """Output retention: run outputs not used for `retention_days`
    move to the trash, then leave it after the trash window. Uploads and
    `keep`-tagged files are exempt. `retention_days` null = off (the default).
    `preview` answers for `?days=`, else for the current setting."""

    retention_days: int | None
    preview: RetentionPreview | None
    keep_tag: str


class AssetRetentionIn(BaseModel):
    retention_days: int | None = Field(default=None, ge=1, le=3650)


class AssetGroupOut(BaseModel):
    """One output in the library — every asset a run saved, or one upload.
    `key` is the run id, else the lone asset's id; `cover` is the asset that
    pictures the output (an image, else a video), if any."""

    key: str
    run_id: str | None
    flow_id: str | None
    flow_name: str | None
    title: str
    created_at: datetime
    size_bytes: int
    cover: AssetOut | None
    items: list[AssetOut]


class AssetGroupPage(BaseModel):
    items: list[AssetGroupOut]
    total: int


class FacetCount(BaseModel):
    value: str
    count: int


class AssetFacetsOut(BaseModel):
    """File counts per filter value, for the library's chips. Each dimension is
    counted under every other filter but not its own; `tags` is the top tags
    under all filters (they combine by AND)."""

    kinds: list[FacetCount]
    sources: dict[str, int]
    tags: list[FacetCount]


class AssetPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=300)
    metadata: dict[str, Any] | None = None
    #: Move to this folder; send `null` for the top level.
    folder: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")


class AssetFolderOut(BaseModel):
    name: str
    files: int
    size_bytes: int
    updated_at: datetime
    #: The soonest a file in it leaves on its own; None when none expire.
    next_expiry: datetime | None
    #: True for a folder Tamtree manages (`knowledge`): files arrive there from
    #: a feature, not by hand, and leave on a clock.
    managed: bool


class AssetFolderPage(BaseModel):
    items: list[AssetFolderOut]


# The same rule as the database CHECK, said before the insert so the caller
# reads a sentence instead of a constraint name.
_FOLDER_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.-]{0,63}$")


def _folder_or_422(folder: str | None) -> str | None:
    if folder is None or folder == "":
        return None
    folder = folder.strip()
    if not _FOLDER_PATTERN.match(folder):
        raise ApiError(
            422,
            "validation_error",
            "a folder name is 1-64 letters, digits, spaces, '.', '_' or '-',"
            " starting with a letter or digit",
        )
    return folder


def _out(record: AssetRecord, *, retention_days: int | None = None) -> AssetOut:
    return AssetOut(
        id=record.id,
        name=record.name,
        kind=record.kind,
        mime_type=record.mime_type,
        size_bytes=record.size_bytes,
        metadata=record.metadata,
        source=record.source,  # type: ignore[arg-type]
        created_by_run_id=record.created_by_run_id,
        content_hash=record.content_hash,
        created_at=record.created_at,
        updated_at=record.updated_at,
        deleted_at=record.deleted_at,
        last_used_at=record.last_used_at,
        folder=record.folder,
        expires_at=record.expires_at,
        deletes_at=assets_service.deletes_at(
            record, retention_days=retention_days, trash_days=TRASH_PURGE_DAYS
        ),
    )


def _store(deps: V1Deps, workspace_id: str) -> WorkspaceObjectStore:
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store unavailable")
    return WorkspaceObjectStore(deps.object_store, workspace_id)


# Upload read chunk: read the body in bounded pieces so an oversized upload
# is aborted at the cap instead of being buffered whole in the api process.
_UPLOAD_CHUNK_BYTES = 1024 * 1024


async def _read_capped(file: UploadFile, cap: int) -> bytes:
    """Read the upload in chunks, aborting with 413 the moment the running total
    exceeds `cap` — so a Content-Length that lies or is absent (chunked upload)
    still can't force an unbounded read."""
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_UPLOAD_CHUNK_BYTES):
        total += len(chunk)
        if total > cap:
            raise ApiError(413, "payload_too_large", "asset exceeds the 500 MB limit")
        chunks.append(chunk)
    return b"".join(chunks)


def _parse_metadata(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        raise ApiError(422, "validation_error", f"metadata is not valid JSON: {error}") from error
    if not isinstance(parsed, dict):
        raise ApiError(422, "validation_error", "metadata must be a JSON object")
    return parsed


@assets_router.post("", status_code=201)
async def upload_asset(
    ctx: WorkspaceDep,
    deps: DepsDep,
    request: Request,
    file: UploadFile,
    name: Annotated[str | None, Form()] = None,
    kind: Annotated[str | None, Form()] = None,
    metadata: Annotated[str | None, Form()] = None,
    tags: Annotated[str | None, Form()] = None,
    folder: Annotated[str | None, Form()] = None,
) -> AssetOut:
    """Multipart upload. `kind` auto-detects from the MIME type when omitted;
    `metadata` is a JSON object; `tags` is a comma-separated convenience that
    merges into `metadata.tags`; `folder` places it in a folder.

    An upload into the `knowledge` folder is a knowledge upload: it is tagged
    `knowledge` and expires 24 hours after it arrives, whatever the caller
    asked — the clock is the folder's rule, not an option."""
    target_folder = _folder_or_422(folder)
    # Consult the storage EntitlementGate before spending any
    # bandwidth on the (up to 500 MB) body. Core resolves the default
    # `AllowAllEntitlementGate` (always True), so single-tenant is unchanged; a
    # SaaS control plane swaps in a gate that weighs the plan against the
    # workspace's current storage rollup. Node-side `Save Asset` writes
    # are governed at run-admission time (a gated workspace's run never starts),
    # so the metering boundary in v1 is the API upload only.
    if not await deps.registry.entitlement_gate().check(ctx.workspace_id, "assets.storage"):
        raise ApiError(
            402,
            "storage_limit_reached",
            "this workspace's plan storage limit has been reached",
        )
    # Reject an over-limit upload from the declared Content-Length before the
    # body is read into memory; the chunked cap below is the backstop for a
    # missing or lying Content-Length.
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > MAX_ASSET_BYTES:
        raise ApiError(413, "payload_too_large", "asset exceeds the 500 MB limit")
    data = await _read_capped(file, MAX_ASSET_BYTES)
    if not data:
        raise ApiError(422, "validation_error", "uploaded file is empty")

    mime_type = file.content_type or "application/octet-stream"
    resolved_kind = kind or assets_service.detect_kind(mime_type)
    if resolved_kind not in assets_service.ASSET_KINDS:
        raise ApiError(
            422,
            "validation_error",
            f"kind must be one of {', '.join(assets_service.ASSET_KINDS)}",
        )
    meta = _parse_metadata(metadata)
    expires_at = None
    if target_folder == assets_service.KNOWLEDGE_FOLDER:
        expires_at = datetime.now(UTC) + assets_service.KNOWLEDGE_UPLOAD_TTL
        tags = f"{tags},{assets_service.KNOWLEDGE_TAG}" if tags else assets_service.KNOWLEDGE_TAG
    if tags:
        tag_list = [t.strip() for t in tags.split(",") if t.strip()]
        if tag_list:
            existing = meta.get("tags")
            merged = list(existing) if isinstance(existing, list) else []
            for tag in tag_list:
                if tag not in merged:
                    merged.append(tag)
            meta["tags"] = merged

    display_name = (name or file.filename or "upload").strip() or "upload"
    async with _tx(deps, ctx.workspace_id) as conn:
        record = await assets_service.create_asset(
            conn,
            _store(deps, ctx.workspace_id),
            ctx.workspace_id,
            data=data,
            name=display_name,
            kind=resolved_kind,
            mime_type=mime_type,
            metadata=meta,
            created_by_run_id=None,  # an API upload is always an "uploaded" asset
            folder=target_folder,
            expires_at=expires_at,
        )
    return _out(record)


@assets_router.get("")
async def list_assets(
    ctx: WorkspaceDep,
    deps: DepsDep,
    kind: str | None = None,
    source: Literal["uploaded", "generated"] | None = None,
    tag: Annotated[list[str] | None, Query()] = None,
    q: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    run_id: str | None = None,
    folder: str | None = None,
    order: Literal["newest", "largest"] = "newest",
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AssetPage:
    """`folder` narrows to one folder, or `/` to the top level."""
    if kind is not None and kind not in assets_service.ASSET_KINDS:
        raise ApiError(422, "validation_error", f"unknown kind {kind!r}")
    if run_id is not None:
        _uuid_or_422(run_id, "run_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        records = await assets_service.list_assets(
            conn,
            ctx.workspace_id,
            kind=kind,
            source=source,
            tags=tag,
            name_query=q,
            created_after=created_after,
            created_before=created_before,
            run_id=run_id,
            folder=_folder_filter(folder),
            order=order,
            limit=limit,
            offset=offset,
        )
        retention = await assets_service.get_retention_days(conn, ctx.workspace_id)
    return AssetPage(items=[_out(r, retention_days=retention) for r in records])


def _folder_filter(folder: str | None) -> str | None:
    """A list's `folder` query: `/` is the top level, anything else a folder."""
    if folder is None or folder == "":
        return None
    if folder == assets_service.ROOT_FOLDER:
        return folder
    return _folder_or_422(folder)


def _uuid_or_422(value: str, field: str) -> None:
    try:
        uuid.UUID(value)
    except ValueError:
        raise ApiError(422, "validation_error", f"{field} must be a UUID") from None


@assets_router.get("/groups")
async def list_asset_groups(
    ctx: WorkspaceDep,
    deps: DepsDep,
    kind: str | None = None,
    source: Literal["uploaded", "generated"] | None = None,
    tag: Annotated[list[str] | None, Query()] = None,
    q: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    folder: str | None = None,
    order: Literal["newest", "largest"] = "newest",
    limit: Annotated[int, Query(ge=1, le=100)] = 24,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AssetGroupPage:
    """The library as outputs: assets grouped by the run that saved them (an
    upload is a group of one), newest first, paged by group. Same filters as
    the flat list; they narrow the files before grouping."""
    if kind is not None and kind not in assets_service.ASSET_KINDS:
        raise ApiError(422, "validation_error", f"unknown kind {kind!r}")
    async with _tx(deps, ctx.workspace_id) as conn:
        groups, total = await assets_service.list_asset_groups(
            conn,
            ctx.workspace_id,
            kind=kind,
            source=source,
            tags=tag,
            name_query=q,
            created_after=created_after,
            created_before=created_before,
            folder=_folder_filter(folder),
            order=order,
            limit=limit,
            offset=offset,
        )
        retention = await assets_service.get_retention_days(conn, ctx.workspace_id)
    return AssetGroupPage(
        items=[
            AssetGroupOut(
                key=group.key,
                run_id=group.run_id,
                flow_id=group.flow_id,
                flow_name=group.flow_name,
                title=group.title,
                created_at=group.created_at,
                size_bytes=group.size_bytes,
                cover=(_out(group.cover, retention_days=retention) if group.cover else None),
                items=[_out(r, retention_days=retention) for r in group.items],
            )
            for group in groups
        ],
        total=total,
    )


@assets_router.get("/facets")
async def get_asset_facets(
    ctx: WorkspaceDep,
    deps: DepsDep,
    kind: str | None = None,
    source: Literal["uploaded", "generated"] | None = None,
    tag: Annotated[list[str] | None, Query()] = None,
    q: str | None = None,
    created_after: datetime | None = None,
    created_before: datetime | None = None,
    folder: str | None = None,
) -> AssetFacetsOut:
    """What the library's kind, source and tag chips would match. Takes the
    same filters as the lists."""
    if kind is not None and kind not in assets_service.ASSET_KINDS:
        raise ApiError(422, "validation_error", f"unknown kind {kind!r}")
    async with _tx(deps, ctx.workspace_id) as conn:
        facets = await assets_service.asset_facets(
            conn,
            ctx.workspace_id,
            kind=kind,
            source=source,
            tags=tag,
            name_query=q,
            created_after=created_after,
            created_before=created_before,
            folder=_folder_filter(folder),
        )
    return AssetFacetsOut(
        kinds=[FacetCount(value=k, count=n) for k, n in facets.kinds],
        sources=facets.sources,
        tags=[FacetCount(value=t, count=n) for t, n in facets.tags],
    )


# Trashed assets are deleted for good after this many days. The purge
# Schedule's own default (`AssetTrashPurgeInput.trash_days`) matches it.
TRASH_PURGE_DAYS = 30


@assets_router.get("/folders")
async def list_asset_folders(ctx: WorkspaceDep, deps: DepsDep) -> AssetFolderPage:
    """The library's folders — each a name with live files in it."""
    async with _tx(deps, ctx.workspace_id) as conn:
        folders = await assets_service.list_folders(conn, ctx.workspace_id)
    return AssetFolderPage(
        items=[
            AssetFolderOut(
                name=f.name,
                files=f.files,
                size_bytes=f.size_bytes,
                updated_at=f.updated_at,
                next_expiry=f.next_expiry,
                managed=f.name == assets_service.KNOWLEDGE_FOLDER,
            )
            for f in folders
        ]
    )


@assets_router.get("/trash")
async def list_trash(
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AssetTrashPage:
    """The trash, most recently deleted first, with its totals."""
    async with _tx(deps, ctx.workspace_id) as conn:
        records = await assets_service.list_assets(
            conn, ctx.workspace_id, trashed=True, limit=limit, offset=offset
        )
        files, size = await assets_service.trash_summary(conn, ctx.workspace_id)
    return AssetTrashPage(
        items=[_out(r) for r in records],
        total_files=files,
        total_bytes=size,
        purge_after_days=TRASH_PURGE_DAYS,
    )


@assets_router.get("/retention")
async def get_retention(
    ctx: WorkspaceDep,
    deps: DepsDep,
    days: Annotated[int | None, Query(ge=1, le=3650)] = None,
) -> AssetRetentionOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        current = await assets_service.get_retention_days(conn, ctx.workspace_id)
        asked = days or current
        preview = None
        if asked is not None:
            outputs, files, size = await assets_service.retention_preview(
                conn, ctx.workspace_id, asked, now=datetime.now(UTC)
            )
            preview = RetentionPreview(days=asked, outputs=outputs, files=files, bytes=size)
    return AssetRetentionOut(retention_days=current, preview=preview, keep_tag=KEEP_TAG)


@assets_router.put("/retention")
async def put_retention(
    body: AssetRetentionIn, ctx: WorkspaceDep, deps: DepsDep
) -> AssetRetentionOut:
    """Admin-only (authz matrix): retention deletes data on a schedule, so it
    is a workspace policy, not an editor's call."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await assets_service.set_retention_days(conn, ctx.workspace_id, body.retention_days)
    return await get_retention(ctx, deps, days=None)


@assets_router.get("/delete-impact")
async def get_delete_impact(
    ctx: WorkspaceDep,
    deps: DepsDep,
    ids: Annotated[list[str], Query(min_length=1, max_length=500)],
) -> AssetDeleteImpactOut:
    """What deleting these assets would touch, for the confirm dialog: the runs
    that share each file, the flows that name it, and what `Load Asset` by its
    name resolves to afterwards. Read-only."""
    for asset_id in ids:
        _uuid_or_422(asset_id, "ids")
    async with _tx(deps, ctx.workspace_id) as conn:
        impacts = await assets_service.delete_impact(conn, ctx.workspace_id, ids)
    return AssetDeleteImpactOut(
        items=[
            AssetImpactOut(
                asset_id=i.asset_id,
                name=i.name,
                size_bytes=i.size_bytes,
                run_count=i.run_count,
                run_ids=i.run_ids,
                flows=[FlowRef(id=f_id, name=f_name) for f_id, f_name in i.flows],
                load_by_name=i.load_by_name,  # type: ignore[arg-type]
            )
            for i in impacts
        ]
    )


@assets_router.post("/bulk-delete")
async def bulk_delete_assets(body: AssetIds, ctx: WorkspaceDep, deps: DepsDep) -> TrashedOut:
    """Move several assets (an output's files, a selection) to the trash. Ids
    already in the trash or not in this workspace are skipped, not an error."""
    for asset_id in body.ids:
        _uuid_or_422(asset_id, "ids")
    async with _tx(deps, ctx.workspace_id) as conn:
        trashed = await assets_service.trash_assets(conn, ctx.workspace_id, body.ids)
    return TrashedOut(trashed=trashed)


@assets_router.post("/trash/empty")
async def empty_trash(ctx: WorkspaceDep, deps: DepsDep) -> PurgedOut:
    """Delete everything in the trash for good, rows then bytes."""
    store = _store(deps, ctx.workspace_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        keys = await assets_service.purge_assets(conn, ctx.workspace_id)
    for key in keys:
        await store.delete_prefix(key)
    return PurgedOut(purged=len(keys))


@assets_router.post("/{asset_id}/restore")
async def restore_asset(asset_id: str, ctx: WorkspaceDep, deps: DepsDep) -> AssetOut:
    _uuid_or_422(asset_id, "asset_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        record = await assets_service.restore_asset(conn, ctx.workspace_id, asset_id)
    if record is None:
        raise ApiError(404, "not_found", f"asset {asset_id} is not in the trash")
    return _out(record)


@assets_router.get("/{asset_id}")
async def get_asset(asset_id: str, ctx: WorkspaceDep, deps: DepsDep) -> AssetOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        record = await assets_service.get_asset(conn, ctx.workspace_id, asset_id)
        retention = await assets_service.get_retention_days(conn, ctx.workspace_id)
    if record is None:
        raise ApiError(404, "not_found", f"asset {asset_id} not found")
    return _out(record, retention_days=retention)


@assets_router.get("/{asset_id}/content")
async def download_asset(
    asset_id: str, ctx: WorkspaceDep, deps: DepsDep, request: Request
) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        record = await assets_service.get_asset(conn, ctx.workspace_id, asset_id)
    if record is None:
        raise ApiError(404, "not_found", f"asset {asset_id} not found")
    return await asset_content_response(_store(deps, ctx.workspace_id), record, request)


async def asset_content_response(
    store: WorkspaceObjectStore, record: AssetRecord, request: Request
) -> Response:
    """The bytes of an asset the caller is already allowed to read — shared by
    the studio download and `/v1/assets/{id}/content`, which
    differ only in who may reach which row."""
    # On a SaaS S3 deployment that opts in (setting default off),
    # hand the client a short-TTL presigned URL and 302 to it, so large media
    # is fetched straight from S3 instead of proxied byte-for-byte through the
    # API. The store returns None for `file://`/in-memory (and any backend that
    # can't presign), so those fall through to the proxy-stream path below. The
    # asset row is already confirmed to exist and `create_asset` writes bytes
    # before committing the row (rolling back on a put failure), so a committed
    # row implies the object exists — no extra HEAD needed. Attachment
    # semantics ride `ResponseContentDisposition` on the signed URL.
    settings = getattr(request.app.state, "settings", None) or Settings()
    if settings.asset_presign:
        url = await store.presign_get(
            record.content_storage_key,
            expires_s=settings.asset_url_ttl_s,
            download_name=record.name,
        )
        if url is not None:
            return RedirectResponse(url, status_code=302)

    # Stream the object in chunks rather than buffering the whole (up to
    # 500 MB) asset in the api process. Peek the first chunk so a missing object
    # still returns 404 rather than an empty 200.
    stream = store.stream_bytes(record.content_storage_key).__aiter__()
    try:
        first_chunk = await stream.__anext__()
    except StopAsyncIteration:
        raise ApiError(404, "not_found", f"asset {record.id} has no stored content") from None

    async def _body() -> AsyncIterator[bytes]:
        yield first_chunk
        async for chunk in stream:
            yield chunk

    # Attachment-only: never render workspace content inline, and never
    # let a browser sniff it into something renderable. The edge sets `nosniff`
    # too, but a deployment without Caddy in front must not depend on it.
    return StreamingResponse(
        _body(),
        media_type=record.mime_type,
        headers={
            "Content-Disposition": _content_disposition(record.name),
            "X-Content-Type-Options": "nosniff",
        },
    )


@assets_router.patch("/{asset_id}")
async def patch_asset(
    asset_id: str, body: AssetPatch, ctx: WorkspaceDep, deps: DepsDep
) -> AssetOut:
    moving = "folder" in body.model_fields_set
    if body.name is None and body.metadata is None and not moving:
        raise ApiError(422, "validation_error", "nothing to update")
    # The knowledge folder is filled by knowledge uploads only — moving a
    # file in would put it on a 24-hour clock nobody asked for.
    if moving and body.folder == assets_service.KNOWLEDGE_FOLDER:
        raise ApiError(
            422,
            "validation_error",
            "the knowledge folder holds knowledge uploads only; files can't be moved into it",
        )
    async with _tx(deps, ctx.workspace_id) as conn:
        record = await assets_service.update_asset(
            conn,
            ctx.workspace_id,
            asset_id,
            name=body.name,
            metadata=body.metadata,
            set_folder=moving,
            folder=body.folder,
        )
        # Moving a knowledge upload out of its folder is choosing to keep it:
        # the clock was the folder's, so it stays behind.
        if record is not None and moving and record.expires_at is not None:
            await conn.execute(
                text(f"UPDATE assets SET expires_at = NULL WHERE id = :id AND {LIVE}"),
                {"id": asset_id},
            )
            record = await assets_service.get_asset(conn, ctx.workspace_id, asset_id)
        retention = await assets_service.get_retention_days(conn, ctx.workspace_id)
    if record is None:
        raise ApiError(404, "not_found", f"asset {asset_id} not found")
    return _out(record, retention_days=retention)


@assets_router.delete("/{asset_id}", status_code=204)
async def delete_asset(
    asset_id: str, ctx: WorkspaceDep, deps: DepsDep, permanent: bool = False
) -> Response:
    """Move the asset to the trash, restorable for `TRASH_PURGE_DAYS`.
    `permanent=true` deletes it for good, from the library or the trash."""
    _uuid_or_404(asset_id, "asset")
    store = _store(deps, ctx.workspace_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        if not permanent:
            trashed = await assets_service.trash_assets(conn, ctx.workspace_id, [asset_id])
            if not trashed:
                raise ApiError(404, "not_found", f"asset {asset_id} not found")
            return Response(status_code=204)
        storage_key = await assets_service.delete_asset(conn, ctx.workspace_id, asset_id)
    if storage_key is None:
        raise ApiError(404, "not_found", f"asset {asset_id} not found")
    # Drop the bytes only after the row DELETE has committed: the worst
    # residual failure is an orphaned object, never a row pointing at absent bytes.
    await store.delete_prefix(storage_key)
    return Response(status_code=204)


# -- /v1 ------------------------------------------------------


class RunAssetOut(BaseModel):
    """An asset as `/v1` shows it: what an app needs to label and fetch it.
    `run_id` is the run it was listed under — a deduped asset is listed under
    every run that saved it, not only the one that first wrote the bytes."""

    id: str
    name: str
    kind: str
    mime_type: str
    size_bytes: int
    created_at: datetime
    run_id: str


class RunAssetPage(BaseModel):
    items: list[RunAssetOut]
    next_cursor: str | None


def _uuid_or_404(value: str, what: str) -> None:
    try:
        uuid.UUID(value)
    except ValueError:
        raise ApiError(404, "not_found", f"{what} {value} not found") from None


@assets_v1_router.get("/runs/{run_id}/assets", dependencies=[scope("read:assets")])
async def list_run_assets(
    run_id: str, deps: DepsDep, limit: int = DEFAULT_PAGE_LIMIT, cursor: str | None = None
) -> RunAssetPage:
    """The assets a run saved (`Save Asset`), cursor-paged on the asset id.
    An empty page when the run saved nothing; 404 when the run is not this
    workspace's. Uploaded library assets never appear: `/v1` reads only what a
    run the caller can see produced."""
    _uuid_or_404(run_id, "run")
    limit, cursor = _page_query(limit, cursor)
    params: dict[str, Any] = {"run": run_id, "ws": deps.workspace_id, "limit": limit}
    after = ""
    if cursor:
        after = " AND l.asset_id > :cursor"
        params["cursor"] = cursor
    async with _tx(deps, deps.workspace_id) as conn:
        run = (
            await conn.execute(
                text("SELECT 1 FROM runs WHERE id = :run AND workspace_id = :ws"),
                {"run": run_id, "ws": deps.workspace_id},
            )
        ).first()
        if run is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")
        rows = (
            await conn.execute(
                text(
                    "SELECT a.id, a.name, a.kind, a.mime_type, a.size_bytes, a.created_at,"
                    " l.run_id FROM run_assets l JOIN assets a ON a.id = l.asset_id"
                    f" WHERE l.run_id = :run AND l.workspace_id = :ws AND a.{LIVE}{after}"
                    " ORDER BY l.asset_id LIMIT :limit"
                ),
                params,
            )
        ).all()
    return RunAssetPage(
        items=[
            RunAssetOut(
                id=str(row.id),
                name=row.name,
                kind=row.kind,
                mime_type=row.mime_type,
                size_bytes=int(row.size_bytes),
                created_at=row.created_at,
                run_id=str(row.run_id),
            )
            for row in rows
        ],
        next_cursor=str(rows[-1].id) if len(rows) == limit else None,
    )


@assets_v1_router.get(
    "/assets/{asset_id}/content",
    dependencies=[scope("read:assets")],
    response_class=StreamingResponse,
)
async def download_run_asset(asset_id: str, deps: DepsDep, request: Request) -> Response:
    """An asset's bytes, always as an attachment. Readable only when some run
    in this workspace saved it; an asset that exists but no run reaches (an
    uploaded brand asset, say) is a 404 exactly like one that does not exist,
    so the status never confirms an id is real."""
    _uuid_or_404(asset_id, "asset")
    async with _tx(deps, deps.workspace_id) as conn:
        reached = (
            await conn.execute(
                text(
                    # A link outlives neither its run nor its asset (both FKs
                    # cascade), so a link is proof enough.
                    "SELECT 1 FROM run_assets WHERE asset_id = :id AND workspace_id = :ws LIMIT 1"
                ),
                {"id": asset_id, "ws": deps.workspace_id},
            )
        ).first()
        record = (
            await assets_service.get_asset(conn, deps.workspace_id, asset_id)
            if reached is not None
            else None
        )
    if record is None:
        raise ApiError(404, "not_found", f"asset {asset_id} not found")
    return await asset_content_response(_store(deps, deps.workspace_id), record, request)
