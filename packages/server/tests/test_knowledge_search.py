"""P6.2 managed knowledge.search tool: ingest a KB, then retrieve through the
CompositeToolRuntime native path (dense / keyword / hybrid), and confirm chunk
ids come back for per-step groundedness capture."""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.tool_runtime import CompositeToolRuntime
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.tools import ToolLimits, ToolSpec
from tamtree_plugin_sdk.vectorstore import Chunk
from tamtree_server.knowledge_ingest import PostgresKbStore, ServerIngestor
from tamtree_server.knowledge_retrieval import EngineRetriever, KnowledgeRetrievalService
from tamtree_server.knowledge_search import ENTRYPOINT, KnowledgeSearchRuntime
from tamtree_testkit.vectorstore import (
    MEMORY_STORE,
    InMemoryVectorStore,
    install_memory_store,
    memory_kb_columns,
)

_FAKE_PROFILE: dict[str, Any] = {
    "id": "11111111-1111-1111-1111-111111111111",
    "name": "fake",
    "provider": "fake",
    "model": "fakemodel",
    "params": {},
    "api_key": None,
    "is_default": True,
}


class FakeModels:
    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return _FAKE_PROFILE

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        return await self.resolve_profile(workspace_id, None)

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        profile = await self.resolve_profile(workspace_id, profile_name)
        return [profile] if profile is not None else []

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


async def _seed_and_ingest(
    admin: AsyncEngine,
    engine_role: AsyncEngine,
    registry: PluginRegistry,
    *,
    ws: str | None = None,
    body: bytes = b"apple banana cherry date elderberry fig grape honeydew kiwi lemon",
) -> tuple[str, str]:
    """A KB with one ingested document — in a new workspace, or in `ws`."""
    kb, doc = str(uuid.uuid4()), str(uuid.uuid4())
    if ws is None:
        ws = str(uuid.uuid4())
        async with admin.begin() as conn:
            await conn.execute(
                text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
                {"id": ws, "s": f"ws-{ws[:8]}"},
            )
    backing = await memory_kb_columns(admin, ws)
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                " chunk_target_tokens, chunk_overlap_pct, retriever_mode,"
                " backing, vector_store, vector_store_connection_id)"
                " VALUES (:id, :ws, :name, 'fake', 20, 0, 'hybrid',"
                " :backing, :vector_store, :vector_store_connection_id)"
            ),
            {"id": kb, "ws": ws, "name": f"KB {kb[:8]}", **backing},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config)"
                " VALUES (:id, :ws, :kb, 'upload', CAST(:cfg AS jsonb))"
            ),
            {"id": doc, "ws": ws, "kb": kb, "cfg": '{"content_ref": "REF"}'},
        )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", body)
    plan = await PostgresKbStore(engine_role).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    return ws, kb


def _memory(registry: PluginRegistry) -> InMemoryVectorStore:
    store = registry.vector_stores()[MEMORY_STORE]
    assert isinstance(store, InMemoryVectorStore)
    return store


def _runtime(engine_role: AsyncEngine, registry: PluginRegistry) -> CompositeToolRuntime:
    return CompositeToolRuntime(
        native_runtimes={
            ENTRYPOINT: KnowledgeSearchRuntime(
                engine=engine_role, registry=registry, models=FakeModels()
            )
        }
    )


_SPEC = ToolSpec(id="kb-search", kind="native", entrypoint=ENTRYPOINT)
_LIMITS = ToolLimits()


async def test_hybrid_search_returns_chunks_and_ids(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    runtime = _runtime(engine_role_engine, registry)
    result = await runtime.execute(
        _SPEC,
        {"kb_id": kb, "query": "banana", "k": 3},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None
    assert result.output["chunks"], "hybrid search must retrieve the banana chunk"
    assert result.output["chunk_ids"]  # per-step groundedness capture
    assert result.output["chunk_ids"][0] == result.output["chunks"][0]["id"]


async def test_keyword_and_dense_modes(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    runtime = _runtime(engine_role_engine, registry)
    for mode in ("keyword", "dense"):
        result = await runtime.execute(
            _SPEC,
            {"kb_id": kb, "query": "cherry", "mode": mode, "k": 5},
            workspace_id=ws,
            idempotency_key=None,
            limits=_LIMITS,
        )
        assert result.ok, (mode, result.error)
        assert result.output is not None


async def test_missing_args_and_unknown_kb(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, _kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    runtime = _runtime(engine_role_engine, registry)

    no_query = await runtime.execute(
        _SPEC, {"kb_id": "x"}, workspace_id=ws, idempotency_key=None, limits=_LIMITS
    )
    assert not no_query.ok and no_query.error is not None

    unknown = await runtime.execute(
        _SPEC,
        {"kb_id": str(uuid.uuid4()), "query": "hi"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert not unknown.ok
    assert unknown.error is not None and "not found" in unknown.error


async def _seed_labeled_kb(
    admin: AsyncEngine,
    registry: PluginRegistry,
    *,
    top_k: int = 5,
    min_score: float | None = None,
    filters: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """A keyword-mode KB (P6.7) with the given retriever config and four chunks
    that all contain `annual`, split `en`/`fr` on a `lang` metadata tag."""
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    backing = await memory_kb_columns(admin, ws)
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                " retriever_mode, retriever_top_k, retriever_min_score, retriever_filters,"
                " backing, vector_store, vector_store_connection_id)"
                " VALUES (:id, :ws, 'KB', 'fake', 'keyword', :k, :min, CAST(:filters AS jsonb),"
                " :backing, :vector_store, :vector_store_connection_id)"
            ),
            {
                "id": kb,
                "ws": ws,
                "k": top_k,
                "min": min_score,
                "filters": json.dumps(filters or {}),
                **backing,
            },
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, status)"
                " VALUES (:id, :ws, :kb, 'upload', 'ready')"
            ),
            {"id": doc, "ws": ws, "kb": kb},
        )
    adapter = _memory(registry)
    await adapter.ensure_collection(ws, kb, 8)
    langs = ["en", "en", "fr", "fr"]
    await adapter.upsert(
        ws,
        kb,
        [
            Chunk(
                id=str(uuid.uuid4()),
                document_id=doc,
                ord=i,
                text=f"annual filing number {i}",
                embedding=None,
                metadata={"lang": lang},
            )
            for i, lang in enumerate(langs)
        ],
    )
    return ws, kb


async def test_kb_default_top_k_is_applied(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb = await _seed_labeled_kb(admin_engine, registry, top_k=2)
    runtime = _runtime(engine_role_engine, registry)
    # No per-call k → the KB's retriever_top_k (2) caps the four matching chunks.
    result = await runtime.execute(
        _SPEC,
        {"kb_id": kb, "query": "annual"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None
    assert len(result.output["chunks"]) == 2


async def test_min_score_threshold_filters_low_scores(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    # A floor above every attainable keyword score removes all hits.
    ws, kb = await _seed_labeled_kb(admin_engine, registry, min_score=999.0)
    runtime = _runtime(engine_role_engine, registry)
    result = await runtime.execute(
        _SPEC,
        {"kb_id": kb, "query": "annual"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None and result.output["chunks"] == []


async def test_metadata_filters_kb_default_and_per_call_override(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    # KB default filter pins retrieval to en chunks.
    ws, kb = await _seed_labeled_kb(admin_engine, registry, filters={"lang": "en"})
    runtime = _runtime(engine_role_engine, registry)
    default = await runtime.execute(
        _SPEC,
        {"kb_id": kb, "query": "annual"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert default.ok and default.output is not None
    assert default.output["chunks"] and len(default.output["chunks"]) == 2

    # A per-call filter merges over the default (fr wins the lang key) → the
    # en-default KB yields nothing for fr… unless the call re-points it.
    override = await runtime.execute(
        _SPEC,
        {"kb_id": kb, "query": "annual", "filters": {"lang": "fr"}},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert override.ok and override.output is not None
    assert len(override.output["chunks"]) == 2


# -- P2.3 (D-K10): the per-attachment knowledge-base allowlist -----------------


async def test_allowlist_permits_a_listed_base(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    runtime = _runtime(engine_role_engine, registry)
    spec = ToolSpec(
        id="knowledge_search",
        kind="native",
        entrypoint=ENTRYPOINT,
        config={"kb_ids": [kb], "kbs": [{"id": kb, "name": "KB", "description": ""}]},
    )
    result = await runtime.execute(
        spec,
        {"kb_id": kb, "query": "banana"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None and result.output["chunks"]


async def test_allowlist_refuses_an_unlisted_base_before_retrieving(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A base outside the attachment is refused by name, not by leaking whether
    it exists — and refused *before* the search, so the embedding call the
    refusal exists to prevent never happens."""
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    runtime = _runtime(engine_role_engine, registry)
    spec = ToolSpec(
        id="knowledge_search",
        kind="native",
        entrypoint=ENTRYPOINT,
        config={
            "kb_ids": [str(uuid.uuid4())],
            "kbs": [{"id": str(uuid.uuid4()), "name": "Support docs", "description": ""}],
        },
    )
    result = await runtime.execute(
        spec,
        {"kb_id": kb, "query": "banana"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert not result.ok
    assert result.error is not None
    assert "doesn't have access to that knowledge base" in result.error
    assert "Support docs" in result.error  # what it *can* search


async def test_kb_ids_searches_several_bases_as_one_list(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """D2: one call, several bases, one ranked list — each chunk naming its base."""
    ws, fruit = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    _, more = await _seed_and_ingest(
        admin_engine, engine_role_engine, registry, ws=ws, body=b"banana bread recipe"
    )
    result = await _runtime(engine_role_engine, registry).execute(
        _SPEC,
        {"kb_ids": [fruit, more], "query": "banana"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None
    assert {chunk["kb_id"] for chunk in result.output["chunks"]} == {fruit, more}
    assert result.output["chunk_ids"] == [chunk["id"] for chunk in result.output["chunks"]]


async def test_an_agent_leaving_the_bases_out_searches_all_attached(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """E1: the agent's tool needs only a query; the attached bases are the
    default, and the conversation the harness adds is accepted."""
    ws, fruit = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    _, more = await _seed_and_ingest(
        admin_engine, engine_role_engine, registry, ws=ws, body=b"banana bread recipe"
    )
    spec = ToolSpec(
        id="knowledge_search",
        kind="native",
        entrypoint=ENTRYPOINT,
        config={"kb_ids": [fruit, more], "kbs": [], "history_turns": 6},
    )
    result = await _runtime(engine_role_engine, registry).execute(
        spec,
        {"query": "banana", "history": [{"role": "user", "text": "what fruit is there?"}]},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None
    assert {chunk["kb_id"] for chunk in result.output["chunks"]} == {fruit, more}


async def test_kb_ids_refuses_when_any_base_is_outside_the_allowlist(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    spec = ToolSpec(
        id="knowledge_search",
        kind="native",
        entrypoint=ENTRYPOINT,
        config={"kb_ids": [kb], "kbs": [{"id": kb, "name": "KB", "description": ""}]},
    )
    result = await _runtime(engine_role_engine, registry).execute(
        spec,
        {"kb_ids": [kb, str(uuid.uuid4())], "query": "banana"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert not result.ok
    assert result.error is not None and "doesn't have access" in result.error


async def test_no_allowlist_keeps_the_pre_p23_behaviour(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A tool attached straight from the catalog carries no `config`, and has
    always been able to search any base in its workspace. P2.3 narrows the new
    path without quietly narrowing that one."""
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    runtime = _runtime(engine_role_engine, registry)
    result = await runtime.execute(
        _SPEC,  # no config at all
        {"kb_id": kb, "query": "banana"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None and result.output["chunks"]


# -- P4.3: the agent tool returns what a chunk is about ------------------------


async def test_chunks_carry_their_metadata_to_the_agent(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A model asked to cite its source has, until P4.3, had only an opaque
    chunk id to cite. The metadata is the citation."""
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    result = await _runtime(engine_role_engine, registry).execute(
        _SPEC,
        {"kb_id": kb, "query": "banana", "k": 3},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok and result.output is not None
    metadata = result.output["chunks"][0]["metadata"]
    # P3.3's document-level facts, which is what an ingested chunk carries.
    assert metadata["source_kind"] == "upload"
    # Rides inside the same chunk dict as the text — not on a side channel that
    # could skip whatever envelope the text gets at prompt entry (SEC-F2).
    assert "text" in result.output["chunks"][0]


async def test_a_chunk_with_no_metadata_returns_the_pre_p43_shape(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Omitted when empty, matching how chunk metadata is written (P3.1): a key
    present-but-empty on every chunk is weight in a payload nobody reads."""
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    store = _memory(registry)
    for document_id in {chunk.document_id for chunk in store.chunks(ws, kb)}:
        store.set_metadata(ws, kb, document_id=document_id, metadata={})
    result = await _runtime(engine_role_engine, registry).execute(
        _SPEC,
        {"kb_id": kb, "query": "banana", "k": 3},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok and result.output is not None
    assert "metadata" not in result.output["chunks"][0]


# -- Phase 3 DoD (D-K10): the node seam and the agent tool are one search ------


async def test_the_node_seam_and_the_agent_tool_return_the_same_chunks(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """`ctx.knowledge_search` (a pipeline node) and the managed
    `knowledge.search` tool (an agent) are the same search, so a `Retrieve` node
    and an agent holding the tool can never see one knowledge base differently.
    Pinned because the two used to be one implementation and one copy of it,
    which is exactly how retrieval quietly diverges.

    Since P2.1 the shared thing is `KnowledgeRetrievalService`, reached here
    through `EngineRetriever` — the seam the node context calls and then
    flattens to plain dicts. The flattening is reproduced here rather than
    imported, because the property under test is that both callers *rank the
    same chunks the same way*, not that one module's helper agrees with itself.

    The `Retrieve` node depends on `id` being here: it emits `chunk_ids`, which
    is what the async groundedness judge harvests from a step's output.
    """
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    seam = EngineRetriever(
        KnowledgeRetrievalService(engine=engine_role_engine, registry=registry, models=FakeModels())
    )
    runtime = _runtime(engine_role_engine, registry)

    payload = await seam.search(ws, kb, "banana", k=3)
    tool = await runtime.execute(
        _SPEC,
        {"kb_id": kb, "query": "banana", "k": 3},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )

    assert tool.ok, tool.error
    assert tool.output is not None
    from_node = [
        {
            "id": chunk.id,
            "text": chunk.text,
            "score": chunk.score,
            "document_id": chunk.document_id,
            "ord": chunk.ord,
            "metadata": dict(chunk.metadata),
        }
        for chunk in payload.chunks
        if not chunk.is_context
    ]
    assert from_node, "the seeded KB must retrieve the banana chunk"
    assert set(from_node[0]) == {"id", "text", "score", "document_id", "ord", "metadata"}
    # Same chunks, same order, same scores. Not dict equality: P4.3 lets the
    # tool omit `metadata` when a chunk carries none, and that divergence in the
    # agent-facing envelope is deliberate — the ranking is what must not differ.
    assert (
        [chunk["id"] for chunk in from_node]
        == [chunk["id"] for chunk in tool.output["chunks"]]
        == tool.output["chunk_ids"]
    )
    assert [chunk["score"] for chunk in from_node] == [
        chunk["score"] for chunk in tool.output["chunks"]
    ]


async def test_the_node_seam_raises_for_a_kb_that_does_not_resolve(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The two callers differ in exactly one place, deliberately: the tool folds
    a failure into a `ToolResult` an agent reads and retries, while the seam
    raises so the step fails and the author sees it. `EngineRetriever` re-raises
    as a plain `LookupError` so a node — which cannot import the server — can
    still catch it."""
    ws, _ = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    seam = EngineRetriever(
        KnowledgeRetrievalService(engine=engine_role_engine, registry=registry, models=FakeModels())
    )

    with pytest.raises(LookupError, match="not found"):
        await seam.search(ws, str(uuid.uuid4()), "banana")


async def test_per_call_overrides_fall_back_to_the_kb_settings(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """None means "use the knowledge base's setting" on the seam, which is what
    lets `Retrieve` expose 0 / "" in the editor as "leave it to the KB". The
    seam spells the score floor `threshold`; `ctx.knowledge_search` still
    publishes it to nodes as `min_score`."""
    ws, kb = await _seed_labeled_kb(admin_engine, registry, top_k=2)
    seam = EngineRetriever(
        KnowledgeRetrievalService(engine=engine_role_engine, registry=registry, models=FakeModels())
    )

    kb_default = await seam.search(ws, kb, "annual")
    assert len(kb_default.chunks) == 2  # the KB's retriever_top_k, not a seam default

    assert len((await seam.search(ws, kb, "annual", k=1)).chunks) == 1
    assert (await seam.search(ws, kb, "annual", threshold=999.0)).chunks == []


async def test_degraded_results_tell_the_model_they_may_be_incomplete(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B3: the agent tool carries `degraded`, so the model can say "results may
    be incomplete" rather than presenting a keyword-only fallback as the whole."""
    from tamtree_server.knowledge_providers import VectorStoreProvider

    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)

    async def embedder_down(*_args: Any, **_kwargs: Any) -> list[float]:
        raise ConnectionError("embedding provider unreachable")

    monkeypatch.setattr(VectorStoreProvider, "_embed_query", embedder_down)
    result = await _runtime(engine_role_engine, registry).execute(
        _SPEC,
        {"kb_id": kb, "query": "banana", "k": 3},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None
    assert result.output["degraded"] == ["embed_unavailable:keyword"]
    assert "incomplete" in result.output["note"]
    assert result.output["chunks"], "keyword search still answered"


async def test_an_unreachable_store_is_a_tool_error_the_agent_can_relay(
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B3 acceptance: never an empty result — a clear error naming the store."""
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)

    async def refused(*_args: Any, **_kwargs: Any) -> list[Any]:
        raise ConnectionError("connection refused")

    monkeypatch.setattr(InMemoryVectorStore, "hybrid_search", refused)
    result = await _runtime(engine_role_engine, registry).execute(
        _SPEC,
        {"kb_id": kb, "query": "banana", "k": 3},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert not result.ok
    assert "unreachable" in (result.error or "")


async def test_an_agent_is_told_the_base_is_still_indexing_not_that_nothing_matched(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """5.3: a base whose documents are on their way answers nothing yet, and
    the model is told why, in words it can pass on."""
    ws, _kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    kb = str(uuid.uuid4())
    backing = await memory_kb_columns(admin_engine, ws)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                " backing, vector_store, vector_store_connection_id)"
                " VALUES (:id, :ws, 'Indexing', 'fake',"
                " :backing, :vector_store, :vector_store_connection_id)"
            ),
            {"id": kb, "ws": ws, **backing},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, status)"
                " VALUES (:id, :ws, :kb, 'url', 'ingesting')"
            ),
            {"id": str(uuid.uuid4()), "ws": ws, "kb": kb},
        )
    result = await _runtime(engine_role_engine, registry).execute(
        _SPEC,
        {"kb_id": kb, "query": "banana", "mode": "keyword"},
        workspace_id=ws,
        idempotency_key=None,
        limits=_LIMITS,
    )
    assert result.ok, result.error
    assert result.output is not None
    assert result.output["chunks"] == []
    assert result.output["degraded"] == ["kb_indexing"]
    assert "still indexing" in result.output["note"]


async def test_budget_profile_is_forwarded_only_for_a_tool_that_asks(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """5.8: an agent's searches are packed for its own model, which the
    harness passes; a plain tool's model-supplied value goes nowhere."""
    ws, kb = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    runtime = KnowledgeSearchRuntime(
        engine=engine_role_engine, registry=registry, models=FakeModels()
    )
    seen: list[str | None] = []
    real = runtime._retrieval.search

    async def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("budget_profile"))
        return await real(*args, **kwargs)

    runtime._retrieval.search = spy  # type: ignore[method-assign]
    asking = ToolSpec(
        id="kb", kind="native", entrypoint=ENTRYPOINT, config={"pass_budget_profile": True}
    )
    for spec in (asking, _SPEC):
        result = await runtime.execute(
            spec,
            {"kb_id": kb, "query": "banana", "budget_profile": "writer"},
            workspace_id=ws,
            idempotency_key=None,
            limits=_LIMITS,
        )
        assert result.ok, result.error
    assert seen == ["writer", None]


async def test_a_search_returns_a_retrieval_digest_for_the_trace(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """5.6: the tool output carries a small digest for the run trace (the
    question, the bases by name, how it ran) and never passage text in it."""
    ws, fruit = await _seed_and_ingest(admin_engine, engine_role_engine, registry)
    spec = ToolSpec(
        id="knowledge_search",
        kind="native",
        entrypoint=ENTRYPOINT,
        config={"kb_ids": [fruit], "kbs": [{"id": fruit, "name": "Fruit facts"}]},
    )
    result = await _runtime(engine_role_engine, registry).execute(
        spec, {"query": "banana"}, workspace_id=ws, idempotency_key=None, limits=_LIMITS
    )
    assert result.ok, result.error
    assert result.output is not None
    digest = result.output["retrieval"]
    assert digest["query"] == "banana"
    assert digest["kbs"] == [{"id": fruit, "name": "Fruit facts"}]
    assert digest["used"]["mode"] and digest["used"]["k"] > 0
    assert isinstance(digest["used"]["stages"], list)
    texts = [chunk["text"] for chunk in result.output["chunks"]]
    assert texts and not any(text in str(digest) for text in texts)
