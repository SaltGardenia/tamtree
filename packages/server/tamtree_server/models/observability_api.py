"""The observability status and config surface (`/api/observability`).

Two halves, split along who is allowed to own each:

- **Instance-level** — where traces go. The OTel exporter is a *process-global*
  provider configured from the environment, so a workspace cannot safely own
  it; egress is an operator concern. This module therefore exposes it
  **read-only**, plus a test-trace button so an operator can prove the pipeline
  end to end without reading logs.
- **Workspace-level** — prompt capture and trace retention. These are data
  decisions about the workspace's own runs, so admins own them here.

The status payload deliberately carries the endpoint **host only**. A full
OTLP URL routinely embeds a token in its userinfo or path, and headers always
do — neither may reach a UI that any viewer can open.
"""

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.telemetry import export_status, otel_content_enabled, send_test_span
from tamtree_server.runs.run_events import (
    CAPTURE_SETTING,
    DEFAULT_RETENTION_DAYS,
    MAX_RETENTION_DAYS,
    MIN_RETENTION_DAYS,
    RETENTION_SETTING,
)
from tamtree_server.v1.api import DepsDep

__all__ = ["observability_router"]

observability_router = APIRouter(
    prefix="/api/observability", dependencies=[Depends(require_workspace)]
)


class TraceExportStatus(BaseModel):
    """What this process's export pipeline is doing. Process-local on purpose —
    the operator's real question is "is *this* process reaching the collector?"."""

    exporter: str  # "" when nothing is configured — the default, not a fault
    endpoint_host: str  # host[:port] only, never a URL or headers
    last_export_at: float | None
    last_ok: bool | None
    last_error: str | None
    spans_exported: int
    # Whether prompt text may ride an exported span. Separate from storing it:
    # `TAMTREE_OTEL_CONTENT=1` is the operator's second, explicit yes.
    content_enabled: bool


class ObservabilityStatus(BaseModel):
    traces: TraceExportStatus
    metrics: dict[str, bool]
    capture: dict[str, Any]


class ObservabilityConfig(BaseModel):
    """The two workspace-level decisions."""

    capture_prompts: bool = False
    retention_days: int = Field(
        default=DEFAULT_RETENTION_DAYS, ge=MIN_RETENTION_DAYS, le=MAX_RETENTION_DAYS
    )


class TestTraceResult(BaseModel):
    """`sent` is whether a span was pushed at all; `ok` whether the exporter
    accepted it. Nothing configured is `sent=false, reason="not_configured"`
    with HTTP 200 — that is the intended default, not an error."""

    sent: bool
    ok: bool | None = None
    error: str | None = None
    reason: str | None = None


async def _read_config(deps: DepsDep, workspace_id: str) -> ObservabilityConfig:
    async with deps.db.begin() as conn:
        await set_tenant(conn, workspace_id)
        row = (
            await conn.execute(
                text(
                    "SELECT settings->>CAST(:capture_key AS text) AS capture,"
                    " settings->>CAST(:retention_key AS text) AS retention FROM workspaces"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"capture_key": CAPTURE_SETTING, "retention_key": RETENTION_SETTING},
            )
        ).first()
    if row is None:
        return ObservabilityConfig()
    return ObservabilityConfig(
        capture_prompts=str(row.capture).lower() == "true" if row.capture is not None else False,
        retention_days=int(row.retention) if row.retention is not None else DEFAULT_RETENTION_DAYS,
    )


@observability_router.get("/status")
async def get_observability_status(ctx: WorkspaceDep, deps: DepsDep) -> ObservabilityStatus:
    """Everything the Settings → Observability page reads. Safe for viewers:
    no credential, no full endpoint URL."""
    config = await _read_config(deps, ctx.workspace_id)
    return ObservabilityStatus(
        traces=TraceExportStatus(**export_status(), content_enabled=otel_content_enabled()),
        metrics={"prometheus": True},  # /metrics is always served
        capture={
            "prompts_enabled": config.capture_prompts,
            "retention_days": config.retention_days,
        },
    )


@observability_router.get("/config")
async def get_observability_config(ctx: WorkspaceDep, deps: DepsDep) -> ObservabilityConfig:
    return await _read_config(deps, ctx.workspace_id)


@observability_router.put("/config")
async def put_observability_config(
    body: ObservabilityConfig, ctx: WorkspaceDep, deps: DepsDep
) -> ObservabilityConfig:
    """Admin-only (authz matrix), and audit-logged by the config-mutation
    sweep — turning prompt capture on changes who can read what, so the change
    itself has to be on the record.

    Numbers go through an explicit cast: asyncpg would otherwise bind a bare
    number as text and store a JSON string (the same trap `put_online_config`
    documents).
    """
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        await conn.execute(
            text(
                "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                " to_jsonb(CAST(:value AS boolean)), true), updated_at = now()"
                " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
            ),
            {"path": [CAPTURE_SETTING], "value": body.capture_prompts},
        )
        await conn.execute(
            text(
                "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                " to_jsonb(CAST(:value AS int)), true), updated_at = now()"
                " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
            ),
            {"path": [RETENTION_SETTING], "value": body.retention_days},
        )
    return body


@observability_router.post("/test-trace")
async def post_test_trace(ctx: WorkspaceDep, deps: DepsDep) -> TestTraceResult:
    """Push one marked span (`tamtree.test = true`) through the live pipeline
    and force-flush, so the answer reflects the collector rather than a queue.

    Admin-only: it is a deliberate egress, small but real."""
    return TestTraceResult(**send_test_span(workspace_id=ctx.workspace_id))
