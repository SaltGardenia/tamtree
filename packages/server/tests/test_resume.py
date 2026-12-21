"""`POST /webhook/resume/{token}`.

The route runs on the webhook role as `tamtree_app`, against tokens the worker
minted as `tamtree_engine` — both real roles here, so the grants and the hash
escape hatch are exercised for real. Temporal is a recording double for the
branch-by-branch tests; the last test drives a real workflow end to end.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    PipelineWorkflow,
    ResumeTokenRequest,
    RunInput,
    RuntimeContext,
    step_output_key,
)
from tamtree_engine.models import ResumeSignal
from tamtree_engine.suspension import resume_event_from_doc
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import CallbackWait, ExecutionContext, Item, NodeManifest, ResumeEvent
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_plugin_sdk.standard_webhooks import signed_headers
from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.platform.app import create_webhook_app
from tamtree_server.runs.resume_tokens import RESUME_PATH, DbResumeTokenStore
from tamtree_server.v1.api import V1Deps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.service import RPCError, RPCStatusCode
from temporalio.testing import WorkflowEnvironment

ROOT_KEY = b"\x0b" * 32
SECRET = "whsec_" + "MfKQ9r8GKYqrTwjUPD8ILPZIo2LaLaSw"


class FakeHandle:
    def __init__(self, temporal: "FakeTemporal", workflow_id: str) -> None:
        self._temporal = temporal
        self._workflow_id = workflow_id

    async def signal(self, signal: Any, arg: ResumeSignal) -> None:
        if self._temporal.fail is not None:
            raise RPCError("signal failed", self._temporal.fail, b"")
        self._temporal.signals.append((self._workflow_id, arg))


class FakeTemporal:
    def __init__(self) -> None:
        self.signals: list[tuple[str, ResumeSignal]] = []
        self.fail: RPCStatusCode | None = None

    def get_workflow_handle(self, workflow_id: str) -> FakeHandle:
        return FakeHandle(self, workflow_id)


class _Stack:
    def __init__(self, app_engine: AsyncEngine, engine_role_engine: AsyncEngine) -> None:
        self.crypto = EnvelopeCrypto(ROOT_KEY)
        self.store = InMemoryObjectStore()
        self.temporal = FakeTemporal()
        self.tokens = DbResumeTokenStore(
            engine_role_engine, self.crypto, public_url="https://tamtree.test"
        )
        registry = PluginRegistry()
        self.app: FastAPI = create_webhook_app(
            V1Deps(
                db=app_engine,
                registry=registry,
                workspace_id=str(uuid.uuid4()),
                temporal=self.temporal,  # type: ignore[arg-type]
                object_store=self.store,
                crypto=self.crypto,
            )
        )


@pytest.fixture
def stack(app_engine: AsyncEngine, engine_role_engine: AsyncEngine) -> _Stack:
    return _Stack(app_engine, engine_role_engine)


@pytest.fixture
async def ingress(stack: _Stack) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=stack.app)
    async with httpx.AsyncClient(transport=transport, base_url="https://tamtree.test") as client:
        yield client


async def _seed_run(admin_engine: AsyncEngine) -> tuple[str, str]:
    ws_id, flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, 'resume', 'pipeline')"
            ),
            {"id": flow_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 1, CAST('running' AS run_status), 'api')"
            ),
            {"id": run_id, "ws": ws_id, "flow": flow_id},
        )
    return ws_id, run_id


async def _seed_connection(
    app_engine: AsyncEngine, crypto: EnvelopeCrypto, ws_id: str, fields: dict[str, str]
) -> str:
    cred_id = str(uuid7())
    async with app_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_id})
        sealed = await crypto.encrypt(
            conn, ws_id, json.dumps(fields), aad=credential_aad(ws_id, cred_id)
        )
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, 'fn', 'https_function', :data)"
            ),
            {"id": cred_id, "ws": ws_id, "data": sealed},
        )
    return cred_id


async def _token(
    stack: _Stack,
    admin_engine: AsyncEngine,
    *,
    connection_id: str | None = None,
    ws_run: tuple[str, str] | None = None,
    expires_in: timedelta = timedelta(hours=1),
) -> tuple[str, str, str, str]:
    """(path, token_id, workspace_id, run_id) for a freshly prepared token."""
    ws_id, run_id = ws_run or await _seed_run(admin_engine)
    handle = await stack.tokens.prepare(
        ResumeTokenRequest(
            workspace_id=ws_id,
            run_id=run_id,
            workflow_id=f"run-{run_id}",
            node_id="fn",
            purpose="node_callback",
            expires_at=datetime.now(UTC) + expires_in,
            connection_id=connection_id,
        )
    )
    return urlsplit(handle.url).path, handle.token_id, ws_id, run_id


async def _stored_event(stack: _Stack, ref: str) -> ResumeEvent:
    doc = await stack.store.get_json(ref)
    assert isinstance(doc, dict), f"nothing stored at {ref}"
    return resume_event_from_doc(doc)


async def _status(admin_engine: AsyncEngine, token_id: str) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT status FROM resume_tokens WHERE id = :id"), {"id": token_id}
                )
            ).scalar_one()
        )


async def test_a_callback_is_stored_spent_and_signalled(
    stack: _Stack, ingress: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path, token_id, ws_id, run_id = await _token(stack, admin_engine)
    assert path.startswith(RESUME_PATH)

    response = await ingress.post(
        path,
        content=b'{"result": 42}',
        headers={
            "content-type": "application/json",
            "webhook-id": "msg_1",
            "authorization": "Bearer should-never-reach-the-node",
        },
    )

    assert response.status_code == 202, response.text
    assert response.json() == {"ok": True}
    [(workflow_id, signal)] = stack.temporal.signals
    assert workflow_id == f"run-{run_id}"
    assert signal.token_id == token_id
    event = await _stored_event(stack, signal.event_ref)
    assert event.body == b'{"result": 42}'
    assert event.content_type == "application/json"
    # Only webhook-* and content-*: the authorization header never reaches a node.
    assert event.headers == {
        "content-type": "application/json",
        "content-length": "14",
        "webhook-id": "msg_1",
    }
    assert event.signature_verified is False
    assert await _status(admin_engine, token_id) == "spent"
    async with admin_engine.begin() as conn:
        audit = (
            await conn.execute(
                text(
                    "SELECT outcome, metadata FROM audit_log"
                    " WHERE workspace_id = :ws AND action = 'run.resume'"
                ),
                {"ws": ws_id},
            )
        ).one()
    assert audit.outcome == "success"
    assert audit.metadata["result"] == "accepted"
    assert audit.metadata["token_id"] == token_id
    assert "rt_" not in json.dumps(audit.metadata)  # never the token itself


async def test_a_retry_with_the_same_webhook_id_resends_the_signal(
    stack: _Stack, ingress: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path, _, _, _ = await _token(stack, admin_engine)
    first = await ingress.post(path, content=b"{}", headers={"webhook-id": "msg_7"})
    again = await ingress.post(path, content=b"{}", headers={"webhook-id": "msg_7"})
    assert first.status_code == 202
    assert again.status_code == 200
    assert again.json() == {"ok": True, "duplicate": True}
    # The duplicate path signals again; the workflow dedups by token.
    assert len(stack.temporal.signals) == 2
    assert stack.temporal.signals[0][1] == stack.temporal.signals[1][1]


async def test_a_spent_token_is_gone_for_anyone_else(
    stack: _Stack, ingress: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path, _, _, _ = await _token(stack, admin_engine)
    assert (await ingress.post(path, content=b"{}", headers={"webhook-id": "a"})).status_code == 202
    other = await ingress.post(path, content=b"{}", headers={"webhook-id": "b"})
    unnamed = await ingress.post(path, content=b"{}")
    assert (other.status_code, unnamed.status_code) == (410, 410)
    assert len(stack.temporal.signals) == 1


async def test_unknown_expired_and_revoked_tokens_say_nothing_more(
    stack: _Stack, ingress: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    unknown = await ingress.post(f"{RESUME_PATH}rt_{'x' * 43}", content=b"{}")
    assert unknown.status_code == 404

    expired_path, _, _, _ = await _token(stack, admin_engine, expires_in=timedelta(seconds=-1))
    revoked_path, revoked_id, ws_id, _ = await _token(stack, admin_engine)
    await stack.tokens.revoke(ws_id, revoked_id)
    for path in (expired_path, revoked_path):
        response = await ingress.post(path, content=b"{}")
        assert response.status_code == 410
        assert "already been used or has expired" in response.text
    assert stack.temporal.signals == []


class _CountingLimiter:
    """The limiter's contract, in memory: a fixed window per key_ref."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def acquire(self, limits: Any) -> bool:
        from tamtree_server.platform.ratelimit import RateLimited

        count = self.counts[limits.key_ref] = self.counts.get(limits.key_ref, 0) + 1
        if limits.rate_limit_rpm is not None and count > limits.rate_limit_rpm:
            raise RateLimited("rate_limited", "this API key is limited", retry_after_s=30)
        return False


async def test_one_address_flooding_made_up_tokens_is_slowed_down(
    stack: _Stack, ingress: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each made-up token has a per-token bucket of its own, so only a limit
    # per address bounds this.
    monkeypatch.setenv("TAMTREE_RESUME_IP_RATE_PER_MIN", "2")
    limiter = _CountingLimiter()
    stack.app.state.rate_limiter = limiter
    codes = [
        (await ingress.post(f"{RESUME_PATH}rt_{str(n) * 43}", content=b"{}")).status_code
        for n in range(3)
    ]
    assert codes == [404, 404, 429]
    refused = await ingress.post(f"{RESUME_PATH}rt_{'9' * 43}", content=b"{}")
    body = refused.json()["error"]
    assert body["message"] == "Too many callbacks. Slow down and retry."
    assert body["detail"] == {"retry_after_s": 30}
    # Keyed on the caller's address (httpx's ASGI client is 127.0.0.1).
    assert limiter.counts["resume-ip:127.0.0.1"] == 4

    monkeypatch.setenv("TAMTREE_RESUME_IP_RATE_PER_MIN", "0")
    assert (await ingress.post(f"{RESUME_PATH}rt_{'8' * 43}", content=b"{}")).status_code == 404
    assert limiter.counts["resume-ip:127.0.0.1"] == 4  # off means not counted


async def test_an_oversize_callback_is_refused_before_anything_is_stored(
    stack: _Stack,
    ingress: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAMTREE_RESUME_MAX_BYTES", "16")
    path, token_id, _, _ = await _token(stack, admin_engine)
    response = await ingress.post(path, content=b"x" * 17)
    assert response.status_code == 413
    assert await _status(admin_engine, token_id) == "prepared"
    assert stack.temporal.signals == []


async def test_an_unsigned_callback_is_refused_when_required_and_stays_resumable(
    stack: _Stack,
    ingress: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    app_engine: AsyncEngine,
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    cred = await _seed_connection(
        app_engine,
        stack.crypto,
        ws_id,
        {"url": "https://fn.example", "signing_secret": SECRET, "require_signed_callbacks": "true"},
    )
    path, token_id, _, _ = await _token(
        stack, admin_engine, connection_id=cred, ws_run=(ws_id, run_id)
    )
    body = b'{"done": true}'

    unsigned = await ingress.post(path, content=body)
    assert unsigned.status_code == 401
    assert await _status(admin_engine, token_id) == "prepared"

    wrong = await ingress.post(
        path, content=body, headers=signed_headers("whsec_" + "A" * 32, msg_id="m1", body=body)
    )
    assert wrong.status_code == 401

    signed = await ingress.post(
        path, content=body, headers=signed_headers(SECRET, msg_id="m1", body=body)
    )
    assert signed.status_code == 202, signed.text
    event = await _stored_event(stack, stack.temporal.signals[0][1].event_ref)
    assert event.signature_verified is True


async def test_a_wrong_signature_is_refused_even_when_not_required(
    stack: _Stack,
    ingress: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    app_engine: AsyncEngine,
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    cred = await _seed_connection(
        app_engine,
        stack.crypto,
        ws_id,
        {"url": "https://fn.example", "signing_secret": SECRET, "require_signed_callbacks": "no"},
    )
    path, _, _, _ = await _token(stack, admin_engine, connection_id=cred, ws_run=(ws_id, run_id))
    body = b"{}"
    wrong = await ingress.post(
        path, content=body, headers=signed_headers("whsec_" + "B" * 32, msg_id="m", body=body)
    )
    assert wrong.status_code == 401
    unsigned = await ingress.post(path, content=body)
    assert unsigned.status_code == 202  # not required, and nothing false was claimed


async def test_a_closed_run_expires_the_token(
    stack: _Stack, ingress: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path, token_id, _, _ = await _token(stack, admin_engine)
    stack.temporal.fail = RPCStatusCode.NOT_FOUND
    response = await ingress.post(path, content=b"{}", headers={"webhook-id": "m"})
    assert response.status_code == 410
    assert await _status(admin_engine, token_id) == "expired"


async def test_temporal_down_is_503_and_the_retry_lands_as_a_duplicate(
    stack: _Stack, ingress: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    path, token_id, _, _ = await _token(stack, admin_engine)
    stack.temporal.fail = RPCStatusCode.UNAVAILABLE
    first = await ingress.post(path, content=b"{}", headers={"webhook-id": "m-503"})
    assert first.status_code == 503
    assert await _status(admin_engine, token_id) == "spent"  # stored, not yet signalled

    stack.temporal.fail = None
    retry = await ingress.post(path, content=b"{}", headers={"webhook-id": "m-503"})
    assert retry.status_code == 200
    assert retry.json()["duplicate"] is True
    assert len(stack.temporal.signals) == 1


# -- end to end: a real workflow waits, the route resumes it -------------------------


def _manifest(name: str) -> NodeManifest:
    return NodeManifest.model_validate(
        {
            "name": name,
            "display_name": name,
            "description": "test node",
            "category": "test",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [],
        }
    )


class _Source:
    manifest: ClassVar[NodeManifest] = _manifest("test.source")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": [Item(json={"n": 1})]}


class _WaitsForCallback:
    manifest: ClassVar[NodeManifest] = _manifest("test.waits")
    urls: ClassVar[list[str]] = []

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        handle = await ctx.prepare_resume(max_wait_s=3600)
        _WaitsForCallback.urls.append(handle.url)
        ctx.suspend(CallbackWait(handle=handle), state={"job": "j-e2e"})

    async def resume(self, ctx: ExecutionContext, event: ResumeEvent) -> dict[str, list[Item]]:
        return {"main": [Item(json={**json.loads(event.body), **ctx.state()})]}


async def test_the_route_resumes_a_real_waiting_workflow(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    flow = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "src", "type": "test.source", "position": (0.0, 0.0)},
                {"id": "fn", "type": "test.waits", "position": (1.0, 0.0)},
            ],
            "connections": [
                {"from_node": "src", "from_port": "main", "to_node": "fn", "to_port": "main"}
            ],
            "nodes_in_order": ["src", "fn"],
        }
    )
    registry = PluginRegistry()
    for impl in (_Source(), _WaitsForCallback()):
        registry.register(GROUP_NODES, impl.manifest.name, impl, plugin="test-plugin")
    crypto = EnvelopeCrypto(ROOT_KEY)
    store = InMemoryObjectStore()
    _WaitsForCallback.urls = []
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        worker_ctx = RuntimeContext(
            registry=registry,
            settings=EngineSettings(),
            object_store=store,
            flows=InMemoryFlowProvider({("flow-e2e", 1): flow}),
            # No run store: this is about the route and the wait, not rows, and
            # every run-row write is skipped when the seam is absent.
            resume_tokens=DbResumeTokenStore(
                engine_role_engine, crypto, public_url="https://tamtree.test"
            ),
        )
        app = create_webhook_app(
            V1Deps(
                db=app_engine,
                registry=registry,
                workspace_id=ws_id,
                temporal=environment.client,
                object_store=store,
                crypto=crypto,
            )
        )
        run = RunInput(run_id=run_id, flow_id="flow-e2e", flow_version=1, workspace_id=ws_id)
        async with create_worker(environment.client, worker_ctx, TQ_DEFAULT):
            handle = await environment.client.start_workflow(
                PipelineWorkflow.run, run, id=f"run-{run_id}", task_queue=TQ_DEFAULT
            )
            for _ in range(400):
                if _WaitsForCallback.urls:
                    break
                await asyncio.sleep(0.025)
            [url] = _WaitsForCallback.urls
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="https://tamtree.test") as c:
                answer = await c.post(urlsplit(url).path, json={"result": "ok"})
            assert answer.status_code == 202, answer.text
            output = await handle.result()
    finally:
        await environment.shutdown()

    assert output.status == "succeeded"
    doc = await store.get_json(step_output_key(ws_id, run_id, "fn"))
    assert isinstance(doc, dict)
    assert doc["main"][0]["json"] == {"result": "ok", "job": "j-e2e"}


async def test_a_signing_secret_requires_signed_callbacks_by_default(
    stack: _Stack,
    ingress: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    app_engine: AsyncEngine,
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    cred = await _seed_connection(
        app_engine, stack.crypto, ws_id, {"url": "https://fn.example", "signing_secret": SECRET}
    )
    path, token_id, _, _ = await _token(
        stack, admin_engine, connection_id=cred, ws_run=(ws_id, run_id)
    )
    assert (await ingress.post(path, content=b"{}")).status_code == 401
    assert await _status(admin_engine, token_id) == "prepared"
