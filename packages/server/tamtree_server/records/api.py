"""sheet-records — the one studio lookup behind the Records steps' panels.

`POST /api/records/inspect` answers everything the panel shows about a list
before anything runs: the tabs a spreadsheet has, the columns of the chosen
tab (with a dropdown's choices), how many records the step's conditions match
right now, and the first few in the order the step would take them.

It reads through the same `RecordSource` the step runs, with the step's own
connection, so the preview cannot disagree with the run. It never writes, and
a source's refusal ("share it with …", "no tab called …") is a sentence in
`error`, not a 4xx: the panel says it beside the field that needs fixing.

It decrypts a stored credential to read the customer's data, so like the
Cloud Function lookups it is an editor route and never returns a secret.
"""

import logging
import time
from typing import Annotated, Any, Literal, cast

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_plugin_sdk import (
    ExecutionContext,
    RecordColumn,
    RecordFilter,
    RecordQuery,
    RecordSort,
    RecordSourceError,
    SafeHttpClient,
)
from tamtree_plugin_sdk.http_client import check_egress_host

from tamtree_server.auth.session import require_workspace
from tamtree_server.credentials.functions_api import _credential
from tamtree_server.platform.bounded_cache import BoundedTTLCache
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["records_router"]

records_router = APIRouter(prefix="/api/records", dependencies=[Depends(require_workspace)])

WorkspaceDep = Annotated[WorkspaceContext, Depends(require_workspace)]

#: A panel asks again as the author types; a sheet allows ~60 reads a minute.
_TTL_S = 10.0
_PREVIEW_MAX = 5
_cache: BoundedTTLCache[str, "InspectOut"] = BoundedTTLCache(512)


class InspectIn(BaseModel):
    source: str = "google_sheets"
    credential_id: str | None = None
    location: dict[str, Any] = Field(default_factory=dict)
    filters: list[dict[str, Any]] = Field(default_factory=list)
    match: Literal["all", "any"] = "all"
    sort: list[dict[str, Any] | str] = Field(default_factory=list)
    key_column: str | None = None
    limit: int = Field(default=3, ge=1, le=_PREVIEW_MAX)


class PreviewRecord(BaseModel):
    fields: dict[str, Any]
    row: int | None = None
    #: Another run holds it right now, so Take next record would skip it.
    held: bool = False


class InspectOut(BaseModel):
    lists: list[str] = Field(default_factory=list)
    #: The tab the step will read — the first one when the step names none.
    selected: str | None = None
    columns: list[RecordColumn] = Field(default_factory=list)
    fingerprint: str | None = None
    matched: int | None = None
    preview: list[PreviewRecord] = Field(default_factory=list)
    #: Conditions whose value is an expression: resolved per run, so the
    #: preview leaves them out and says so.
    skipped_filters: int = 0
    error: str | None = None


class _StudioContext:
    """Just enough `ExecutionContext` for a source to read with one stored
    connection: its fields, an egress-checked client, and nothing to run."""

    run_id = "studio"
    node_id = "studio"

    def __init__(
        self, workspace_id: str, credential_type: str | None, fields: dict[str, str]
    ) -> None:
        self.workspace_id = workspace_id
        self.logger = logging.getLogger("tamtree.records.studio")
        self._type, self._fields = credential_type, fields
        self._block_private = Settings().egress_block_private_effective()
        self._http: SafeHttpClient | None = None

    async def credential(self, type_: str) -> dict[str, str]:
        if type_ != self._type:
            raise KeyError(type_)
        return dict(self._fields)

    async def refresh_credential(self, type_: str, rejected: dict[str, str]) -> None:
        return None  # a stale OAuth token reads as "reconnect", which is the fix

    def http(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = SafeHttpClient(block_private=self._block_private)
        return self._http  # type: ignore[return-value]

    async def validate_egress(self, host: str, port: int = 0) -> None:
        await check_egress_host(host, port, block_private=self._block_private)

    def dry_run(self) -> bool:
        return True

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()


def _query(body: InspectIn) -> tuple[RecordQuery, int]:
    usable = []
    skipped = 0
    for raw in body.filters:
        value = raw.get("value")
        if isinstance(value, str) and "{{" in value:
            skipped += 1
            continue
        if not str(raw.get("column") or "").strip():
            continue
        usable.append(RecordFilter.model_validate(raw))
    sort = [
        RecordSort(column=s) if isinstance(s, str) else RecordSort.model_validate(s)
        for s in body.sort
    ]
    return RecordQuery(filters=usable, match=body.match, sort=sort), skipped


@records_router.post("/inspect")
async def inspect_records(ctx: WorkspaceDep, deps: DepsDep, body: InspectIn) -> InspectOut:
    source = deps.registry.record_sources().get(body.source)
    if source is None:
        raise ApiError(422, "validation_error", f"no record source named {body.source!r}")
    key = f"{ctx.workspace_id}:{body.model_dump_json()}"
    now = time.monotonic()
    cached = _cache.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]
    credential_type: str | None = None
    fields: dict[str, str] = {}
    if body.credential_id:
        credential_type, fields = await _credential(deps, ctx.workspace_id, body.credential_id)
        if credential_type not in source.credential_types:
            raise ApiError(
                422,
                "validation_error",
                f"a {credential_type} connection cannot be used with {body.source}",
            )
    studio = _StudioContext(ctx.workspace_id, credential_type, fields)
    as_ctx = cast(ExecutionContext, studio)
    out = InspectOut()
    try:
        lists = getattr(source, "lists", None)
        if lists is not None:
            out.lists = list(await lists(as_ctx, body.location))
            out.selected = str(body.location.get("sheet") or "") or (
                out.lists[0] if out.lists else None
            )
        schema = await source.schema(as_ctx, body.location)
        out.columns, out.fingerprint = schema.columns, schema.fingerprint
        query, out.skipped_filters = _query(body)
        found = await source.find(as_ctx, body.location, query, key_column=body.key_column)
        out.matched = len(found)
        out.preview = [
            PreviewRecord(fields=r.fields, row=r.ref.hint, held=bool(r.marker.claimed_by))
            for r in found[: body.limit]
        ]
    except (RecordSourceError, ValueError) as error:
        # Not cached: the fix is usually in the sheet (share it, rename a
        # tab), and the next look should see it.
        out.error = str(error)
        return out
    finally:
        await studio.aclose()
    _cache[key] = (now + _TTL_S, out)
    return out
