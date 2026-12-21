"""GDPR erase API tests — the full synchronous fan-out as the
`tamtree_app` role (proving migration 0022's DELETE grants): runs (+ cascaded
run_steps), conversations, object-store payloads, scope=user memories, named KB
documents (+ cascaded chunks), identity rows, and the end_users row itself —
while a bystander subject in the same workspace stays fully intact. Thread
dispatch is reported honestly (`thread_erase_dispatched=False` without a system
Temporal client); the workflow slice is covered in packages/engine."""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore, step_output_key
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.vectorstore import Chunk
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import (
    InMemoryVectorStore,
    current_memory_store,
    install_memory_store,
    memory_chunks,
    memory_kb_columns,
)

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(app_engine: AsyncEngine, object_store: InMemoryObjectStore) -> FastAPI:
    # The pgvector memory store + vector adapter run on the SAME app-role
    # engine as the API (as in prod boot) — the erase exercises their RLS
    # paths as tamtree_app.
    from tamtree_server.agents.pgvector_memory import configure as configure_pgvector_memory

    configure_pgvector_memory(engine=app_engine)
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p6-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Privacy Tester",
            "email": f"privacy-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app)
    yield client
    await client.aclose()


async def _resolve_end_user(api: httpx.AsyncClient, external_id: str) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": external_id},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _workspace_of(admin_engine: AsyncEngine, end_user_id: str) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": end_user_id},
                )
            ).scalar_one()
        )


async def _seed_subject(
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    workspace_id: str,
    end_user_id: str,
) -> dict[str, str]:
    """One subject's full footprint: a conversation, a run (+ step) on it,
    object-store payloads under the run prefix, a scope=user memory, and a KB
    document with one chunk."""
    ids = {
        "flow": str(uuid7()),
        "conversation": str(uuid7()),
        "run": str(uuid7()),
        "kb": str(uuid7()),
        "doc": str(uuid7()),
        "asset": str(uuid7()),
    }
    # The KB names a store, and the chunk lives only there.
    backing = await memory_kb_columns(admin_engine, workspace_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'crew')"
            ),
            {"id": ids["flow"], "ws": workspace_id, "name": f"privacy-flow-{ids['flow'][-12:]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO conversations (id, workspace_id, flow_id, end_user_id)"
                " VALUES (:id, :ws, :flow, :eu)"
            ),
            {"id": ids["conversation"], "ws": workspace_id, "flow": ids["flow"], "eu": end_user_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, conversation_id, status,"
                " trigger_type) VALUES (:id, :ws, :flow, :conv, 'succeeded', 'chat')"
            ),
            {
                "id": ids["run"],
                "ws": workspace_id,
                "flow": ids["flow"],
                "conv": ids["conversation"],
            },
        )
        await conn.execute(
            text(
                "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id, node_type,"
                " status) VALUES (:run, :ws, 0, 'lead', 'test.agent_root', 'succeeded')"
            ),
            {"run": ids["run"], "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_memories (workspace_id, scope, scope_key, text)"
                " VALUES (:ws, 'user', :key, 'prefers email over phone')"
            ),
            {"ws": workspace_id, "key": end_user_id},
        )
        # The persisted trace. `run_events` FKs `workspaces`, not
        # `runs`, so — like `assets` above — the run delete does NOT cascade it
        # and the erase must delete it explicitly.
        await conn.execute(
            text(
                "INSERT INTO run_events (workspace_id, run_id, seq, event, payload)"
                " VALUES (:ws, :run, 1, 'think', CAST(:payload AS jsonb))"
            ),
            {
                "ws": workspace_id,
                "run": ids["run"],
                "payload": '{"event": "think", "summary": "the subject asked about X"}',
            },
        )
        await conn.execute(
            text(
                "INSERT INTO feedback (workspace_id, run_id, end_user_id, rating, comment)"
                " VALUES (:ws, :run, :eu, 2, 'the answer named me directly')"
            ),
            {"ws": workspace_id, "run": ids["run"], "eu": end_user_id},
        )
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, backing, vector_store,"
                " vector_store_connection_id)"
                " VALUES (:id, :ws, :name, :backing, :vector_store, :vector_store_connection_id)"
            ),
            {
                "id": ids["kb"],
                "ws": workspace_id,
                "name": f"privacy-kb-{ids['kb'][-12:]}",
                **backing,
            },
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, status)"
                " VALUES (:id, :ws, :kb, 'upload', 'ready')"
            ),
            {"id": ids["doc"], "ws": workspace_id, "kb": ids["kb"]},
        )
        # An asset generated by the subject's run — provenance is
        # `created_by_run_id`. `assets` has no FK to `runs`, so the run delete
        # does NOT cascade it; the erase must delete the row and its bytes.
        await conn.execute(
            text(
                "INSERT INTO assets (id, workspace_id, name, kind, mime_type, size_bytes,"
                " storage_key, content_hash, created_by_run_id)"
                " VALUES (:id, :ws, 'subject-clip', 'image', 'image/png', 3, :key, :hash, :run)"
            ),
            {
                "id": ids["asset"],
                "ws": workspace_id,
                "key": f"ws/{workspace_id}/assets/{ids['asset']}",
                "hash": ids["asset"][:16],  # unique per subject, avoids dedupe collisions
                "run": ids["run"],
            },
        )
    await current_memory_store().upsert(
        workspace_id,
        ids["kb"],
        [
            Chunk(
                id=str(uuid7()),
                document_id=ids["doc"],
                ord=0,
                text="the subject uploaded this",
                embedding=None,
            )
        ],
    )
    await object_store.put_json(
        step_output_key(workspace_id, ids["run"], "lead"), {"main": [{"text": "hi"}]}
    )
    await object_store.put_bytes(f"ws/{workspace_id}/runs/{ids['run']}/trigger.json", b"{}")
    await object_store.put_bytes(f"ws/{workspace_id}/assets/{ids['asset']}/content", b"PNG")
    return ids


async def _count(admin_engine: AsyncEngine, sql: str, params: dict[str, Any]) -> int:
    async with admin_engine.begin() as conn:
        return int((await conn.execute(text(sql), params)).scalar_one())


async def _footprint(
    admin_engine: AsyncEngine, end_user_id: str, ids: dict[str, str]
) -> dict[str, int]:
    """Row counts for one subject across every store the erase touches."""
    return {
        "end_users": await _count(
            admin_engine, "SELECT count(*) FROM end_users WHERE id = :eu", {"eu": end_user_id}
        ),
        "identities": await _count(
            admin_engine,
            "SELECT count(*) FROM end_user_identities WHERE end_user_id = :eu",
            {"eu": end_user_id},
        ),
        "conversations": await _count(
            admin_engine,
            "SELECT count(*) FROM conversations WHERE id = :id",
            {"id": ids["conversation"]},
        ),
        "runs": await _count(
            admin_engine, "SELECT count(*) FROM runs WHERE id = :id", {"id": ids["run"]}
        ),
        "run_steps": await _count(
            admin_engine, "SELECT count(*) FROM run_steps WHERE run_id = :id", {"id": ids["run"]}
        ),
        "run_events": await _count(
            admin_engine, "SELECT count(*) FROM run_events WHERE run_id = :id", {"id": ids["run"]}
        ),
        "memories": await _count(
            admin_engine,
            "SELECT count(*) FROM agent_memories WHERE scope = 'user' AND scope_key = :eu",
            {"eu": end_user_id},
        ),
        "feedback": await _count(
            admin_engine,
            "SELECT count(*) FROM feedback WHERE end_user_id = :eu OR run_id = :run",
            {"eu": end_user_id, "run": ids["run"]},
        ),
        "kb_documents": await _count(
            admin_engine, "SELECT count(*) FROM kb_documents WHERE id = :id", {"id": ids["doc"]}
        ),
        "kb_chunks": len(memory_chunks(ids["kb"], document_id=ids["doc"])),
        "assets": await _count(
            admin_engine, "SELECT count(*) FROM assets WHERE id = :id", {"id": ids["asset"]}
        ),
    }


def _object_keys(store: InMemoryObjectStore, prefix: str) -> list[str]:
    return [key for key in [*store._json, *store._bytes] if key.startswith(prefix)]


async def test_erase_purges_the_subject_and_spares_bystanders(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    subject = await _resolve_end_user(api, f"subject-{uuid.uuid4().hex[:8]}")
    bystander = await _resolve_end_user(api, f"bystander-{uuid.uuid4().hex[:8]}")
    workspace_id = await _workspace_of(admin_engine, subject)
    subject_ids = await _seed_subject(admin_engine, object_store, workspace_id, subject)
    bystander_ids = await _seed_subject(admin_engine, object_store, workspace_id, bystander)

    resp = await api.post(
        f"/api/privacy/erase/{subject}",
        json={"kb_document_ids": [subject_ids["doc"]]},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["end_user_id"] == subject
    assert result["runs_deleted"] == 1
    assert result["conversations_deleted"] == 1
    assert result["memories_deleted"] == 1
    assert result["feedback_deleted"] == 1
    assert result["trace_events_deleted"] == 1
    assert result["kb_documents_deleted"] == 1
    assert result["assets_deleted"] == 1
    assert result["threads_dispatched"] == 1
    assert result["thread_erase_dispatched"] is False  # no system Temporal client wired

    # The subject is gone from every store...
    erased = await _footprint(admin_engine, subject, subject_ids)
    assert erased == dict.fromkeys(erased, 0)
    assert _object_keys(object_store, f"ws/{workspace_id}/runs/{subject_ids['run']}/") == []
    assert _object_keys(object_store, f"ws/{workspace_id}/assets/{subject_ids['asset']}") == []

    # ...and the bystander is fully intact everywhere.
    kept = await _footprint(admin_engine, bystander, bystander_ids)
    assert all(count == 1 for count in kept.values()), kept
    assert len(_object_keys(object_store, f"ws/{workspace_id}/runs/{bystander_ids['run']}/")) == 2
    assert (
        _object_keys(object_store, f"ws/{workspace_id}/assets/{bystander_ids['asset']}/content")
        != []
    )


async def test_erase_unknown_end_user_is_404(api: httpx.AsyncClient) -> None:
    resp = await api.post(f"/api/privacy/erase/{uuid.uuid4()}", json={}, headers=CSRF)
    assert resp.status_code == 404


async def test_erase_is_workspace_confined(
    ws_app: FastAPI, admin_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """RLS keeps another workspace's subject unreachable (404) — and a foreign
    kb_document_id named in an otherwise-valid erase is skipped, not deleted."""
    client_a = await _register(ws_app)
    client_b = await _register(ws_app)
    try:
        eu_a = await _resolve_end_user(client_a, "cross-a")
        eu_b = await _resolve_end_user(client_b, "cross-b")
        ws_a = await _workspace_of(admin_engine, eu_a)
        ids_a = await _seed_subject(admin_engine, object_store, ws_a, eu_a)

        # B cannot erase A's subject.
        resp = await client_b.post(f"/api/privacy/erase/{eu_a}", json={}, headers=CSRF)
        assert resp.status_code == 404, resp.text

        # B erasing its own subject cannot touch A's KB document.
        resp = await client_b.post(
            f"/api/privacy/erase/{eu_b}",
            json={"kb_document_ids": [ids_a["doc"]]},
            headers=CSRF,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["kb_documents_deleted"] == 0
        docs = await _count(
            admin_engine,
            "SELECT count(*) FROM kb_documents WHERE id = :id",
            {"id": ids_a["doc"]},
        )
        assert docs == 1
    finally:
        await client_a.aclose()
        await client_b.aclose()


async def test_an_unreachable_store_leaves_the_document_and_a_retry_finishes_it(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    object_store: InMemoryObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Content lives only in the store, so an erase that cannot reach it
    must not delete the row that says where the content is. It reports the ids
    still pending, and calling again with them finishes the job even though the
    end user is already gone."""
    from tamtree_plugin_sdk.knowledge_provider import StoreUnavailableError

    subject = await _resolve_end_user(api, f"subject-{uuid.uuid4().hex[:8]}")
    workspace_id = await _workspace_of(admin_engine, subject)
    ids = await _seed_subject(admin_engine, object_store, workspace_id, subject)

    async def unreachable(*_args: object, **_kwargs: object) -> None:
        raise StoreUnavailableError("memory", "connection refused")

    with monkeypatch.context() as patch:
        patch.setattr(InMemoryVectorStore, "delete", unreachable)
        first = await api.post(
            f"/api/privacy/erase/{subject}", json={"kb_document_ids": [ids["doc"]]}, headers=CSRF
        )
    assert first.status_code == 200, first.text
    assert first.json()["kb_partial"] is True
    assert first.json()["kb_documents_pending"] == [ids["doc"]]
    assert first.json()["kb_documents_deleted"] == 0
    assert len(memory_chunks(ids["kb"], document_id=ids["doc"])) == 1

    retry = await api.post(
        f"/api/privacy/erase/{subject}", json={"kb_document_ids": [ids["doc"]]}, headers=CSRF
    )
    assert retry.status_code == 200, retry.text
    assert retry.json()["kb_partial"] is False
    assert retry.json()["kb_documents_deleted"] == 1
    assert memory_chunks(ids["kb"], document_id=ids["doc"]) == []
