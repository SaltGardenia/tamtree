"""Knowledge bases CRUD tests — create/list/get/patch/delete, name
uniqueness, embed-profile change clears embed_dim, and RLS cross-tenant
isolation (a KB in workspace A is invisible to workspace B)."""

import base64
import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_nodes.local_volume import LocalVolumeKnowledgeSource
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES, GROUP_VECTOR_STORES
from tamtree_plugin_sdk.vectorstore import (
    AdapterCapabilities,
    Chunk,
    ScoredChunk,
    VectorStoreAdapterBase,
)
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import api_memory_backing, install_memory_store

from ._paging import walk_pages

CSRF = {"X-Tamtree-Client": "studio"}


class _FakeStore(VectorStoreAdapterBase):
    """Minimal observable adapter for the two-store repoint test: records the
    (workspace, kb) pairs it is asked to delete so the purge is checkable."""

    def __init__(self) -> None:
        self.deleted: list[tuple[str, str]] = []

    def for_connection(self, *, params: dict[str, Any], credential: dict[str, str]) -> "_FakeStore":
        # The same instance, so what a bound copy deletes stays observable.
        return self

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        return None

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        return None

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        self.deleted.append((workspace_id, kb_id))

    async def dense_search(
        self,
        workspace_id: str,
        kb_id: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        metric: str = "cosine",
    ) -> list[ScoredChunk]:
        return []

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        return []


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    # Register the pgvector adapter so the vector_store validation accepts
    # the default 'pgvector' on create/patch and DELETE can purge its vectors.
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            # temporal_system is None → ingest is not fired; documents stay pending.
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p6-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "KB Tester",
            "email": f"kb-{uuid.uuid4().hex[:10]}@example.com",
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


class _FixedMetricStore(_FakeStore):
    """A store that binds its distance metric at collection creation.

    Deliberately anonymous: the metric-change refusal is keyed off this
    capability flag and never off a store's name, so the test that proves
    it must not name one either — otherwise it would pass for a reason that does
    not generalize to the adapters that do not exist yet.
    """

    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=False, fixed_metric=True)


async def _connection_to(client: httpx.AsyncClient, provider: str) -> str:
    """A vector-store connection to a registered store, in the caller's workspace."""
    resp = await client.post(
        "/api/vector-store-connections",
        json={"name": f"{provider}-{uuid.uuid4().hex[:6]}", "provider": provider, "params": {}},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def _seed_one_chunk(admin: AsyncEngine, kb_id: str) -> None:
    """Give a KB one document and one chunk, so it counts as populated.

    Written with the superuser engine (bypassing RLS) because the point is to
    reach the state a completed ingest leaves behind, not to exercise ingestion.
    """
    async with admin.begin() as conn:
        workspace_id = (
            await conn.execute(
                text("SELECT workspace_id FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
            )
        ).scalar_one()
        document_id = str(uuid.uuid4())
        # The chunk itself lives in the store; what Tamtree counts is
        # the document row's `chunk_count`.
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, status,"
                " chunk_count) VALUES (:id, :ws, :kb, 'upload', 'ready', 1)"
            ),
            {"id": document_id, "ws": workspace_id, "kb": kb_id},
        )


async def test_kb_crud_roundtrip(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Handbook",
            "description": "HR docs",
            "embed_profile": "fake",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert kb["name"] == "Handbook"
    assert kb["embed_profile"] == "fake"
    assert kb["chunk_target_tokens"] == 800
    assert kb["chunk_overlap_pct"] == 15
    assert kb["retriever_mode"] == "hybrid"
    assert kb["vector_store"] == "memory"  # from the connection
    assert kb["backing"] == "vector_store"
    assert kb["document_count"] == 0 and kb["chunk_count"] == 0

    listed = await api.get("/api/knowledge-bases")
    assert listed.status_code == 200
    assert any(item["id"] == kb["id"] for item in listed.json()["items"])

    got = await api.get(f"/api/knowledge-bases/{kb['id']}")
    assert got.status_code == 200 and got.json()["id"] == kb["id"]

    deleted = await api.delete(f"/api/knowledge-bases/{kb['id']}", headers=CSRF)
    assert deleted.status_code == 204
    assert (await api.get("/api/knowledge-bases")).json()["items"] == []


async def test_duplicate_name_conflicts(api: httpx.AsyncClient) -> None:
    body = {**await api_memory_backing(api), "name": "Docs", "embed_profile": "fake"}
    first = await api.post("/api/knowledge-bases", json=body, headers=CSRF)
    assert first.status_code == 201, first.text
    second = await api.post("/api/knowledge-bases", json=body, headers=CSRF)
    assert second.status_code == 409, second.text


async def test_patch_updates_config(api: httpx.AsyncClient) -> None:
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={
                **await api_memory_backing(api),
                "name": "Faq",
                "embed_profile": "fake",
                "chunk_target_tokens": 500,
            },
            headers=CSRF,
        )
    ).json()
    patched = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"description": "Frequently asked", "chunk_overlap_pct": 20},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["description"] == "Frequently asked"
    assert patched.json()["chunk_overlap_pct"] == 20
    assert patched.json()["chunk_target_tokens"] == 500


async def test_retriever_config_defaults_roundtrip_and_validation(api: httpx.AsyncClient) -> None:
    # Defaults: top-k 5, no score floor, no default filters.
    default = (
        await api.post(
            "/api/knowledge-bases",
            json={**await api_memory_backing(api), "name": "RC", "embed_profile": "fake"},
            headers=CSRF,
        )
    ).json()
    assert default["retriever_top_k"] == 5
    assert default["retriever_min_score"] is None
    assert default["retriever_filters"] == {}

    created = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Tuned",
            "embed_profile": "fake",
            "retriever_top_k": 8,
            "retriever_min_score": 0.25,
            "retriever_filters": {"lang": "en", "tier": 1},
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert kb["retriever_top_k"] == 8
    assert kb["retriever_min_score"] == 0.25
    assert kb["retriever_filters"] == {"lang": "en", "tier": 1}

    patched = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"retriever_top_k": 3, "retriever_filters": {"lang": "fr"}},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["retriever_top_k"] == 3
    assert patched.json()["retriever_filters"] == {"lang": "fr"}
    assert patched.json()["retriever_min_score"] == 0.25  # untouched

    # An explicit null clears the score floor back to no-floor.
    cleared = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"retriever_min_score": None},
        headers=CSRF,
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["retriever_min_score"] is None
    assert cleared.json()["retriever_top_k"] == 3  # untouched

    # Out-of-range top-k and a non-scalar filter value are clean 422s.
    bad_k = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "BadK",
            "embed_profile": "fake",
            "retriever_top_k": 99,
        },
        headers=CSRF,
    )
    assert bad_k.status_code == 422, bad_k.text
    bad_filter = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "BadF",
            "embed_profile": "fake",
            "retriever_filters": {"x": [1, 2]},
        },
        headers=CSRF,
    )
    assert bad_filter.status_code == 422, bad_filter.text


# -- Retrieval tuning on the KB row -------------------------


async def test_tuning_defaults_are_the_original_behaviour(api: httpx.AsyncClient) -> None:
    """As the API states it: a KB created without naming either field comes
    back unweighted and on cosine — the exact configuration every KB that
    predates this migration already has."""
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={**await api_memory_backing(api), "name": "Untuned", "embed_profile": "fake"},
            headers=CSRF,
        )
    ).json()
    assert kb["retriever_hybrid_alpha"] is None
    assert kb["distance_metric"] == "cosine"


async def test_alpha_and_metric_roundtrip(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Tuned hybrid",
            "embed_profile": "fake",
            "retriever_hybrid_alpha": 0.8,
            "distance_metric": "l2",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert kb["retriever_hybrid_alpha"] == pytest.approx(0.8)
    assert kb["distance_metric"] == "l2"

    patched = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"retriever_hybrid_alpha": 0.2, "distance_metric": "dot"},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["retriever_hybrid_alpha"] == pytest.approx(0.2)
    assert patched.json()["distance_metric"] == "dot"

    # An explicit null returns the KB to unweighted fusion — a real setting, not
    # an omission, and distinct from parking the slider at 0.5.
    cleared = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"retriever_hybrid_alpha": None},
        headers=CSRF,
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["retriever_hybrid_alpha"] is None
    assert cleared.json()["distance_metric"] == "dot"  # untouched


@pytest.mark.parametrize(
    "body",
    [
        {"retriever_hybrid_alpha": 1.5},
        {"retriever_hybrid_alpha": -0.1},
        {"distance_metric": "manhattan"},
        # The metric vocabulary is the platform's, never a store's name.
        {"distance_metric": "qdrant"},
    ],
)
async def test_out_of_range_tuning_is_a_clean_422(
    api: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    resp = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": f"Bad {uuid.uuid4().hex[:6]}",
            "embed_profile": "fake",
            **body,
        },
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text


async def test_metric_change_is_refused_on_a_populated_fixed_metric_store(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """A store that binds its metric at collection creation cannot honour
    a change in place, so core refuses rather than letting the KB row claim one
    metric while the store computes another.

    Driven off `capabilities.fixed_metric` and never off a store name —
    which is why the fixture is an anonymous fake rather than a real vendor.
    """
    fixed = _FixedMetricStore()
    ws_app.state.v1.registry.register(GROUP_VECTOR_STORES, "fixed", fixed, plugin="test-fake")
    client = await _register(ws_app)
    try:
        kb = (
            await client.post(
                "/api/knowledge-bases",
                json={
                    "backing": "vector_store",
                    "vector_store_connection_id": await _connection_to(client, "fixed"),
                    "name": "Fixed metric",
                    "embed_profile": "fake",
                },
                headers=CSRF,
            )
        ).json()

        # An *empty* KB is always free to change: there is no collection worth
        # preserving, and the next ingest creates one under the new metric.
        empty_ok = await client.patch(
            f"/api/knowledge-bases/{kb['id']}", json={"distance_metric": "dot"}, headers=CSRF
        )
        assert empty_ok.status_code == 200, empty_ok.text
        assert empty_ok.json()["distance_metric"] == "dot"

        await _seed_one_chunk(admin_engine, kb["id"])

        refused = await client.patch(
            f"/api/knowledge-bases/{kb['id']}", json={"distance_metric": "l2"}, headers=CSRF
        )
        assert refused.status_code == 409, refused.text
        assert "Re-index" in refused.json()["error"]["message"]

        # Re-sending the metric it already has is not a change, so it is allowed
        # — a client PATCHing a whole settings form must not be blocked by a
        # field it never touched.
        unchanged = await client.patch(
            f"/api/knowledge-bases/{kb['id']}",
            json={"distance_metric": "dot", "retriever_top_k": 9},
            headers=CSRF,
        )
        assert unchanged.status_code == 200, unchanged.text
        assert unchanged.json()["retriever_top_k"] == 9
    finally:
        await client.aclose()


async def test_metric_change_is_allowed_on_a_populated_flexible_store(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The mirror of the refusal: pgvector picks its operator per query, so a
    populated KB changes metric freely and no reindex is implied."""
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={
                **await api_memory_backing(api),
                "name": "Flexible metric",
                "embed_profile": "fake",
            },
            headers=CSRF,
        )
    ).json()
    await _seed_one_chunk(admin_engine, kb["id"])

    patched = await api.patch(
        f"/api/knowledge-bases/{kb['id']}", json={"distance_metric": "l2"}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["distance_metric"] == "l2"
    # Same vectors, different measure — nothing to re-embed.
    assert patched.json()["embed_dim"] == kb["embed_dim"]


async def test_changing_embed_profile_clears_dim(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={**await api_memory_backing(api), "name": "Reindex", "embed_profile": "fake"},
            headers=CSRF,
        )
    ).json()
    # Simulate a completed ingest having set embed_dim.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET embed_dim = 8 WHERE id = :id"),
            {"id": kb["id"]},
        )
    patched = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"embed_profile": "openai-small"},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    # New profile invalidates existing vectors → dim reset for the next ingest.
    assert patched.json()["embed_dim"] == 0


async def test_a_knowledge_base_must_say_where_its_knowledge_lives(
    api: httpx.AsyncClient,
) -> None:
    """Nothing defaults the backing — no store is chosen for a customer."""
    missing = await api.post(
        "/api/knowledge-bases", json={"name": "Nowhere", "embed_profile": "fake"}, headers=CSRF
    )
    assert missing.status_code == 422, missing.text

    no_connection = await api.post(
        "/api/knowledge-bases",
        json={"name": "No store", "embed_profile": "fake", "backing": "vector_store"},
        headers=CSRF,
    )
    assert no_connection.status_code == 422, no_connection.text
    assert "connection" in no_connection.json()["error"]["message"]

    unknown_provider = await api.post(
        "/api/knowledge-bases",
        json={"name": "No provider", "backing": "provider", "provider": "pinecone"},
        headers=CSRF,
    )
    assert unknown_provider.status_code == 422, unknown_provider.text
    assert "pinecone" in unknown_provider.json()["error"]["message"]


async def test_a_vector_store_kb_takes_its_store_from_the_connection(
    api: httpx.AsyncClient,
) -> None:
    created = await api.post(
        "/api/knowledge-bases",
        json={**await api_memory_backing(api), "name": "Bound", "embed_profile": "fake"},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert (kb["backing"], kb["vector_store"], kb["provider"]) == ("vector_store", "memory", None)


async def test_a_provider_kb_names_a_registered_provider(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/knowledge-bases",
        json={
            "name": "Over HTTP",
            "backing": "provider",
            "provider": "http",
            "provider_config": {"capabilities": {"filters": True}},
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert (kb["backing"], kb["provider"], kb["vector_store"]) == ("provider", "http", "")
    assert kb["provider_config"] == {"capabilities": {"filters": True}}


async def test_a_provider_that_fills_itself_refuses_documents(api: httpx.AsyncClient) -> None:
    """Studio's upload screens are for a provider that ingests; one that
    syncs from its own sources is told so instead of queueing a dead document."""
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={
                "name": "Search only",
                "backing": "provider",
                "provider": "http",
                "provider_config": {
                    "url": "https://kb.example.com",
                    "capabilities": {"filters": True},
                },
            },
            headers=CSRF,
        )
    ).json()
    resp = await api.post(
        f"/api/knowledge-bases/{kb['id']}/documents",
        json={"source_kind": "upload", "text": "hello", "filename": "a.txt"},
        headers=CSRF,
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "provider_has_no_ingest"


async def test_an_unbound_kb_refuses_documents_and_search_with_needs_storage(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A template-carried KB arrives unbound; until someone chooses a
    store it holds nothing and answers nothing, and says why."""
    created = (
        await api.post(
            "/api/knowledge-bases",
            json={**await api_memory_backing(api), "name": "Soon unbound", "embed_profile": "fake"},
            headers=CSRF,
        )
    ).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE knowledge_bases SET backing = NULL, vector_store = NULL,"
                " vector_store_connection_id = NULL WHERE id = :id"
            ),
            {"id": created["id"]},
        )
    kb = (await api.get(f"/api/knowledge-bases/{created['id']}")).json()
    assert kb["backing"] is None

    document = await api.post(
        f"/api/knowledge-bases/{kb['id']}/documents",
        json={"source_kind": "upload", "text": "hello", "filename": "a.txt"},
        headers=CSRF,
    )
    assert document.status_code == 409, document.text
    assert document.json()["error"]["code"] == "needs_storage"
    # Search on an unbound KB is `test_knowledge_retrieval`'s, whose app has the
    # model resolver a search needs.

    # Binding it is one PATCH, and then it is an ordinary KB.
    bound = await api.patch(
        f"/api/knowledge-bases/{kb['id']}", json=await api_memory_backing(api), headers=CSRF
    )
    assert bound.status_code == 200, bound.text
    assert bound.json()["backing"] == "vector_store"


async def test_rebinding_to_an_unknown_connection_is_refused(api: httpx.AsyncClient) -> None:
    kb = (
        await api.post(
            "/api/knowledge-bases",
            json={**await api_memory_backing(api), "name": "Repoint", "embed_profile": "fake"},
            headers=CSRF,
        )
    ).json()
    resp = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"vector_store_connection_id": str(uuid.uuid4())},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "not found" in resp.json()["error"]["message"]


async def test_moving_a_kb_to_another_store_clears_dim_and_purges_the_old_one(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """A repoint has reindex semantics (embed_dim cleared), and the *old*
    store is purged of this KB's content, best-effort, through the old binding."""
    fake = _FakeStore()
    ws_app.state.v1.registry.register(GROUP_VECTOR_STORES, "observed", fake, plugin="test-fake")
    client = await _register(ws_app)
    try:
        kb = (
            await client.post(
                "/api/knowledge-bases",
                json={
                    "backing": "vector_store",
                    "vector_store_connection_id": await _connection_to(client, "observed"),
                    "name": "Repoint OK",
                    "embed_profile": "fake",
                },
                headers=CSRF,
            )
        ).json()
        assert kb["vector_store"] == "observed"
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE knowledge_bases SET embed_dim = 8 WHERE id = :id"), {"id": kb["id"]}
            )
        patched = await client.patch(
            f"/api/knowledge-bases/{kb['id']}",
            json=await api_memory_backing(client),
            headers=CSRF,
        )
        assert patched.status_code == 200, patched.text
        assert patched.json()["vector_store"] == "memory"
        assert patched.json()["embed_dim"] == 0
        assert any(kb["id"] == purged_kb for _ws, purged_kb in fake.deleted)
    finally:
        await client.aclose()


async def test_missing_kb_is_404(api: httpx.AsyncClient) -> None:
    missing = await api.get(f"/api/knowledge-bases/{uuid.uuid4()}")
    assert missing.status_code == 404


async def test_rls_isolates_across_workspaces(ws_app: FastAPI) -> None:
    alice = await _register(ws_app)
    bob = await _register(ws_app)
    try:
        kb = (
            await alice.post(
                "/api/knowledge-bases",
                json={
                    **await api_memory_backing(alice),
                    "name": "Alice KB",
                    "embed_profile": "fake",
                },
                headers=CSRF,
            )
        ).json()
        # Bob's workspace cannot see or fetch Alice's KB.
        assert (await bob.get("/api/knowledge-bases")).json()["items"] == []
        assert (await bob.get(f"/api/knowledge-bases/{kb['id']}")).status_code == 404
    finally:
        await alice.aclose()
        await bob.aclose()


async def _create_kb(api: httpx.AsyncClient, name: str = "Docs KB") -> str:
    kb = await api.post(
        "/api/knowledge-bases",
        json={**await api_memory_backing(api), "name": name, "embed_profile": "fake"},
        headers=CSRF,
    )
    assert kb.status_code == 201, kb.text
    return str(kb.json()["id"])


async def test_url_document_crud(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api)
    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "url", "url": "https://example.com/policy.txt"},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    assert doc["source_kind"] == "url"
    assert doc["uri"] == "https://example.com/policy.txt"
    assert doc["status"] == "pending"  # no system Temporal client in tests

    listed = await api.get(f"/api/knowledge-bases/{kb_id}/documents")
    assert [d["id"] for d in listed.json()["items"]] == [doc["id"]]

    reingest = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}/reingest", headers=CSRF
    )
    assert reingest.status_code == 200

    deleted = await api.delete(f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}", headers=CSRF)
    assert deleted.status_code == 204
    assert (await api.get(f"/api/knowledge-bases/{kb_id}/documents")).json()["items"] == []


async def test_upload_document_stores_bytes(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Upload KB")
    # inline text
    text_doc = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "upload", "text": "hello handbook", "filename": "handbook.md"},
        headers=CSRF,
    )
    assert text_doc.status_code == 201, text_doc.text
    assert text_doc.json()["uri"] == "handbook.md"

    # base64 binary
    payload = base64.b64encode(b"binary bytes").decode()
    bin_doc = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "upload", "content_base64": payload, "filename": "data.bin"},
        headers=CSRF,
    )
    assert bin_doc.status_code == 201, bin_doc.text


async def test_upload_requires_content(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Empty KB")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "upload", "filename": "x.txt"},
        headers=CSRF,
    )
    assert resp.status_code == 422


async def test_reindex_returns_documents(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Reindex KB")
    await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "url", "url": "https://example.com/a.txt"},
        headers=CSRF,
    )
    reindex = await api.post(f"/api/knowledge-bases/{kb_id}/reindex", headers=CSRF)
    assert reindex.status_code == 200
    assert len(reindex.json()["items"]) == 1


# -- Document title + tags -----------------------------------------------


async def test_a_document_can_be_created_with_a_title_and_tags(
    api: httpx.AsyncClient,
) -> None:
    kb_id = await _create_kb(api, "Tagged KB")
    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "url",
            "url": "https://example.com/policy.txt",
            "title": "Refund policy",
            "tags": ["billing", "policy"],
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert created.json()["title"] == "Refund policy"
    assert created.json()["tags"] == ["billing", "policy"]


async def test_tags_are_normalised_at_the_edge(api: httpx.AsyncClient) -> None:
    """`["billing", "", " billing "]` and `["billing"]` must not be two
    different documents to a `@>` filter, so cleaning happens before storage
    rather than at every read."""
    kb_id = await _create_kb(api, "Messy tags KB")
    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "url",
            "url": "https://example.com/a.txt",
            "tags": ["billing", "", "  billing  ", "policy"],
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert created.json()["tags"] == ["billing", "policy"]


async def test_title_and_tags_are_patchable_without_a_reingest(
    api: httpx.AsyncClient,
) -> None:
    """Neither re-embeds. A title is display only, and tags reach chunk metadata
    on the *next* ingest — re-embedding a whole document because someone fixed a
    typo in a tag would be a surprising thing for a text field to do."""
    kb_id = await _create_kb(api, "Patch KB")
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": "https://example.com/b.txt"},
            headers=CSRF,
        )
    ).json()
    assert doc["title"] == "" and doc["tags"] == []

    patched = await api.patch(
        f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}",
        json={"title": "  Expenses  ", "tags": ["hr"]},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "Expenses"
    assert patched.json()["tags"] == ["hr"]

    # A partial patch leaves the other field alone.
    only_tags = await api.patch(
        f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}",
        json={"tags": ["hr", "2026"]},
        headers=CSRF,
    )
    assert only_tags.json()["title"] == "Expenses"
    assert only_tags.json()["tags"] == ["hr", "2026"]


async def test_patching_a_missing_document_is_404(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Missing doc KB")
    resp = await api.patch(
        f"/api/knowledge-bases/{kb_id}/documents/{uuid.uuid4()}",
        json={"title": "nope"},
        headers=CSRF,
    )
    assert resp.status_code == 404


# -- Provenance surfaced, and re-index releases the drift guard ----------


async def test_reindex_clears_the_recorded_embedding_model(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Re-index is the action the drift guard's own message tells a user to
    take, so it has to be the thing that releases the guard — otherwise it would
    refuse every document of the re-index it asked for."""
    kb_id = await _create_kb(api, "Drift KB")
    await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "url", "url": "https://example.com/a.txt"},
        headers=CSRF,
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE knowledge_bases SET embed_model = 'openai/old', embed_dim = 8"
                " WHERE id = :id"
            ),
            {"id": kb_id},
        )
    assert (await api.get(f"/api/knowledge-bases/{kb_id}")).json()["embed_model"] == "openai/old"

    assert (
        await api.post(f"/api/knowledge-bases/{kb_id}/reindex", headers=CSRF)
    ).status_code == 200

    after = (await api.get(f"/api/knowledge-bases/{kb_id}")).json()
    assert after["embed_model"] == ""
    assert after["embed_dim"] == 0


async def test_changing_the_embedding_profile_also_clears_the_recorded_model(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Same reason: clearing `embed_dim` without `embed_model` would leave the
    guard armed against the reingest the change exists to invite."""
    kb_id = await _create_kb(api, "Reprofile KB")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE knowledge_bases SET embed_model = 'openai/old', embed_dim = 8"
                " WHERE id = :id"
            ),
            {"id": kb_id},
        )
    patched = await api.patch(
        f"/api/knowledge-bases/{kb_id}", json={"embed_profile": "something-else"}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["embed_model"] == ""
    assert patched.json()["embed_dim"] == 0


# -- Structured preview + field mapping ----------------------------------

_CSV = "sku,name,country,price\nA1,Kettle,LK,19.99\nB2,Toaster,AU,29.50\n"


async def test_preview_describes_the_fields_of_a_csv(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Products")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/preview",
        json={
            "source_kind": "upload",
            "text": _CSV,
            "filename": "products.csv",
            "mime_type": "text/csv",
        },
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["format"] == "csv"
    assert [field["name"] for field in body["fields"]] == ["sku", "name", "country", "price"]
    # The whole file was read, so the count is exact rather than estimated.
    assert body["record_count_estimate"] == 2
    country = next(field for field in body["fields"] if field["name"] == "country")
    assert country["sample_values"] == ["LK", "AU"]
    # CSV has no types — every cell is text, and saying `number` would be a
    # guess the file does not support.
    assert country["type_guess"] == "string"


async def test_preview_reads_json_types_and_dedupes_samples(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Tickets")
    payload = json.dumps(
        [
            {"id": 1, "open": True, "team": "billing", "tags": ["a"]},
            {"id": 2, "open": False, "team": "billing"},
        ]
    )
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/preview",
        json={
            "source_kind": "upload",
            "text": payload,
            "filename": "tickets.json",
            "mime_type": "application/json",
        },
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    fields = {field["name"]: field for field in resp.json()["fields"]}
    assert fields["id"]["type_guess"] == "number"
    assert fields["open"]["type_guess"] == "boolean"
    assert fields["tags"]["type_guess"] == "list"
    # The same team twice is one sample: three *distinct* values is what makes a
    # field recognisable, and three copies of one makes it less so.
    assert fields["team"]["sample_values"] == ["billing"]


async def test_preview_estimates_the_record_count_of_a_truncated_file(
    api: httpx.AsyncClient,
) -> None:
    """Only the first 64 KB are parsed, so the count is scaled from the sampled
    fraction rather than reported as the sample size — which would tell a user
    their 5,000-row file has 900 rows."""
    kb_id = await _create_kb(api, "Big")
    rows = "".join(f"R{n},somewhat lengthy description number {n},LK\n" for n in range(5000))
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/preview",
        json={
            "source_kind": "upload",
            "text": f"sku,name,country\n{rows}",
            "filename": "big.csv",
            "mime_type": "text/csv",
        },
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    estimate = resp.json()["record_count_estimate"]
    assert 4000 < estimate < 6000, estimate


async def test_preview_refuses_a_file_with_no_fields_to_pick(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Prose")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/preview",
        json={"source_kind": "upload", "text": "# Handbook", "filename": "handbook.md"},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "CSV or JSON" in resp.json()["error"]["message"]


async def test_preview_refuses_records_that_are_not_objects(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Scalars")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/preview",
        json={
            "source_kind": "upload",
            "text": '["one", "two"]',
            "filename": "list.json",
            "mime_type": "application/json",
        },
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "not an object with fields" in resp.json()["error"]["message"]


async def test_preview_of_a_missing_kb_is_404(api: httpx.AsyncClient) -> None:
    """Same shape as every sibling route: a KB in another workspace, or none at
    all, is indistinguishable from here."""
    resp = await api.post(
        f"/api/knowledge-bases/{uuid.uuid4()}/documents/preview",
        json={"source_kind": "upload", "text": _CSV, "filename": "p.csv", "mime_type": "text/csv"},
        headers=CSRF,
    )
    assert resp.status_code == 404, resp.text


async def test_a_field_map_is_stored_normalized_on_the_document(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    kb_id = await _create_kb(api, "Mapped")
    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "upload",
            "text": _CSV,
            "filename": "products.csv",
            "mime_type": "text/csv",
            "field_map": {"embed": [" name ", "name", ""], "metadata": ["country"]},
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    async with admin_engine.connect() as conn:
        config = (
            await conn.execute(
                text("SELECT source_config FROM kb_documents WHERE id = :id"),
                {"id": created.json()["id"]},
            )
        ).scalar_one()
    stored = json.loads(config) if isinstance(config, str) else config
    # Normalized at the edge, by the same function the ingest reads it with, so
    # a map the API accepted cannot be one the chunker then ignores.
    assert stored["field_map"] == {"embed": ["name"], "metadata": ["country"]}


async def test_a_field_map_with_nothing_to_search_on_is_refused(api: httpx.AsyncClient) -> None:
    """A silent fallback to prose would look like the picker did nothing."""
    kb_id = await _create_kb(api, "Unmapped")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "upload",
            "text": _CSV,
            "filename": "products.csv",
            "mime_type": "text/csv",
            "field_map": {"embed": [], "metadata": ["country"]},
        },
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "at least one field to search on" in resp.json()["error"]["message"]


# -- Metadata keys -------------------------------------------------------


async def _seed_chunk_metadata(
    admin: AsyncEngine, kb_id: str, metadata: list[dict[str, Any]]
) -> None:
    """The state a completed ingest leaves behind, written past RLS: the document
    row with the metadata key *names* the chunk writer records."""
    async with admin.begin() as conn:
        workspace_id = (
            await conn.execute(
                text("SELECT workspace_id FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
            )
        ).scalar_one()
        document_id = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, status,"
                " chunk_count, metadata_keys)"
                " VALUES (:id, :ws, :kb, 'upload', 'ready', :count, :keys)"
            ),
            {
                "id": document_id,
                "ws": workspace_id,
                "kb": kb_id,
                "count": len(metadata),
                "keys": sorted({key for entry in metadata for key in entry}),
            },
        )


async def test_metadata_keys_lists_what_can_be_filtered_on(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """Read from what ingest recorded rather than from a declared schema, because
    there is no declared schema — keys arrive from structure, from the document
    row and from a field map alike. Names only: a value is
    knowledge content and stays in the customer's store."""
    api = await _register(ws_app)
    try:
        kb_id = await _create_kb(api, "Filterable")
        await _seed_chunk_metadata(
            admin_engine,
            kb_id,
            [
                {"country": "LK", "page": 1, "public": True, "headings_path": ["A", "B"]},
                {"country": "AU", "page": 2, "title": "x" * 80},
            ],
        )
        resp = await api.get(f"/api/knowledge-bases/{kb_id}/metadata-keys")
        assert resp.status_code == 200, resp.text
        keys = {key["name"]: key["sample_values"] for key in resp.json()["keys"]}
        assert set(keys) == {"country", "page", "public", "headings_path", "title"}
        assert all(values == [] for values in keys.values())
    finally:
        await api.aclose()


async def test_metadata_keys_of_an_empty_kb_is_an_empty_list(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Nothing yet")
    resp = await api.get(f"/api/knowledge-bases/{kb_id}/metadata-keys")
    assert resp.status_code == 200 and resp.json()["keys"] == []


async def test_metadata_keys_do_not_leak_across_workspaces(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """Every new query path is RLS-scoped, and the proof is that the other
    workspace's KB is a 404 rather than an empty answer."""
    owner = await _register(ws_app)
    other = await _register(ws_app)
    try:
        kb_id = await _create_kb(owner, "Private")
        await _seed_chunk_metadata(admin_engine, kb_id, [{"country": "LK"}])
        assert (await owner.get(f"/api/knowledge-bases/{kb_id}/metadata-keys")).status_code == 200
        assert (await other.get(f"/api/knowledge-bases/{kb_id}/metadata-keys")).status_code == 404
    finally:
        await owner.aclose()
        await other.aclose()


# -- Sync settings -------------------------------------------------


async def test_sync_frequency_defaults_to_manual_and_roundtrips(api: httpx.AsyncClient) -> None:
    """`manual` is the default because a KB must not start re-fetching the
    documents of every KB that already existed."""
    created = (
        await api.post(
            "/api/knowledge-bases",
            json={**await api_memory_backing(api), "name": "Sync KB", "embed_profile": "fake"},
            headers=CSRF,
        )
    ).json()
    assert created["sync_frequency"] == "manual"
    assert created["last_synced_at"] is None

    patched = await api.patch(
        f"/api/knowledge-bases/{created['id']}",
        json={"sync_frequency": "daily"},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["sync_frequency"] == "daily"
    # Choosing a cadence is not itself a sync — the stamp is the sweep's to write.
    assert patched.json()["last_synced_at"] is None


async def test_sync_frequency_can_be_set_at_create(api: httpx.AsyncClient) -> None:
    created = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Six Hourly KB",
            "embed_profile": "fake",
            "sync_frequency": "6h",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert created.json()["sync_frequency"] == "6h"


async def test_an_unknown_sync_frequency_is_a_clean_422(api: httpx.AsyncClient) -> None:
    """The set is closed and platform-owned, so an unrecognised cadence is a
    validation error rather than a value the sweep would silently never match."""
    bad_create = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Hourly KB",
            "embed_profile": "fake",
            "sync_frequency": "hourly",
        },
        headers=CSRF,
    )
    assert bad_create.status_code == 422, bad_create.text

    kb_id = await _create_kb(api, "Patch Frequency KB")
    bad_patch = await api.patch(
        f"/api/knowledge-bases/{kb_id}", json={"sync_frequency": "hourly"}, headers=CSRF
    )
    assert bad_patch.status_code == 422, bad_patch.text


async def test_reindex_clears_change_detection_state(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Re-index means rebuild. The skip exists to make *scheduled* syncs
    cheap, and must not overrule a user who asked for the work — so the stored
    hash and fingerprint are cleared, or every unchanged document would no-op."""
    kb_id = await _create_kb(api, "Reindex Clears KB")
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": "https://example.com/b.txt"},
            headers=CSRF,
        )
    ).json()

    async def _state() -> tuple[str, str]:
        async with admin_engine.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT content_hash, config_fingerprint FROM kb_documents WHERE id = :id"
                    ),
                    {"id": doc["id"]},
                )
            ).first()
        assert row is not None
        return str(row.content_hash), str(row.config_fingerprint)

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET content_hash = 'abc', config_fingerprint = 'def'"
                " WHERE id = :id"
            ),
            {"id": doc["id"]},
        )
    assert await _state() == ("abc", "def")

    reindexed = await api.post(f"/api/knowledge-bases/{kb_id}/reindex", headers=CSRF)
    assert reindexed.status_code == 200, reindexed.text
    assert await _state() == ("", "")


async def test_reingest_clears_change_detection_state(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    kb_id = await _create_kb(api, "Reingest Clears KB")
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": "https://example.com/c.txt"},
            headers=CSRF,
        )
    ).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET content_hash = 'abc' WHERE id = :id"),
            {"id": doc["id"]},
        )

    reingested = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}/reingest", headers=CSRF
    )
    assert reingested.status_code == 200, reingested.text

    async with admin_engine.connect() as conn:
        stored = (
            await conn.execute(
                text("SELECT content_hash FROM kb_documents WHERE id = :id"), {"id": doc["id"]}
            )
        ).scalar_one()
    assert stored == ""


# -- Crawl documents and DOM scoping --------------------------------


async def test_a_crawl_document_records_its_bounds_and_selectors(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    kb_id = await _create_kb(api, "Crawl KB")
    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "crawl",
            "url": "https://docs.test/",
            "max_pages": 10,
            "use_sitemap": False,
            "content_selector": "main",
            "exclude_selectors": ["nav", "footer"],
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["source_kind"] == "crawl"
    # A crawl parent holds no bytes of its own; calling it text/plain would be a
    # lie the record route could act on.
    assert body["mime_type"] == "text/html"
    assert body["parent_document_id"] is None

    async with admin_engine.connect() as conn:
        config = (
            await conn.execute(
                text("SELECT source_config FROM kb_documents WHERE id = :id"), {"id": body["id"]}
            )
        ).scalar_one()
    stored = json.loads(config) if isinstance(config, str) else dict(config)
    assert stored["url"] == "https://docs.test/"
    assert stored["max_pages"] == 10
    assert stored["use_sitemap"] is False
    assert stored["content_selector"] == "main"
    assert stored["exclude_selectors"] == ["nav", "footer"]


async def test_scoping_keys_are_omitted_rather_than_written_empty(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The config fingerprint hashes this dict, so `{"content_selector":
    ""}` and no key at all must not be two different documents."""
    kb_id = await _create_kb(api, "Bare Url KB")
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": "https://docs.test/page"},
            headers=CSRF,
        )
    ).json()
    async with admin_engine.connect() as conn:
        config = (
            await conn.execute(
                text("SELECT source_config FROM kb_documents WHERE id = :id"), {"id": doc["id"]}
            )
        ).scalar_one()
    stored = json.loads(config) if isinstance(config, str) else dict(config)
    assert "content_selector" not in stored
    assert "exclude_selectors" not in stored


async def test_a_url_document_can_carry_dom_scoping_too(api: httpx.AsyncClient) -> None:
    """Scoping is shared between `url` and `crawl` — a single documentation page
    has the same navigation problem a whole site does."""
    kb_id = await _create_kb(api, "Scoped Url KB")
    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "url",
            "url": "https://docs.test/one",
            "content_selector": "#docs-content",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert created.json()["warning"] == ""


async def test_a_crawl_without_a_url_is_a_clean_422(api: httpx.AsyncClient) -> None:
    kb_id = await _create_kb(api, "Crawl No Url KB")
    refused = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "crawl"},
        headers=CSRF,
    )
    assert refused.status_code == 422, refused.text
    assert "crawl" in refused.text


async def test_max_pages_beyond_the_cap_is_refused_at_the_edge(api: httpx.AsyncClient) -> None:
    """Unlike the source's own clamp, the DTO bound is a typed field — so an
    obviously-wrong number is a validation error rather than a silent clamp the
    user never sees."""
    kb_id = await _create_kb(api, "Crawl Cap KB")
    refused = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "crawl", "url": "https://docs.test/", "max_pages": 5000},
        headers=CSRF,
    )
    assert refused.status_code == 422, refused.text


# -- Sync now --------------------------------------------------------------


async def test_sync_now_starts_only_the_documents_that_can_be_re_fetched(
    api: httpx.AsyncClient,
) -> None:
    """An upload's bytes came from the user and sit immutable in the object
    store, so re-fetching one could never find a change. Same rule as the sweep,
    through the same helper, so the button and the schedule cannot disagree."""
    kb_id = await _create_kb(api, "Sync Now KB")
    url_doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": "https://docs.test/page"},
            headers=CSRF,
        )
    ).json()
    await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "upload", "text": "pasted content", "filename": "notes.txt"},
        headers=CSRF,
    )

    synced = await api.post(f"/api/knowledge-bases/{kb_id}/sync", headers=CSRF)
    assert synced.status_code == 200, synced.text
    # Returns what it started, not the whole list — a response containing the
    # upload it deliberately skipped would read as though that were queued too.
    assert [item["id"] for item in synced.json()["items"]] == [url_doc["id"]]


async def test_sync_now_leaves_the_change_detection_state_alone(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The difference from re-index, and the whole reason the button is safe to
    press repeatedly: an unchanged KB completes without embedding anything."""
    kb_id = await _create_kb(api, "Sync Cheap KB")
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": "https://docs.test/unchanged"},
            headers=CSRF,
        )
    ).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET content_hash = 'abc', config_fingerprint = 'def'"
                " WHERE id = :id"
            ),
            {"id": doc["id"]},
        )

    assert (await api.post(f"/api/knowledge-bases/{kb_id}/sync", headers=CSRF)).status_code == 200

    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT content_hash, config_fingerprint FROM kb_documents WHERE id = :id"),
                {"id": doc["id"]},
            )
        ).first()
    assert row is not None
    assert (row.content_hash, row.config_fingerprint) == ("abc", "def")


async def test_sync_now_skips_a_document_already_being_ingested(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Two concurrent ingests of one document would both rewrite its chunks and
    the loser's write would be the one that stuck — the same guard the sweep
    applies."""
    kb_id = await _create_kb(api, "Sync Busy KB")
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": "https://docs.test/busy"},
            headers=CSRF,
        )
    ).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET status = 'ingesting' WHERE id = :id"),
            {"id": doc["id"]},
        )

    synced = await api.post(f"/api/knowledge-bases/{kb_id}/sync", headers=CSRF)
    assert synced.status_code == 200, synced.text
    assert synced.json()["items"] == []


async def test_sync_now_on_a_missing_kb_is_404(api: httpx.AsyncClient) -> None:
    missing = await api.post(f"/api/knowledge-bases/{uuid.uuid4()}/sync", headers=CSRF)
    assert missing.status_code == 404


async def test_the_listing_counts_active_and_failed_documents(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The cards never load the documents, so the counts come from the
    listing query or the card cannot say "still working"."""
    kb_id = await _create_kb(api, "Counting KB")
    for path in ("a", "b", "c"):
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": f"https://docs.test/{path}"},
            headers=CSRF,
        )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET status = 'error' WHERE kb_id = :kb"
                " AND uri = 'https://docs.test/a'"
            ),
            {"kb": kb_id},
        )
        await conn.execute(
            text(
                "UPDATE kb_documents SET status = 'ready' WHERE kb_id = :kb"
                " AND uri = 'https://docs.test/b'"
            ),
            {"kb": kb_id},
        )

    listed = (await api.get(f"/api/knowledge-bases/{kb_id}")).json()
    assert listed["document_count"] == 3
    # `c` is still pending — queued counts as active, or a KB whose worker has
    # not picked it up yet would look finished.
    assert listed["active_document_count"] == 1
    assert listed["error_document_count"] == 1


# -- The server-folder source, at the API edge --------------------


@pytest.fixture
def volume_api_app(app_engine: AsyncEngine, tmp_path: Path) -> tuple[FastAPI, Path]:
    """An app whose registry serves `local_volume` for one tmp root."""
    root = tmp_path / "vol"
    root.mkdir()
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    registry.register(
        GROUP_KNOWLEDGE_SOURCES,
        "local_volume",
        LocalVolumeKnowledgeSource(roots=(root.resolve(),)),
        plugin="tests",
    )
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p7-test-secret-0123456789abcdef"),
    )
    return app, root


@pytest.fixture
async def volume_api(
    volume_api_app: tuple[FastAPI, Path],
) -> AsyncIterator[tuple[httpx.AsyncClient, Path]]:
    app, root = volume_api_app
    client = await _register(app)
    yield client, root
    await client.aclose()


async def test_a_server_folder_document_is_created_with_its_walk_config(
    volume_api: tuple[httpx.AsyncClient, Path],
) -> None:
    api, root = volume_api
    kb_id = await _create_kb(api, "Volume KB")
    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "local_volume",
            "path": str(root / "docs"),
            "glob": "**/*.md",
            "mime_allowlist": ["text/markdown"],
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    assert doc["source_kind"] == "local_volume"
    assert doc["uri"] == str(root / "docs")


async def test_a_path_outside_the_roots_is_refused_at_create(
    volume_api: tuple[httpx.AsyncClient, Path], tmp_path: Path
) -> None:
    """The checkpoint's other half: the refusal lands in the form the user is
    looking at, not half an hour later inside a sweep."""
    api, _root = volume_api
    kb_id = await _create_kb(api, "Escape KB")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "local_volume", "path": str(tmp_path / "elsewhere")},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "outside the folders" in resp.text


async def test_a_relative_path_is_refused_at_create(
    volume_api: tuple[httpx.AsyncClient, Path],
) -> None:
    api, _root = volume_api
    kb_id = await _create_kb(api, "Relative KB")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "local_volume", "path": "docs/handbook"},
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "absolute" in resp.text


async def test_a_missing_path_is_refused_at_create(
    volume_api: tuple[httpx.AsyncClient, Path],
) -> None:
    api, _root = volume_api
    kb_id = await _create_kb(api, "Pathless KB")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "local_volume"},
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "path is required" in resp.text


async def test_the_source_is_refused_where_it_is_not_enabled(api: httpx.AsyncClient) -> None:
    """The default app has no volume roots, so the source never registered.
    "This server does not offer that" beats a document that sits at `pending`
    until someone reads a worker log."""
    kb_id = await _create_kb(api, "No Volumes KB")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "local_volume", "path": "/srv/docs"},
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "no source of kind 'local_volume' is available" in resp.text


async def test_field_mapping_is_refused_for_a_folder(
    volume_api: tuple[httpx.AsyncClient, Path],
) -> None:
    """The picker previews one file; a folder's members are not known until the
    walk runs. Refused in its own words rather than as a missing upload body."""
    api, root = volume_api
    kb_id = await _create_kb(api, "Preview KB")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/preview",
        json={"source_kind": "local_volume", "path": str(root)},
        headers=CSRF,
    )
    assert resp.status_code == 422
    assert "server folder" in resp.text


# -- Documents on a declarative source ----------------------------

_API_SOURCE_SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
    "records": {"id_key": "id", "embed_keys": ["subject"], "metadata_keys": ["status"]},
}


async def _install_api_source(engine: AsyncEngine, kb_id: str) -> str:
    """Install the spec into whichever workspace this KB belongs to.

    Read back rather than passed in: the API's workspace comes from the
    registered session, so the KB is the only handle a test has on it.
    """
    from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES
    from tamtree_server.plugins.declarative import upsert_declarative_extension

    async with engine.begin() as conn:
        workspace_id = str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
                )
            ).scalar_one()
        )
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await upsert_declarative_extension(
            conn,
            workspace_id=workspace_id,
            family=GROUP_KNOWLEDGE_SOURCES,
            name=_API_SOURCE_SPEC["kind"],
            spec=_API_SOURCE_SPEC,
        )
    return workspace_id


async def test_a_document_can_be_created_on_a_declarative_source(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The kind is not in any list core ships — it is a row this workspace
    installed, and that is the whole point of the declarative tier."""
    kb_id = await _create_kb(api, "Tickets KB")
    await _install_api_source(admin_engine, kb_id)

    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={
            "source_kind": "acme-tickets",
            "config": {"project": "SUP"},
            "credential_id": "cred-1",
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    doc = created.json()
    assert doc["source_kind"] == "acme-tickets"
    assert doc["uri"] == "acme-tickets"

    async with admin_engine.connect() as conn:
        config = (
            await conn.execute(
                text("SELECT source_config FROM kb_documents WHERE id = :id"), {"id": doc["id"]}
            )
        ).scalar_one()
    stored = json.loads(config) if isinstance(config, str) else dict(config)
    # The source's own params, untouched, plus the credential binding as
    # plumbing beside them.
    assert stored == {"project": "SUP", "credential_id": "cred-1"}


async def test_an_unknown_source_kind_is_refused_with_what_is_served(
    api: httpx.AsyncClient,
) -> None:
    kb_id = await _create_kb(api, "Unknown Source KB")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "not-installed", "config": {}},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "no source of kind 'not-installed'" in resp.text
    # Names what *is* available, because "unknown" alone leaves the reader
    # guessing whether they mistyped or never installed it.
    assert "upload" in resp.text


async def test_a_declarative_source_is_swept_like_any_other(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`kind_is_re_syncable` resolves both tiers, so a declarative source is
    re-fetchable without core knowing it exists — and "Sync now" offers it."""
    kb_id = await _create_kb(api, "Swept Tickets KB")
    await _install_api_source(admin_engine, kb_id)
    await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "acme-tickets", "config": {"project": "SUP"}},
        headers=CSRF,
    )

    synced = await api.post(f"/api/knowledge-bases/{kb_id}/sync", headers=CSRF)
    assert synced.status_code == 200, synced.text
    assert [item["source_kind"] for item in synced.json()["items"]] == ["acme-tickets"]


# -- Workflow provenance -------------------------------------------------


async def _seed_workflow_document(
    admin: AsyncEngine,
    kb_id: str,
    *,
    run_id: str,
    flow_name: str = "Nightly crawl",
    doc_key: str = "handbook",
    chunk_count: int = 4,
    status: str = "succeeded",
) -> str:
    """A run, its flow, and one document a pipeline would have written from it.

    Written with the superuser engine for the reason `_seed_one_chunk` is: the
    point is to reach the state a completed workflow run leaves behind, not to
    execute one.
    """
    async with admin.begin() as conn:
        workspace_id = (
            await conn.execute(
                text("SELECT workspace_id FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
            )
        ).scalar_one()
        flow_id = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'pipeline')"
            ),
            {"id": flow_id, "ws": workspace_id, "name": flow_name},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type,"
                " started_at, completed_at)"
                " VALUES (:id, :ws, :flow, 1, CAST(:status AS run_status), 'api',"
                " now() - interval '1 minute', now())"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id, "status": status},
        )
        document_id = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, status, chunk_count)"
                " VALUES (:id, :ws, :kb, 'workflow', CAST(:cfg AS jsonb), :uri, 'ready', :chunks)"
            ),
            {
                "id": document_id,
                "ws": workspace_id,
                "kb": kb_id,
                "cfg": json.dumps(
                    {"doc_key": doc_key, "run_id": run_id, "workflow_id": "", "node_id": "index"}
                ),
                "uri": doc_key,
                "chunks": chunk_count,
            },
        )
    return document_id


async def test_indexing_runs_names_the_flows_that_fed_the_kb(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    kb_id = await _create_kb(api, name="Fed KB")
    run_id = str(uuid.uuid4())
    await _seed_workflow_document(admin_engine, kb_id, run_id=run_id, chunk_count=4)

    runs = await api.get(f"/api/knowledge-bases/{kb_id}/indexing-runs")
    assert runs.status_code == 200, runs.text
    items = runs.json()["items"]
    assert len(items) == 1
    assert items[0]["run_id"] == run_id
    assert items[0]["flow_name"] == "Nightly crawl"
    assert items[0]["status"] == "succeeded"
    # Counted off `kb_documents`, so these are what the run put *in this base* —
    # not what it did overall.
    assert (items[0]["documents"], items[0]["chunks"]) == (1, 4)
    assert items[0]["started_at"] and items[0]["finished_at"]


async def test_indexing_runs_aggregates_a_runs_documents_into_one_row(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """One run writing ten documents is one row, not ten — the panel answers
    "what did that run do", and a row per document would bury it."""
    kb_id = await _create_kb(api, name="Batch KB")
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        workspace_id = (
            await conn.execute(
                text("SELECT workspace_id FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
            )
        ).scalar_one()
        flow_id = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, 'Batch', 'pipeline')"
            ),
            {"id": flow_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type,"
                " started_at) VALUES (:id, :ws, :flow, 1, 'succeeded', 'api', now())"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
        for index in range(3):
            await conn.execute(
                text(
                    "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind,"
                    " source_config, uri, status, chunk_count)"
                    " VALUES (:id, :ws, :kb, 'workflow', CAST(:cfg AS jsonb), :uri, 'ready', 2)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "ws": workspace_id,
                    "kb": kb_id,
                    "cfg": json.dumps({"doc_key": f"d{index}", "run_id": run_id}),
                    "uri": f"d{index}",
                },
            )

    items = (await api.get(f"/api/knowledge-bases/{kb_id}/indexing-runs")).json()["items"]
    assert len(items) == 1
    assert (items[0]["documents"], items[0]["chunks"]) == (3, 6)


async def test_indexing_runs_ignores_documents_from_other_sources(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A source that happens to keep something called `run_id` in its own config
    must not appear here — a row linking to a run id belonging to a vendor's API
    would be worse than no row at all."""
    kb_id = await _create_kb(api, name="Mixed KB")
    async with admin_engine.begin() as conn:
        workspace_id = (
            await conn.execute(
                text("SELECT workspace_id FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
            )
        ).scalar_one()
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, status) VALUES (:id, :ws, :kb, 'api', CAST(:cfg AS jsonb), 'tickets',"
                " 'ready')"
            ),
            {
                "id": str(uuid.uuid4()),
                "ws": workspace_id,
                "kb": kb_id,
                "cfg": json.dumps({"run_id": "vendor-run-77"}),
            },
        )

    assert (await api.get(f"/api/knowledge-bases/{kb_id}/indexing-runs")).json()["items"] == []


async def test_a_document_carries_its_run_only_when_a_workflow_wrote_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`run_id` on the DTO, lifted out of `source_config` — which is *not*
    returned, because a source's config holds its credential binding and its
    vendor params and a documents list has no business carrying either."""
    kb_id = await _create_kb(api, name="Provenance KB")
    run_id = str(uuid.uuid4())
    await _seed_workflow_document(admin_engine, kb_id, run_id=run_id)
    await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "url", "url": "https://example.com/policy.txt"},
        headers=CSRF,
    )

    items = (await api.get(f"/api/knowledge-bases/{kb_id}/documents")).json()["items"]
    by_kind = {item["source_kind"]: item for item in items}
    assert by_kind["workflow"]["run_id"] == run_id
    assert by_kind["url"]["run_id"] is None
    assert "source_config" not in by_kind["workflow"]


async def test_indexing_runs_on_another_workspaces_kb_is_404(
    api: httpx.AsyncClient, ws_app: FastAPI
) -> None:
    """and the same shape every other KB route takes: cross-workspace is a
    404, not a 403 — a 403 would confirm the knowledge base exists."""
    kb_id = await _create_kb(api, name="Mine")
    other = await _register(ws_app)
    try:
        assert (await other.get(f"/api/knowledge-bases/{kb_id}/indexing-runs")).status_code == 404
    finally:
        await other.aclose()


async def test_a_pipeline_naming_an_uninstalled_stage_is_refused(api: httpx.AsyncClient) -> None:
    """Said at write time, not discovered as a fallback on every ingest."""
    resp = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Piped",
            "pipeline": {"parser": {"name": "docling"}, "enrichers": [{"name": "raptor"}]},
        },
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    message = resp.json()["error"]["message"]
    assert "parser 'docling'" in message and "enricher 'raptor'" in message


async def test_a_pipeline_of_built_ins_round_trips_and_can_be_cleared(
    api: httpx.AsyncClient,
) -> None:
    created = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Built-in stages",
            "pipeline": {"parser": {"name": "markdown"}, "chunker": {"name": "heading"}},
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert kb["pipeline"]["parser"]["name"] == "markdown"
    assert kb["pipeline"]["on_error"] == "fallback"
    cleared = await api.patch(
        f"/api/knowledge-bases/{kb['id']}", json={"pipeline": None}, headers=CSRF
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["pipeline"] is None


async def test_a_query_pipeline_round_trips_and_names_unknown_transforms(
    api: httpx.AsyncClient,
) -> None:
    """The built-in transforms are installed, a made-up one is refused at
    write time, and `null` turns them off."""
    refused = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Transformed",
            "query_pipeline": {"transforms": [{"name": "multi_query"}, {"name": "rag-fusion"}]},
        },
        headers=CSRF,
    )
    assert refused.status_code == 422, refused.text
    assert "rag-fusion" in refused.json()["error"]["message"]

    created = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Transformed",
            "query_pipeline": {
                "transforms": [{"name": "condense"}, {"name": "multi_query", "params": {"n": 2}}],
                "weight": 2,
            },
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert [t["name"] for t in kb["query_pipeline"]["transforms"]] == ["condense", "multi_query"]
    assert kb["query_pipeline"]["weight"] == 2
    cleared = await api.patch(
        f"/api/knowledge-bases/{kb['id']}", json={"query_pipeline": None}, headers=CSRF
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["query_pipeline"] is None


# -- Drafts ----------------------------------------------


async def test_a_draft_saves_unbound_takes_no_documents_and_publishes_once_bound(
    api: httpx.AsyncClient,
) -> None:
    """The wizard saves a draft from its first step, before anyone has chosen
    where the knowledge lives. A draft keeps the wizard's state, takes no
    documents, and finishing it needs a home."""
    only_a_name = await api.post("/api/knowledge-bases", json={"name": "Not yet"}, headers=CSRF)
    assert only_a_name.status_code == 422  # only a draft may be unbound

    created = await api.post(
        "/api/knowledge-bases",
        json={"name": "Handbook", "status": "draft", "draft": {"step": 1}},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb = created.json()
    assert kb["status"] == "draft" and kb["backing"] is None and kb["draft"] == {"step": 1}
    listed = (await api.get("/api/knowledge-bases")).json()["items"]
    assert [(item["name"], item["status"]) for item in listed] == [("Handbook", "draft")]

    saved = await api.patch(
        f"/api/knowledge-bases/{kb['id']}",
        json={"draft": {"step": 4, "asset_ids": ["a"]}},
        headers=CSRF,
    )
    assert saved.json()["draft"] == {"step": 4, "asset_ids": ["a"]}

    document = await api.post(
        f"/api/knowledge-bases/{kb['id']}/documents",
        json={"source_kind": "upload", "text": "hello", "filename": "a.txt"},
        headers=CSRF,
    )
    assert document.status_code == 409 and document.json()["error"]["code"] == "draft"

    homeless = await api.post(f"/api/knowledge-bases/{kb['id']}/publish", headers=CSRF)
    assert homeless.status_code == 409 and homeless.json()["error"]["code"] == "needs_storage"

    await api.patch(
        f"/api/knowledge-bases/{kb['id']}", json=await api_memory_backing(api), headers=CSRF
    )
    published = await api.post(f"/api/knowledge-bases/{kb['id']}/publish", headers=CSRF)
    assert published.status_code == 200, published.text
    assert published.json()["status"] == "active" and published.json()["draft"] == {}
    again = await api.post(f"/api/knowledge-bases/{kb['id']}/publish", headers=CSRF)
    assert again.status_code == 200 and again.json()["status"] == "active"

    late = await api.patch(
        f"/api/knowledge-bases/{kb['id']}", json={"draft": {"step": 2}}, headers=CSRF
    )
    assert late.status_code == 409


async def test_an_upload_document_reads_its_bytes_from_an_asset(api: httpx.AsyncClient) -> None:
    """The wizard's files go to Assets first; Finish names them by id."""
    kb_id = await _create_kb(api)
    asset = (
        await api.post(
            "/api/assets",
            files={"file": ("policy.md", b"# Leave\nTwenty days.", "text/markdown")},
            data={"folder": "knowledge"},
            headers=CSRF,
        )
    ).json()

    created = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "upload", "asset_id": asset["id"]},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    assert created.json()["uri"] == "policy.md"
    assert created.json()["mime_type"] == "text/markdown"

    await api.delete(f"/api/assets/{asset['id']}", headers=CSRF)
    gone = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents",
        json={"source_kind": "upload", "asset_id": asset["id"]},
        headers=CSRF,
    )
    assert gone.status_code == 409 and gone.json()["error"]["code"] == "asset_expired"


async def test_reingest_reads_an_upload_from_its_asset_while_it_is_in_assets(
    api: httpx.AsyncClient,
) -> None:
    """An upload made from an asset remembers it. Re-ingest and re-index
    read the file from Assets while it is there; once it is gone (trashed,
    expired, deleted) the document needs a re-upload, as before."""
    kb_id = await _create_kb(api)
    asset = (
        await api.post(
            "/api/assets",
            files={"file": ("policy.pdf", b"%PDF-1.4 leave policy", "application/pdf")},
            data={"folder": "knowledge"},
            headers=CSRF,
        )
    ).json()
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "upload", "asset_id": asset["id"]},
            headers=CSRF,
        )
    ).json()
    assert doc["asset_id"] == asset["id"]

    again = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}/reingest", headers=CSRF
    )
    assert again.status_code == 200, again.text
    assert again.json()["status"] != "needs_reupload"
    reindexed = (await api.post(f"/api/knowledge-bases/{kb_id}/reindex", headers=CSRF)).json()
    assert [d["status"] for d in reindexed["items"]] != ["needs_reupload"]

    await api.delete(f"/api/assets/{asset['id']}", headers=CSRF)  # to the trash
    gone = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}/reingest", headers=CSRF
    )
    assert gone.json()["status"] == "needs_reupload"


async def test_reingest_of_an_upload_with_no_asset_still_needs_the_file(
    api: httpx.AsyncClient,
) -> None:
    kb_id = await _create_kb(api)
    doc = (
        await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "upload", "text": "hello", "filename": "a.txt"},
            headers=CSRF,
        )
    ).json()
    assert doc["asset_id"] is None
    again = await api.post(
        f"/api/knowledge-bases/{kb_id}/documents/{doc['id']}/reingest", headers=CSRF
    )
    assert again.json()["status"] == "needs_reupload"


async def test_document_list_pages_newest_first(api: httpx.AsyncClient) -> None:
    """`limit` + `cursor` page a knowledge base's documents."""
    kb_id = await _create_kb(api)
    for i in range(5):
        created = await api.post(
            f"/api/knowledge-bases/{kb_id}/documents",
            json={"source_kind": "url", "url": f"https://example.com/{i}.txt"},
            headers=CSRF,
        )
        assert created.status_code == 201, created.text
    url = f"/api/knowledge-bases/{kb_id}/documents"
    every = [item["id"] for item in (await api.get(url)).json()["items"]]
    assert len(every) == 5
    assert await walk_pages(api, url) == every
