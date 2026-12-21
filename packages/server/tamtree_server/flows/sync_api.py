"""Git sync — the `/v1` config-as-code surface (key auth).

Two endpoints back the `tamtree pull`/`push` CLI verbs (the CLI talks HTTP to a
running instance with a scoped API key, which is what makes dev→staging→prod
promotion over Git branches work):

- `GET /v1/sync/export` streams the whole workspace's config tier as a zip of
  Git-sync layout YAML (secret-scanned before a byte leaves the workspace).
- `POST /v1/sync/import` validates that archive (schema, ref resolution, skill
  scan) and upserts it as drafts by name; activation stays behind the
  promotion gate.

Both require the `admin` scope: git sync reads and writes across every config
kind in the workspace. Import is a config mutation, so it writes a `sync.import`
 audit row (the `/v1` surface is not covered by the sweep).
"""

import base64
import binascii

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from tamtree_server.audit.writer import record_audit
from tamtree_server.flows.git_sync import (
    MAX_SNAPSHOT_BYTES,
    export_workspace,
    import_workspace,
    parse_snapshot_zip,
    snapshot_to_zip,
)
from tamtree_server.templates.package_io import TemplateError
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    V1AuthDep,
    _audit_ctx,
    _tx,
    scope,
)

sync_router = APIRouter(prefix="/v1")


def _api_error(error: TemplateError) -> ApiError:
    status = {"not_found": 404}.get(error.code, 422)
    return ApiError(status, error.code, error.message, detail=error.detail)


class SyncImportBody(BaseModel):
    data_base64: str = Field(description="the workspace zip, base64-encoded")


class SyncImportOut(BaseModel):
    created: dict[str, list[str]]
    updated: dict[str, list[str]]


@sync_router.get("/sync/export", dependencies=[scope("admin")])
async def sync_export(deps: DepsDep, context: V1AuthDep) -> Response:
    """The whole workspace's config tier as a downloadable zip in the sync layout."""
    async with _tx(deps) as conn:
        try:
            snapshot = await export_workspace(conn, deps.registry)
        except TemplateError as error:
            raise _api_error(error) from error
        await record_audit(
            conn, _audit_ctx(deps, context), action="sync.export", target_type="workspace"
        )
    return Response(
        content=snapshot_to_zip(snapshot),
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="tamtree-workspace.zip"'},
    )


@sync_router.post("/sync/import", dependencies=[scope("admin")])
async def sync_import(body: SyncImportBody, deps: DepsDep, context: V1AuthDep) -> SyncImportOut:
    """Validate + upsert a workspace archive as drafts (name-based desired
    state). One transaction: a bad ref or a quarantining skill rolls it back."""
    try:
        data = base64.b64decode(body.data_base64, validate=True)
    except (binascii.Error, ValueError) as error:
        raise ApiError(422, "sync_invalid", "data_base64 is not valid base64") from error
    if len(data) > MAX_SNAPSHOT_BYTES:
        raise ApiError(422, "sync_invalid", "workspace archive exceeds the 5 MB limit")
    try:
        snapshot = parse_snapshot_zip(data)
        async with _tx(deps) as conn:
            report = await import_workspace(conn, deps.workspace_id, deps.registry, snapshot)
            await record_audit(
                conn, _audit_ctx(deps, context), action="sync.import", target_type="workspace"
            )
    except TemplateError as error:
        raise _api_error(error) from error
    return SyncImportOut(created=report.created, updated=report.updated)
