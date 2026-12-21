"""Try a crew turn on the draft.

The try replays the turn (its message, the turns before it) on a synthetic
thread, simulated, against the draft; it is scratch work the run lists leave
out, found by the turn's `tries`.
"""

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import draft_definition_key, trigger_input_key
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}

DRAFT = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0], "params": {}}
    ],
    "connections": [],
    "nodes_in_order": ["start"],
}


class _SpyTemporal:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(self, run_fn: Any, arg: Any, *, id: str, task_queue: str) -> None:
        self.started.append({"fn": run_fn, "arg": arg, "id": id, "task_queue": task_queue})


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def spy() -> _SpyTemporal:
    return _SpyTemporal()


@pytest.fixture
async def api(
    app_engine: AsyncEngine, object_store: InMemoryObjectStore, spy: _SpyTemporal
) -> AsyncIterator[httpx.AsyncClient]:
    registry = PluginRegistry()
    registry.discover()
    app: FastAPI = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
            temporal=cast(TemporalClient, spy),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="turn-try-secret-0123456789abcdef"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        registered = await client.post(
            "/api/auth/register",
            json={
                "name": "Turn Tryer",
                "email": f"tt-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert registered.status_code == 201, registered.text
        yield client


async def _crew_conversation(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, last_status: str = "succeeded"
) -> tuple[str, str, list[str]]:
    """A crew flow with a draft and a two-turn conversation."""
    created = await api.post(
        "/api/flows",
        json={"name": f"Try crew {uuid.uuid4().hex[:6]}", "definition": DRAFT},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]
    async with admin_engine.begin() as conn:
        ws = str(
            (
                await conn.execute(
                    text(
                        "UPDATE flows SET flow_type = 'crew', draft_definition = CAST(:d AS jsonb)"
                        " WHERE id = :id RETURNING workspace_id"
                    ),
                    {"id": flow_id, "d": json.dumps(DRAFT)},
                )
            ).scalar_one()
        )
        conversation = str(uuid7())
        await conn.execute(
            text("INSERT INTO conversations (id, workspace_id, flow_id) VALUES (:id, :ws, :f)"),
            {"id": conversation, "ws": ws, "f": flow_id},
        )
        turns = []
        for n, (asked, said) in enumerate(
            [("Remember PELICAN-42.", "Noted."), ("What was it?", "PELICAN-42.")], start=1
        ):
            run_id = str(uuid7())
            await conn.execute(
                text(
                    "INSERT INTO runs (id, workspace_id, flow_id, conversation_id, status,"
                    " trigger_type, created_at)"
                    " VALUES (:id, :ws, :f, :c, CAST(:status AS run_status), 'chat',"
                    " now() - make_interval(mins => 10 - :n))"
                ),
                {
                    "id": run_id,
                    "ws": ws,
                    "f": flow_id,
                    "c": conversation,
                    "n": n,
                    "status": last_status if n == 2 else "succeeded",
                },
            )
            for seq, (event, payload) in enumerate(
                [("human_message", {"content": asked}), ("think", {"said": True, "summary": said})],
                start=1,
            ):
                await conn.execute(
                    text(
                        "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                        " VALUES (:ws, :run, :seq, :event, CAST(:payload AS jsonb))"
                    ),
                    {
                        "ws": ws,
                        "run": run_id,
                        "seq": seq,
                        "event": event,
                        "payload": json.dumps(payload),
                    },
                )
            turns.append(run_id)
    return ws, flow_id, turns


async def test_a_try_replays_the_turn_on_the_draft_and_stays_out_of_the_lists(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    spy: _SpyTemporal,
) -> None:
    ws, flow_id, (first, second) = await _crew_conversation(api, admin_engine)

    tried = await api.post(f"/api/runs/{second}/try-on-draft", headers=CSRF)
    assert tried.status_code == 202, tried.text
    new = tried.json()["run_id"]
    assert tried.json()["replay_of_run_id"] == second

    # The replay: turn 2's message with turn 1 ahead of it, on the draft.
    assert await object_store.get_json(trigger_input_key(ws, new)) == {
        "main": [
            {
                "json": {
                    "message": "What was it?",
                    "history": [
                        {"role": "user", "content": "Remember PELICAN-42."},
                        {"role": "assistant", "content": "Noted."},
                    ],
                }
            }
        ]
    }
    assert await object_store.get_json(draft_definition_key(ws, new)) == DRAFT
    [started] = spy.started
    arg = started["arg"]
    assert (arg.run_id, arg.flow_version, arg.conversation_id, arg.simulate) == (new, 0, new, True)
    assert started["id"] == f"run-{new}"

    # Found from its turn, never listed.
    tries = (await api.get(f"/api/runs/{second}/tries")).json()["items"]
    assert [t["id"] for t in tries] == [new]
    listed = (await api.get("/api/runs", params={"flow_id": flow_id, "limit": 50})).json()["items"]
    assert new not in {r["id"] for r in listed}
    assert {first, second} <= {r["id"] for r in listed}
    grouped = (await api.get("/api/runs/grouped", params={"flow_id": flow_id})).json()["items"]
    assert all(item.get("run", {}) is None or item["run"]["id"] != new for item in grouped)


async def test_a_turn_still_running_cannot_be_tried(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, spy: _SpyTemporal
) -> None:
    _, _, (_, second) = await _crew_conversation(api, admin_engine, last_status="running")
    refused = await api.post(f"/api/runs/{second}/try-on-draft", headers=CSRF)
    assert refused.status_code == 409
    assert spy.started == []
