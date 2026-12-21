"""`GET /api/runs/{id}/approval-attachments/{binary_id}`.

The route serves the bytes an approval gate put in front of its reviewer —
and nothing else. The tests that matter are the refusals: a binary that exists
but the gate never listed, another workspace's run, and a stored event whose
key points outside the caller's workspace are all 404s, because a route that
serves "any binary the run touched" would be a way to read arbitrary run data.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
VIDEO = b"\x00\x00\x00\x18ftypmp42 draft render bytes"


@pytest.fixture
def store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, store: InMemoryObjectStore) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="approval-attach-secret-0123456789"),
    )


async def _client(app: FastAPI) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Reviewer",
            "email": f"review-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _client(ws_app)
    yield client
    await client.aclose()


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"e-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )


async def _parked_run(
    admin_engine: AsyncEngine, workspace_id: str, attachments: list[dict[str, Any]]
) -> str:
    flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4())
    event = {
        "event": "awaiting_human",
        "kind": "approval",
        "prompt": "Approve this short?",
        "payload": {
            "node_id": "review",
            "step_id": "review",
            "subject": "digest 3f9a1c",
            "attachments": attachments,
        },
    }
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": flow_id, "ws": workspace_id, "name": f"short-{flow_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type) VALUES (:id, :ws, :flow, 1, 'awaiting_human', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                " VALUES (:ws, :run_id, 1, 'awaiting_human', CAST(:payload AS jsonb))"
            ),
            {"ws": workspace_id, "run_id": run_id, "payload": json.dumps(event)},
        )
    return run_id


def _entry(workspace_id: str, binary_id: str = "bin_draft") -> dict[str, Any]:
    return {
        "binary_id": binary_id,
        "attachment": "video",
        "item_index": 0,
        "mime_type": "video/mp4",
        "size_bytes": len(VIDEO),
        "file_name": "output.mp4",
        "storage_key": f"ws/{workspace_id}/binary/{binary_id}",
    }


async def test_a_listed_attachment_is_served_as_a_download(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, store: InMemoryObjectStore
) -> None:
    workspace_id = await _workspace_id(api, admin_engine)
    entry = _entry(workspace_id)
    await store.put_bytes(entry["storage_key"], VIDEO)
    run_id = await _parked_run(admin_engine, workspace_id, [entry])

    resp = await api.get(f"/api/runs/{run_id}/approval-attachments/bin_draft")

    assert resp.status_code == 200, resp.text
    assert resp.content == VIDEO
    assert resp.headers["content-type"].startswith("video/mp4")
    # A navigation downloads; a <video> element plays it regardless.
    assert resp.headers["content-disposition"].startswith("attachment;")
    assert "output.mp4" in resp.headers["content-disposition"]


async def test_a_binary_the_gate_did_not_list_is_404_even_when_it_exists(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, store: InMemoryObjectStore
) -> None:
    workspace_id = await _workspace_id(api, admin_engine)
    await store.put_bytes(f"ws/{workspace_id}/binary/bin_clip", b"a source clip")
    run_id = await _parked_run(admin_engine, workspace_id, [_entry(workspace_id)])

    resp = await api.get(f"/api/runs/{run_id}/approval-attachments/bin_clip")

    assert resp.status_code == 404


async def test_a_listed_key_outside_the_workspace_is_refused(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, store: InMemoryObjectStore
) -> None:
    """Defence in depth: even a stored event naming another workspace's key
    cannot be turned into a read of it."""
    workspace_id = await _workspace_id(api, admin_engine)
    foreign = {**_entry(workspace_id), "storage_key": "ws/someone-else/binary/bin_draft"}
    await store.put_bytes(foreign["storage_key"], b"not yours")
    run_id = await _parked_run(admin_engine, workspace_id, [foreign])

    resp = await api.get(f"/api/runs/{run_id}/approval-attachments/bin_draft")

    assert resp.status_code == 404


async def test_another_workspaces_run_is_404(
    api: httpx.AsyncClient,
    ws_app: FastAPI,
    admin_engine: AsyncEngine,
    store: InMemoryObjectStore,
) -> None:
    workspace_id = await _workspace_id(api, admin_engine)
    entry = _entry(workspace_id)
    await store.put_bytes(entry["storage_key"], VIDEO)
    run_id = await _parked_run(admin_engine, workspace_id, [entry])

    stranger = await _client(ws_app)
    try:
        resp = await stranger.get(f"/api/runs/{run_id}/approval-attachments/bin_draft")
    finally:
        await stranger.aclose()

    assert resp.status_code == 404
