"""`KnowledgeIndexService` — the write path a workflow reaches.

End-to-end against the real pgvector adapter and the NOBYPASSRLS
`tamtree_engine` role, with the deterministic fake embedding profile, because
the properties worth pinning here are all database-shaped: doc_key idempotency
under a real unique index, the drift guard, the ledger's dedupe, the attributed
guardrail event and tenant isolation. Node-level behaviour (param resolution,
item shaping) is exercised over the SDK fake in `packages/nodes/tests/test_rag.py`
— duplicating it here against Postgres would prove nothing extra and cost a
container.
"""

import json
import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.indexing import IndexItem
from tamtree_server.knowledge.indexing import (
    ChunkWriter,
    EmbeddingDriftError,
    EngineIndexer,
    KnowledgeIndexService,
    _upsert_with_heartbeat,
)
from tamtree_server.knowledge.retrieval import KnowledgeBaseNotFoundError
from tamtree_testkit.vectorstore import install_memory_store, memory_chunks, memory_kb_columns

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
        self, workspace_id: str, *, tier: str | None = None, profile_name: str | None = None
    ) -> list[dict[str, Any]]:
        return [_FAKE_PROFILE]

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        return {"ok": True, "message": "connected", "latency_ms": 0}

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        # Decimal, like the real resolver: `step_cost_usd` multiplies against a
        # Decimal token count and floats do not mix with those.
        return {"input_per_1k": Decimal("0.001"), "output_per_1k": Decimal("0.002")}


@pytest.fixture
def registry(engine_role_engine: AsyncEngine) -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    return reg


@pytest.fixture
def service(engine_role_engine: AsyncEngine, registry: PluginRegistry) -> KnowledgeIndexService:
    return KnowledgeIndexService(engine=engine_role_engine, registry=registry, models=FakeModels())


async def _seed_kb(
    admin: AsyncEngine, *, prep: dict[str, Any] | None = None, target_tokens: int = 40
) -> tuple[str, str]:
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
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
                " chunk_target_tokens, chunk_overlap_pct, chunk_strategy, prep,"
                " backing, vector_store, vector_store_connection_id)"
                " VALUES (:id, :ws, 'KB', 'fake', :tt, 25, 'fixed', CAST(:prep AS jsonb),"
                " :backing, :vector_store, :vector_store_connection_id)"
            ),
            {"id": kb, "ws": ws, "tt": target_tokens, "prep": json.dumps(prep or {}), **backing},
        )
    return ws, kb


async def _chunks(admin: AsyncEngine, kb_id: str) -> list[str]:
    """The KB's chunk texts, read from the store — the only place they live."""
    del admin
    return [chunk.text for chunk in memory_chunks(kb_id)]


async def _documents(admin: AsyncEngine, kb_id: str) -> list[Any]:
    async with admin.connect() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT id, uri, title, status, chunk_count, source_kind, source_config,"
                        " content_hash FROM kb_documents WHERE kb_id = :kb ORDER BY created_at"
                    ),
                    {"kb": kb_id},
                )
            ).all()
        )


def _as_json(value: Any) -> dict[str, Any]:
    return json.loads(value) if isinstance(value, str) else dict(value)


async def test_upsert_writes_a_workflow_document_and_its_chunks(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    ws, kb = await _seed_kb(admin_engine)
    result = await service.upsert(
        ws,
        kb,
        [IndexItem(text=" ".join(f"word{i}" for i in range(120)), doc_key="handbook")],
        run_id=str(uuid.uuid4()),
        workflow_id="flow-1",
        node_id="index-step",
    )

    assert result.documents == 1
    assert result.chunks > 1
    assert len(await _chunks(admin_engine, kb)) == result.chunks

    rows = await _documents(admin_engine, kb)
    assert len(rows) == 1
    # `source_kind='workflow'` is what the "fed by workflow" chip reads, and
    # the provenance is what links the document back to the step that wrote it.
    assert rows[0].source_kind == "workflow"
    assert rows[0].status == "ready"
    assert rows[0].chunk_count == result.chunks
    config = _as_json(rows[0].source_config)
    assert config["doc_key"] == "handbook"
    assert config["workflow_id"] == "flow-1"
    assert config["node_id"] == "index-step"


async def test_the_same_doc_key_replaces_rather_than_accumulates(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """The property that makes a pipeline safe to put on a schedule."""
    ws, kb = await _seed_kb(admin_engine)
    await service.upsert(ws, kb, [IndexItem(text="First version.", doc_key="page")])
    await service.upsert(ws, kb, [IndexItem(text="Second version.", doc_key="page")])

    assert await _chunks(admin_engine, kb) == ["Second version."]
    assert len(await _documents(admin_engine, kb)) == 1


async def test_a_different_doc_key_is_a_different_document(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    ws, kb = await _seed_kb(admin_engine)
    await service.upsert(
        ws,
        kb,
        [IndexItem(text="Alpha.", doc_key="a"), IndexItem(text="Beta.", doc_key="b")],
    )
    assert len(await _documents(admin_engine, kb)) == 2
    assert sorted(await _chunks(admin_engine, kb)) == ["Alpha.", "Beta."]


async def test_items_sharing_a_doc_key_become_one_document(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """Within one call they merge rather than the second wiping the first —
    which is what "replace that document's chunks" has to mean when a batch
    carries two halves of the same document."""
    ws, kb = await _seed_kb(admin_engine)
    result = await service.upsert(
        ws,
        kb,
        [IndexItem(text="Front half.", doc_key="one"), IndexItem(text="Back half.", doc_key="one")],
    )
    assert result.documents == 1
    assert sorted(await _chunks(admin_engine, kb)) == ["Back half.", "Front half."]
    # Both items still get an outcome, and both name the same document.
    assert len(result.items) == 2
    assert result.items[0].document_id == result.items[1].document_id


async def test_an_omitted_doc_key_is_derived_from_the_text(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """So an author who never thought about idempotency still gets it: the same
    text twice is one document, not two."""
    ws, kb = await _seed_kb(admin_engine)
    await service.upsert(ws, kb, [IndexItem(text="Unchanged text.")])
    await service.upsert(ws, kb, [IndexItem(text="Unchanged text.")])
    assert len(await _documents(admin_engine, kb)) == 1


async def test_unchanged_content_and_config_skips_the_embedding(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    ws, kb = await _seed_kb(admin_engine)
    first = await service.upsert(ws, kb, [IndexItem(text="Stable.", doc_key="k")])
    second = await service.upsert(ws, kb, [IndexItem(text="Stable.", doc_key="k")])

    assert first.items[0].skipped is False
    assert second.items[0].skipped is True
    # Skipped means *nothing was re-embedded*, not that the chunks went away.
    assert second.chunks == first.chunks
    assert await _chunks(admin_engine, kb) == ["Stable."]


async def test_changed_metadata_alone_forces_a_rewrite(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """Copies metadata onto every chunk, so a workflow that changes only an
    attribute has changed the chunks — a hash that ignored it would skip the
    very re-index the change needs."""
    ws, kb = await _seed_kb(admin_engine)
    await service.upsert(ws, kb, [IndexItem(text="Stable.", doc_key="k", metadata={"team": "a"})])
    second = await service.upsert(
        ws, kb, [IndexItem(text="Stable.", doc_key="k", metadata={"team": "b"})]
    )
    assert second.items[0].skipped is False

    metadata = memory_chunks(kb)[0].metadata
    assert metadata["team"] == "b"


async def test_pre_chunked_items_are_stored_as_they_stand(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """`knowledge_chunk` upstream shaped these deliberately; re-splitting them
    would silently undo the author's decision."""
    ws, kb = await _seed_kb(admin_engine, target_tokens=5)
    long_text = " ".join(f"word{i}" for i in range(200))
    await service.upsert(ws, kb, [IndexItem(text=long_text, doc_key="k", is_chunk=True)])
    assert await _chunks(admin_engine, kb) == [long_text]


async def test_plain_items_take_the_knowledge_bases_own_chunking(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """The same `chunk_document` the upload path calls, with the KB's settings —
    which is what makes a workflow-written document indistinguishable from an
    uploaded one."""
    ws, kb = await _seed_kb(admin_engine, target_tokens=20)
    long_text = ". ".join(f"Sentence number {i}" for i in range(80)) + "."
    result = await service.upsert(ws, kb, [IndexItem(text=long_text, doc_key="k")])
    assert result.chunks > 1


async def test_document_metadata_reaches_every_chunk(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    ws, kb = await _seed_kb(admin_engine)
    await service.upsert(
        ws,
        kb,
        [IndexItem(text="Body.", doc_key="k", metadata={"title": "Handbook", "team": "billing"})],
    )
    metadata = memory_chunks(kb)[0].metadata
    assert metadata["source_kind"] == "workflow"
    assert metadata["doc_key"] == "k"
    assert metadata["team"] == "billing"
    # A `title` in the metadata names the document, not just the chunk.
    assert (await _documents(admin_engine, kb))[0].title == "Handbook"


async def test_the_drift_guard_refuses_a_second_embedding_model(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The guard covers the workflow path too, and it is the whole's
    enforcement: because no node can name a model, guarding the KB's recorded
    pair guards every write."""
    ws, kb = await _seed_kb(admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET embed_model = 'other/model' WHERE id = :kb"),
            {"kb": kb},
        )
    service = KnowledgeIndexService(
        engine=engine_role_engine, registry=registry, models=FakeModels()
    )
    with pytest.raises(EmbeddingDriftError, match="Re-index this knowledge base"):
        await service.upsert(ws, kb, [IndexItem(text="Body.", doc_key="k")])

    # And the document says why, rather than sitting at `ingesting` forever.
    rows = await _documents(admin_engine, kb)
    assert rows[0].status == "error"
    async with admin_engine.connect() as conn:
        error = (
            await conn.execute(
                text("SELECT error FROM kb_documents WHERE id = :id"), {"id": rows[0].id}
            )
        ).scalar_one()
    assert "Embedding model changed" in error


async def test_the_first_write_stamps_the_embedding_model_on_the_kb(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    ws, kb = await _seed_kb(admin_engine)
    await service.upsert(ws, kb, [IndexItem(text="Body.", doc_key="k")])
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT embed_model, embed_dim FROM knowledge_bases WHERE id = :kb"),
                {"kb": kb},
            )
        ).one()
    assert row.embed_model == "fake/fakemodel"
    assert row.embed_dim > 0


class _PricedBatch:
    """An `EmbeddingBatch`-shaped stand-in that actually bought tokens.

    The `fake` provider deliberately reports `tokens=0` — an in-process
    embedding buys nothing from anyone — so the ledger's SQL is exercised
    directly, exactly as `test_kb_ingest_server.py` does for the ingest side.
    Doing it the same way in both places is the point: the two rows differ by
    one field and nothing else.
    """

    provider = "openai"
    model = "text-embedding-3-small"
    tokens = 1200
    dim = 8


async def test_workflow_spend_is_ledgered_against_the_run_and_deduped(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Attributed, unlike the built-in ingest's — a workflow write happens inside
    a run. The dedupe predicate has to match on `run_id` as well as `node_id`,
    because `= NULL` is never true and ingest's rows carry NULL, so a predicate
    written for one would silently stop deduping the other."""
    ws, _kb = await _seed_kb(admin_engine)
    run_id = await _seed_run(admin_engine, ws)
    writer = _writer(engine_role_engine, registry)
    for _ in range(3):  # the activity's retries
        await writer.ledger_embedding(ws, _PricedBatch(), node_id="kb-upsert:doc-1", run_id=run_id)

    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT run_id, node_id, tokens_in, tokens_out, cost_usd FROM usage_ledger"
                    " WHERE workspace_id = CAST(:ws AS uuid)"
                ),
                {"ws": ws},
            )
        ).all()
    assert len(rows) == 1
    assert str(rows[0].run_id) == run_id
    assert rows[0].node_id == "kb-upsert:doc-1"
    # Embedding is input-only: writing 0 out says so, rather than leaving a
    # reader to wonder whether output tokens went unrecorded.
    assert (rows[0].tokens_in, rows[0].tokens_out) == (1200, 0)
    assert rows[0].cost_usd > 0


async def test_an_ingest_row_and_an_upsert_row_do_not_dedupe_each_other(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Both writers share one predicate now, so this pins that the shared one
    still tells a NULL run apart from a real one."""
    ws, _kb = await _seed_kb(admin_engine)
    run_id = await _seed_run(admin_engine, ws)
    writer = _writer(engine_role_engine, registry)
    await writer.ledger_embedding(ws, _PricedBatch(), node_id="kb-ingest:doc-1", run_id=None)
    await writer.ledger_embedding(ws, _PricedBatch(), node_id="kb-upsert:doc-1", run_id=run_id)

    async with admin_engine.connect() as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM usage_ledger WHERE workspace_id = CAST(:ws AS uuid)"),
                {"ws": ws},
            )
        ).scalar_one()
    assert count == 2


def _writer(engine: AsyncEngine, registry: PluginRegistry) -> ChunkWriter:
    return ChunkWriter(engine=engine, registry=registry, models=FakeModels())


# -- The heartbeat reaches an adapter that can take it, and only that one ---


class _BeatingAdapter:
    """Stands in for pgvector: loops internally, so it wants the callable."""

    def __init__(self) -> None:
        self.got: list[Any] = []

    async def upsert(
        self, workspace_id: str, kb_id: str, chunks: list[Any], *, heartbeat: Any = None
    ) -> None:
        self.got.append(heartbeat)


class _PlainAdapter:
    """Stands in for every vector store written before — including out-of-tree
    ones. Raises on an unexpected kwarg exactly as Python would."""

    def __init__(self) -> None:
        self.calls = 0

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Any]) -> None:
        self.calls += 1


async def test_the_heartbeat_reaches_an_adapter_that_accepts_it() -> None:
    adapter = _BeatingAdapter()

    def beat() -> None:
        return None

    await _upsert_with_heartbeat(adapter, "ws", "kb", [], heartbeat=beat)  # type: ignore[arg-type]
    assert adapter.got == [beat]


async def test_an_adapter_without_the_parameter_is_called_unchanged() -> None:
    """The reason this is reflective rather than a Protocol member.

    `VectorStoreAdapter` is `runtime_checkable`, so a Protocol member would be
    mandatory and every vector store written earlier would stop satisfying it
    — including ones this repo cannot update. Passing the kwarg regardless would
    be a `TypeError` on the first upsert.
    """
    adapter = _PlainAdapter()
    await _upsert_with_heartbeat(adapter, "ws", "kb", [], heartbeat=lambda: None)  # type: ignore[arg-type]
    assert adapter.calls == 1


async def test_no_heartbeat_skips_the_inspection_entirely() -> None:
    """The `knowledge_upsert` node path passes none — it runs under a pipeline
    activity with its own heartbeat."""
    adapter = _PlainAdapter()
    await _upsert_with_heartbeat(adapter, "ws", "kb", [], heartbeat=None)  # type: ignore[arg-type]
    assert adapter.calls == 1


async def test_redaction_strips_secrets_and_writes_an_attributed_event(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """Through the workflow path. The difference from ingest is one field
    and it is the point: `run_id` is set, so the verdict reaches the run's trust
    status with no extra code."""
    ws, kb = await _seed_kb(admin_engine, prep={"redact": True})
    run_id = await _seed_run(admin_engine, ws)
    await service.upsert(
        ws,
        kb,
        [IndexItem(text="Mail finance@acme.example about invoice 88.", doc_key="k")],
        run_id=run_id,
        node_id="step",
    )

    stored = "\n".join(await _chunks(admin_engine, kb))
    assert "finance@acme.example" not in stored
    assert "[REDACTED:email]" in stored
    # Redaction is not summarization — the surrounding text survives.
    assert "invoice 88" in stored

    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT run_id, detector, action, detail FROM guardrail_events"
                    " WHERE workspace_id = CAST(:ws AS uuid)"
                ),
                {"ws": ws},
            )
        ).all()
        trust = (
            await conn.execute(
                text("SELECT trust_status FROM runs WHERE id = CAST(:id AS uuid)"), {"id": run_id}
            )
        ).scalar_one()
    assert len(rows) == 1
    assert str(rows[0].run_id) == run_id
    assert rows[0].action == "redact"
    # Counts and kinds, never values.
    assert "finance@acme.example" not in (rows[0].detail or "")
    # The rollup already watches this table, which is why this cost no code.
    assert trust == "redacted"


async def test_no_redaction_configured_writes_no_event(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    ws, kb = await _seed_kb(admin_engine)
    run_id = await _seed_run(admin_engine, ws)
    await service.upsert(
        ws,
        kb,
        [IndexItem(text="Mail finance@acme.example about invoice 88.", doc_key="k")],
        run_id=run_id,
    )
    async with admin_engine.connect() as conn:
        count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM guardrail_events WHERE workspace_id = CAST(:ws AS uuid)"
                ),
                {"ws": ws},
            )
        ).scalar_one()
    assert count == 0


async def test_a_knowledge_base_in_another_workspace_is_not_found(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """The message does not distinguish "deleted" from "someone else's",
    because telling them apart would confirm the second one exists."""
    _ws_a, kb = await _seed_kb(admin_engine)
    ws_b, _kb_b = await _seed_kb(admin_engine)
    with pytest.raises(KnowledgeBaseNotFoundError):
        await service.upsert(ws_b, kb, [IndexItem(text="Body.", doc_key="k")])
    assert await _documents(admin_engine, kb) == []


async def test_the_engine_adapter_translates_not_found_to_lookup_error(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    """A node cannot import the server, so it catches `LookupError` — and the
    adapter re-raises as that base type rather than leaving the node depending
    on an inheritance detail."""
    ws, _kb = await _seed_kb(admin_engine)
    indexer = EngineIndexer(service)
    with pytest.raises(LookupError) as caught:
        await indexer.upsert(ws, str(uuid.uuid4()), [IndexItem(text="Body.")])
    assert not isinstance(caught.value, KnowledgeBaseNotFoundError)


async def test_no_items_is_not_a_write(
    admin_engine: AsyncEngine, service: KnowledgeIndexService
) -> None:
    ws, kb = await _seed_kb(admin_engine)
    result = await service.upsert(ws, kb, [])
    assert (result.documents, result.chunks, result.items) == (0, 0, [])
    assert await _documents(admin_engine, kb) == []


async def _seed_run(admin: AsyncEngine, workspace_id: str) -> str:
    run_id, flow_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, 'Indexer', 'pipeline')"
            ),
            {"id": flow_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 1, 'running', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
    return run_id


# -- The code tier for embeddings, end to end ---------------------------


class _LocalProvider:
    """A registered `EmbeddingProvider` standing in for the fastembed plugin.

    A fake rather than the real thing on purpose: what is under test here is
    that a *registered in-process provider is reachable from the write path at
    all* — the seam — and the real model would make that a 130 MB download
    on every gate. The plugin's own suite holds it to the contract.
    """

    name = "localonnx"
    dim = 8

    async def embed(self, texts: "list[str]") -> list[list[float]]:
        return [[float(len(text) % 7)] * self.dim for text in texts]


@pytest.fixture
def local_registry(engine_role_engine: AsyncEngine) -> PluginRegistry:
    from tamtree_plugin_sdk.groups import GROUP_EMBEDDING_PROVIDERS

    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    reg.register(GROUP_EMBEDDING_PROVIDERS, "localonnx", _LocalProvider(), plugin="p")
    return reg


class _LocalModels(FakeModels):
    """Resolves to a profile whose `provider` names the registered provider,
    which is how a KB selects the code tier — the same mechanism it uses to
    select a `ModelProfile`, from a second source."""

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return {**_FAKE_PROFILE, "name": "localonnx", "provider": "localonnx"}


async def test_a_registered_in_process_provider_is_reachable_from_the_write_path(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, local_registry: PluginRegistry
) -> None:
    """The gap depended on: `embed_texts` takes a keyword-only `registry`,
    and until threaded it through no production call site passed one — so
    the code tier registered correctly, appeared in the inventory, and never
    ran. This is the assertion that it does."""
    service = KnowledgeIndexService(
        engine=engine_role_engine, registry=local_registry, models=_LocalModels()
    )
    ws, kb = await _seed_kb(admin_engine)
    result = await service.upsert(ws, kb, [IndexItem(text="Local vectors.", doc_key="a")])

    assert result.chunks == 1
    async with admin_engine.connect() as conn:
        recorded = (
            await conn.execute(
                text("SELECT embed_model, embed_dim FROM knowledge_bases WHERE id = :kb"),
                {"kb": kb},
            )
        ).one()
    # Provenance records the provider the same way it records a gateway
    # model — one shape, two sources.
    assert recorded.embed_model == "localonnx/fakemodel"
    assert recorded.embed_dim == _LocalProvider.dim


async def test_switching_to_an_in_process_provider_trips_the_drift_guard(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, local_registry: PluginRegistry
) -> None:
    """The dangerous case model recording exists for, now reachable across tiers: two models
    of the same width live in unrelated spaces, so retrieval keeps working and
    keeps returning noise. Nothing surfaces it because nothing errors — which is
    why the guard refuses the write instead."""
    ws, kb = await _seed_kb(admin_engine)
    remote = KnowledgeIndexService(
        engine=engine_role_engine, registry=local_registry, models=FakeModels()
    )
    await remote.upsert(ws, kb, [IndexItem(text="Indexed remotely.", doc_key="a")])

    local = KnowledgeIndexService(
        engine=engine_role_engine, registry=local_registry, models=_LocalModels()
    )
    with pytest.raises(EmbeddingDriftError) as caught:
        await local.upsert(ws, kb, [IndexItem(text="Indexed locally.", doc_key="b")])
    # The message names the action, because no retry fixes it.
    assert "Re-index" in str(caught.value)


async def test_re_indexing_releases_the_guard_and_the_local_provider_takes_over(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, local_registry: PluginRegistry
) -> None:
    """Re-index is exactly the action the guard's message tells a user to take,
    so it has to be the thing that releases it — otherwise the guard would
    refuse every document of the re-index it asked for."""
    ws, kb = await _seed_kb(admin_engine)
    await KnowledgeIndexService(
        engine=engine_role_engine, registry=local_registry, models=FakeModels()
    ).upsert(ws, kb, [IndexItem(text="Indexed remotely.", doc_key="a")])

    # What `POST /{kb_id}/reindex` does: clear the recorded pair.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET embed_model = '', embed_dim = 0 WHERE id = :kb"),
            {"kb": kb},
        )

    local = KnowledgeIndexService(
        engine=engine_role_engine, registry=local_registry, models=_LocalModels()
    )
    assert (await local.upsert(ws, kb, [IndexItem(text="Now local.", doc_key="a")])).chunks == 1
    async with admin_engine.connect() as conn:
        model = (
            await conn.execute(
                text("SELECT embed_model FROM knowledge_bases WHERE id = :kb"), {"kb": kb}
            )
        ).scalar_one()
    assert model == "localonnx/fakemodel"
