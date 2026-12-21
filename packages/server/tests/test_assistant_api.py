"""Ask: the member's own assistant (`/api/assistant`).

Pure helpers first (handles, mentions, context lines, the generated crew), then
the real vertical: a signed-in member's assistant is created on first use as a
hidden crew flow, a topic is a conversation on it, and a message runs a turn
through the ordinary conversation routing with the roster, the `@handle` and the
page folded in by code."""

import json
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_CREW
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.ask.api import title_from
from tamtree_server.ask.crew import (
    CONTEXT_CLOSE,
    CONTEXT_OPEN,
    PageHint,
    RosterAgent,
    RosterFlow,
    build_definition,
    handle_for,
    mentioned,
    with_context,
)
from tamtree_server.ask.tools import ASK_TOOL_IDS
from tamtree_server.auth.session import AuthDeps
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_conversations import AgentRootNode, AnswerImmediatelyRunner, _stack
from .test_webhook import CSRF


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


# -- pure helpers ---------------------------------------------------------------


def test_handles_are_short_lowercase_and_unique() -> None:
    taken: set[str] = set()
    assert handle_for("Billing Specialist", taken) == "billing-specialist"
    assert handle_for("billing specialist!", taken) == "billing-specialist-2"
    assert handle_for("???", taken) == "agent"
    assert len(handle_for("x" * 90, taken)) == 40


def test_only_roster_handles_count_as_mentions() -> None:
    handles = {"research", "billing"}
    text_ = "@Research look, then @billing, @research again, @nobody, me@research.io"
    assert mentioned(text_, handles) == ["research", "billing"]


def test_context_lines_are_added_only_when_there_are_some() -> None:
    assert with_context("hi", handles=[], page=None) == "hi"
    content = with_context(
        "why did it fail?",
        handles=["research"],
        page=PageHint(path="/runs/r-1", title="Run r-1"),
    )
    body, block = content.split("\n\n", 1)
    assert body == "why did it fail?"
    assert block.startswith(CONTEXT_OPEN) and block.endswith(CONTEXT_CLOSE)
    assert "Routing: hand this to member `research`." in block
    assert "Page: the person is looking at Run r-1 (/runs/r-1)." in block


def test_titles_come_from_the_first_message() -> None:
    assert title_from("  find   the invoice ") == "find the invoice"
    long = title_from("word " * 40)
    assert len(long) == 60 and long.endswith("…")


def test_the_generated_crew_names_its_roster_and_remembers_per_member() -> None:
    assistant = SimpleNamespace(instructions="Be brief.", model_profile=None, model_tier="fast")
    definition = build_definition(
        assistant,
        [RosterAgent(id="a-1", name="Research", handle="research", description="Finds things")],
        [RosterFlow(tool_id="t-1", flow_id="f-1", name="Refund", description="Refunds")],
    )
    params = definition["nodes"][0]["params"]
    assert definition["flow_type"] == "crew"
    assert params["members"] == [
        {"name": "research", "description": "Finds things", "agent_id": "a-1"}
    ]
    assert params["member_threads"] == "persistent"
    # The flow tools, then Ask's own read-only tools.
    assert params["overrides"] == {"tool_ids": ["t-1", *ASK_TOOL_IDS]}
    assert params["model_tier"] == "fast" and "model_profile" not in params
    assert "Be brief." in params["instructions"]
    assert "- research: Finds things" in params["instructions"]
    assert "- Refund: Refunds" in params["instructions"]
    assert "ask_needs_attention" in params["instructions"]
    assert "<follow-ups>" in params["instructions"]


# -- the vertical ------------------------------------------------------------------


async def _publish_agent(admin: AsyncEngine, workspace_id: str, name: str) -> str:
    agent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO agents (id, workspace_id, name, description)"
                " VALUES (:id, :ws, :name, 'Digs into questions')"
            ),
            {"id": agent_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Research.')"
            ),
            {"id": version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


async def test_a_member_talks_to_their_assistant_in_topics(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
) -> None:
    runner = AnswerImmediatelyRunner()
    app, worker_ctx = _stack(
        temporal_env,
        registry,
        engine_role_engine,
        str(uuid.uuid4()),  # overridden per request by the session
        runner,
        auth=AuthDeps(db=app_engine, jwt_secret="assistant-test-secret-0123456789abcdef"),
    )
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Ask Tester",
                "email": f"ask-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = str(register.json()["workspace_id"])
        agent_id = await _publish_agent(admin_engine, workspace_id, "Research")

        # Created on first use, with the published agent on its roster.
        assistant = await api.get("/api/assistant")
        assert assistant.status_code == 200, assistant.text
        body = assistant.json()
        assert [a["handle"] for a in body["agents"]] == ["research"]
        assert body["agents"][0]["id"] == agent_id
        assert body["agent_ids"] is None  # "everything published"
        # The same assistant on the next call, not a second one.
        again = (await api.get("/api/assistant")).json()
        assert again["id"] == body["id"]

        # Its flow is generated, never listed with the authored ones.
        flows = (await api.get("/api/flows")).json()
        assert body["flow_id"] not in {f["id"] for f in flows["items"]}
        found = await api.get("/api/search", params={"q": "Ask assistant"})
        assert found.status_code == 200, found.text
        assert body["flow_id"] not in json.dumps(found.json())

        session = await api.post("/api/assistant/sessions", headers=CSRF)
        assert session.status_code == 201, session.text
        session_id = session.json()["id"]
        assert session.json()["title"] == "New topic"

        sent = await api.post(
            f"/api/assistant/sessions/{session_id}/message",
            json={"content": "@research find the March invoice", "page": {"path": "/runs/abc"}},
            headers=CSRF,
        )
        assert sent.status_code == 202, sent.text
        accepted = sent.json()
        assert accepted["disposition"] == "started"
        assert accepted["session"]["title"] == "@research find the March invoice"
        conversation_id = accepted["session"]["conversation_id"]
        await temporal_env.client.get_workflow_handle(
            f"conv-{conversation_id}-{accepted['run_id']}"
        ).result()

        # Code, not the model, routed the mention and named the page.
        message = runner.calls[0]["resume_value"]
        assert message.startswith("@research find the March invoice\n\n<ask-context>")
        assert "Routing: hand this to member `research`." in message
        assert "Page: the person is looking at /runs/abc." in message

        # The turn ran the generated crew: the agent as a member that remembers.
        async with admin_engine.begin() as conn:
            draft = (
                await conn.execute(
                    text("SELECT draft_definition FROM flows WHERE id = :id"),
                    {"id": body["flow_id"]},
                )
            ).scalar_one()
        params = (draft if isinstance(draft, dict) else json.loads(draft))["nodes"][0]["params"]
        assert params["members"][0]["agent_id"] == agent_id
        assert params["member_threads"] == "persistent"

        # Topics: listed newest first, renamed, closed.
        listed = (await api.get("/api/assistant/sessions")).json()
        assert [s["id"] for s in listed["items"]] == [session_id]
        assert listed["next_cursor"] is None
        renamed = await api.patch(
            f"/api/assistant/sessions/{session_id}",
            json={"title": "March invoice", "status": "closed"},
            headers=CSRF,
        )
        assert renamed.status_code == 200, renamed.text
        assert (renamed.json()["title"], renamed.json()["status"]) == ("March invoice", "closed")

        # Topics: search by title (wildcards are literal) and keyset paging.
        others = [
            (await api.post("/api/assistant/sessions", headers=CSRF)).json() for _ in range(2)
        ]
        await api.patch(
            f"/api/assistant/sessions/{others[0]['id']}", json={"title": "100% done"}, headers=CSRF
        )
        found = (await api.get("/api/assistant/sessions", params={"q": "invoice"})).json()
        assert [s["id"] for s in found["items"]] == [session_id]
        literal = (await api.get("/api/assistant/sessions", params={"q": "0%"})).json()
        assert [s["title"] for s in literal["items"]] == ["100% done"]
        none = (await api.get("/api/assistant/sessions", params={"q": "_"})).json()
        assert none["items"] == []
        first = (await api.get("/api/assistant/sessions", params={"limit": 2})).json()
        assert len(first["items"]) == 2 and first["next_cursor"]
        rest = (
            await api.get(
                "/api/assistant/sessions", params={"limit": 2, "cursor": first["next_cursor"]}
            )
        ).json()
        paged = [s["id"] for s in first["items"] + rest["items"]]
        assert sorted(paged) == sorted([session_id, *(o["id"] for o in others)])
        assert rest["next_cursor"] is None
        bad = await api.get("/api/assistant/sessions", params={"cursor": "nope"})
        assert bad.status_code == 422

        # Narrowing the roster drops the agent from the next turn's crew.
        narrowed = await api.patch("/api/assistant", json={"agent_ids": []}, headers=CSRF)
        assert narrowed.status_code == 200, narrowed.text
        assert narrowed.json()["agents"] == []
        widened = await api.patch("/api/assistant", json={"all_agents": True}, headers=CSRF)
        assert [a["handle"] for a in widened.json()["agents"]] == ["research"]

        # Somebody else's (or no) topic is a 404, never a peek.
        missing = await api.post(
            f"/api/assistant/sessions/{uuid.uuid4()}/message",
            json={"content": "hi"},
            headers=CSRF,
        )
        assert missing.status_code == 404
        bad = await api.patch(
            "/api/assistant/sessions/not-a-uuid", json={"title": "x"}, headers=CSRF
        )
        assert bad.status_code == 404


async def test_reset_ask_starts_over_and_erases_member_memory(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reset replaces delete: defaults back, every member's thread under the
    flow erased, topics kept unless asked, the flow and its runs untouched."""
    import dataclasses

    from tamtree_server.ask import api as ask_api

    app, worker_ctx = _stack(
        temporal_env,
        registry,
        engine_role_engine,
        str(uuid.uuid4()),
        AnswerImmediatelyRunner(),
        auth=AuthDeps(db=app_engine, jwt_secret="assistant-reset-secret-0123456789abcdef"),
    )
    # The API as production runs it: `tamtree_app` (the worker keeps its role).
    app.state.v1 = dataclasses.replace(
        app.state.v1, db=app_engine, temporal_system=temporal_env.client
    )
    started: list[str] = []
    real_erase = ask_api._erase_threads

    async def recording_erase(deps: Any, workspace_id: str, prefixes: list[str]) -> None:
        started.append(prefixes[0])
        await real_erase(deps, workspace_id, prefixes)

    monkeypatch.setattr(ask_api, "_erase_threads", recording_erase)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Reset Tester",
                "email": f"reset-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        patched = await api.patch(
            "/api/assistant", json={"instructions": "Be terse.", "agent_ids": []}, headers=CSRF
        )
        flow_id = patched.json()["flow_id"]
        session = (await api.post("/api/assistant/sessions", headers=CSRF)).json()
        sent = await api.post(
            f"/api/assistant/sessions/{session['id']}/message",
            json={"content": "hello"},
            headers=CSRF,
        )
        run_id = sent.json()["run_id"]
        await temporal_env.client.get_workflow_handle(
            f"conv-{session['conversation_id']}-{run_id}"
        ).result()

        # A live turn holds the reset off.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE conversations SET current_workflow_id = 'busy' WHERE id = :id"),
                {"id": session["conversation_id"]},
            )
        busy = await api.post("/api/assistant/reset", json={}, headers=CSRF)
        assert busy.status_code == 409, busy.text
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE conversations SET current_workflow_id = NULL WHERE id = :id"),
                {"id": session["conversation_id"]},
            )

        # Settings back to the defaults; topics kept; members' threads erased.
        reset = await api.post("/api/assistant/reset", json={}, headers=CSRF)
        assert reset.status_code == 200, reset.text
        body = reset.json()
        assert body["topics_deleted"] == 0
        assert body["assistant"]["instructions"] == ""
        assert body["assistant"]["agent_ids"] is None
        assert body["assistant"]["flow_id"] == flow_id  # same flow: runs keep theirs
        assert started == [flow_id]
        topics = (await api.get("/api/assistant/sessions")).json()["items"]
        assert [t["id"] for t in topics] == [session["id"]]

        # With topics: they and their conversations go, the runs stay.
        cleared = await api.post("/api/assistant/reset", json={"clear_topics": True}, headers=CSRF)
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["topics_deleted"] == 1
        assert (await api.get("/api/assistant/sessions")).json()["items"] == []
        assert started == [flow_id, flow_id]
        async with admin_engine.begin() as conn:
            gone = (
                await conn.execute(
                    text("SELECT count(*) FROM conversations WHERE id = :id"),
                    {"id": session["conversation_id"]},
                )
            ).scalar_one()
            run = (
                await conn.execute(
                    text("SELECT flow_id, conversation_id FROM runs WHERE id = :id"),
                    {"id": run_id},
                )
            ).one()
        assert gone == 0
        assert str(run.flow_id) == flow_id and run.conversation_id is None


async def test_readiness_says_why_ask_cannot_answer_and_what_would_work(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
) -> None:
    """Asked when Ask opens: no model, a Bedrock model with no key, a model the
    provider refused on the last turn, a broken moderation judge; and the chat
    models that would work, one of which Ask can pin for itself."""
    app, _ = _stack(
        temporal_env,
        registry,
        engine_role_engine,
        str(uuid.uuid4()),
        AnswerImmediatelyRunner(),
        auth=AuthDeps(db=app_engine, jwt_secret="assistant-ready-secret-0123456789abcdef"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as api:
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Ready Tester",
                "email": f"ready-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        ws = str(register.json()["workspace_id"])

        async def sql(statement: str, **params: Any) -> None:
            async with admin_engine.begin() as conn:
                await conn.execute(text(statement), {"ws": ws, **params})

        async def ready() -> dict[str, Any]:
            response = await api.get("/api/assistant/readiness")
            assert response.status_code == 200, response.text
            body: dict[str, Any] = response.json()
            return body

        await sql("DELETE FROM model_profiles WHERE workspace_id = :ws")
        first = await ready()
        assert first["ready"] is False and first["chat"]["status"] == "no_model"
        assert first["moderation"]["status"] == "off"

        # The production case: the default is Bedrock with no key of its own.
        await sql(
            "INSERT INTO model_profiles (workspace_id, name, provider, model, is_default)"
            " VALUES (:ws, 'Bedrock_Haiku', 'bedrock', 'anthropic.claude-haiku', true)"
        )
        cred = str(uuid.uuid4())
        await sql(
            "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
            " VALUES (:id, :ws, 'router key', 'api_key', '\\x00')",
            id=cred,
        )
        await sql(
            "INSERT INTO model_profiles (workspace_id, name, provider, model, credential_id)"
            " VALUES (:ws, 'Router', 'openrouter', 'some/model', :cred)",
            cred=cred,
        )
        await sql(
            "UPDATE workspaces SET settings = settings ||"
            ' \'{"guardrail_model_profile": "Bedrock_Haiku"}\'::jsonb WHERE id = :ws'
        )
        broken = await ready()
        assert broken["chat"]["status"] == "missing_credential"
        assert broken["chat"]["profile"] == "Bedrock_Haiku"
        assert [c["name"] for c in broken["choices"]] == ["Router"]
        assert broken["moderation"]["status"] == "missing_credential"
        assert "skipped" in broken["moderation"]["message"]

        # One click: Ask pins the working model for itself.
        picked = await api.patch("/api/assistant", json={"model_profile": "Router"}, headers=CSRF)
        assert picked.status_code == 200, picked.text
        fine = await ready()
        assert fine["ready"] is True and fine["chat"] == {
            "status": "ok",
            "profile": "Router",
            "message": None,
        }
        assert fine["choices"] == []

        # A refusal only a call can see: the last turn failed on the model.
        flow_id = picked.json()["flow_id"]
        await sql(
            "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type,"
            " error) VALUES (:id, :ws, :flow, 0, 'failed', 'chat', CAST(:error AS jsonb))",
            id=str(uuid.uuid4()),
            flow=flow_id,
            error=json.dumps(
                {"code": "workflow.model_request_rejected", "message": "Bedrock said no"}
            ),
        )
        failing = await ready()
        assert failing["chat"]["status"] == "failing"
        assert failing["chat"]["message"] == "Bedrock said no"
        # Editing the profile clears it: the failure is older than the fix.
        await sql(
            "UPDATE model_profiles SET updated_at = now() + interval '1 second'"
            " WHERE workspace_id = :ws AND name = 'Router'"
        )
        assert (await ready())["ready"] is True

        # Pinned to a profile that was deleted.
        await sql("DELETE FROM model_profiles WHERE workspace_id = :ws AND name = 'Router'")
        gone = await ready()
        assert gone["chat"]["status"] == "missing_profile"
        assert gone["chat"]["profile"] == "Router"
