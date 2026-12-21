"""Acceptance for the public widget runtime `/v1/widgets/{id}`:

- **origin allowlist:** a disallowed `Origin` → 403 at session mint;
  a `"*"` widget accepts any origin.
- **visitor token:** a forged/foreign/expired `vt_` → 401; an
  `Origin` that does not match the token claim → 403.
- **per-widget rate limit:** a second message within the window → 429.
- **end-to-end:** session → conversation → message → SSE stream to
  `run_complete`, with the visitor bound as an `end_users` identity so the run
  is an untrusted channel.

Runs the real crew vertical in injected mode (API → Postgres → Temporal
time-skipping → tq-crew worker) exactly like `test_conversations`.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_CREW, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.agents.conversation_queue import crew_workflow_id
from tamtree_server.auth.session import mint_visitor_token
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.platform.ratelimit import KeyRateLimiter
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.api.enums.v1 import EventType
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_api_v1 import seed_lead_agent

JWT_SECRET = "widget-test-secret-0123456789abcdef"
ORIGIN = "https://shop.example.com"


class AgentRootNode:
    # Registered under the real `tamtree.agent` type so crew validation
    # recognizes the crew lead — a minimal Agent stand-in.
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tamtree.agent",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            "params": [{"name": "agent_id", "label": "Agent", "type": "string"}],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


def crew_definition(agent_id: str) -> dict[str, Any]:
    return {
        "flow_type": "crew",
        "nodes": [
            {
                "id": "lead",
                "type": "tamtree.agent",
                "position": [0.0, 0.0],
                "params": {"agent_id": agent_id},
            }
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


class AnswerImmediatelyRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        heartbeat()
        self.calls.append(segment)
        return {"kind": "final_answer", "turns_used": 1, "answer": "done"}

    async def extract_memory(self, payload: dict[str, Any]) -> None:  # SegmentRunner protocol
        return None

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        return None


class ParkingRunner:
    """Parks the very first segment on `awaiting_human` (kind `input`) so a
    run stays live (status `awaiting_human`, not terminal) long enough to be
    cancelled mid-flight — mirrors `_parked_run` in `test_studio.py`, which
    parks via an approval-gate *pipeline* node; a widget conversation must
    run a *crew* flow (`open_widget_conversation` 409s otherwise), so here
    the segment result itself reports the park instead."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        heartbeat()
        self.calls.append(segment)
        return {"kind": "awaiting_human", "turns_used": 1, "human_kind": "input", "prompt": "?"}

    async def extract_memory(self, payload: dict[str, Any]) -> None:  # SegmentRunner protocol
        return None

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        return None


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
    root = AgentRootNode()
    reg.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return reg


@pytest.fixture
async def workspace_id(admin_engine: AsyncEngine) -> str:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"widget-{ws_id[:8]}"},
        )
    # Publish wants the lead's agent; the engine role can't write one.
    await seed_lead_agent(admin_engine, ws_id, agent_id=_lead_agent_id(ws_id))
    return ws_id


def _lead_agent_id(workspace_id: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"widget-lead/{workspace_id}"))


@pytest.fixture
async def stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    workspace_id: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncEngine, str, AnswerImmediatelyRunner, FastAPI]]:
    runner = AnswerImmediatelyRunner()
    # One store shared by the API (widget uploads land here) and the worker (the
    # harness reads attachment bytes from it) so refs round-trip end-to-end.
    object_store = InMemoryObjectStore()
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=object_store,
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
        crew=runner,
        events=RedisRunEventStream(redis_client),
    )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=workspace_id,
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
            object_store=object_store,
        ),
    )
    # Injected mode (no key auth on `/v1/flows`); pin the widget-token secret so
    # mint/verify agree and the direct-mint tests below can forge with it.
    app.state.widget_jwt_secret = JWT_SECRET
    transport = httpx.ASGITransport(app=app)
    async with (
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        yield client, engine_role_engine, workspace_id, runner, app


@pytest.fixture
async def parked_stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    workspace_id: str,
) -> AsyncIterator[tuple[httpx.AsyncClient, AsyncEngine, str, FastAPI]]:
    """Same wiring as `stack`, but the crew always parks its first segment on
    `awaiting_human` (see `ParkingRunner`), so a run started here stays live
    long enough to exercise cancelling a non-terminal run."""
    runner = ParkingRunner()
    object_store = InMemoryObjectStore()
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=object_store,
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
        crew=runner,
        events=RedisRunEventStream(redis_client),
    )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=workspace_id,
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
            object_store=object_store,
        ),
    )
    app.state.widget_jwt_secret = JWT_SECRET
    transport = httpx.ASGITransport(app=app)
    async with (
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        yield client, engine_role_engine, workspace_id, app


async def _crew_flow(api: httpx.AsyncClient, workspace_id: str) -> str:
    definition = crew_definition(_lead_agent_id(workspace_id))
    flow = await api.post("/v1/flows", json={"name": "crew", "definition": definition})
    assert flow.status_code == 201, flow.text
    return str(flow.json()["id"])


async def _make_widget(
    engine: AsyncEngine,
    workspace_id: str,
    flow_id: str,
    *,
    origins: list[str],
    is_active: bool = True,
    rate_limit_rpm: int | None = None,
) -> str:
    widget_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO widgets (id, workspace_id, flow_id, name, allowed_origins,"
                " config, rate_limit_rpm, is_active)"
                " VALUES (:id, :ws, :flow, :name, CAST(:origins AS jsonb),"
                " CAST(:config AS jsonb), :rpm, :active)"
            ),
            {
                "id": widget_id,
                "ws": workspace_id,
                "flow": flow_id,
                "name": "Shop assistant",
                "origins": json.dumps(origins),
                "config": json.dumps({"mode": "bubble", "greeting": "Hi!"}),
                "rpm": rate_limit_rpm,
                "active": is_active,
            },
        )
    return widget_id


async def _wait_run_status(
    engine: AsyncEngine, workspace_id: str, run_id: str, status: str
) -> None:
    # 30 s at most: returns as soon as the status lands. 10 s was enough alone
    # but not under a full `-n auto` run, where the crew worker shares the box.
    row = None
    for _ in range(600):
        async with engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            row = (
                await conn.execute(text("SELECT status FROM runs WHERE id = :id"), {"id": run_id})
            ).first()
        if row is not None and row.status == status:
            return
        await asyncio.sleep(0.05)
    last = row.status if row is not None else None
    raise AssertionError(f"run {run_id} never reached status {status!r} (last: {last!r})")


async def _wait_crew_parked(env: WorkflowEnvironment, workflow_id: str) -> None:
    """Until the crew is parked on a person: its wait's timeout timer exists.

    A chat crew's park writes nothing to `runs`, so the row reads `running`
    from the first segment on. A Stop sent then can land as the segment
    activity completes, and the time-skipping test server rejects that
    activity cancel (`ACTIVITY_UNKNOWN`) and never retries the workflow task,
    so the run stays `running`. The timer is started only once parked."""
    handle = env.client.get_workflow_handle(workflow_id)
    for _ in range(600):
        history = await handle.fetch_history()
        if any(ev.event_type == EventType.EVENT_TYPE_TIMER_STARTED for ev in history.events):
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"workflow {workflow_id} never parked")


def _parse_sse(payload: str) -> list[dict[str, str]]:
    frames = []
    for block in payload.strip().split("\n\n"):
        frame: dict[str, str] = {}
        for line in block.splitlines():
            key, _, value = line.partition(": ")
            frame[key] = value
        if frame:
            frames.append(frame)
    return frames


# -- config -------------------------------------------------------------------


async def test_config_is_public_and_hides_inactive(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    config = await api.get(f"/v1/widgets/{widget_id}/config")
    assert config.status_code == 200, config.text
    body = config.json()
    assert body["widget_id"] == widget_id
    assert body["type"] == "chat"
    assert body["config"]["greeting"] == "Hi!"

    assert (await api.get(f"/v1/widgets/{uuid.uuid4()}/config")).status_code == 404

    inactive = await _make_widget(engine, ws, flow_id, origins=[ORIGIN], is_active=False)
    assert (await api.get(f"/v1/widgets/{inactive}/config")).status_code == 404


# -- session mint + origin allowlist ---------------------------------


async def test_session_rejects_disallowed_origin(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])

    denied = await api.post(
        f"/v1/widgets/{widget_id}/session",
        json={},
        headers={"Origin": "https://evil.example.com"},
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "forbidden"

    no_origin = await api.post(f"/v1/widgets/{widget_id}/session", json={})
    assert no_origin.status_code == 403


async def test_session_mints_token_for_allowed_origin(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])

    session = await api.post(
        f"/v1/widgets/{widget_id}/session",
        json={"visitor_id": "visitor-42"},
        headers={"Origin": ORIGIN},
    )
    assert session.status_code == 201, session.text
    body = session.json()
    assert body["visitor_id"] == "visitor-42"
    assert body["token"].startswith("vt_")
    assert body["expires_in"] > 0


async def test_wildcard_origin_accepts_any(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=["*"])
    session = await api.post(
        f"/v1/widgets/{widget_id}/session",
        json={},
        headers={"Origin": "https://anywhere.example.org"},
    )
    assert session.status_code == 201, session.text
    assert session.json()["token"].startswith("vt_")


# -- token verification ----------------------------------------------


async def test_forged_and_foreign_tokens_are_rejected(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    headers = {"Origin": ORIGIN}

    # No token.
    assert (
        await api.post(f"/v1/widgets/{widget_id}/conversation", headers=headers)
    ).status_code == 401
    # Garbage token.
    bad = await api.post(
        f"/v1/widgets/{widget_id}/conversation",
        headers={**headers, "Authorization": "Bearer vt_not-a-jwt"},
    )
    assert bad.status_code == 401

    # A valid token minted for a *different* widget.
    foreign = mint_visitor_token(
        JWT_SECRET,
        widget_id=str(uuid.uuid4()),
        visitor_id="v",
        workspace_id=ws,
        origin=ORIGIN,
    )
    resp = await api.post(
        f"/v1/widgets/{widget_id}/conversation",
        headers={**headers, "Authorization": f"Bearer {foreign}"},
    )
    assert resp.status_code == 401


async def test_origin_must_match_token_claim(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(
        engine, ws, flow_id, origins=[ORIGIN, "https://other.example.com"]
    )
    token = mint_visitor_token(
        JWT_SECRET, widget_id=widget_id, visitor_id="v", workspace_id=ws, origin=ORIGIN
    )
    # A different (still-allowlisted) origin than the token was minted for.
    resp = await api.post(
        f"/v1/widgets/{widget_id}/conversation",
        headers={"Origin": "https://other.example.com", "Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "forbidden"


# -- end-to-end converse + stream ---------------------------------------------


async def _session(api: httpx.AsyncClient, widget_id: str) -> str:
    resp = await api.post(
        f"/v1/widgets/{widget_id}/session", json={"visitor_id": "e2e"}, headers={"Origin": ORIGIN}
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["token"])


async def test_converse_and_stream_to_completion(stack: Any) -> None:
    api, engine, ws, runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}

    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    assert conv.status_code == 201, conv.text
    conversation_id = conv.json()["conversation_id"]

    message = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "hello there"},
        headers=auth,
    )
    assert message.status_code == 202, message.text
    run_id = message.json()["run_id"]

    async with api.stream(
        "GET",
        f"/v1/widgets/{widget_id}/stream",
        params={"run_id": run_id, "token": token},
        headers={"Origin": ORIGIN},
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        frames = _parse_sse((await response.aread()).decode())
    names = [frame["event"] for frame in frames]
    assert names[-1] == "run_complete"

    # The visitor was bound as an untrusted-channel end user.
    ours = [c for c in runner.calls if c["run"]["run_id"] == run_id]
    assert ours and ours[0]["run"]["untrusted_channel"] is True
    async with engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        identity = (
            await conn.execute(
                text(
                    "SELECT external_id FROM end_user_identities"
                    " WHERE channel = 'widget' AND workspace_id = :ws"
                ),
                {"ws": ws},
            )
        ).first()
    assert identity is not None and identity.external_id == "e2e"


async def test_conversation_new_flag_bypasses_reuse(stack: Any) -> None:
    """Widget 'New chat' button (additive): a bare POST still reuses the
    visitor's latest thread (back-compat); `{"new": true}` always opens a
    fresh one, and a later bare POST then reuses *that* one."""
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}

    first = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    assert first.status_code == 201, first.text
    first_id = first.json()["conversation_id"]

    reused = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    assert reused.status_code == 201, reused.text
    assert reused.json()["conversation_id"] == first_id

    fresh = await api.post(
        f"/v1/widgets/{widget_id}/conversation", json={"new": True}, headers=auth
    )
    assert fresh.status_code == 201, fresh.text
    fresh_id = fresh.json()["conversation_id"]
    assert fresh_id != first_id

    reused_fresh = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    assert reused_fresh.status_code == 201, reused_fresh.text
    assert reused_fresh.json()["conversation_id"] == fresh_id


async def test_stream_rejects_run_from_another_visitor(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    # A run id this visitor never started is not streamable by them.
    resp = await api.get(
        f"/v1/widgets/{widget_id}/stream",
        params={"run_id": str(uuid.uuid4()), "token": token},
        headers={"Origin": ORIGIN},
    )
    assert resp.status_code == 404


async def test_stream_allows_missing_origin_when_claim_matches_allowlist(stack: Any) -> None:
    """Same-origin EventSource often omits Origin; the signed claim must still
    satisfy the allowlist without comparing to an empty string."""
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}
    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    conversation_id = conv.json()["conversation_id"]
    message = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "ping"},
        headers=auth,
    )
    assert message.status_code == 202, message.text
    run_id = message.json()["run_id"]

    # No Origin header — the failure mode of same-origin EventSource via the
    # Vite proxy (and prod same-host embeds).
    resp = await api.get(
        f"/v1/widgets/{widget_id}/stream",
        params={"run_id": run_id, "token": token},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/event-stream")


# -- One-use stream tickets ------------------------------------------------


async def test_the_stream_opens_with_a_one_use_ticket(stack: Any, redis_client: Redis) -> None:
    api, engine, ws, _runner, app = stack
    app.state.rate_limiter = KeyRateLimiter(redis_client)
    try:
        flow_id = await _crew_flow(api, ws)
        widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
        token = await _session(api, widget_id)
        auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}
        conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
        message = await api.post(
            f"/v1/widgets/{widget_id}/message",
            json={"conversation_id": conv.json()["conversation_id"], "content": "ping"},
            headers=auth,
        )
        run_id = message.json()["run_id"]

        minted = await api.post(
            f"/v1/widgets/{widget_id}/stream-ticket", json={"run_id": run_id}, headers=auth
        )
        assert minted.status_code == 201, minted.text
        ticket = minted.json()["ticket"]
        assert ticket.startswith("st_") and minted.json()["expires_in"] == 60

        params = {"run_id": run_id, "ticket": ticket}
        first = await api.get(
            f"/v1/widgets/{widget_id}/stream", params=params, headers={"Origin": ORIGIN}
        )
        assert first.status_code == 200, first.text
        replayed = await api.get(
            f"/v1/widgets/{widget_id}/stream", params=params, headers={"Origin": ORIGIN}
        )
        assert replayed.status_code == 401  # single use

        # The session token is not a ticket, and a ticket is not a session token.
        as_ticket = await api.get(
            f"/v1/widgets/{widget_id}/stream",
            params={"run_id": run_id, "ticket": token},
            headers={"Origin": ORIGIN},
        )
        assert as_ticket.status_code == 401
        as_token = await api.post(
            f"/v1/widgets/{widget_id}/conversation",
            headers={"Origin": ORIGIN, "Authorization": f"Bearer {ticket}"},
        )
        assert as_token.status_code == 401
        await asyncio.sleep(0)
    finally:
        app.state.rate_limiter = None


async def test_a_ticket_is_bound_to_its_run(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}
    # No ticket for a run this visitor never started.
    refused = await api.post(
        f"/v1/widgets/{widget_id}/stream-ticket", json={"run_id": str(uuid.uuid4())}, headers=auth
    )
    assert refused.status_code == 404
    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    message = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conv.json()["conversation_id"], "content": "ping"},
        headers=auth,
    )
    run_id = message.json()["run_id"]
    ticket = (
        await api.post(
            f"/v1/widgets/{widget_id}/stream-ticket", json={"run_id": run_id}, headers=auth
        )
    ).json()["ticket"]
    elsewhere = await api.get(
        f"/v1/widgets/{widget_id}/stream",
        params={"run_id": str(uuid.uuid4()), "ticket": ticket},
        headers={"Origin": ORIGIN},
    )
    assert elsewhere.status_code == 401
    await asyncio.sleep(0)


# -- per-widget rate limit ----------------------------------------------------


async def test_message_rate_limited_per_widget(stack: Any, redis_client: Redis) -> None:
    api, engine, ws, _runner, app = stack
    app.state.rate_limiter = KeyRateLimiter(redis_client)
    try:
        flow_id = await _crew_flow(api, ws)
        widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN], rate_limit_rpm=1)
        token = await _session(api, widget_id)
        auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}
        conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
        conversation_id = conv.json()["conversation_id"]

        first = await api.post(
            f"/v1/widgets/{widget_id}/message",
            json={"conversation_id": conversation_id, "content": "one"},
            headers=auth,
        )
        assert first.status_code == 202, first.text
        second = await api.post(
            f"/v1/widgets/{widget_id}/message",
            json={"conversation_id": conversation_id, "content": "two"},
            headers=auth,
        )
        assert second.status_code == 429
        assert second.json()["error"]["code"] == "rate_limited"
        await asyncio.sleep(0)  # let any started workflow settle
    finally:
        app.state.rate_limiter = None


async def test_session_mint_is_limited_per_ip(stack: Any, redis_client: Redis) -> None:
    """Fresh visitor ids cannot reset the budget, because minting one is
    itself counted per (widget, client IP)."""
    from tamtree_server.webhooks.widget_runtime import WIDGET_SESSION_RPM

    api, engine, ws, _runner, app = stack
    app.state.rate_limiter = KeyRateLimiter(redis_client)
    try:
        flow_id = await _crew_flow(api, ws)
        widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
        statuses = [
            (
                await api.post(
                    f"/v1/widgets/{widget_id}/session", json={}, headers={"Origin": ORIGIN}
                )
            ).status_code
            for _ in range(WIDGET_SESSION_RPM + 1)
        ]
        assert statuses[:-1] == [201] * WIDGET_SESSION_RPM
        assert statuses[-1] == 429
    finally:
        app.state.rate_limiter = None


async def test_a_widget_has_a_ceiling_across_visitors(
    stack: Any, redis_client: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two visitors each inside their own budget still meet the widget's."""
    api, engine, ws, _runner, app = stack
    monkeypatch.setenv("TAMTREE_WIDGET_MAX_RPM", "1")
    app.state.rate_limiter = KeyRateLimiter(redis_client)
    saved_settings = getattr(app.state, "settings", None)
    app.state.settings = None  # read the ceiling from the environment
    try:
        flow_id = await _crew_flow(api, ws)
        widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN], rate_limit_rpm=5)
        results = []
        for visitor in ("first-visitor", "second-visitor"):
            minted = await api.post(
                f"/v1/widgets/{widget_id}/session",
                json={"visitor_id": visitor},
                headers={"Origin": ORIGIN},
            )
            auth = {"Origin": ORIGIN, "Authorization": f"Bearer {minted.json()['token']}"}
            conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
            message = await api.post(
                f"/v1/widgets/{widget_id}/message",
                json={"conversation_id": conv.json()["conversation_id"], "content": "hi"},
                headers=auth,
            )
            results.append(message.status_code)
        assert results == [202, 429]
        await asyncio.sleep(0)
    finally:
        app.state.rate_limiter = None
        app.state.settings = saved_settings


# -- Security: no secret / internal strings in any widget-served payload --


async def test_no_secret_or_internal_strings_in_widget_payloads(stack: Any) -> None:
    """The public widget surface is served to an anonymous visitor on an
    untrusted origin. It must never carry the widget signing secret, and the
    public config must not leak internal identifiers or the origin allowlist
    (which would enable enumeration / partner disclosure)."""
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    # A second allowlisted origin the visitor must never learn about.
    secret_origin = "https://internal-partner.example.net"
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN, secret_origin])

    bodies: list[str] = []

    config = await api.get(f"/v1/widgets/{widget_id}/config")
    assert config.status_code == 200, config.text
    # The config payload carries ONLY display fields — no workspace_id/flow_id,
    # no allowed_origins, no rate_limit_rpm.
    assert set(config.json()) == {"widget_id", "name", "type", "config"}
    bodies.append(config.text)

    # The iframe hosted page is widget-served too.
    bodies.append((await api.get(f"/widget/{widget_id}/embed")).text)

    session = await api.post(
        f"/v1/widgets/{widget_id}/session",
        json={"visitor_id": "sec"},
        headers={"Origin": ORIGIN},
    )
    assert session.status_code == 201, session.text
    bodies.append(session.text)
    token = session.json()["token"]
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}

    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    bodies.append(conv.text)
    conversation_id = conv.json()["conversation_id"]

    message = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "hello"},
        headers=auth,
    )
    bodies.append(message.text)
    run_id = message.json()["run_id"]

    async with api.stream(
        "GET",
        f"/v1/widgets/{widget_id}/stream",
        params={"run_id": run_id, "token": token},
        headers={"Origin": ORIGIN},
    ) as response:
        bodies.append((await response.aread()).decode())

    haystack = "\n".join(bodies)
    # The widget HMAC signing secret must never traverse to a visitor.
    assert JWT_SECRET not in haystack
    # The other allowlisted origin must not leak on any widget-served payload.
    assert secret_origin not in haystack


# -- File upload ----------------------------------------------------------


async def _upload(
    api: httpx.AsyncClient,
    widget_id: str,
    token: str,
    *,
    content_type: str,
    data: bytes,
    filename: str = "note.txt",
) -> httpx.Response:
    return await api.post(
        f"/v1/widgets/{widget_id}/upload",
        content=data,
        headers={
            "Origin": ORIGIN,
            "Authorization": f"Bearer {token}",
            "Content-Type": content_type,
            "X-Filename": filename,
        },
    )


async def test_upload_stores_and_returns_ref(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)

    resp = await _upload(
        api, widget_id, token, content_type="text/plain", data=b"a quiet note", filename="hi.txt"
    )
    assert resp.status_code == 201, resp.text
    ref = resp.json()
    assert set(ref) == {"id", "name", "content_type", "size", "key"}
    assert ref["name"] == "hi.txt"
    assert ref["content_type"] == "text/plain"
    assert ref["size"] == len(b"a quiet note")
    # The key encodes workspace + widget + visitor so ownership is provable.
    assert ref["key"].startswith(f"widgets/{ws}/{widget_id}/e2e/")


async def test_upload_rejects_disallowed_type(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    resp = await _upload(
        api, widget_id, token, content_type="application/x-msdownload", data=b"MZ..."
    )
    assert resp.status_code == 415
    assert resp.json()["error"]["code"] == "unsupported_media_type"


async def test_upload_rejects_over_size_cap(stack: Any) -> None:
    api, engine, ws, _runner, app = stack
    app.state.settings = type("S", (), {"widget_max_upload_bytes": 16, "widget_max_rpm": 600})()
    try:
        flow_id = await _crew_flow(api, ws)
        widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
        token = await _session(api, widget_id)
        resp = await _upload(api, widget_id, token, content_type="text/plain", data=b"x" * 64)
        assert resp.status_code == 413
        assert resp.json()["error"]["code"] == "payload_too_large"
    finally:
        app.state.settings = None


async def test_upload_rejects_secret_in_text(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    secret = b"aws_secret_access_key = AKIAIOSFODNN7EXAMPLEwJalrXUtnFEMIK7MDENGbPxRfiCY\n"
    resp = await _upload(api, widget_id, token, content_type="text/plain", data=secret)
    assert resp.status_code == 422
    assert resp.json()["error"]["code"] == "secret_material_found"


async def test_message_rejects_foreign_attachment(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}
    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    conversation_id = conv.json()["conversation_id"]

    # A ref whose key belongs to a different visitor is refused.
    foreign = {
        "id": str(uuid.uuid4()),
        "name": "steal.txt",
        "content_type": "text/plain",
        "size": 3,
        "key": f"widgets/{ws}/{widget_id}/someone-else/{uuid.uuid4()}",
    }
    resp = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "hi", "attachments": [foreign]},
        headers=auth,
    )
    assert resp.status_code == 404


async def test_message_carries_own_attachment_to_crew(stack: Any) -> None:
    api, engine, ws, runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}

    up = await _upload(
        api, widget_id, token, content_type="text/csv", data=b"a,b\n1,2\n", filename="data.csv"
    )
    assert up.status_code == 201, up.text
    ref = up.json()

    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    conversation_id = conv.json()["conversation_id"]
    msg = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "look at this", "attachments": [ref]},
        headers=auth,
    )
    assert msg.status_code == 202, msg.text
    run_id = msg.json()["run_id"]
    async with api.stream(
        "GET",
        f"/v1/widgets/{widget_id}/stream",
        params={"run_id": run_id, "token": token},
        headers={"Origin": ORIGIN},
    ) as response:
        _parse_sse((await response.aread()).decode())

    # The resume payload the crew segment received carries the attachment ref.
    # This run's own call: the task queue is shared across the module, so a
    # run an earlier test left going can reach this test's runner first.
    resume = next(c for c in runner.calls if c["run"]["run_id"] == run_id)["resume_value"]
    assert isinstance(resume, dict)
    assert resume["message"] == "look at this"
    assert resume["attachments"][0]["key"] == ref["key"]


# -- Visitor cancel -------------------------------------------------------


async def test_cancel_accepts_owning_visitor_and_stops_a_parked_run(
    parked_stack: Any, temporal_env: WorkflowEnvironment
) -> None:
    """The visitor's own "stop" button: a run this visitor owns, still live
    (parked on `awaiting_human`, not just an approval gate), cancels and
    finishes `cancelled`.

    A crew's `awaiting_human` park is a workflow-level wait with a 24 h
    default timeout (`human_input_timeout_s`) — it is never itself written to
    `runs.status` (only the pipeline approval-gate path does that); the
    time-skipping test server would otherwise race straight through that
    timeout to `succeeded` before the test gets to cancel, so the park is
    held open with `auto_time_skipping_disabled`, confirmed non-terminal
    via `runs.status` (`running`, not `awaiting_human`), and confirmed parked
    in the workflow history before the Stop is sent."""
    api, engine, ws, _app = parked_stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}

    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    assert conv.status_code == 201, conv.text
    conversation_id = conv.json()["conversation_id"]

    with temporal_env.auto_time_skipping_disabled():
        message = await api.post(
            f"/v1/widgets/{widget_id}/message",
            json={"conversation_id": conversation_id, "content": "hang on"},
            headers=auth,
        )
        assert message.status_code == 202, message.text
        run_id = message.json()["run_id"]
        await _wait_run_status(engine, ws, run_id, "running")
        await _wait_crew_parked(temporal_env, crew_workflow_id(conversation_id, run_id))

        resp = await api.post(
            f"/v1/widgets/{widget_id}/cancel", json={"run_id": run_id}, headers=auth
        )
        assert resp.status_code == 202, resp.text
        assert resp.json()["run_id"] == run_id
        await _wait_run_status(engine, ws, run_id, "cancelled")


async def test_cancel_rejects_run_from_a_different_visitor(stack: Any) -> None:
    """The important one: a run belonging to another visitor's conversation
    404s — not 403, which would confirm the run exists at all."""
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])

    owner_session = await api.post(
        f"/v1/widgets/{widget_id}/session", json={"visitor_id": "owner"}, headers={"Origin": ORIGIN}
    )
    assert owner_session.status_code == 201, owner_session.text
    owner_auth = {"Origin": ORIGIN, "Authorization": f"Bearer {owner_session.json()['token']}"}

    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=owner_auth)
    conversation_id = conv.json()["conversation_id"]
    message = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "hi"},
        headers=owner_auth,
    )
    assert message.status_code == 202, message.text
    run_id = message.json()["run_id"]

    intruder_session = await api.post(
        f"/v1/widgets/{widget_id}/session",
        json={"visitor_id": "intruder"},
        headers={"Origin": ORIGIN},
    )
    assert intruder_session.status_code == 201, intruder_session.text
    intruder_auth = {
        "Origin": ORIGIN,
        "Authorization": f"Bearer {intruder_session.json()['token']}",
    }

    resp = await api.post(
        f"/v1/widgets/{widget_id}/cancel", json={"run_id": run_id}, headers=intruder_auth
    )
    assert resp.status_code == 404, resp.text

    # An unknown run id 404s the same way — no existence oracle either way.
    unknown = await api.post(
        f"/v1/widgets/{widget_id}/cancel",
        json={"run_id": str(uuid.uuid4())},
        headers=owner_auth,
    )
    assert unknown.status_code == 404, unknown.text


async def test_cancel_rejects_disallowed_origin(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}

    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    conversation_id = conv.json()["conversation_id"]
    message = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "hi"},
        headers=auth,
    )
    run_id = message.json()["run_id"]

    resp = await api.post(
        f"/v1/widgets/{widget_id}/cancel",
        json={"run_id": run_id},
        headers={"Origin": "https://evil.example.com", "Authorization": f"Bearer {token}"},
    )
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"]["code"] == "forbidden"


async def test_cancel_rejects_missing_or_invalid_token(stack: Any) -> None:
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    body = {"run_id": str(uuid.uuid4())}

    no_token = await api.post(
        f"/v1/widgets/{widget_id}/cancel", json=body, headers={"Origin": ORIGIN}
    )
    assert no_token.status_code == 401, no_token.text

    bad_token = await api.post(
        f"/v1/widgets/{widget_id}/cancel",
        json=body,
        headers={"Origin": ORIGIN, "Authorization": "Bearer vt_not-a-jwt"},
    )
    assert bad_token.status_code == 401, bad_token.text


async def test_cancel_of_already_finished_run_is_noop_success(stack: Any) -> None:
    """Cancelling a run that finished right before the visitor's "stop"
    landed is a success from the visitor's side, not a 409/500 — there is
    nothing useful to tell an anonymous visitor about a race they cannot
    see."""
    api, engine, ws, _runner, _app = stack
    flow_id = await _crew_flow(api, ws)
    widget_id = await _make_widget(engine, ws, flow_id, origins=[ORIGIN])
    token = await _session(api, widget_id)
    auth = {"Origin": ORIGIN, "Authorization": f"Bearer {token}"}

    conv = await api.post(f"/v1/widgets/{widget_id}/conversation", headers=auth)
    conversation_id = conv.json()["conversation_id"]
    message = await api.post(
        f"/v1/widgets/{widget_id}/message",
        json={"conversation_id": conversation_id, "content": "hi"},
        headers=auth,
    )
    assert message.status_code == 202, message.text
    run_id = message.json()["run_id"]
    await _wait_run_status(engine, ws, run_id, "succeeded")

    resp = await api.post(f"/v1/widgets/{widget_id}/cancel", json={"run_id": run_id}, headers=auth)
    assert resp.status_code == 202, resp.text
    assert resp.json()["run_id"] == run_id
