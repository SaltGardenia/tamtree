"""The observability status and config surface.

Two things this pins that are easy to get wrong. First, the default has to
*read* as intended rather than broken: no exporter configured is a 200 with
`reason="not_configured"`, never an error. Second, the status payload is
viewer-readable, so it must never carry a credential — which a full OTLP
endpoint URL routinely does.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform import telemetry
from tamtree_server.platform.app import create_app
from tamtree_server.runs.run_events import CAPTURE_SETTING, RETENTION_SETTING
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="observability-secret-0123456789ab"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Obs Tester",
            "email": f"obs-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    yield client
    await client.aclose()


# -- status --------------------------------------------------------------------


async def test_status_reports_the_unconfigured_default_without_alarm(
    api: httpx.AsyncClient,
) -> None:
    """Nothing configured is the intended state, so the payload says so
    plainly: no exporter, no error."""
    resp = await api.get("/api/observability/status")

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["traces"]["exporter"] == ""
    assert body["traces"]["endpoint_host"] == ""
    assert body["traces"]["last_error"] is None
    assert body["traces"]["content_enabled"] is False
    assert body["metrics"]["prometheus"] is True
    assert body["capture"] == {"prompts_enabled": False, "retention_days": 30}


async def test_status_never_exposes_the_full_endpoint_or_headers(
    api: httpx.AsyncClient,
) -> None:
    """Viewers can open this page. An OTLP URL can carry a token in userinfo or
    the path, and `OTEL_EXPORTER_OTLP_HEADERS` always carries one."""
    saved = telemetry._RECORDER
    try:
        telemetry._RECORDER = telemetry.ExportRecorder(
            object(), kind="otlp", endpoint="collector.example.com:4318"
        )
        resp = await api.get("/api/observability/status")
    finally:
        telemetry._RECORDER = saved

    traces = resp.json()["traces"]
    assert traces["exporter"] == "otlp"
    assert traces["endpoint_host"] == "collector.example.com:4318"
    assert "/v1/traces" not in str(traces)
    assert "authorization" not in str(traces).lower()


async def test_status_surfaces_a_failing_collector(api: httpx.AsyncClient) -> None:
    """The question the page exists to answer: is this reaching the collector?"""
    saved = telemetry._RECORDER
    try:
        recorder = telemetry.ExportRecorder(object(), kind="otlp", endpoint="c.example.com:4318")
        recorder.last_ok = False
        recorder.last_error = "connection refused"
        recorder.spans_exported = 12
        telemetry._RECORDER = recorder
        resp = await api.get("/api/observability/status")
    finally:
        telemetry._RECORDER = saved

    traces = resp.json()["traces"]
    assert traces["last_ok"] is False
    assert traces["last_error"] == "connection refused"
    assert traces["spans_exported"] == 12


# -- config --------------------------------------------------------------------


async def test_config_round_trips_and_lands_in_the_workspace_settings(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await api.put(
        "/api/observability/config",
        json={"capture_prompts": True, "retention_days": 90},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text

    read_back = (await api.get("/api/observability/config")).json()
    assert read_back == {"capture_prompts": True, "retention_days": 90}

    # Stored as real jsonb types, not strings — the worker reads them with a
    # `::boolean` / `::int` cast. This test's workspace only: the database is
    # shared, so another test's workspace may hold the key too.
    workspace_id = (await api.get("/api/auth/me")).json()["workspace_id"]
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    f"SELECT jsonb_typeof(settings->'{CAPTURE_SETTING}') AS capture,"
                    f" jsonb_typeof(settings->'{RETENTION_SETTING}') AS retention"
                    " FROM workspaces WHERE id = CAST(:ws AS uuid)"
                ),
                {"ws": workspace_id},
            )
        ).first()
    assert row is not None
    assert (row.capture, row.retention) == ("boolean", "number")


async def test_status_reflects_the_capture_config(api: httpx.AsyncClient) -> None:
    await api.put(
        "/api/observability/config",
        json={"capture_prompts": True, "retention_days": 7},
        headers=CSRF,
    )

    body = (await api.get("/api/observability/status")).json()
    assert body["capture"] == {"prompts_enabled": True, "retention_days": 7}


@pytest.mark.parametrize("days", [0, 366, -5])
async def test_config_refuses_a_retention_window_outside_the_allowed_range(
    api: httpx.AsyncClient, days: int
) -> None:
    resp = await api.put(
        "/api/observability/config",
        json={"capture_prompts": False, "retention_days": days},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text


async def test_turning_capture_on_is_audit_logged(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """It changes who can read what, so the change itself is on the record."""
    await api.put(
        "/api/observability/config",
        json={"capture_prompts": True, "retention_days": 30},
        headers=CSRF,
    )

    async with admin_engine.begin() as conn:
        actions = [
            row.action
            for row in (
                await conn.execute(
                    text("SELECT action FROM audit_log WHERE action LIKE 'observability%'")
                )
            ).all()
        ]
    # The sweep derives the action from the route path, so the config
    # PUT lands as `observability_config.update` — no handler work needed.
    assert "observability_config.update" in actions


# -- test-trace ----------------------------------------------------------------


async def test_test_trace_reports_not_configured_as_a_normal_answer(
    api: httpx.AsyncClient,
) -> None:
    """Not an error — it is the shipped default. A 4xx/5xx here would teach
    operators that Tamtree is misconfigured out of the box."""
    resp = await api.post("/api/observability/test-trace", headers=CSRF)

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"sent": False, "ok": None, "error": None, "reason": "not_configured"}


async def test_test_trace_pushes_a_marked_span_through_a_live_pipeline(
    api: httpx.AsyncClient,
) -> None:
    from typing import Any, cast

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider(id_generator=cast(Any, telemetry._ForcedIdGenerator()))
    recorder = telemetry.ExportRecorder(exporter, kind="console", endpoint="")
    provider.add_span_processor(SimpleSpanProcessor(cast(Any, recorder)))

    saved = (telemetry._TRACER, telemetry._RECORDER)
    try:
        telemetry._TRACER = provider.get_tracer("tamtree.runs.test")
        telemetry._RECORDER = recorder
        resp = await api.post("/api/observability/test-trace", headers=CSRF)
    finally:
        (telemetry._TRACER, telemetry._RECORDER) = saved

    assert resp.status_code == 200, resp.text
    assert resp.json()["sent"] is True
    names = [span.name for span in exporter.get_finished_spans()]
    assert "tamtree.test_trace" in names
    marked = next(s for s in exporter.get_finished_spans() if s.name == "tamtree.test_trace")
    assert marked.attributes is not None
    assert marked.attributes["tamtree.test"] is True
