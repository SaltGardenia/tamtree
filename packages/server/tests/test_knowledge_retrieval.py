"""The extracted `KnowledgeRetrievalService` and the search
endpoint it backs.

The service is the single seam every retrieval path goes through, so what is
tested here is config resolution — per-call args over KB defaults, filter
merging, the k clamp, the score floor — plus the `used` echo the playground
renders. The tool runtime's own behaviour stays pinned by
`test_knowledge_search.py`, which passes unmodified across the extraction and is
the regression proof that this refactor changed no retrieval semantics.
"""

import asyncio
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.groups import GROUP_EMBEDDING_PROVIDERS, GROUP_RERANKERS
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.knowledge.ingest import PostgresKbStore, ServerIngestor
from tamtree_server.knowledge.retrieval import (
    KnowledgeBaseNotFoundError,
    KnowledgeRetrievalService,
)
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import (
    MEMORY_STORE,
    InMemoryVectorStore,
    api_memory_backing,
    install_memory_store,
    memory_kb_columns,
)

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x07" * 32

# Two documents with disjoint vocabulary, so keyword and dense modes have
# unambiguous and *different* best hits — enough for filters, thresholds and
# mode overrides to be told apart from each other.
_FRUIT = b"apple banana cherry date elderberry fig grape honeydew kiwi lemon"
_LEDGER = b"quarterly revenue exceeded every forecast in the annual ledger report"


class FakeModels:
    """Resolves to the `fake` provider, whose embeddings are deterministic and
    8-dimensional — no network, and stable rankings across runs."""

    _PROFILE: ClassVar[dict[str, Any]] = {
        "id": "11111111-1111-1111-1111-111111111111",
        "name": "fake",
        "provider": "fake",
        "model": "fakemodel",
        "params": {},
        "api_key": None,
        "is_default": True,
    }

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return self._PROFILE

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        return await self.resolve_profile(workspace_id, None)

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        return [self._PROFILE]

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        return {"ok": True, "message": "connected", "latency_ms": 0}

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return None


@pytest.fixture
def registry(engine_role_engine: AsyncEngine) -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    return reg


def _memory(registry: PluginRegistry) -> InMemoryVectorStore:
    store = registry.vector_stores()[MEMORY_STORE]
    assert isinstance(store, InMemoryVectorStore)
    return store


async def _seed_workspace(admin: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _seed_kb(admin: AsyncEngine, ws: str, **columns: Any) -> str:
    kb = str(uuid.uuid4())
    # Every KB names a store; the tests' is the in-memory one.
    columns = {**await memory_kb_columns(admin, ws), **columns}
    extra_names = "".join(f", {name}" for name in columns)
    extra_binds = "".join(f", :{name}" for name in columns)
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                f" chunk_target_tokens, chunk_overlap_pct{extra_names})"
                f" VALUES (:id, :ws, :name, 'fake', 20, 0{extra_binds})"
            ),
            {"id": kb, "ws": ws, "name": f"KB {kb[:8]}", **columns},
        )
    return kb


async def _ingest(
    admin: AsyncEngine,
    engine_role: AsyncEngine,
    registry: PluginRegistry,
    ws: str,
    kb: str,
    body: bytes,
    *,
    uri: str,
) -> str:
    doc, ref = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, uri,"
                " source_config) VALUES (:id, :ws, :kb, 'upload', :uri, CAST(:cfg AS jsonb))"
            ),
            {"id": doc, "ws": ws, "kb": kb, "uri": uri, "cfg": f'{{"content_ref": "{ref}"}}'},
        )
    store = InMemoryObjectStore()
    await store.put_bytes(ref, body)
    plan = await PostgresKbStore(engine_role).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    return doc


def _service(engine_role: AsyncEngine, registry: PluginRegistry) -> KnowledgeRetrievalService:
    return KnowledgeRetrievalService(engine=engine_role, registry=registry, models=FakeModels())


# -- the service ---------------------------------------------------------------


async def test_unknown_kb_raises_a_typed_error(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A distinct exception type, because the HTTP endpoint owes a 404 and the
    tool runtime owes a readable tool failure — neither is a crash."""
    ws = await _seed_workspace(admin_engine)
    with pytest.raises(KnowledgeBaseNotFoundError):
        await _service(engine_role_engine, registry).search(ws, str(uuid.uuid4()), "anything")


async def test_a_kb_in_another_workspace_is_not_found(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The kb_id alone is not authority. Workspace B holding A's kb_id gets
    the same answer as if the KB did not exist."""
    ws_a = await _seed_workspace(admin_engine)
    ws_b = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws_a)
    await _ingest(admin_engine, engine_role_engine, registry, ws_a, kb, _FRUIT, uri="fruit.txt")

    service = _service(engine_role_engine, registry)
    assert (await service.search(ws_a, kb, "banana")).chunks
    with pytest.raises(KnowledgeBaseNotFoundError):
        await service.search(ws_b, kb, "banana")


async def test_used_echoes_the_effective_config(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(
        admin_engine,
        ws,
        retriever_mode="hybrid",
        retriever_top_k=4,
        retriever_hybrid_alpha=0.7,
        distance_metric="l2",
    )
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    service = _service(engine_role_engine, registry)

    defaults = (await service.search(ws, kb, "banana")).used
    assert (defaults.mode, defaults.k) == ("hybrid", 4)
    assert defaults.alpha == pytest.approx(0.7)
    assert defaults.distance_metric == "l2"
    assert defaults.embed_profile == "fake"
    assert defaults.vector_store == "memory"

    # Per-call args win over the KB's defaults, and `used` reports what ran —
    # not what the KB is configured with.
    overridden = (await service.search(ws, kb, "banana", mode="keyword", k=2, alpha=0.1)).used
    assert (overridden.mode, overridden.k) == ("keyword", 2)
    assert overridden.alpha == pytest.approx(0.1)


async def test_k_is_clamped_to_the_supported_range(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    service = _service(engine_role_engine, registry)

    assert (await service.search(ws, kb, "banana", k=500)).used.k == 50
    assert (await service.search(ws, kb, "banana", k=0)).used.k == 1


async def test_threshold_post_filters_and_shrinks_chunk_ids(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The score floor must reach `chunk_ids` too: groundedness judges against
    what the caller was actually shown, so a filtered-out chunk appearing there
    would have the guardrail crediting evidence nobody saw."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    service = _service(engine_role_engine, registry)

    unfiltered = await service.search(ws, kb, "banana", k=10)
    assert unfiltered.chunks
    assert unfiltered.chunk_ids == [chunk.id for chunk in unfiltered.chunks]

    # A floor above every achievable score empties the result entirely.
    floored = await service.search(ws, kb, "banana", k=10, threshold=99.0)
    assert floored.chunks == []
    assert floored.chunk_ids == []


async def test_per_call_filters_merge_over_kb_defaults(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A KB-level filter is a scoping rule, not a suggestion: a caller may
    narrow it with new keys but cannot shed the keys it already sets."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    doc = await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    # Tag the chunks directly — the behaviour under test is filter *merging*,
    # not where metadata comes from.
    _memory(registry).set_metadata(ws, kb, document_id=doc, metadata={"lang": "en"})
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET retriever_filters = CAST(:f AS jsonb) WHERE id = :id"),
            {"f": '{"lang": "en"}', "id": kb},
        )
    service = _service(engine_role_engine, registry)

    assert (await service.search(ws, kb, "banana", k=10)).chunks
    # A per-call key the chunks do not carry narrows to nothing...
    assert (await service.search(ws, kb, "banana", k=10, filters={"tier": 9})).chunks == []
    # ...while overriding the KB's own key to a non-matching value also empties
    # it, which is what "call keys win" means for a key already present.
    assert (await service.search(ws, kb, "banana", k=10, filters={"lang": "fr"})).chunks == []


async def test_explain_ranks_are_absent_unless_requested(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    service = _service(engine_role_engine, registry)

    plain = await service.search(ws, kb, "banana", k=5)
    assert plain.chunks
    assert all(c.dense_rank is None and c.keyword_rank is None for c in plain.chunks)

    explained = await service.search(ws, kb, "banana", k=5, explain=True)
    assert explained.chunks
    assert any(c.dense_rank is not None or c.keyword_rank is not None for c in explained.chunks)


async def test_document_title_falls_back_to_the_uri(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Documents get real titles; until then the uri is the best name
    available, and it must be joined per hit rather than left blank."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="handbook.txt")
    result = await _service(engine_role_engine, registry).search(ws, kb, "banana", k=5)
    assert result.chunks
    assert all(chunk.document_title == "handbook.txt" for chunk in result.chunks)


async def test_keyword_mode_needs_no_embedding_profile(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A keyword-only search must not pay for — or depend on — an embedding
    call. Proved with a resolver that raises if it is ever consulted."""

    class ExplodingModels(FakeModels):
        async def resolve_profile(
            self, workspace_id: str, name: str | None = None
        ) -> dict[str, Any] | None:
            raise AssertionError("keyword mode must not resolve an embedding profile")

    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _LEDGER, uri="ledger.txt")

    service = KnowledgeRetrievalService(
        engine=engine_role_engine, registry=registry, models=ExplodingModels()
    )
    result = await service.search(ws, kb, "revenue", mode="keyword", k=5)
    assert result.chunks


# -- Neighbour expansion ------------------------------------------

# Ten short sentences, chunked at 20 tokens with no overlap, so the document
# lands as several ordered chunks and "the piece before this one" is a question
# with an answer.
_ORDERED = (
    b"Alpha opens the report. Bravo follows alpha closely. Charlie explains bravo. "
    b"Delta contradicts charlie. Echo resolves delta. Foxtrot summarises echo. "
    b"Golf introduces a new topic. Hotel expands on golf. India closes hotel. "
    b"Juliett ends the report."
)


async def test_neighbours_are_appended_beside_their_hit_and_flagged(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Context chunks ride next to the result they belong to, marked and
    unscored — a flat appendix would lose which hit each one explains."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_top_k=1)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _ORDERED, uri="report.txt")

    plain = await _service(engine_role_engine, registry).search(ws, kb, "charlie")
    expanded = await _service(engine_role_engine, registry).search(
        ws, kb, "charlie", neighbor_radius=1
    )

    assert [c.is_context for c in plain.chunks] == [False]
    assert expanded.chunks[0].is_context is False
    assert expanded.chunks[0].id == plain.chunks[0].id
    assert len(expanded.chunks) > 1
    assert all(c.is_context for c in expanded.chunks[1:])
    assert all(c.score == 0.0 for c in expanded.chunks[1:])
    hit_ord = expanded.chunks[0].ord
    assert all(abs(c.ord - hit_ord) <= 1 for c in expanded.chunks[1:])


async def test_context_chunks_are_in_chunk_ids_for_groundedness(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Decided this explicitly: the guardrail judges against what the model
    was shown, and a context chunk is text the model read. Leaving it out would
    make a grounded answer look ungrounded."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_top_k=1)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _ORDERED, uri="report.txt")

    result = await _service(engine_role_engine, registry).search(
        ws, kb, "charlie", neighbor_radius=2
    )
    assert result.chunk_ids == [chunk.id for chunk in result.chunks]
    assert any(chunk.is_context for chunk in result.chunks)


async def test_a_chunk_is_never_returned_twice_however_it_was_reached(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Two adjacent hits are each other's neighbours, and two hits three apart
    share one. Left alone the same text would be answered twice and counted
    twice by the groundedness judge."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_top_k=5)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _ORDERED, uri="report.txt")

    result = await _service(engine_role_engine, registry).search(
        ws, kb, "charlie delta echo", neighbor_radius=2
    )
    ids = [chunk.id for chunk in result.chunks]
    assert len(ids) == len(set(ids))
    # A chunk that ranked is never also emitted as somebody else's context.
    ranked = {chunk.id for chunk in result.chunks if not chunk.is_context}
    context = {chunk.id for chunk in result.chunks if chunk.is_context}
    assert not (ranked & context)


async def test_the_kb_default_radius_applies_and_an_explicit_zero_overrides_it(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_top_k=1, retriever_neighbor_radius=1)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _ORDERED, uri="report.txt")

    result = await _service(engine_role_engine, registry).search(ws, kb, "charlie")
    assert result.used.neighbor_radius == 1
    assert any(chunk.is_context for chunk in result.chunks)

    # An explicit 0 turns it off rather than reading as "unset" and falling back
    # to the KB's 1 — the distinction `k`'s sentinel deliberately does not make,
    # because here 0 is a meaningful value rather than an empty box.
    off = await _service(engine_role_engine, registry).search(ws, kb, "charlie", neighbor_radius=0)
    assert off.used.neighbor_radius == 0
    assert not any(chunk.is_context for chunk in off.chunks)


async def test_an_out_of_range_radius_clamps_rather_than_failing(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Same bargain as `k`: the caller asked for more context than the design
    offers, and failing the search teaches nothing the clamp does not."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_top_k=1)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _ORDERED, uri="report.txt")

    result = await _service(engine_role_engine, registry).search(
        ws, kb, "charlie", neighbor_radius=99
    )
    assert result.used.neighbor_radius == 2


async def test_expansion_happens_after_the_score_floor(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Otherwise context is fetched around chunks that are then discarded — work
    paid for and thrown away, around results nobody saw."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_top_k=5)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _ORDERED, uri="report.txt")

    result = await _service(engine_role_engine, registry).search(
        ws, kb, "charlie", threshold=99.0, neighbor_radius=2
    )
    assert result.chunks == [] and result.chunk_ids == []


async def test_tag_filtering_works_end_to_end_through_the_service(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The payoff: a document's tags reach chunk metadata at ingest, so a
    search can scope to them without knowing anything about documents."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    fruit = await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="a.txt")
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _LEDGER, uri="b.txt")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET tags = CAST(:tags AS jsonb) WHERE id = :id"),
            {"id": fruit, "tags": '["produce", "2026"]'},
        )
    # Tags reach chunks at ingest, so the tagged document has to be re-ingested
    # for the filter to see them — which is exactly what the PATCH copy says.
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, fruit)
    store = InMemoryObjectStore()
    await store.put_bytes(str(plan.source_config["content_ref"]), _FRUIT)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    service = _service(engine_role_engine, registry)
    tagged = await service.search(ws, kb, "banana", filters={"tags": ["produce"]})
    assert tagged.chunks and all(c.document_id == fruit for c in tagged.chunks)
    # Superset containment: one of several tags still matches.
    assert (await service.search(ws, kb, "banana", filters={"tags": ["2026"]})).chunks
    # And a tag the document does not carry matches nothing.
    assert (await service.search(ws, kb, "banana", filters={"tags": ["finance"]})).chunks == []


async def test_document_title_is_preferred_over_the_uri_once_there_is_one(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    doc = await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET title = 'Fruit basket' WHERE id = :id"), {"id": doc}
        )

    result = await _service(engine_role_engine, registry).search(ws, kb, "banana")
    assert result.chunks and all(c.document_title == "Fruit basket" for c in result.chunks)


# -- the endpoint --------------------------------------------------------------


@pytest.fixture
def app(app_engine: AsyncEngine, engine_role_engine: AsyncEngine) -> FastAPI:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=reg,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="search-test-secret-0123456789ab"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Search Tester",
                "email": f"search-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _api_kb(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> tuple[str, str]:
    """A KB created through the API, plus the workspace it landed in — needed
    because ingestion is seeded out of band with the superuser engine."""
    created = await api.post(
        "/api/knowledge-bases",
        json={
            "name": f"Searchable {uuid.uuid4().hex[:6]}",
            "embed_profile": "fake",
            **await api_memory_backing(api),
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    kb_id = created.json()["id"]
    async with admin_engine.begin() as conn:
        workspace_id = str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM knowledge_bases WHERE id = :id"), {"id": kb_id}
                )
            ).scalar_one()
        )
        # The endpoint resolves the embedding profile from the database, so the
        # workspace needs a real `fake` profile rather than the FakeModels stub.
        await conn.execute(
            text(
                "INSERT INTO model_profiles (workspace_id, name, provider, model, is_default)"
                " VALUES (:ws, 'fake', 'fake', 'fakemodel', true)"
            ),
            {"ws": workspace_id},
        )
    return kb_id, workspace_id


async def test_search_endpoint_also_searches_other_bases_and_names_each_chunks_base(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
) -> None:
    """The playground's "Also search" — one request, several bases, one list."""
    kb_id, ws = await _api_kb(api, admin_engine)
    other = await api.post(
        "/api/knowledge-bases",
        json={"name": "Ledger", "embed_profile": "fake", **await api_memory_backing(api)},
        headers=CSRF,
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb_id, _FRUIT, uri="fruit.txt")
    await _ingest(admin_engine, engine_role_engine, registry, ws, other_id, _LEDGER, uri="l.txt")

    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/search",
        json={"query": "banana revenue", "k": 4, "also_search": [other_id], "mode": "keyword"},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    assert {chunk["kb_id"] for chunk in resp.json()["chunks"]} == {kb_id, other_id}


async def test_golden_set_drafts_a_question_per_passage_without_saving_anything(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
) -> None:
    """Drafts come back with a retrieval check expecting their passage."""
    kb_id, ws = await _api_kb(api, admin_engine)
    long_text = b"Refunds are paid within thirty days of purchase for every plan we sell. " * 3
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb_id, long_text, uri="r.txt")

    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/golden-set", json={"count": 2, "k": 4}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    cases = resp.json()["cases"]
    assert cases and all(case["input"] for case in cases)
    (check,) = cases[0]["assertions"]
    assert check["type"] == "retrieval_recall_at_k" and check["k"] == 4
    assert len(check["expected_chunks"]) == 1


async def test_search_endpoint_returns_ranked_chunks_and_used(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
) -> None:
    kb_id, ws = await _api_kb(api, admin_engine)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb_id, _FRUIT, uri="fruit.txt")

    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/search",
        json={"query": "banana", "k": 3, "explain": True},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["chunks"], "the seeded chunk should be retrievable"
    first = payload["chunks"][0]
    assert first["document_title"] == "fruit.txt"
    assert set(first) >= {"id", "document_id", "ord", "text", "score", "metadata"}
    assert first["dense_rank"] is not None or first["keyword_rank"] is not None
    # The stage trace, by name — durations differ every run.
    assert [stage["name"] for stage in payload["used"].pop("stages")] == ["retrieve", "cite"]
    assert payload["used"] == {
        "mode": "hybrid",
        "k": 3,
        "alpha": None,
        "distance_metric": "cosine",
        "embed_profile": "fake",
        "vector_store": "memory",
        "reranked": False,
        "neighbor_radius": 0,
        "degraded": None,
    }


async def test_search_explain_ranks_absent_by_default(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
) -> None:
    kb_id, ws = await _api_kb(api, admin_engine)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb_id, _FRUIT, uri="fruit.txt")
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/search", json={"query": "banana"}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    chunks = resp.json()["chunks"]
    assert chunks
    assert all(c["dense_rank"] is None and c["keyword_rank"] is None for c in chunks)


async def test_search_on_a_kb_in_another_workspace_is_404(
    app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """The cross-workspace check is the endpoint's load-bearing one: a 404 (not
    a 403) so the response does not confirm the id exists somewhere."""
    transport = httpx.ASGITransport(app=app)

    async def _client() -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=transport, base_url="http://test")
        resp = await client.post(
            "/api/auth/register",
            json={
                "name": "Tenant",
                "email": f"tenant-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert resp.status_code == 201, resp.text
        return client

    owner = await _client()
    intruder = await _client()
    try:
        kb_id = (
            await owner.post(
                "/api/knowledge-bases",
                json={
                    **await api_memory_backing(owner),
                    "name": "Private",
                    "embed_profile": "fake",
                },
                headers=CSRF,
            )
        ).json()["id"]
        resp = await intruder.post(
            f"/api/knowledge-bases/{kb_id}/search", json={"query": "anything"}, headers=CSRF
        )
        assert resp.status_code == 404, resp.text
    finally:
        await owner.aclose()
        await intruder.aclose()


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "x", "k": 0},
        {"query": "x", "k": 51},
        {"query": "x", "alpha": 1.5},
        {"query": "x", "mode": "fuzzy"},
        {"query": "x", "filters": {"lang": [1, 2]}},
    ],
)
async def test_search_validation_is_a_clean_422(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, body: dict[str, Any]
) -> None:
    kb_id, _ws = await _api_kb(api, admin_engine)
    resp = await api.post(f"/api/knowledge-bases/{kb_id}/search", json=body, headers=CSRF)
    assert resp.status_code == 422, resp.text


async def test_search_requires_authentication(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anon:
        resp = await anon.post(
            f"/api/knowledge-bases/{uuid.uuid4()}/search",
            json={"query": "anything"},
            headers=CSRF,
        )
        assert resp.status_code in (401, 403), resp.text


# -- The code tier for embeddings is reachable in production --------------


class _LocalEmbedder:
    """An in-process provider — the one case a LiteLLM route cannot express:
    a bundled model with no endpoint to call. Three dimensions, and
    deterministic, so a chunk and a query that were embedded by *it* land in the
    same space and a hit is a hit for the right reason."""

    name: ClassVar[str] = "localonnx"
    dim: ClassVar[int] = 3
    calls: ClassVar[list[list[str]]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        _LocalEmbedder.calls.append(list(texts))
        return [[float(text.lower().count("a")), float(len(text)), 0.5] for text in texts]


class LocalModels(FakeModels):
    """A profile naming the registered provider rather than a LiteLLM route."""

    _PROFILE: ClassVar[dict[str, Any]] = {
        **FakeModels._PROFILE,
        "name": "local",
        "provider": "localonnx",
        "model": "bge-small",
    }


@pytest.fixture
def local_registry(engine_role_engine: AsyncEngine) -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    reg.register(GROUP_EMBEDDING_PROVIDERS, "localonnx", _LocalEmbedder(), plugin="p")
    return reg


async def test_a_registered_provider_embeds_both_the_chunks_and_the_query(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, local_registry: PluginRegistry
) -> None:
    """The gap flagged, closed: `embed_texts` has taken a `registry`
    argument for a while and **no production call site passed it**, so the whole
    code tier was reachable only from `packages/ai`'s own tests — a dropdown
    offering a provider that could not run.

    Both sides are asserted, and the second is the one that matters. A KB whose
    chunks were embedded in-process and whose *queries* went out to a LiteLLM
    route would return results, in unrelated vector spaces, with nothing
    erroring — the same silent failure the drift guard exists for, from the
    other direction.
    """
    _LocalEmbedder.calls.clear()
    ws = await _seed_workspace(admin_engine)
    # The KB's profile *name* is beside the point here — `LocalModels` resolves
    # whatever it is asked for to the profile naming the registered provider,
    # which is what a workspace default pointing at one looks like.
    kb = await _seed_kb(admin_engine, ws)

    doc, ref = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, uri,"
                " source_config) VALUES (:id, :ws, :kb, 'upload', 'a.txt', CAST(:cfg AS jsonb))"
            ),
            {"id": doc, "ws": ws, "kb": kb, "cfg": f'{{"content_ref": "{ref}"}}'},
        )
    store = InMemoryObjectStore()
    await store.put_bytes(ref, _FRUIT)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine,
        registry=local_registry,
        object_store=store,
        models=LocalModels(),
    ).ingest(plan)

    assert result.embed_dim == 3, "the in-process provider produced the vectors, not LiteLLM"
    ingest_calls = len(_LocalEmbedder.calls)
    assert ingest_calls >= 1

    service = KnowledgeRetrievalService(
        engine=engine_role_engine, registry=local_registry, models=LocalModels()
    )
    found = await service.search(ws, kb, "banana", k=3, mode="dense")
    assert found.chunks, "a query embedded by the same provider must find the chunks"
    # The query went through the provider too — not through a router that would
    # have produced a vector of a different width in a different space.
    assert len(_LocalEmbedder.calls) == ingest_calls + 1
    assert _LocalEmbedder.calls[-1] == ["banana"]


# -- The re-ranking pass -------------------------------------------------


class _InvertingReranker:
    """Reverses whatever it is given, and records what it was given.

    Deliberately not a good re-ranker: what is under test is the *pipeline*
    — over-fetch, then rerank, then cut to k, then expand context, then apply
    the floor — and an inverting fake makes each of those steps observable from
    the result. Ranking quality belongs in `packages/ai`'s own tests.
    """

    name: ClassVar[str] = "llm"
    seen: ClassVar[list[dict[str, Any]]] = []

    async def rerank(
        self,
        workspace_id: str,
        query: str,
        candidates: list[Any],
        *,
        top_n: int,
        profile: dict[str, Any] | None,
    ) -> list[Any]:
        _InvertingReranker.seen.append(
            {
                "workspace_id": workspace_id,
                "candidates": len(candidates),
                "top_n": top_n,
                "profile": profile,
            }
        )
        from tamtree_plugin_sdk.vectorstore import ScoredChunk

        reversed_ = list(reversed(candidates))[:top_n]
        # Descending scores, as the Protocol requires — and on a different scale
        # from RRF, which is exactly why the floor cannot be applied before this.
        return [
            ScoredChunk(chunk=candidate.chunk, score=float(len(reversed_) - index))
            for index, candidate in enumerate(reversed_)
        ]


@pytest.fixture
def rerank_registry(engine_role_engine: AsyncEngine) -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    reg.register(GROUP_RERANKERS, "llm", _InvertingReranker(), plugin="p")
    return reg


async def _seed_corpus(
    admin: AsyncEngine, engine_role: AsyncEngine, registry: PluginRegistry, **kb_columns: Any
) -> tuple[str, str]:
    ws = await _seed_workspace(admin)
    kb = await _seed_kb(admin, ws, **kb_columns)
    await _ingest(admin, engine_role, registry, ws, kb, _FRUIT, uri="fruit.txt")
    await _ingest(admin, engine_role, registry, ws, kb, _LEDGER, uri="ledger.txt")
    return ws, kb


async def test_an_untouched_kb_does_not_rerank(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, rerank_registry: PluginRegistry
) -> None:
    """Re-ranking is off unless a profile was configured, so a KB nobody
    has touched runs exactly the pipeline it ran before."""
    _InvertingReranker.seen.clear()
    ws, kb = await _seed_corpus(admin_engine, engine_role_engine, rerank_registry)
    result = await _service(engine_role_engine, rerank_registry).search(ws, kb, "apple", k=2)
    assert _InvertingReranker.seen == []
    assert result.used.reranked is False


async def test_rerank_overfetches_then_cuts_to_k(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, rerank_registry: PluginRegistry
) -> None:
    """The whole point of the pass: re-ranking the same `k` retrieval already
    chose can only permute it. The candidate pool is what gives it something to
    reorder — and the caller still gets `k`."""
    _InvertingReranker.seen.clear()
    ws, kb = await _seed_corpus(admin_engine, engine_role_engine, rerank_registry)
    result = await _service(engine_role_engine, rerank_registry).search(
        ws, kb, "apple banana", k=1, rerank=True
    )
    assert len(_InvertingReranker.seen) == 1
    call = _InvertingReranker.seen[0]
    assert call["top_n"] == 1
    # Every chunk the corpus has, which is more than the one asked for: the
    # pool is what gives the re-ranker something to reorder.
    assert call["candidates"] > 1, "a candidate pool, not the answer"
    assert call["workspace_id"] == ws
    assert len(result.chunks) <= 1
    assert result.used.reranked is True


async def test_rerank_runs_before_the_relevance_floor(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, rerank_registry: PluginRegistry
) -> None:
    """The floor is calibrated against fusion scores; a re-ranker's are on a
    different scale entirely. Applying an RRF floor to those would drop
    everything or nothing, which is why the order is rerank → cut → floor."""
    _InvertingReranker.seen.clear()
    ws, kb = await _seed_corpus(admin_engine, engine_role_engine, rerank_registry)
    # A floor no RRF score would clear, but every reranked score does.
    result = await _service(engine_role_engine, rerank_registry).search(
        ws, kb, "apple banana", k=2, rerank=True, threshold=0.5
    )
    assert result.chunks, "the reranker's own scores are what the floor sees"


async def test_a_reranker_failure_is_not_a_failed_search(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A re-ranker exists to improve an ordering that was already usable."""

    class _Exploding:
        name: ClassVar[str] = "llm"

        async def rerank(self, *args: Any, **kwargs: Any) -> list[Any]:
            raise RuntimeError("provider is down")

    registry.register(GROUP_RERANKERS, "llm", _Exploding(), plugin="p")
    ws, kb = await _seed_corpus(admin_engine, engine_role_engine, registry)
    result = await _service(engine_role_engine, registry).search(ws, kb, "apple", k=2, rerank=True)
    assert result.chunks, "the search still answers"
    assert result.used.reranked is False, "and says plainly that it did not rerank"


async def test_rerank_false_beats_a_kb_that_has_it_on(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, rerank_registry: PluginRegistry
) -> None:
    """Three-valued on purpose: a caller who explicitly turned it off must get
    their answer, not the KB's."""
    _InvertingReranker.seen.clear()
    ws, kb = await _seed_corpus(
        admin_engine, engine_role_engine, rerank_registry, rerank_profile="fake"
    )
    result = await _service(engine_role_engine, rerank_registry).search(
        ws, kb, "apple", k=2, rerank=False
    )
    assert _InvertingReranker.seen == []
    assert result.used.reranked is False


async def test_a_configured_kb_reranks_and_ledgers_the_spend(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, rerank_registry: PluginRegistry
) -> None:
    """BC's cost rule. Tokens are **not** fabricated — `arerank` reports none
    and the fallback's usage is not threaded back through the Protocol — so the
    row records that the call happened, priced at zero, which is the same rule
     set for zero-token embeddings."""
    _InvertingReranker.seen.clear()
    ws, kb = await _seed_corpus(
        admin_engine, engine_role_engine, rerank_registry, rerank_profile="fake"
    )
    result = await _service(engine_role_engine, rerank_registry).search(ws, kb, "apple", k=2)
    assert result.used.reranked is True
    # The KB's profile was resolved and handed to the reranker.
    assert _InvertingReranker.seen[0]["profile"] is not None

    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT node_id, tokens_in, cost_usd FROM usage_ledger"
                    " WHERE workspace_id = :ws AND node_id = :node"
                ),
                {"ws": ws, "node": f"kb-rerank:{kb}"},
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].tokens_in == 0 and rows[0].cost_usd == 0


async def test_searching_an_unbound_kb_says_it_needs_storage(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A template-carried KB arrives unbound and answers nothing until
    bound — with `409 needs_storage`, never an empty result."""
    kb_id, _ws = await _api_kb(api, admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE knowledge_bases SET backing = NULL, vector_store = NULL,"
                " vector_store_connection_id = NULL WHERE id = :id"
            ),
            {"id": kb_id},
        )
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/search", json={"query": "banana"}, headers=CSRF
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "needs_storage"


async def test_a_provider_backed_kb_answers_through_the_same_service(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Batch A acceptance: a KB on a vector store and a KB on a
    provider answer `knowledge.search` with the same shape — the engine sees one
    interface, whichever backing a KB has."""
    from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_PROVIDERS
    from tamtree_plugin_sdk.testing import InMemoryKnowledgeProvider

    provider = InMemoryKnowledgeProvider()
    registry.register(GROUP_KNOWLEDGE_PROVIDERS, "memprov", provider, plugin="tests")
    ws = await _seed_workspace(admin_engine)
    on_store = await _seed_kb(admin_engine, ws)
    await _ingest(admin_engine, engine_role_engine, registry, ws, on_store, _FRUIT, uri="fruit.txt")
    on_provider = await _seed_kb(
        admin_engine, ws, backing="provider", provider="memprov", vector_store_connection_id=None
    )
    provider.seed(ws, on_provider, {"fruit": _FRUIT.decode()})

    service = _service(engine_role_engine, registry)
    stored = await service.search(ws, on_store, "banana", k=1)
    provided = await service.search(ws, on_provider, "banana", k=1)

    assert stored.chunks and provided.chunks
    assert type(stored.chunks[0]) is type(provided.chunks[0])
    assert "banana" in provided.chunks[0].text
    assert provided.chunk_ids == [chunk.id for chunk in provided.chunks]
    assert provider.requests[-1].workspace_id == ws, "the request is tenant-scoped"


# -- Budgets, the breaker, degraded modes ----------------


async def _set_budget(admin: AsyncEngine, kb: str, budget: dict[str, Any]) -> None:
    import json

    async with admin.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET provider_config = CAST(:c AS jsonb) WHERE id = :id"),
            {"c": json.dumps({"budget": budget}), "id": kb},
        )


async def test_a_store_that_keeps_timing_out_is_retried_then_store_unavailable(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Per-attempt timeout, one retry, then a typed error naming the
    connection — never an empty result (decision 7)."""
    from tamtree_plugin_sdk.knowledge_provider import StoreUnavailableError

    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_mode="keyword")
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    await _set_budget(admin_engine, kb, {"timeout_s": 0.05, "retries": 1, "backoff_s": 0.01})
    attempts = 0

    async def hangs(*_args: Any, **_kwargs: Any) -> list[Any]:
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(1)
        return []

    monkeypatch.setattr(InMemoryVectorStore, "keyword_search", hangs)
    with pytest.raises(StoreUnavailableError, match="memory connection") as raised:
        await _service(engine_role_engine, registry).search(ws, kb, "banana")
    assert "timed out" in str(raised.value)
    assert attempts == 2


async def test_the_breaker_stops_calling_a_store_that_keeps_failing(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tamtree_plugin_sdk.knowledge_provider import StoreUnavailableError

    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_mode="keyword")
    await _set_budget(admin_engine, kb, {"retries": 0})
    calls = 0

    async def refused(*_args: Any, **_kwargs: Any) -> list[Any]:
        nonlocal calls
        calls += 1
        raise ConnectionError("connection refused")

    monkeypatch.setattr(InMemoryVectorStore, "keyword_search", refused)
    service = _service(engine_role_engine, registry)
    for _ in range(5):  # the default threshold
        with pytest.raises(StoreUnavailableError):
            await service.search(ws, kb, "banana")
    with pytest.raises(StoreUnavailableError, match="not retrying"):
        await service.search(ws, kb, "banana")
    assert calls == 5, "an open circuit refuses without calling the store"


async def test_a_store_refusal_is_not_dressed_up_as_unavailable(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed request says nothing about whether the store is up: it
    surfaces as itself, unretried, and the breaker does not count it."""
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, retriever_mode="keyword")

    async def refuses(*_args: Any, **_kwargs: Any) -> list[Any]:
        raise ValueError("unsupported filter")

    monkeypatch.setattr(InMemoryVectorStore, "keyword_search", refuses)
    with pytest.raises(ValueError, match="unsupported filter"):
        await _service(engine_role_engine, registry).search(ws, kb, "banana")


async def test_degraded_an_unreachable_embedder_falls_back_to_keyword_and_says_so(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The store scores keywords itself, so it can still answer — worse,
    and recorded, never silently."""
    from tamtree_server.knowledge.providers import VectorStoreProvider

    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws)
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")
    await _set_budget(admin_engine, kb, {"retries": 0})

    async def embedder_down(*_args: Any, **_kwargs: Any) -> list[float]:
        raise ConnectionError("embedding provider unreachable")

    monkeypatch.setattr(VectorStoreProvider, "_embed_query", embedder_down)
    result = await _service(engine_role_engine, registry).search(ws, kb, "banana")
    assert result.chunks, "keyword search still finds it"
    assert result.used.mode == "keyword"
    assert result.used.degradations == ["embed_unavailable:keyword"]


async def test_degraded_a_failing_reranker_keeps_the_order_and_records_it(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
) -> None:
    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, rerank_profile="fake")
    await _ingest(admin_engine, engine_role_engine, registry, ws, kb, _FRUIT, uri="fruit.txt")

    class Broken:
        name: ClassVar[str] = "llm"

        async def rerank(self, *_args: Any, **_kwargs: Any) -> list[Any]:
            raise ConnectionError("reranker down")

    registry.register(GROUP_RERANKERS, "llm", Broken(), plugin="tests")
    result = await _service(engine_role_engine, registry).search(ws, kb, "banana", rerank=True)
    assert result.chunks
    assert result.used.reranked is False
    assert "rerank_unavailable" in result.used.degradations


# -- Restricted knowledge bases ----------------------------------------------------


async def test_a_restricted_base_shows_each_user_only_their_passages(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Chunks carry `allowed_principals` from their source; a restricted base
    filters on it, and a chunk with no list is shown to nobody."""
    from tamtree_plugin_sdk.vectorstore import Chunk
    from tamtree_server.knowledge.retrieval import KnowledgeBaseRestrictedError

    ws = await _seed_workspace(admin_engine)
    kb = await _seed_kb(admin_engine, ws, restricted=True, retriever_mode="keyword")
    store = _memory(registry)
    await store.ensure_collection(ws, kb, 8)
    await store.upsert(
        ws,
        kb,
        [
            Chunk(
                id=str(uuid.uuid4()),
                document_id=str(uuid.uuid4()),
                ord=0,
                text="salary bands for engineering",
                embedding=[0.1] * 8,
                metadata={"allowed_principals": ["alice", "hr"]},
            ),
            Chunk(
                id=str(uuid.uuid4()),
                document_id=str(uuid.uuid4()),
                ord=0,
                text="salary bands for sales",
                embedding=[0.1] * 8,
                metadata={"allowed_principals": ["bob"]},
            ),
            Chunk(
                id=str(uuid.uuid4()),
                document_id=str(uuid.uuid4()),
                ord=0,
                text="salary bands for everyone",
                embedding=[0.1] * 8,
                metadata={},
            ),
        ],
    )
    service = _service(engine_role_engine, registry)

    alice = await service.search(ws, kb, "salary bands", principal="alice")
    assert [c.text for c in alice.chunks] == ["salary bands for engineering"]
    bob = await service.search(ws, kb, "salary bands", principal="bob")
    assert [c.text for c in bob.chunks] == ["salary bands for sales"]
    with pytest.raises(KnowledgeBaseRestrictedError):
        await service.search(ws, kb, "salary bands")


async def test_restricted_round_trips_and_the_playground_says_why_it_refused(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    kb_id, _ = await _api_kb(api, admin_engine)
    patched = await api.patch(
        f"/api/knowledge-bases/{kb_id}", json={"restricted": True}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["restricted"] is True

    refused = await api.post(
        f"/api/knowledge-bases/{kb_id}/search", json={"query": "anything"}, headers=CSRF
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "restricted"
    as_alice = await api.post(
        f"/api/knowledge-bases/{kb_id}/search",
        json={"query": "anything", "principal": "alice"},
        headers=CSRF,
    )
    assert as_alice.status_code == 200, as_alice.text


async def test_searching_a_draft_kb_is_refused(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Nothing uses a draft. The search endpoint, the
    agent tool and workflow nodes all load the KB through the same config,
    which refuses a draft before anything is searched."""
    kb_id, _ws = await _api_kb(api, admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET status = 'draft' WHERE id = :id"), {"id": kb_id}
        )
    resp = await api.post(
        f"/api/knowledge-bases/{kb_id}/search", json={"query": "banana"}, headers=CSRF
    )
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "draft"
