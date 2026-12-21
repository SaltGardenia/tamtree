"""Acceptance: conversation routing implemented exactly —
the row lock serializes racing messages onto one workflow, a stale
pointer falls through to a fresh workflow, and `finalize_conversation`
clears the pointer at workflow end. Real vertical: API -> Postgres ->
Temporal (time-skipping) -> tq-crew worker with a scripted SegmentRunner
behind the harness seam."""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_CREW, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.api.enums.v1 import EventType
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_webhook import CSRF


class AgentRootNode:
    """Registry stand-in for the crew's Agent root (kind ai_root). Registered
    under the real `tamtree.agent` type so crew validation recognizes it
    as the lead."""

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


def _crew_definition(agent_id: str | None = None) -> dict[str, Any]:
    """A one-lead crew. Publish wants the lead's agent; a draft may
    still leave it unset."""
    params: dict[str, Any] = {"agent_id": agent_id} if agent_id else {}
    return {
        "flow_type": "crew",
        "nodes": [
            {"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": params}
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


CREW_DEFINITION: dict[str, Any] = _crew_definition()


class ParkThenAnswerRunner:
    """SegmentRunner double: each run's first segment parks on
    awaiting_human; the resumed segment finishes. `calls` records every
    `resume_value` so tests can assert which message reached which
    segment."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._seen_runs: set[str] = set()

    async def run_segment(
        self, segment: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        heartbeat()
        self.calls.append(segment)
        run_id = str(segment["run"]["run_id"])
        if run_id not in self._seen_runs:
            self._seen_runs.add(run_id)
            return {"kind": "awaiting_human", "turns_used": 1, "prompt": "Waiting for you."}
        return {
            "kind": "final_answer",
            "turns_used": 1,
            "answer": f"echo:{segment['resume_value']}",
        }


class HoldFirstSegmentRunner:
    """SegmentRunner double for a message sent mid-turn: the first run's
    first segment holds until `release` is set (heartbeating), so a test can
    send a message while the crew is busy. It then answers, or with
    `park=True` asks a question. Every later segment echoes what it resumed
    with."""

    def __init__(self, *, park: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self._park = park
        self._held = False

    async def run_segment(
        self, segment: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        self.calls.append(segment)
        if not self._held:
            self._held = True
            self.entered.set()
            while not self.release.is_set():
                heartbeat()
                await asyncio.sleep(0.02)
            if self._park:
                return {"kind": "awaiting_human", "turns_used": 1, "prompt": "Which order?"}
        heartbeat()
        return {
            "kind": "final_answer",
            "turns_used": 1,
            "answer": f"echo:{segment['resume_value']}",
        }


class AnswerImmediatelyRunner:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run_segment(
        self, segment: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        heartbeat()
        self.calls.append(segment)
        return {"kind": "final_answer", "turns_used": 1, "answer": "done"}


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
            {"id": ws_id, "slug": f"conv-{ws_id[:8]}"},
        )
    return ws_id


@pytest.fixture
async def lead_agent(admin_engine: AsyncEngine, workspace_id: str) -> str:
    """The crew lead's agent, published in this workspace (Publish
    refuses a lead without one). The runner here is a double, so its
    content is never read."""
    agent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Lead')"),
            {"id": agent_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Lead.')"
            ),
            {"id": version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


def _stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    db: AsyncEngine,
    workspace_id: str,
    runner: Any,
    *,
    auth: AuthDeps | None = None,
) -> tuple[FastAPI, RuntimeContext]:
    # Shared between the API and the worker, not one each — a draft
    # fallback snapshots into the object store from the API side and the
    # worker's `CrewActivities._definition` must read the very same one.
    store = InMemoryObjectStore()
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=store,
        flows=PostgresFlowProvider(db),
        runs=PostgresRunStore(db),
        crew=runner,
    )
    app = create_app(
        V1Deps(
            db=db,
            registry=registry,
            workspace_id=workspace_id,
            temporal=temporal_env.client,
            object_store=store,
        ),
        auth=auth,
    )
    return app, worker_ctx


async def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _create_crew_conversation(
    api: httpx.AsyncClient, lead_agent: str, *, simulate_untrusted: bool = False
) -> str:
    flow = await api.post(
        "/v1/flows", json={"name": "crew", "definition": _crew_definition(lead_agent)}
    )
    assert flow.status_code == 201, flow.text
    assert flow.json()["task_queue"] == TQ_CREW  # Crew default routing
    conversation = await api.post(
        "/v1/conversations",
        json={"flow_id": flow.json()["id"], "simulate_untrusted": simulate_untrusted},
    )
    assert conversation.status_code == 201, conversation.text
    body: dict[str, Any] = conversation.json()
    assert body["current_workflow_id"] is None
    return str(body["id"])


async def _pointer(db: AsyncEngine, workspace_id: str, conversation_id: str) -> str | None:
    async with db.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT current_workflow_id FROM conversations WHERE id = :id"),
                {"id": conversation_id},
            )
        ).first()
    assert row is not None
    pointer: str | None = row.current_workflow_id
    return pointer


async def _await_pointer_cleared(db: AsyncEngine, workspace_id: str, conversation_id: str) -> None:
    for _ in range(200):
        if await _pointer(db, workspace_id, conversation_id) is None:
            return
        await asyncio.sleep(0.05)
    raise AssertionError("finalize_conversation never cleared current_workflow_id")


async def _await_pointer(
    db: AsyncEngine, workspace_id: str, conversation_id: str, workflow_id: str
) -> None:
    for _ in range(200):
        if await _pointer(db, workspace_id, conversation_id) == workflow_id:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"the conversation never moved on to {workflow_id}")


async def _messages(db: AsyncEngine, workspace_id: str, conversation_id: str) -> list[Any]:
    """The conversation's `conversation_messages` rows, oldest first."""
    async with db.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT payload->>'content' AS content, status, disposition,"
                        " CAST(run_id AS text) AS run_id FROM conversation_messages"
                        " WHERE conversation_id = :c ORDER BY seq"
                    ),
                    {"c": conversation_id},
                )
            ).all()
        )


async def _run_status(db: AsyncEngine, workspace_id: str, run_id: str) -> str:
    async with db.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        status = (
            await conn.execute(text("SELECT status FROM runs WHERE id = :id"), {"id": run_id})
        ).scalar_one()
    return str(status)


async def _await_parked(handle: Any) -> None:
    """Until the crew is in its wait, so `send_human_input` will be accepted:
    the park activity completed *and* the workflow task that applied it
    finished. "No activity in flight" alone is also true between the segment
    and the park, while the crew is still busy."""
    for _ in range(1500):
        events = [event async for event in handle.fetch_history_events()]
        kinds = [EventType.Name(event.event_type) for event in events]
        scheduled = [
            event.activity_task_scheduled_event_attributes.activity_type.name
            for event in events
            if kinds[events.index(event)] == "EVENT_TYPE_ACTIVITY_TASK_SCHEDULED"
        ]
        last = {kind: at for at, kind in enumerate(kinds)}
        if (
            "park_crew_for_human" in scheduled
            and kinds.count("EVENT_TYPE_ACTIVITY_TASK_COMPLETED") == len(scheduled)
            # The task that applied the park's result has finished; what it
            # recorded after (the wait's timer) comes later in the history.
            and last.get("EVENT_TYPE_WORKFLOW_TASK_COMPLETED", -1)
            > last["EVENT_TYPE_ACTIVITY_TASK_COMPLETED"]
        ):
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the crew never parked")


async def test_message_starts_workflow_and_finalize_clears_pointer(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """First message -> 202 {run_id}, pointer set to conv-{cid}-{run_id};
    the run completes and `finalize_conversation` clears the pointer."""
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        response = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "hello"}
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        workflow_id = f"conv-{conversation_id}-{run_id}"

        await temporal_env.client.get_workflow_handle(workflow_id).result()
        await _await_pointer_cleared(engine_role_engine, workspace_id, conversation_id)
        # The first segment saw the message as the thread's opening input.
        assert runner.calls[0]["resume_value"] == "hello"
        assert runner.calls[0]["thread_id"] == conversation_id


async def test_concurrent_messages_serialize_onto_one_workflow(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """The race test: two racing messages -> the row lock serializes
    them; exactly one workflow starts. The loser reaches it either way: as
    the reply to its park (accepted, or claimed from the queue when it came
    mid-segment), never as a turn of its own."""
    runner = ParkThenAnswerRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        first, second = await asyncio.gather(
            api.post(f"/v1/conversations/{conversation_id}/message", json={"content": "msg-a"}),
            api.post(f"/v1/conversations/{conversation_id}/message", json={"content": "msg-b"}),
        )
        assert first.status_code == 202 and second.status_code == 202
        messages = await _messages(engine_role_engine, workspace_id, conversation_id)
        run_id = next(m.run_id for m in messages if m.disposition == "started")

        output = await temporal_env.client.get_workflow_handle(
            f"conv-{conversation_id}-{run_id}"
        ).result()
        assert output["status"] == "succeeded"
        # Serialized: both messages answered by ONE workflow. The starter's
        # message opened the thread; the loser's resumed it.
        resumes = [call["resume_value"] for call in runner.calls]
        assert sorted(resumes) == ["msg-a", "msg-b"]
        messages = await _messages(engine_role_engine, workspace_id, conversation_id)
        assert [(m.status, m.run_id) for m in messages] == [("delivered", run_id)] * 2


async def test_stale_pointer_falls_through_to_a_new_workflow(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """The message-vs-completion race: the pointer names a workflow Temporal
    no longer knows -> NotFound on signal -> fall through to a fresh
    workflow and re-point the conversation."""
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        stale = f"conv-{conversation_id}-{uuid.uuid4()}"
        async with engine_role_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            await conn.execute(
                text("UPDATE conversations SET current_workflow_id = :wf WHERE id = :id"),
                {"wf": stale, "id": conversation_id},
            )
        response = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "still there?"}
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        pointer = await _pointer(engine_role_engine, workspace_id, conversation_id)
        assert pointer == f"conv-{conversation_id}-{run_id}"
        assert pointer != stale  # re-pointed to the NEW workflow
        await temporal_env.client.get_workflow_handle(pointer).result()
        await _await_pointer_cleared(engine_role_engine, workspace_id, conversation_id)


async def test_second_conversation_burst_reuses_the_thread(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """Scenario 2: after the first workflow ends and the pointer is
    cleared, the next message starts a NEW workflow bound to the SAME
    thread_id (the conversation id)."""
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        first = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "burst one"}
        )
        run_1 = first.json()["run_id"]
        await temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_1}").result()
        await _await_pointer_cleared(engine_role_engine, workspace_id, conversation_id)

        second = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "burst two"}
        )
        run_2 = second.json()["run_id"]
        assert run_2 != run_1
        await temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_2}").result()
        assert [call["thread_id"] for call in runner.calls] == [conversation_id, conversation_id]
        assert runner.calls[1]["resume_value"] == "burst two"


async def test_conversation_requires_a_crew_flow(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
) -> None:
    app, _ = _stack(temporal_env, registry, engine_role_engine, workspace_id, None)
    pipeline = {
        "flow_type": "pipeline",
        "nodes": [{"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]}],
        "connections": [],
        "nodes_in_order": ["start"],
    }
    async with await _client(app) as api:
        flow = await api.post("/v1/flows", json={"name": "pipe", "definition": pipeline})
        response = await api.post("/v1/conversations", json={"flow_id": flow.json()["id"]})
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "conflict"
        missing = await api.post(
            f"/v1/conversations/{uuid.uuid4()}/message", json={"content": "hi"}
        )
        assert missing.status_code == 404


async def test_decision_message_reaches_the_parked_workflow(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """API surface: a message carrying an approval decision rides the
    same signal path and resumes the parked workflow with the
    decision payload, not plain text."""
    runner = ParkThenAnswerRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        first = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "deploy it"}
        )
        run_id = first.json()["run_id"]
        decision = await api.post(
            f"/v1/conversations/{conversation_id}/message",
            json={"decision": "approve"},
        )
        assert decision.status_code == 202
        await temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_id}").result()
        assert runner.calls[1]["resume_value"] == {"decision": "approve"}
        # Answered by the parked run, not restarted as a turn of its own.
        messages = await _messages(engine_role_engine, workspace_id, conversation_id)
        assert [(m.status, m.run_id) for m in messages] == [("delivered", run_id)] * 2


async def test_simulate_untrusted_conversation_runs_on_the_untrusted_channel(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """`simulate_untrusted` binds the thread to a synthetic end
    user so its run counts as untrusted-channel — the mechanism that
    lets the editor test chat exercise the approval gate. A default
    conversation stays trusted."""
    runner = ParkThenAnswerRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent, simulate_untrusted=True)
        first = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "refund it"}
        )
        assert first.status_code == 202
        for _ in range(200):
            if runner.calls:
                break
            await asyncio.sleep(0.05)
        assert runner.calls, "the parked segment never ran"
        assert runner.calls[0]["run"]["untrusted_channel"] is True
        async with engine_role_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            preview_untrusted = (
                await conn.execute(
                    text("SELECT preview_untrusted FROM conversations WHERE id = :id"),
                    {"id": conversation_id},
                )
            ).scalar_one()
        assert preview_untrusted is True


async def test_studio_test_chat_falls_back_to_the_draft_when_unpublished(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
) -> None:
    """Studio's Test chat can exercise a crew that has never
    been published — the same `flow_version = 0` draft-run escape hatch the
    pipeline editor's draft test-run already has, which
    `CrewActivities._definition` (packages/engine/tamtree_engine/activities/
    crew.py) already knew how to read. Scoped to a real studio session
    (`surface == "studio"`, computed from the session cookie's `user:`
    principal) — the companion test below shows a `/v1` API-key caller on
    the same unpublished flow still gets the 409."""
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(
        temporal_env,
        registry,
        engine_role_engine,
        str(uuid.uuid4()),  # overridden per-request by the session
        runner,
        auth=AuthDeps(db=app_engine, jwt_secret="conv-draft-chat-test-secret-0123456789ab"),
    )
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Draft Chat Tester",
                "email": f"draft-chat-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text

        created = await api.post(
            "/api/flows",
            json={"name": "Draft crew", "flow_type": "crew", "definition": CREW_DEFINITION},
            headers=CSRF,
        )
        assert created.status_code == 201, created.text
        flow_id = created.json()["id"]
        assert created.json()["published_version"] == 0  # never published — draft only

        conversation = await api.post("/api/conversations", json={"flow_id": flow_id}, headers=CSRF)
        assert conversation.status_code == 201, conversation.text
        conversation_id = conversation.json()["id"]

        response = await api.post(
            f"/api/conversations/{conversation_id}/message",
            json={"content": "hello"},
            headers=CSRF,
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        workflow_id = f"conv-{conversation_id}-{run_id}"

        await temporal_env.client.get_workflow_handle(workflow_id).result()
        assert runner.calls[0]["resume_value"] == "hello"


async def test_studio_test_chat_runs_the_draft_even_once_published(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
) -> None:
    """Try-it tests what the editor shows. Once a crew was published, studio's
    chat used to run the published snapshot, so every later draft edit (an
    unpinned lead following its agent's newer version, say) was invisible to
    it. A studio turn runs the draft (`flow_version = 0`) whether or not a
    published version exists; `/v1` and widget traffic keep the published one."""
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(
        temporal_env,
        registry,
        engine_role_engine,
        str(uuid.uuid4()),  # overridden per-request by the session
        runner,
        auth=AuthDeps(db=app_engine, jwt_secret="conv-draft-chat-test-secret-0123456789ab"),
    )
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Draft Chat Tester",
                "email": f"draft-chat-pub-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text

        created = await api.post(
            "/api/flows",
            json={"name": "Published crew", "flow_type": "crew", "definition": CREW_DEFINITION},
            headers=CSRF,
        )
        assert created.status_code == 201, created.text
        flow_id = created.json()["id"]
        # Seed the published version directly: Publish validates the lead
        # agent, which this fixture's `agent_id` doesn't name in a fresh workspace.
        workspace_id = (await api.get("/api/auth/me")).json()["workspace_id"]
        async with engine_role_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            version_id = str(uuid.uuid4())
            await conn.execute(
                text(
                    "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition)"
                    " VALUES (:id, :ws, :flow, 1, CAST(:definition AS jsonb))"
                ),
                {
                    "id": version_id,
                    "ws": workspace_id,
                    "flow": flow_id,
                    "definition": json.dumps(CREW_DEFINITION),
                },
            )
            await conn.execute(
                text("UPDATE flows SET active_version_id = :v WHERE id = :id"),
                {"v": version_id, "id": flow_id},
            )
        edited = json.loads(json.dumps(CREW_DEFINITION))
        edited["nodes"][0]["note"] = "edited after publish"
        updated = await api.put(f"/api/flows/{flow_id}", json={"definition": edited}, headers=CSRF)
        assert updated.status_code == 200, updated.text

        conversation = await api.post("/api/conversations", json={"flow_id": flow_id}, headers=CSRF)
        assert conversation.status_code == 201, conversation.text
        conversation_id = conversation.json()["id"]

        response = await api.post(
            f"/api/conversations/{conversation_id}/message",
            json={"content": "hello"},
            headers=CSRF,
        )
        assert response.status_code == 202, response.text
        run_id = response.json()["run_id"]
        workflow_id = f"conv-{conversation_id}-{run_id}"

        await temporal_env.client.get_workflow_handle(workflow_id).result()
        run = (await api.get(f"/api/runs/{run_id}")).json()
        assert run["flow_version"] == 0  # the draft, not published version 1


async def test_v1_conversation_still_requires_a_published_crew(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
) -> None:
    """The draft fallback above is scoped to `surface == 'studio'` only — a
    `/v1` API-key caller (and, by the same code path, a widget visitor) must
    still target a published crew. Untested draft behaviour must never run in
    response to traffic the builder isn't watching."""
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    flow_id = str(uuid.uuid4())
    async with engine_role_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type, task_queue,"
                " draft_definition)"
                " VALUES (:id, :ws, 'Draft crew', 'crew', :tq, CAST(:definition AS jsonb))"
            ),
            {
                "id": flow_id,
                "ws": workspace_id,
                "tq": TQ_CREW,
                "definition": json.dumps(CREW_DEFINITION),
            },
        )
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation = await api.post(
            "/v1/conversations", json={"flow_id": flow_id, "simulate_untrusted": False}
        )
        assert conversation.status_code == 201, conversation.text
        conversation_id = conversation.json()["id"]

        response = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "hello"}
        )
        assert response.status_code == 409, response.text
        assert "no published version" in response.json()["error"]["message"]


async def test_a_message_sent_mid_turn_becomes_the_next_turn(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """Chat midturn message, the bug Phase B exists for: a message sent
    while the crew is answering the last one used to vanish. It waits behind
    the turn under its own run, and the turn's ending starts it."""
    runner = HoldFirstSegmentRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        first = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "first"}
        )
        run_1 = first.json()["run_id"]
        await asyncio.wait_for(runner.entered.wait(), timeout=10)

        second = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "second"}
        )
        assert second.status_code == 202, second.text
        run_2 = second.json()["run_id"]
        assert run_2 != run_1  # its own run, not the busy turn's
        # The caller is told, and can match the message by its id.
        assert first.json()["disposition"] == "started"
        assert second.json()["disposition"] == "queued"
        assert second.json()["message_id"] != first.json()["message_id"]
        assert await _run_status(engine_role_engine, workspace_id, run_2) == "queued"
        waiting = (await _messages(engine_role_engine, workspace_id, conversation_id))[1]
        assert (waiting.status, waiting.disposition) == ("pending", "queued")

        runner.release.set()
        await temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_1}").result()
        await _await_pointer(
            engine_role_engine, workspace_id, conversation_id, f"conv-{conversation_id}-{run_2}"
        )
        output = await temporal_env.client.get_workflow_handle(
            f"conv-{conversation_id}-{run_2}"
        ).result()
        assert output["status"] == "succeeded"
        assert output["answer"] == "echo:second"
        await _await_pointer_cleared(engine_role_engine, workspace_id, conversation_id)
        messages = await _messages(engine_role_engine, workspace_id, conversation_id)
        assert [(m.content, m.status, m.run_id) for m in messages] == [
            ("first", "delivered", run_1),
            ("second", "delivered", run_2),
        ]


async def test_a_waiting_message_answers_the_question_the_crew_parks_on(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """The crew finishes its segment by asking a question while a message
    is already waiting. That message is the answer — as a mid-turn message
    always was — and the queued run holding its place is cancelled."""
    runner = HoldFirstSegmentRunner(park=True)
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        first = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "refund me"}
        )
        run_1 = first.json()["run_id"]
        await asyncio.wait_for(runner.entered.wait(), timeout=10)
        second = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "ORD-42"}
        )
        run_2 = second.json()["run_id"]

        runner.release.set()
        output = await temporal_env.client.get_workflow_handle(
            f"conv-{conversation_id}-{run_1}"
        ).result()
        assert output["answer"] == "echo:ORD-42"
        assert await _run_status(engine_role_engine, workspace_id, run_2) == "cancelled"
        await _await_pointer_cleared(engine_role_engine, workspace_id, conversation_id)
        messages = await _messages(engine_role_engine, workspace_id, conversation_id)
        assert [(m.status, m.run_id) for m in messages] == [("delivered", run_1)] * 2


async def test_a_parked_crew_takes_the_message_as_the_update(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """A crew waiting on a person accepts `send_human_input`; the reply
    answers the running turn and is marked delivered to it."""
    runner = ParkThenAnswerRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        first = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "refund me"}
        )
        run_id = first.json()["run_id"]
        handle = temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_id}")
        await _await_parked(handle)

        reply = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "ORD-42"}
        )
        assert reply.json()["run_id"] == run_id
        assert reply.json()["disposition"] == "resumed"
        output = await handle.result()
        assert output["answer"] == "echo:ORD-42"
        messages = await _messages(engine_role_engine, workspace_id, conversation_id)
        assert [(m.disposition, m.status, m.run_id) for m in messages] == [
            ("started", "delivered", run_id),
            ("resumed", "delivered", run_id),
        ]


async def test_a_queued_turn_can_be_cancelled_before_it_starts(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """Stop on a turn still waiting in the queue — it has no workflow —
    takes it and its message out; the running turn then has nothing to start."""
    runner = HoldFirstSegmentRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        first = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "first"}
        )
        run_1 = first.json()["run_id"]
        await asyncio.wait_for(runner.entered.wait(), timeout=10)
        second = await api.post(
            f"/v1/conversations/{conversation_id}/message", json={"content": "never mind"}
        )
        run_2 = second.json()["run_id"]

        cancelled = await api.post(f"/v1/runs/{run_2}/cancel")
        assert cancelled.status_code == 202, cancelled.text
        assert await _run_status(engine_role_engine, workspace_id, run_2) == "cancelled"

        runner.release.set()
        await temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_1}").result()
        await _await_pointer_cleared(engine_role_engine, workspace_id, conversation_id)
        messages = await _messages(engine_role_engine, workspace_id, conversation_id)
        assert [(m.status, m.run_id) for m in messages] == [
            ("delivered", run_1),
            ("cancelled", run_2),
        ]


async def test_a_retried_message_is_one_turn(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    workspace_id: str,
    lead_agent: str,
) -> None:
    """A client that retries after a network error sends the same
    `client_message_id` and gets the first answer back — not a second turn."""
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(temporal_env, registry, engine_role_engine, workspace_id, runner)
    async with (
        await _client(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        conversation_id = await _create_crew_conversation(api, lead_agent)
        body = {"content": "hello", "client_message_id": "tab-1:1"}
        first = await api.post(f"/v1/conversations/{conversation_id}/message", json=body)
        again = await api.post(f"/v1/conversations/{conversation_id}/message", json=body)

        assert first.status_code == again.status_code == 202
        assert again.json() == first.json()
        run_id = first.json()["run_id"]
        await temporal_env.client.get_workflow_handle(f"conv-{conversation_id}-{run_id}").result()
        assert len(runner.calls) == 1
        assert len(await _messages(engine_role_engine, workspace_id, conversation_id)) == 1
