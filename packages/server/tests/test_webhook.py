"""Acceptance: the webhook role end to end — activation registers the
path (deactivation frees it), `POST /webhook/{path}` starts the published
version through a live worker, both respond modes round-trip, inbound auth
headers never reach the trigger items, and unknown paths get the
envelope.

Plus Respond to Webhook: a flow that runs one answers with the status,
headers and body it authored, and one that does not keeps the historical
envelope untouched (`test_respond_when_finished_roundtrip` is that pin)."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_DEFAULT, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app, create_webhook_app
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.runs.triggers import register_flow_triggers
from tamtree_server.v1.api import ApiError, V1Deps
from tamtree_server.webhooks.ingress import (
    MAX_RESPONSE_BYTES,
    RESPOND_NODE_TYPE,
    RESPONSE_KEY,
    _authored_headers,
    _authored_response,
    _authored_status,
    _envelope,
)
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_concurrency_quota import _seed_live_run

CSRF = {"X-Tamtree-Client": "studio"}


def _definition(
    path: str | None,
    respond: str = "immediately",
    *,
    idempotency_header: str | None = None,
    filter_expr: str | None = None,
    verify: str | None = None,
    secret_id: str | None = None,
) -> dict[str, Any]:
    params: dict[str, Any] = {"respond": respond}
    if verify is not None:
        params["verify"] = verify
    if path is not None:
        params["path"] = path
    if idempotency_header is not None:
        params["idempotency_header"] = idempotency_header
    if filter_expr is not None:
        params["filter"] = filter_expr
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "hook",
                "type": "tamtree.webhook_trigger",
                "position": [0.0, 0.0],
                "params": params,
                "credentials": {"webhook_secret": secret_id} if secret_id else {},
            },
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"greeting": "hello"}},
            },
        ],
        "connections": [{"from_node": "hook", "to_node": "greet"}],
        "nodes_in_order": ["hook", "greet"],
    }


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
async def stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    redis_client: Redis,
) -> AsyncIterator[FastAPI]:
    """Full app + live worker sharing the object store, as in test_studio."""
    # Sender verification reads the trigger's `webhook_secret` credential.
    from tamtree_server.auth.crypto import EnvelopeCrypto
    from tamtree_server.credentials.envelope import configure as configure_credentials

    crypto = EnvelopeCrypto(bytes(range(32)))
    configure_credentials(engine=app_engine, crypto=crypto)
    # The envelope provider registers at discovery only once credentials are
    # configured, so the app gets a registry discovered after that.
    app_registry = PluginRegistry()
    app_registry.discover()
    object_store = InMemoryObjectStore()
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=object_store,
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
        events=RedisRunEventStream(redis_client),
    )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=app_registry,
            workspace_id=str(uuid.uuid4()),
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
            object_store=object_store,
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="webhook-test-secret-0123456789abcdef"),
    )
    async with create_worker(temporal_env.client, worker_ctx, TQ_DEFAULT):
        yield app


@pytest.fixture
async def api(stack: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Webhook Tester",
                "email": f"webhook-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


def _path() -> str:
    return f"whk_test_{uuid.uuid4().hex}"


async def _activated_flow(
    api: httpx.AsyncClient,
    path: str,
    respond: str = "immediately",
    *,
    idempotency_header: str | None = None,
    filter_expr: str | None = None,
    verify: str | None = None,
    secret_id: str | None = None,
) -> dict[str, Any]:
    created = await api.post(
        "/api/flows",
        json={
            "name": f"hook {path[-6:]}",
            "definition": _definition(
                path,
                respond,
                idempotency_header=idempotency_header,
                filter_expr=filter_expr,
                verify=verify,
                secret_id=secret_id,
            ),
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow: dict[str, Any] = created.json()
    assert (await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)).status_code == 200
    activated = await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)
    assert activated.status_code == 200, activated.text
    body: dict[str, Any] = activated.json()
    return body


async def _wait_terminal(api: httpx.AsyncClient, run_id: str) -> dict[str, Any]:
    for _ in range(200):
        run: dict[str, Any] = (await api.get(f"/api/runs/{run_id}")).json()
        if run["status"] in ("succeeded", "failed", "cancelled"):
            return run
        await asyncio.sleep(0.05)
    raise AssertionError(f"run {run_id} never reached a terminal status")


# -- registration ---------------------------------------------------------------


async def test_activation_registers_and_frees_the_path(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path = _path()
    flow = await _activated_flow(api, path)

    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text("SELECT path FROM webhooks WHERE flow_id = :id"), {"id": flow["id"]}
            )
        ).all()
        trigger_types = (
            await conn.execute(
                text("SELECT type FROM triggers WHERE flow_id = :id"), {"id": flow["id"]}
            )
        ).all()
    assert [row.path for row in rows] == [path]
    assert [row.type for row in trigger_types] == ["webhook"]

    assert (await api.post(f"/api/flows/{flow['id']}/deactivate", headers=CSRF)).status_code == 200
    async with admin_engine.begin() as conn:
        remaining = (
            await conn.execute(
                text("SELECT count(*) FROM webhooks WHERE flow_id = :id"), {"id": flow["id"]}
            )
        ).scalar_one()
    assert remaining == 0

    hit = await api.post(f"/webhook/{path}", json={})
    assert hit.status_code == 404


async def test_publishing_without_a_self_firing_trigger_switches_the_flow_off(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Active gates only triggers that fire by themselves, so a publish that
    removes the last of them clears it: left on, it would arm whatever trigger a
    later publish adds without anyone switching it on."""
    path = _path()
    flow = await _activated_flow(api, path)
    assert flow["is_active"] is True

    manual_only = {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0], "params": {}},
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"greeting": "hello"}},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "greet"}],
        "nodes_in_order": ["start", "greet"],
    }
    saved = await api.put(
        f"/api/flows/{flow['id']}", json={"definition": manual_only}, headers=CSRF
    )
    assert saved.status_code == 200, saved.text
    published = await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    assert published.json()["is_active"] is False

    async with admin_engine.begin() as conn:
        triggers = (
            await conn.execute(
                text("SELECT count(*) FROM triggers WHERE flow_id = :id"), {"id": flow["id"]}
            )
        ).scalar_one()
    assert triggers == 0
    assert (await api.post(f"/webhook/{path}", json={})).status_code == 404

    # Putting the webhook back does not switch it on by itself.
    saved = await api.put(
        f"/api/flows/{flow['id']}", json={"definition": _definition(path)}, headers=CSRF
    )
    assert saved.status_code == 200, saved.text
    republished = await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)
    assert republished.json()["is_active"] is False
    assert (await api.post(f"/webhook/{path}", json={})).status_code == 404


async def test_duplicate_path_conflicts(api: httpx.AsyncClient) -> None:
    path = _path()
    await _activated_flow(api, path)
    created = await api.post(
        "/api/flows",
        json={"name": "same path", "definition": _definition(path)},
        headers=CSRF,
    )
    flow_id = created.json()["id"]
    await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    conflict = await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "conflict"


async def test_missing_path_param_blocks_activation(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/flows",
        json={"name": "no path", "definition": _definition(None)},
        headers=CSRF,
    )
    flow_id = created.json()["id"]
    await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    response = await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


# -- ingress ----------------------------------------------------------------------


async def test_unknown_path_is_the_error_envelope(api: httpx.AsyncClient) -> None:
    response = await api.post(f"/webhook/{_path()}", json={"ping": True})
    assert response.status_code == 404
    body = response.json()
    assert body["error"]["code"] == "not_found"
    assert set(body["error"]) == {"code", "message", "detail"}


async def test_respond_immediately_roundtrip(api: httpx.AsyncClient) -> None:
    """202 + poll URL; the run executes the published version with the
    request payload as trigger items — auth headers stripped."""
    path = _path()
    flow = await _activated_flow(api, path)

    response = await api.post(
        f"/webhook/{path}?source=test",
        json={"order": 42},
        headers={"Authorization": "Bearer super-secret", "X-Custom": "kept"},
    )
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["poll_url"] == f"/v1/runs/{body['run_id']}"

    run = await _wait_terminal(api, body["run_id"])
    assert run["status"] == "succeeded"
    assert run["flow_version"] == flow["published_version"]
    assert run["trigger_type"] == "webhook"

    trigger_out = (await api.get(f"/api/runs/{body['run_id']}/nodes/hook/output")).json()
    (item,) = trigger_out["ports"]["main"]
    assert item["json"]["body"] == {"order": 42}
    assert item["json"]["query"] == {"source": "test"}
    assert item["json"]["headers"]["x-custom"] == "kept"
    assert "authorization" not in item["json"]["headers"]
    assert "cookie" not in item["json"]["headers"]


async def test_webhook_fire_writes_a_run_trigger_audit_row(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The anonymous ingress leaves one `run.trigger` row per
    fire, attributed to the webhook path itself."""
    path = _path()
    await _activated_flow(api, path)
    response = await api.post(f"/webhook/{path}", json={"order": 1})
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]

    async with admin_engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT actor_user_id, actor_role, target_id, outcome, metadata"
                        " FROM audit_log WHERE action = 'run.trigger'"
                        " AND metadata ->> 'run_id' = :run_id"
                    ),
                    {"run_id": run_id},
                )
            )
            .mappings()
            .one()
        )
    assert row["actor_user_id"] is None
    assert row["outcome"] == "success"
    assert row["metadata"]["trigger"] == "webhook"
    assert row["metadata"]["path"] == path
    assert row["metadata"]["principal"] == f"webhook:{path}"


async def test_respond_when_finished_roundtrip(api: httpx.AsyncClient) -> None:
    """200 with the terminal node's output once the run finishes."""
    path = _path()
    await _activated_flow(api, path, respond="when_finished")

    response = await api.post(f"/webhook/{path}", json={"order": 7})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "succeeded"
    (output,) = body["output"]
    assert output["greeting"] == "hello"  # the Set node ran
    assert output["body"] == {"order": 7}  # trigger payload passed through


# -- the thin webhook role ---------------------------------------------------------


async def test_webhook_role_serves_only_the_ingress(api: httpx.AsyncClient, stack: FastAPI) -> None:
    """`tamtree webhook`: same deps, no studio/v1/session surface."""
    path = _path()
    await _activated_flow(api, path, respond="when_finished")

    thin = create_webhook_app(stack.state.v1)
    transport = httpx.ASGITransport(app=thin)
    async with httpx.AsyncClient(transport=transport, base_url="http://ingress") as client:
        response = await client.post(f"/webhook/{path}", json={"via": "ingress"})
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "succeeded"
        assert (await client.get("/api/flows")).status_code == 404
        assert (await client.post("/v1/flows", json={})).status_code == 404


# -- Webhook idempotency -----------------------------------------------------


async def _run_count(admin_engine: AsyncEngine, flow_id: str) -> int:
    async with admin_engine.connect() as conn:
        return int(
            (
                await conn.execute(
                    text("SELECT count(*) FROM runs WHERE flow_id = :f"), {"f": flow_id}
                )
            ).scalar_one()
        )


async def test_idempotent_redelivery_returns_the_original_run(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A repeat with the same idempotency-header value returns the original run
    (same run_id, one runs row, one audit row) — no second run."""
    path = _path()
    flow = await _activated_flow(api, path, idempotency_header="X-Idempotency-Key")
    headers = {"X-Idempotency-Key": "evt-42"}

    first = await api.post(f"/webhook/{path}", json={"order": 1}, headers=headers)
    second = await api.post(f"/webhook/{path}", json={"order": 1}, headers=headers)
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["run_id"] == second.json()["run_id"]

    assert await _run_count(admin_engine, flow["id"]) == 1
    async with admin_engine.connect() as conn:
        audits = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM audit_log WHERE action = 'run.trigger'"
                    " AND metadata ->> 'run_id' = :run_id"
                ),
                {"run_id": first.json()["run_id"]},
            )
        ).scalar_one()
    assert audits == 1


async def test_distinct_idempotency_values_start_distinct_runs(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path = _path()
    flow = await _activated_flow(api, path, idempotency_header="X-Idempotency-Key")

    a = await api.post(f"/webhook/{path}", json={}, headers={"X-Idempotency-Key": "a"})
    b = await api.post(f"/webhook/{path}", json={}, headers={"X-Idempotency-Key": "b"})
    assert a.json()["run_id"] != b.json()["run_id"]
    assert await _run_count(admin_engine, flow["id"]) == 2


async def test_missing_header_when_configured_is_non_breaking(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Configured header absent from the request → processed as an ordinary
    fire; each delivery starts its own run."""
    path = _path()
    flow = await _activated_flow(api, path, idempotency_header="X-Idempotency-Key")

    first = await api.post(f"/webhook/{path}", json={})
    second = await api.post(f"/webhook/{path}", json={})
    assert first.json()["run_id"] != second.json()["run_id"]
    assert await _run_count(admin_engine, flow["id"]) == 2


async def test_idempotency_key_is_trigger_scoped(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The key embeds the trigger id, so the same header value on a different
    trigger is a different run (the cross-tenant property)."""
    path_a, path_b = _path(), _path()
    flow_a = await _activated_flow(api, path_a, idempotency_header="X-Idempotency-Key")
    flow_b = await _activated_flow(api, path_b, idempotency_header="X-Idempotency-Key")
    headers = {"X-Idempotency-Key": "shared"}

    run_a = (await api.post(f"/webhook/{path_a}", json={}, headers=headers)).json()["run_id"]
    run_b = (await api.post(f"/webhook/{path_b}", json={}, headers=headers)).json()["run_id"]
    assert run_a != run_b
    assert await _run_count(admin_engine, flow_a["id"]) == 1
    assert await _run_count(admin_engine, flow_b["id"]) == 1


# -- Trigger health ------------------------------------------------


async def _trigger_state(admin_engine: AsyncEngine, flow_id: str) -> dict[str, Any] | None:
    async with admin_engine.connect() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT ts.last_status, ts.last_fire_at, ts.fired_count"
                        " FROM trigger_state ts JOIN triggers t ON t.id = ts.trigger_id"
                        " WHERE t.flow_id = :id"
                    ),
                    {"id": flow_id},
                )
            )
            .mappings()
            .first()
        )
    return dict(row) if row is not None else None


async def test_activation_seeds_the_health_row_for_a_webhook_trigger(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Phase 1 seeded `trigger_state` for polling only; seeds every kind,
    so "registered but never fired" is itself reportable."""
    flow = await _activated_flow(api, _path())

    state = await _trigger_state(admin_engine, flow["id"])
    assert state is not None
    assert state["last_status"] is None
    assert state["last_fire_at"] is None
    assert state["fired_count"] == 0


async def test_webhook_fire_records_health(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path = _path()
    flow = await _activated_flow(api, path)

    assert (await api.post(f"/webhook/{path}", json={"order": 1})).status_code == 202
    assert (await api.post(f"/webhook/{path}", json={"order": 2})).status_code == 202

    state = await _trigger_state(admin_engine, flow["id"])
    assert state is not None
    assert state["last_status"] == "ok"
    assert state["last_fire_at"] is not None
    assert state["fired_count"] == 2


async def test_gated_delivery_records_skipped_health(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The 429 (and 402) admission gates answer the *caller*, who
    is not the flow's author — without a `skipped` health write the panel would
    keep reading "Working" while every delivery is turned away. Mirrors the
    schedule/poll paths' behaviour at the same gates."""
    path = _path()
    flow = await _activated_flow(api, path)
    async with admin_engine.begin() as conn:
        workspace_id = str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM flows WHERE id = :id"), {"id": flow["id"]}
                )
            ).scalar_one()
        )
        await conn.execute(
            text("UPDATE workspaces SET max_concurrent_runs = 1 WHERE id = :id"),
            {"id": workspace_id},
        )
    await _seed_live_run(admin_engine, workspace_id, flow["id"])

    response = await api.post(f"/webhook/{path}", json={"order": 1})

    assert response.status_code == 429, response.text
    state = await _trigger_state(admin_engine, flow["id"])
    assert state is not None
    assert state["last_status"] == "skipped"
    assert state["fired_count"] == 0


async def test_health_write_failure_never_fails_the_ingress(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run is already admitted and started when health is written — a
    failure there must not tell the caller their delivery failed (they would
    redeliver a request that in fact ran)."""
    path = _path()
    flow = await _activated_flow(api, path)

    async def _boom(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("trigger_state is on fire")

    monkeypatch.setattr("tamtree_server.webhooks.ingress.write_trigger_state", _boom)
    response = await api.post(f"/webhook/{path}", json={"order": 1})

    assert response.status_code == 202, response.text
    run = await _wait_terminal(api, response.json()["run_id"])
    assert run["status"] == "succeeded"
    # The fire ran; only its health went unrecorded.
    state = await _trigger_state(admin_engine, flow["id"])
    assert state is not None and state["fired_count"] == 0


async def test_webhook_fire_stores_a_redacted_sample(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Sample capture: the fire stores what arrived so the editor (and
    the pills) can show real fields — with auth material stripped. The
    sample is read back by the health API, so a leak here is a leak to every
    viewer of the flow."""
    path = _path()
    flow = await _activated_flow(api, path)

    response = await api.post(
        f"/webhook/{path}?source=test",
        json={"order": 42, "status": "open"},
        headers={
            "Authorization": "Bearer super-secret",
            "X-Api-Key": "also-secret",
            "Cookie": "session=secret",
            "X-Custom": "kept",
        },
    )
    assert response.status_code == 202, response.text

    (item,) = (await api.get(f"/api/flows/{flow['id']}/triggers")).json()["items"]
    sample = item["last_sample"]["item"]
    assert sample["body"] == {"order": 42, "status": "open"}
    assert sample["query"] == {"source": "test"}
    assert sample["headers"]["x-custom"] == "kept"
    for stripped in ("authorization", "x-api-key", "cookie"):
        assert stripped not in sample["headers"]
    assert "super-secret" not in json.dumps(item)
    assert "also-secret" not in json.dumps(item)


async def test_oversized_sample_is_reported_not_half_stored(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A sample over the 16 KB cap becomes a marker: slicing the JSON would
    store a broken object, and the pills that read it need whole keys. The run
    itself still gets the full payload."""
    path = _path()
    flow = await _activated_flow(api, path)

    response = await api.post(f"/webhook/{path}", json={"blob": "x" * (17 * 1024)})
    assert response.status_code == 202, response.text

    (item,) = (await api.get(f"/api/flows/{flow['id']}/triggers")).json()["items"]
    assert item["last_sample"]["truncated"] is True
    assert item["last_sample"]["bytes"] > 16 * 1024
    assert item["last_status"] == "ok"

    run_id = response.json()["run_id"]
    assert (await _wait_terminal(api, run_id))["status"] == "succeeded"
    trigger_out = (await api.get(f"/api/runs/{run_id}/nodes/hook/output")).json()
    (run_item,) = trigger_out["ports"]["main"]
    assert run_item["json"]["body"]["blob"] == "x" * (17 * 1024)


async def test_declared_input_schema_reaches_the_health_endpoint(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The trigger's declared `input_schema` rides `triggers.config`,
    so the editor can offer node-1 pills from it before a single fire. It is a
    declaration, not a gate — the fire below is admitted either way."""
    path = _path()
    schema = {"type": "object", "properties": {"order_id": {"type": "string"}}}
    definition = _definition(path)
    definition["nodes"][0]["params"]["input_schema"] = schema
    created = await api.post(
        "/api/flows", json={"name": "declared", "definition": definition}, headers=CSRF
    )
    flow_id = created.json()["id"]
    assert (await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)).status_code == 200
    assert (await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)).status_code == 200

    async with admin_engine.connect() as conn:
        config = (
            await conn.execute(
                text("SELECT config FROM triggers WHERE flow_id = :id"), {"id": flow_id}
            )
        ).scalar_one()
    assert config["input_schema"] == schema

    # A payload that does not match the declaration still runs: this is a hint
    # for the editor, never a filter on a tenant's live events.
    response = await api.post(f"/webhook/{path}", json={"totally": "different"})
    assert response.status_code == 202, response.text
    (item,) = (await api.get(f"/api/flows/{flow_id}/triggers")).json()["items"]
    assert item["fired_count"] == 1


# -- Ingress filters -----------------------------------------------


async def test_matching_request_starts_a_run(api: httpx.AsyncClient) -> None:
    path = _path()
    await _activated_flow(api, path, filter_expr="{{ $json['body']['status'] == 'open' }}")

    response = await api.post(f"/webhook/{path}", json={"status": "open"})
    assert response.status_code == 202, response.text
    assert (await _wait_terminal(api, response.json()["run_id"]))["status"] == "succeeded"


async def test_filtered_request_starts_nothing(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A filtered delivery is a success from the caller's side — we received it
    and decided it was not interesting — so it answers 200, not 202: there is no
    run to poll for. Nothing is spent: no run row, no audit, no workflow."""
    path = _path()
    flow = await _activated_flow(api, path, filter_expr="{{ $json['body']['status'] == 'open' }}")

    response = await api.post(f"/webhook/{path}", json={"status": "closed"})
    assert response.status_code == 200, response.text
    assert response.json() == {"filtered": True}
    assert "run_id" not in response.json()

    assert await _run_count(admin_engine, flow["id"]) == 0
    async with admin_engine.connect() as conn:
        audits = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM audit_log WHERE action = 'run.trigger'"
                    " AND target_id = :flow"
                ),
                {"flow": flow["id"]},
            )
        ).scalar_one()
    assert audits == 0

    state = await _trigger_state(admin_engine, flow["id"])
    assert state is not None
    assert state["last_status"] == "filtered"
    assert state["fired_count"] == 0


async def test_filtered_count_is_visible_on_the_health_endpoint(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """ "My trigger never fires" must be answerable without guessing: the filter
    said no, and the count says how often."""
    path = _path()
    flow = await _activated_flow(api, path, filter_expr="{{ $json['body']['status'] == 'open' }}")

    for _ in range(3):
        assert (await api.post(f"/webhook/{path}", json={"status": "closed"})).status_code == 200
    assert (await api.post(f"/webhook/{path}", json={"status": "open"})).status_code == 202

    (item,) = (await api.get(f"/api/flows/{flow['id']}/triggers")).json()["items"]
    assert item["filtered_count"] == 3
    assert item["fired_count"] == 1


async def test_a_broken_filter_fails_open_and_records_the_error(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A typo must not silently discard a tenant's production events. The
    request runs, and the health row says the filter is broken."""
    path = _path()
    flow = await _activated_flow(api, path, filter_expr="{{ $json.body.status == 'open' }}")

    response = await api.post(f"/webhook/{path}", json={"status": "closed"})
    assert response.status_code == 202, response.text

    (item,) = (await api.get(f"/api/flows/{flow['id']}/triggers")).json()["items"]
    assert item["fired_count"] == 1
    assert item["last_status"] == "ok"
    # The event ran; the health row is where the broken filter surfaces.
    assert item["last_error"]


async def test_filter_cannot_reach_beyond_the_item(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """SEC boundary: there are no prior nodes at ingress, so a filter that tries
    to read one fails open (and is recorded) rather than resolving anything."""
    path = _path()
    flow = await _activated_flow(api, path, filter_expr="{{ $node('other').json['x'] }}")

    response = await api.post(f"/webhook/{path}", json={"status": "open"})
    assert response.status_code == 202, response.text  # fail open, never a 500

    (item,) = (await api.get(f"/api/flows/{flow['id']}/triggers")).json()["items"]
    assert item["fired_count"] == 1
    assert item["last_error"]  # "unknown node 'other'" — it resolved nothing


# -- A crew flow never fires a trigger --------------------------------------


async def test_registering_a_trigger_on_a_crew_flow_is_refused(admin_engine: AsyncEngine) -> None:
    """The activation guard: `validate_flow` already blocks saving a
    crew that holds a trigger node, but `register_flow_triggers` refuses one
    outright (409) so no code path can register a trigger against a crew."""
    definition = FlowDefinition.model_validate(
        {
            "flow_type": "crew",
            "nodes": [
                {"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": {}},
                {
                    "id": "hook",
                    "type": "tamtree.webhook_trigger",
                    "position": [1.0, 0.0],
                    "params": {"path": "would-be-path"},
                },
            ],
            "connections": [],
            "nodes_in_order": ["lead", "hook"],
        }
    )
    async with admin_engine.begin() as conn:
        with pytest.raises(ApiError) as raised:
            await register_flow_triggers(
                conn,
                workspace_id=str(uuid.uuid4()),
                flow_id=str(uuid.uuid4()),
                definition=definition,
                temporal=None,
            )
    assert raised.value.status == 409
    assert raised.value.code == "conflict"


async def _seed_crew_webhook(admin_engine: AsyncEngine, path: str) -> tuple[str, str]:
    """Inject an out-of-band webhook registration on an active crew flow —
    exactly what `validate_flow`/`register_flow_triggers` prevent, but what a
    legacy row or a direct write could leave behind. Returns (flow_id, ws_id)."""
    ws_id, flow_id, version_id, trigger_id = (str(uuid.uuid4()) for _ in range(4))
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": ws_id, "name": "crew hook ws", "slug": f"crewhook-{ws_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, is_active, task_queue)"
                " VALUES (:id, :ws, :name, 'crew', true, 'tq-crew')"
            ),
            {"id": flow_id, "ws": ws_id, "name": "crew hook"},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                " VALUES (:id, :ws, :flow, 1, CAST(:def AS jsonb))"
            ),
            {
                "id": version_id,
                "ws": ws_id,
                "flow": flow_id,
                "def": json.dumps({"flow_type": "crew", "nodes": [], "connections": []}),
            },
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :v WHERE id = :id"),
            {"v": version_id, "id": flow_id},
        )
        await conn.execute(
            text(
                "INSERT INTO triggers (id, workspace_id, flow_id, type, config)"
                " VALUES (:id, :ws, :flow, 'webhook', CAST(:cfg AS jsonb))"
            ),
            {
                "id": trigger_id,
                "ws": ws_id,
                "flow": flow_id,
                "cfg": json.dumps({"node_id": "hook", "path": path}),
            },
        )
        await conn.execute(
            text(
                "INSERT INTO webhooks (id, workspace_id, flow_id, path) VALUES (:id, :ws, :f, :p)"
            ),
            {"id": str(uuid.uuid4()), "ws": ws_id, "f": flow_id, "p": path},
        )
        await conn.execute(
            text("INSERT INTO trigger_state (trigger_id, workspace_id) VALUES (:tid, :ws)"),
            {"tid": trigger_id, "ws": ws_id},
        )
    return flow_id, ws_id


async def test_a_crew_behind_a_webhook_row_refuses_the_fire(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Belt-and-braces: an out-of-band webhook row on a crew flow must never
    start a PipelineWorkflow the crew has no shape to run. The fire is refused
    (404, no run row) and the health row records it as `refused`, not `ok`."""
    path = _path()
    flow_id, _ws = await _seed_crew_webhook(admin_engine, path)

    response = await api.post(f"/webhook/{path}", json={"order": 1})
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"

    assert await _run_count(admin_engine, flow_id) == 0
    state = await _trigger_state(admin_engine, flow_id)
    assert state is not None
    assert state["last_status"] == "refused"
    assert state["fired_count"] == 0


# -- Respond to Webhook -------------------------------------------------------


def _respond_definition(path: str, **respond_params: Any) -> dict[str, Any]:
    """A `when_finished` webhook whose second step authors the reply."""
    return {
        "flow_type": "pipeline",
        "nodes": [
            {
                "id": "hook",
                "type": "tamtree.webhook_trigger",
                "position": [0.0, 0.0],
                "params": {"path": path, "respond": "when_finished"},
            },
            {
                "id": "reply",
                "type": "tamtree.respond_to_webhook",
                "position": [1.0, 0.0],
                "params": respond_params,
            },
        ],
        "connections": [{"from_node": "hook", "to_node": "reply"}],
        "nodes_in_order": ["hook", "reply"],
    }


async def _respond_flow(api: httpx.AsyncClient, path: str, **respond_params: Any) -> dict[str, Any]:
    created = await api.post(
        "/api/flows",
        json={
            "name": f"reply {path[-6:]}",
            "definition": _respond_definition(path, **respond_params),
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow: dict[str, Any] = created.json()
    assert (await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)).status_code == 200
    assert (await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)).status_code == 200
    return flow


def test_the_ingress_reads_the_node_by_the_same_keys_it_writes() -> None:
    """The ingress spells the node's type and reserved key out as literals —
    `tamtree_nodes` is a plugin the kernel does not install. This is the
    seam that keeps the two copies honest."""
    from tamtree_nodes import RespondToWebhookNode
    from tamtree_nodes.utility import RESPONSE_KEY as NODE_RESPONSE_KEY

    assert RespondToWebhookNode.manifest.name == RESPOND_NODE_TYPE
    assert NODE_RESPONSE_KEY == RESPONSE_KEY


async def test_authored_json_body_is_returned_raw(api: httpx.AsyncClient) -> None:
    """No `{"run_id", "status", "output"}` wrapper — the author's contract is
    what the caller gets. That absence is the whole feature."""
    path = _path()
    await _respond_flow(
        api,
        path,
        source="json",
        status_code=201,
        body={"order": "{{ $json['body']['order'] }}", "state": "accepted"},
    )

    response = await api.post(f"/webhook/{path}", json={"order": "A-9"})
    assert response.status_code == 201, response.text
    assert response.json() == {"order": "A-9", "state": "accepted"}
    assert response.headers["content-type"] == "application/json"


async def test_an_authored_404_is_a_real_404(api: httpx.AsyncClient) -> None:
    path = _path()
    await _respond_flow(api, path, source="json", status_code=404, body={"error": "unknown order"})

    response = await api.post(f"/webhook/{path}", json={"order": "nope"})
    assert response.status_code == 404
    assert response.json() == {"error": "unknown order"}


async def test_authored_headers_reach_the_caller(api: httpx.AsyncClient) -> None:
    path = _path()
    await _respond_flow(
        api,
        path,
        source="text",
        body="pong",
        headers={"x-order-state": "shipped", "Content-Type": "text/plain; charset=utf-8"},
    )

    response = await api.post(f"/webhook/{path}", json={})
    assert response.status_code == 200
    assert response.text == "pong"
    assert response.headers["x-order-state"] == "shipped"
    assert response.headers["content-type"] == "text/plain; charset=utf-8"


async def test_an_authored_html_reply_is_sandboxed_on_the_studio_origin(
    api: httpx.AsyncClient,
) -> None:
    """(security sweep 2026-11-17): the reply is served on the studio's own
    origin, so a Respond step answering `text/html` with a `<script>` would be
    XSS against every member who opens the link, and `Set-Cookie` would let
    a flow overwrite their session. The page still renders; its script cannot
    reach the studio, and the flow cannot loosen or replace the sandbox."""
    path = _path()
    html = "<html><script>fetch('/api/me')</script></html>"
    await _respond_flow(
        api,
        path,
        source="text",
        body=html,
        headers={
            "Content-Type": "text/html; charset=utf-8",
            "Set-Cookie": "tamtree_session=attacker; Path=/",
            "Content-Security-Policy": "script-src 'unsafe-inline'",
            "Content-Security-Policy-Report-Only": "default-src *",
            "Access-Control-Allow-Origin": "*",
            "Refresh": "0; url=https://evil.example/",
            "X-Content-Type-Options": "sniff-please",
            "x-order-state": "shipped",
        },
    )

    response = await api.post(f"/webhook/{path}", json={})
    assert response.status_code == 200, response.text
    assert response.text == html
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-order-state"] == "shipped"
    for dropped in (
        "set-cookie",
        "content-security-policy-report-only",
        "access-control-allow-origin",
        "refresh",
    ):
        assert dropped not in response.headers, dropped
    assert "tamtree_session" not in response.cookies


async def test_an_empty_body_answers_204_with_no_content(api: httpx.AsyncClient) -> None:
    path = _path()
    await _respond_flow(api, path, source="none", status_code=204)

    response = await api.post(f"/webhook/{path}", json={"fire": True})
    assert response.status_code == 204
    assert response.content == b""


async def test_a_crlf_in_a_header_is_dropped_not_sent(api: httpx.AsyncClient) -> None:
    """Header names and values are flow data reaching an HTTP response: a
    newline in either is response splitting. Refused the way `render_template`
    refuses one, and the rest of the reply still goes out."""
    path = _path()
    await _respond_flow(
        api,
        path,
        source="json",
        body={"ok": True},
        headers={
            "x-safe": "kept",
            "x-bad-name\r\nX-Injected": "1",
            "x-bad-value": "one\r\nX-Also-Injected: 2",
        },
    )

    response = await api.post(f"/webhook/{path}", json={})
    assert response.status_code == 200, response.text
    assert response.headers["x-safe"] == "kept"
    assert "x-injected" not in response.headers
    assert "x-also-injected" not in response.headers
    assert "x-bad-value" not in response.headers


async def test_hop_by_hop_headers_are_dropped(api: httpx.AsyncClient) -> None:
    """The connection owns these, not the message — and `content-length` is
    computed from the body we are about to send."""
    path = _path()
    await _respond_flow(
        api,
        path,
        source="json",
        body={"ok": True},
        headers={"Connection": "close", "Transfer-Encoding": "chunked", "content-length": "99"},
    )

    response = await api.post(f"/webhook/{path}", json={})
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True}
    assert "transfer-encoding" not in response.headers
    assert response.headers["content-length"] == str(len(response.content))


async def test_an_out_of_range_status_falls_back_to_200(api: httpx.AsyncClient) -> None:
    path = _path()
    await _respond_flow(api, path, source="json", status_code=999, body={"ok": True})

    response = await api.post(f"/webhook/{path}", json={})
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True}


async def test_a_run_that_has_not_finished_still_answers_202(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The timeout path is unchanged by the respond node: no terminal status
    means there is nothing to serve, so the caller gets the poll URL."""
    path = _path()
    flow = await _respond_flow(api, path, source="json", body={"ok": True})
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET sync_timeout_ms = 0 WHERE id = :id"), {"id": flow["id"]}
        )

    response = await api.post(f"/webhook/{path}", json={})
    assert response.status_code == 202, response.text
    assert response.json()["poll_url"].startswith("/v1/runs/")


async def test_the_earliest_respond_step_wins(api: httpx.AsyncClient) -> None:
    """Two respond steps in one run: ascending `step_index`, so the answer is
    a rule an author can read off the canvas rather than branch order."""
    path = _path()
    definition = _respond_definition(path, source="json", body={"which": "first"})
    definition["nodes"].append(
        {
            "id": "reply2",
            "type": "tamtree.respond_to_webhook",
            "position": [2.0, 0.0],
            "params": {"source": "json", "status_code": 500, "body": {"which": "second"}},
        }
    )
    definition["connections"].append({"from_node": "reply", "to_node": "reply2"})
    definition["nodes_in_order"].append("reply2")
    created = await api.post(
        "/api/flows", json={"name": f"two {path[-6:]}", "definition": definition}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    flow = created.json()
    assert (await api.post(f"/api/flows/{flow['id']}/publish", headers=CSRF)).status_code == 200
    assert (await api.post(f"/api/flows/{flow['id']}/activate", headers=CSRF)).status_code == 200

    response = await api.post(f"/webhook/{path}", json={})
    assert response.status_code == 200, response.text
    assert response.json() == {"which": "first"}


# -- the sanitisers, at the corners an end-to-end flow cannot reach -----------------


def test_a_malformed_document_falls_back_to_the_old_envelope() -> None:
    """`_envelope` returning None is what preserves back-compat: every shape
    that is not an authored response leaves the historical path alone."""
    assert _envelope(None) is None
    assert _envelope({}) is None
    assert _envelope({"main": []}) is None
    assert _envelope({"main": [{"json": {"order": 1}}]}) is None
    assert _envelope({"main": [{"json": {RESPONSE_KEY: "not-an-object"}}]}) is None
    assert _envelope({"main": [{"json": {RESPONSE_KEY: {"status_code": 201}}}]}) == {
        "status_code": 201
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(201, 201), ("404", 404), (99, 200), (600, 200), (None, 200), ("teapot", 200), (True, 200)],
)
def test_status_codes_are_clamped_to_the_http_range(raw: Any, expected: int) -> None:
    assert _authored_status(raw) == expected


def test_headers_that_cannot_go_on_the_wire_are_dropped() -> None:
    # Latin-1 is what an ASGI server can put on the wire; anything outside it
    # would raise inside uvicorn, where the caller learns nothing.
    assert _authored_headers({"x-ok": "1", "x-emoji": "🚚"}) == {"x-ok": "1"}
    assert _authored_headers("not a dict") == {}
    assert _authored_headers({"x-num": 7}) == {"x-num": "7"}


def test_an_oversized_authored_body_is_loud_rather_than_truncated() -> None:
    """Half a JSON document is not a smaller answer, it is an invalid one."""
    envelope = {"status_code": 200, "headers": {}, "body": {"blob": "x" * MAX_RESPONSE_BYTES}}
    with pytest.raises(ApiError) as raised:
        _authored_response(envelope, "run-1")
    assert raised.value.status == 500
    assert raised.value.detail["limit"] == MAX_RESPONSE_BYTES


def test_a_bodyless_status_never_carries_content() -> None:
    for status in (204, 304, 100):
        response = _authored_response({"status_code": status, "body": {"ignored": True}}, "run-1")
        assert response.status_code == status
        assert response.body == b""
        # The sandbox rides every branch, bodyless ones included.
        assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"


@pytest.mark.parametrize(
    "name",
    [
        "Set-Cookie",
        "set-cookie2",
        "Clear-Site-Data",
        "Content-Security-Policy",
        "content-security-policy-report-only",
        "Access-Control-Allow-Origin",
        "access-control-allow-credentials",
        "Refresh",
        "Service-Worker-Allowed",
        "X-Content-Type-Options",
    ],
)
def test_headers_that_act_on_the_studio_origin_are_dropped(name: str) -> None:
    """The reply shares the studio's origin, so these are refused by name,
    in any case, and the harmless ones beside them still go out."""
    assert _authored_headers({name: "x", "x-keep": "1"}) == {"x-keep": "1"}


def test_a_json_reply_body_is_unchanged_by_the_sandbox() -> None:
    """Must not move an API integration: the body and content type of a
    JSON reply are exactly what they were; only the two forced headers join."""
    body = {"order": "A-9", "state": "accepted", "n": [1, 2]}
    response = _authored_response({"status_code": 201, "body": body}, "run-1")
    assert response.status_code == 201
    assert response.body == json.dumps(body).encode("utf-8")
    assert response.headers["content-type"] == "application/json"
    assert response.headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert response.headers["x-content-type-options"] == "nosniff"


# -- Listen for a test event ----------------------------------------------


async def _draft_flow(api: httpx.AsyncClient) -> dict[str, Any]:
    """A flow that is **never published** — the state this feature exists for.

    A webhook trigger's payload is the one shape nothing else in the system can
    know, and the moment an author needs to know it is while they are still
    building the steps that read it.
    """
    created = await api.post(
        "/api/flows",
        json={"name": f"draft {uuid.uuid4().hex[:6]}", "definition": _definition(_path())},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow: dict[str, Any] = created.json()
    return flow


async def test_capture_catches_one_delivery_on_a_draft_flow(api: httpx.AsyncClient) -> None:
    flow = await _draft_flow(api)
    armed = await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    assert armed.status_code == 200, armed.text
    state = armed.json()
    assert state["armed"] is True
    assert state["captured_at"] is None
    token = state["url"].rsplit("/", 1)[-1]

    delivered = await api.post(
        f"/webhook/test/{token}",
        json={"order_id": "A-1", "customer": {"email": "ada@example.com"}, "note": None},
    )
    assert delivered.status_code == 200, delivered.text

    read = await api.get(f"/api/flows/{flow['id']}/steps/hook/webhook-capture")
    assert read.status_code == 200
    caught = read.json()
    assert caught["captured_at"] is not None
    assert caught["payload"]["customer"]["email"] == "ada@example.com"


async def test_capture_never_starts_a_run(api: httpx.AsyncClient) -> None:
    """The whole point of a separate path: a draft flow reachable from a public
    URL would be the feature shipping a hole."""
    flow = await _draft_flow(api)
    armed = await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    token = armed.json()["url"].rsplit("/", 1)[-1]
    before = (await api.get("/api/runs")).json()["items"]
    await api.post(f"/webhook/test/{token}", json={"x": 1})
    after = (await api.get("/api/runs")).json()["items"]
    assert len(after) == len(before)


async def test_first_delivery_wins(api: httpx.AsyncClient) -> None:
    """Webhook senders retry constantly. The payload the author is reading must
    not change under them."""
    flow = await _draft_flow(api)
    armed = await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    token = armed.json()["url"].rsplit("/", 1)[-1]

    assert (await api.post(f"/webhook/test/{token}", json={"first": True})).status_code == 200
    second = await api.post(f"/webhook/test/{token}", json={"second": True})
    assert second.status_code == 404

    caught = (await api.get(f"/api/flows/{flow['id']}/steps/hook/webhook-capture")).json()
    assert caught["payload"] == {"first": True}


async def test_capture_strips_inbound_credentials(api: httpx.AsyncClient) -> None:
    """Same rule as the live ingress: the caller authenticates the
    webhook, and a credential visible in an editor panel is one leaked."""
    flow = await _draft_flow(api)
    armed = await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    token = armed.json()["url"].rsplit("/", 1)[-1]
    await api.post(
        f"/webhook/test/{token}",
        json={"ok": True},
        headers={"Authorization": "Bearer super-secret", "X-Api-Key": "also-secret"},
    )
    caught = (await api.get(f"/api/flows/{flow['id']}/steps/hook/webhook-capture")).json()
    assert "super-secret" not in json.dumps(caught)
    assert "also-secret" not in json.dumps(caught)


async def test_rearming_mints_a_new_token_and_clears_the_payload(
    api: httpx.AsyncClient,
) -> None:
    flow = await _draft_flow(api)
    first = (
        await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    ).json()
    old_token = first["url"].rsplit("/", 1)[-1]
    await api.post(f"/webhook/test/{old_token}", json={"stale": True})

    second = (
        await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    ).json()
    assert second["url"] != first["url"]
    assert second["payload"] is None and second["captured_at"] is None
    # The old URL stops working the moment a fresh one is asked for — which is
    # what "I pasted that somewhere I shouldn't have" has to mean.
    assert (await api.post(f"/webhook/test/{old_token}", json={"late": True})).status_code == 404


async def test_stopping_deletes_what_was_caught(api: httpx.AsyncClient) -> None:
    flow = await _draft_flow(api)
    armed = (
        await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    ).json()
    token = armed["url"].rsplit("/", 1)[-1]
    await api.post(f"/webhook/test/{token}", json={"personal": "data"})

    stopped = await api.request(
        "DELETE", f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF
    )
    assert stopped.status_code == 204
    read = (await api.get(f"/api/flows/{flow['id']}/steps/hook/webhook-capture")).json()
    assert read["armed"] is False and read["payload"] is None
    assert (await api.post(f"/webhook/test/{token}", json={"late": True})).status_code == 404


async def test_a_step_that_never_armed_is_not_an_error(api: httpx.AsyncClient) -> None:
    flow = await _draft_flow(api)
    read = await api.get(f"/api/flows/{flow['id']}/steps/hook/webhook-capture")
    assert read.status_code == 200
    assert read.json() == {
        "armed": False,
        "url": None,
        "expires_at": None,
        "expired": False,
        "captured_at": None,
        "payload": None,
    }


async def test_an_unknown_token_is_the_error_envelope(api: httpx.AsyncClient) -> None:
    missing = await api.post(f"/webhook/test/{uuid.uuid4()}", json={"x": 1})
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "not_found"


async def test_a_non_json_body_is_kept_as_text_rather_than_refused(
    api: httpx.AsyncClient,
) -> None:
    """A sender that posts form data has still proved the URL works."""
    flow = await _draft_flow(api)
    armed = (
        await api.post(f"/api/flows/{flow['id']}/steps/hook/webhook-capture", headers=CSRF)
    ).json()
    token = armed["url"].rsplit("/", 1)[-1]
    posted = await api.post(
        f"/webhook/test/{token}",
        content=b"name=ada&seats=2",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert posted.status_code == 200
    caught = (await api.get(f"/api/flows/{flow['id']}/steps/hook/webhook-capture")).json()
    assert caught["payload"] == {"body": "name=ada&seats=2"}


# -- The ingress filter runs off the event loop, under a deadline ------------


async def test_a_filter_that_times_out_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    import time

    from tamtree_server.webhooks import ingress as webhook

    def slow(filter_expr: str, payload: Any) -> Any:
        time.sleep(0.5)
        raise AssertionError("the deadline should have won")

    monkeypatch.setattr(webhook, "evaluate_item_filter", slow)
    monkeypatch.setattr(webhook, "FILTER_TIMEOUT_S", 0.05)
    verdict = await webhook._judge("{{ $json['x'] }}", {"x": 1})
    assert verdict.passes is False
    assert verdict.error is not None and "too long" in verdict.error


async def test_a_filter_still_judges_normally_off_the_loop() -> None:
    from tamtree_server.webhooks import ingress as webhook

    assert (await webhook._judge("{{ $json['x'] == 1 }}", {"x": 1})).passes is True
    assert (await webhook._judge("{{ $json['x'] == 1 }}", {"x": 2})).passes is False
    assert (await webhook._judge("", {"x": 2})).passes is True


# -- The body cap ----------------------------------------------------------


async def test_a_declared_oversized_body_is_refused(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tamtree_server.webhooks import ingress as webhook

    path = _path()
    await _activated_flow(api, path)
    monkeypatch.setattr(webhook, "_max_body_bytes", lambda request: 64)
    response = await api.post(f"/webhook/{path}", content=b"x" * 65)
    assert response.status_code == 413, response.text
    assert response.json()["error"]["code"] == "payload_too_large"


async def test_a_streamed_oversized_body_is_cut_off(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No Content-Length (chunked): counted as it streams."""
    from tamtree_server.webhooks import ingress as webhook

    path = _path()
    await _activated_flow(api, path)
    monkeypatch.setattr(webhook, "_max_body_bytes", lambda request: 64)

    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(10):
            yield b"x" * 16

    response = await api.post(f"/webhook/{path}", content=chunks())
    assert response.status_code == 413, response.text


# -- Sender verification and the path oracle ---------------------------------


async def _signing_secret(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, secret: str = "s3cret-value"
) -> str:
    """A `webhook_secret` credential in the caller's workspace, sealed with the
    stack's root key. Seeded directly: the webhook stack's `/api` runs on the
    engine role, which has no grant on `workspace_keys` to mint a DEK."""
    from tamtree_kernel.ids import uuid7
    from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad

    workspace_id = str((await api.get("/api/auth/me")).json()["workspace_id"])
    credential_id = str(uuid7())
    async with admin_engine.begin() as conn:
        blob = await EnvelopeCrypto(bytes(range(32))).encrypt(
            conn,
            workspace_id,
            json.dumps({"secret": secret}),
            aad=credential_aad(workspace_id, credential_id),
        )
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, 'hook secret', 'webhook_secret', :data)"
            ),
            {"id": credential_id, "ws": workspace_id, "data": blob},
        )
    return credential_id


async def test_a_signed_delivery_is_accepted_and_an_unsigned_one_refused(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    import time

    from tamtree_server.platform.callbacks import sign

    path = _path()
    secret_id = await _signing_secret(api, admin_engine)
    flow = await _activated_flow(api, path, verify="hmac_sha256", secret_id=secret_id)
    body = b'{"ok": true}'

    unsigned = await api.post(f"/webhook/{path}", content=body)
    assert unsigned.status_code == 401, unsigned.text
    forged = await api.post(
        f"/webhook/{path}",
        content=body,
        headers={
            "X-Tamtree-Timestamp": str(int(time.time())),
            "X-Tamtree-Signature": sign("wrong", int(time.time()), body),
        },
    )
    assert forged.status_code == 401
    stale_at = int(time.time()) - 3600
    stale = await api.post(
        f"/webhook/{path}",
        content=body,
        headers={
            "X-Tamtree-Timestamp": str(stale_at),
            "X-Tamtree-Signature": sign("s3cret-value", stale_at, body),
        },
    )
    assert stale.status_code == 401
    assert await _run_count(admin_engine, flow["id"]) == 0

    now = int(time.time())
    signed = await api.post(
        f"/webhook/{path}",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-Tamtree-Timestamp": str(now),
            "X-Tamtree-Signature": sign("s3cret-value", now, body),
        },
    )
    assert signed.status_code == 202, signed.text


async def test_a_shared_secret_header_is_checked(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path = _path()
    secret_id = await _signing_secret(api, admin_engine)
    await _activated_flow(api, path, verify="shared_secret", secret_id=secret_id)
    wrong = await api.post(f"/webhook/{path}", json={}, headers={"X-Tamtree-Secret": "nope"})
    assert wrong.status_code == 401
    right = await api.post(
        f"/webhook/{path}", json={}, headers={"X-Tamtree-Secret": "s3cret-value"}
    )
    assert right.status_code == 202, right.text


async def test_verification_without_a_secret_blocks_activation(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/flows",
        json={"name": "no secret", "definition": _definition(_path(), verify="hmac_sha256")},
        headers=CSRF,
    )
    flow_id = created.json()["id"]
    await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    response = await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)
    assert response.status_code == 422, response.text
    assert "signing secret" in response.json()["error"]["message"]


async def test_a_path_conflict_does_not_echo_or_confirm_the_path(api: httpx.AsyncClient) -> None:
    path = _path()
    await _activated_flow(api, path)
    created = await api.post(
        "/api/flows", json={"name": "probe", "definition": _definition(path)}, headers=CSRF
    )
    flow_id = created.json()["id"]
    await api.post(f"/api/flows/{flow_id}/publish", headers=CSRF)
    conflict = await api.post(f"/api/flows/{flow_id}/activate", headers=CSRF)
    assert conflict.status_code == 409
    assert path not in conflict.text
    assert "in use" not in conflict.text
