"""Server ingest seams end-to-end: ServerIngestor drives
fetch → parse → chunk → embed → upsert against the in-memory store, and
PostgresKbStore runs the document status machine. Uses the deterministic fake
embedding profile (offline) and the NOBYPASSRLS tamtree_engine role."""

import asyncio
import json
import time
import uuid
from pathlib import Path
from typing import Any, ClassVar

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.models import IngestPlan
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_nodes.local_volume import LocalVolumeKnowledgeSource
from tamtree_plugin_sdk.extensions import SourceDocument
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES
from tamtree_server.knowledge.ingest import (
    EmbeddingDriftError,
    PostgresKbStore,
    ServerIngestor,
)
from tamtree_testkit.vectorstore import (
    current_memory_store,
    install_memory_store,
    memory_chunks,
    memory_kb_sql,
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


def _as_json(value: Any) -> dict[str, Any]:
    """A jsonb column arrives as a str (asyncpg) or an already-parsed dict."""
    return json.loads(value) if isinstance(value, str) else dict(value)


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


async def _seed(admin: AsyncEngine) -> tuple[str, str, str]:
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                    " chunk_target_tokens, chunk_overlap_pct)"
                    " VALUES (:id, :ws, 'KB', 'fake', 40, 25)"
                )
            ),
            {"id": kb, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config)"
                " VALUES (:id, :ws, :kb, 'upload', CAST(:cfg AS jsonb))"
            ),
            {
                "id": doc,
                "ws": ws,
                "kb": kb,
                "cfg": '{"content_ref": "REF", "mime_type": "text/markdown"}',
            },
        )
    return ws, kb, doc


@pytest.fixture
def registry(engine_role_engine: AsyncEngine) -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    return reg


async def test_ingest_upload_end_to_end(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    # Simulate the document-create API having stored the upload bytes.
    body = " ".join(f"word{i}" for i in range(100))
    await store.put_bytes("REF", body.encode())

    kb_store = PostgresKbStore(engine_role_engine)
    plan = await kb_store.prepare_ingest(ws, doc)
    assert plan.source_kind == "upload"
    assert plan.chunk_target_tokens == 40

    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    result = await ingestor.ingest(plan)
    assert result.chunk_count > 1  # 100 words at 40/chunk with overlap → several chunks
    assert result.embed_dim == 8  # fake embedding dims

    await kb_store.complete_ingest(ws, doc, chunk_count=result.chunk_count)

    # The chunks are searchable through the same adapter (dense + keyword).
    adapter = current_memory_store()
    keyword = await adapter.keyword_search(ws, kb, "word5", k=10)
    assert keyword, "ingested chunks must be keyword-searchable"

    # Document status reflects ready + chunk_count; KB embed_dim recorded.
    async with admin_engine.connect() as conn:
        docrow = (
            await conn.execute(
                text("SELECT status, chunk_count, source_version FROM kb_documents WHERE id = :id"),
                {"id": doc},
            )
        ).first()
        dim = (
            await conn.execute(
                text("SELECT embed_dim FROM knowledge_bases WHERE id = :id"), {"id": kb}
            )
        ).scalar_one()
    assert docrow is not None
    assert docrow.status == "ready"
    assert docrow.chunk_count == result.chunk_count
    assert dim == 8
    # The run records the extension version it resolved. `upload` is a code
    # source with no declared manifest, which is version 1 — the point is that
    # *something* is recorded, so a document can be traced to what produced it.
    assert docrow.source_version == 1


async def test_ingest_beats_the_heartbeat_through_every_stage(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The whole point: the activity's heartbeat reaches the pipeline.

    `KbIngestWorkflow` runs this activity with `heartbeat_timeout=90s`, and for
    the whole of nothing in the ingest path called it — so one document had
    90 seconds of wall clock for fetch → parse → chunk → embed → upsert, not the
    30 minutes the workflow declares beside it.

    Asserted as a count across stages rather than a single call, because one beat
    at the top would satisfy "it heartbeats" and still time out on anything
    large. The stages that must each produce at least one: fetching, parsing,
    embedding, indexing.
    """
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(100))).encode())
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)

    beats = 0

    def beat() -> None:
        nonlocal beats
        beats += 1

    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    result = await ingestor.ingest(plan, heartbeat=beat)

    assert result.chunk_count > 1
    assert beats >= 4, f"expected a beat per stage at least, got {beats}"


async def test_parse_does_not_block_the_event_loop(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The gate: a slow parse must not starve the loop the heartbeat rides on.

    `pdf_blocks` is synchronous pypdf called straight from `async def ingest`.
    On a several-thousand-page manual that is minutes of pure CPU with no await
    in it, so the loop runs nothing at all for the duration — which is what made
     decorative on their own: the beat cannot be *sent* while the
    parse holds the loop.

    Rather than ship a fixture whose parse really takes 90 seconds, this asserts
    the property that matters directly: a ticker running concurrently with a
    deliberately slow parse still gets scheduled. Before it gets exactly
    zero ticks.
    """
    import tamtree_nodes.chunking as chunking_module

    real_parse = chunking_module.parse_blocks

    def slow_parse(data: bytes, mime_type: str) -> Any:
        time.sleep(0.5)  # sync and slow on purpose — that is what pypdf is
        return real_parse(data, mime_type)

    monkeypatch.setattr(chunking_module, "parse_blocks", slow_parse)

    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(100))).encode())
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)

    ticks = 0
    stop = False

    async def ticker() -> None:
        nonlocal ticks
        while not stop:
            ticks += 1
            await asyncio.sleep(0.01)

    task = asyncio.create_task(ticker())
    try:
        ingestor = ServerIngestor(
            engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
        )
        result = await ingestor.ingest(plan)
    finally:
        stop = True
        await task

    assert result.chunk_count > 1
    # 0.5 s of parse at a 10 ms tick is ~50 opportunities. Asserted well under
    # that so the test is not a timing race, but far enough above zero that a
    # parse back on the loop fails it.
    assert ticks > 5, f"the loop was starved during the parse ({ticks} ticks)"


async def test_ingest_survives_a_heartbeat_that_raises(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A failed beat must not lose an ingest that has already done the work.

    Same contract as `report_stage`, and for a stronger reason: by the
    time the later stages beat, the document has been fetched, parsed and
    embedded. Dropping all of that because a liveness signal lost a race would
    be the pipeline defeating itself.
    """
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(100))).encode())
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)

    def beat() -> None:
        raise RuntimeError("activity is not registered on this worker")

    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    result = await ingestor.ingest(plan, heartbeat=beat)
    assert result.chunk_count > 1


async def test_reingest_replaces_chunks(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"a{i}" for i in range(100))).encode())
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    first = await ingestor.ingest(plan)

    # Re-ingest the same document (idempotent replace) → chunk count unchanged.
    second = await ingestor.ingest(plan)
    assert second.chunk_count == first.chunk_count
    total = len(memory_chunks(document_id=doc))
    assert total == first.chunk_count  # not doubled


async def test_fail_ingest_records_error(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    ws, _, doc = await _seed(admin_engine)
    kb_store = PostgresKbStore(engine_role_engine)
    await kb_store.prepare_ingest(ws, doc)
    await kb_store.fail_ingest(ws, doc, error="boom")
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT status, error FROM kb_documents WHERE id = :id"), {"id": doc}
            )
        ).first()
    assert row is not None
    assert row.status == "error"
    assert row.error == "boom"


# -- The strategy reaches the chunker and its metadata lands ------


async def _seed_with(admin: AsyncEngine, *, strategy: str, mime: str) -> tuple[str, str, str]:
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                    " chunk_target_tokens, chunk_overlap_pct, chunk_strategy)"
                    " VALUES (:id, :ws, 'KB', 'fake', 800, 15, :strategy)"
                )
            ),
            {"id": kb, "ws": ws, "strategy": strategy},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config)"
                " VALUES (:id, :ws, :kb, 'upload', CAST(:cfg AS jsonb))"
            ),
            {
                "id": doc,
                "ws": ws,
                "kb": kb,
                "cfg": f'{{"content_ref": "REF", "mime_type": "{mime}"}}',
            },
        )
    return ws, kb, doc


_HANDBOOK = b"""# Handbook

The introduction.

## Expenses

Claim within 30 days.

## Travel

Book through the portal.
"""


async def test_heading_chunks_land_with_a_filterable_headings_path(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The whole point: chunk metadata stops being `{}`, so the filter
    machinery that has existed since 0021 finally has something to filter on."""
    ws, kb, doc = await _seed_with(admin_engine, strategy="heading", mime="text/markdown")
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _HANDBOOK)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    assert plan.chunk_strategy == "heading"
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    # One piece per heading-bounded section — three sections, and no preamble.
    assert result.chunk_count == 3

    rows = memory_chunks(kb)
    paths = [_as_json(row.metadata)["headings_path"] for row in rows]
    assert paths == [["Handbook"], ["Handbook", "Expenses"], ["Handbook", "Travel"]]

    # And it is `@>`-filterable, which is the claim that matters — a metadata
    # column nothing can query is a column nobody should have written.
    adapter = current_memory_store()
    hits = await adapter.keyword_search(
        ws, kb, "portal", k=10, filters={"headings_path": ["Handbook", "Travel"]}
    )
    assert [hit.chunk.metadata["headings_path"] for hit in hits] == [["Handbook", "Travel"]]


async def test_whole_strategy_indexes_the_document_unsplit(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb, doc = await _seed_with(admin_engine, strategy="whole", mime="text/markdown")
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _HANDBOOK)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    assert result.chunk_count == 1

    body = memory_chunks(kb)[0].text
    assert "Expenses" in body and "Travel" in body


async def test_an_untouched_knowledge_base_defaults_to_auto(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The half of migration 0070: the column defaults, so a KB created before
    this existed plans as `auto` rather than as an empty string."""
    ws, _kb, doc = await _seed(admin_engine)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    assert plan.chunk_strategy == "auto"


# -- Document metadata reaches every chunk -------------------------------


async def test_document_facts_land_on_every_chunk_and_the_title_is_recorded(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The document's own facts are copied onto each of its chunks, because the
    filter runs inside the vector store — which has no `kb_documents` to join
    against, and for an external adapter no SQL at all."""
    ws, kb, doc = await _seed_with(admin_engine, strategy="heading", mime="text/markdown")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET uri = 'handbook.md', tags = CAST(:tags AS jsonb)"
                " WHERE id = :id"
            ),
            {"id": doc, "tags": '["hr", "policy"]'},
        )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _HANDBOOK)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    assert plan.tags == ["hr", "policy"]
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    async with admin_engine.connect() as conn:
        rows = memory_chunks(kb)
        title = (
            await conn.execute(text("SELECT title FROM kb_documents WHERE id = :id"), {"id": doc})
        ).scalar_one()

    for row in rows:
        metadata = _as_json(row.metadata)
        assert metadata["title"] == "Handbook"
        assert metadata["tags"] == ["hr", "policy"]
        assert metadata["source_kind"] == "upload"
        assert metadata["mime"] == "text/markdown"
        # The per-piece key survives beside the document ones.
        assert metadata["headings_path"][0] == "Handbook"
    # Extracted from the content's first heading and written back to the row.
    assert title == "Handbook"


async def test_tags_are_containment_filterable_which_is_what_a_tag_filter_means(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """`{"tags": ["hr"]}` matches a document tagged hr *and three other things* —
    jsonb `@>` is superset containment, which is exactly the semantics wanted
    and exactly what a `text[]` equality would have got wrong."""
    ws, kb, doc = await _seed_with(admin_engine, strategy="heading", mime="text/markdown")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET tags = CAST(:tags AS jsonb) WHERE id = :id"),
            {"id": doc, "tags": '["hr", "policy", "2026"]'},
        )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _HANDBOOK)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    adapter = current_memory_store()
    assert await adapter.keyword_search(ws, kb, "portal", k=10, filters={"tags": ["hr"]})
    # A tag it does not carry matches nothing, so the filter is doing work.
    assert await adapter.keyword_search(ws, kb, "portal", k=10, filters={"tags": ["finance"]}) == []


async def test_an_author_set_title_is_never_overwritten_by_extraction(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Extraction is a fallback for a document nobody has named, not a
    correction of one somebody did."""
    ws, _kb, doc = await _seed_with(admin_engine, strategy="heading", mime="text/markdown")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET title = 'Staff handbook 2026' WHERE id = :id"),
            {"id": doc},
        )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _HANDBOOK)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    async with admin_engine.connect() as conn:
        title = (
            await conn.execute(text("SELECT title FROM kb_documents WHERE id = :id"), {"id": doc})
        ).scalar_one()
    assert title == "Staff handbook 2026"


async def test_an_object_store_key_never_becomes_a_title(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """An upload with no filename gets `uri = content_ref`, which ends in a
    uuid. Naming a document after that and then persisting it would be worse
    than leaving it unnamed."""
    ws, _kb, doc = await _seed(admin_engine)  # uri defaults to '', source_config REF
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE kb_documents SET uri = 'REF' WHERE id = :id"), {"id": doc})
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"a document with no headings and no name")

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    async with admin_engine.connect() as conn:
        title = (
            await conn.execute(text("SELECT title FROM kb_documents WHERE id = :id"), {"id": doc})
        ).scalar_one()
    assert title == ""


# -- Embedding provenance, the drift guard, and the ingest ledger --------


async def _kb_provenance(admin: AsyncEngine, kb: str) -> tuple[str, int]:
    async with admin.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT embed_model, embed_dim FROM knowledge_bases WHERE id = :id"),
                {"id": kb},
            )
        ).first()
    assert row is not None
    return str(row.embed_model), int(row.embed_dim)


async def test_the_first_successful_ingest_records_what_produced_the_vectors(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb, doc = await _seed(admin_engine)
    assert await _kb_provenance(admin_engine, kb) == ("", 0)  # nothing recorded yet

    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"some words to embed here")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    # `provider/model`, not just the width — two models of the same width is the
    # case `embed_dim` alone has never been able to catch.
    assert await _kb_provenance(admin_engine, kb) == ("fake/fakemodel", 8)


async def test_a_changed_embedding_model_is_refused_before_any_embedding_call(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The dangerous drift is same-width: the vectors land in an unrelated space,
    retrieval keeps working, and every result is noise. Nothing errors, so
    nothing surfaces it — which is why this refuses rather than warns."""
    ws, kb, doc = await _seed(admin_engine)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET embed_model = 'fake/othermodel' WHERE id = :id"),
            {"id": kb},
        )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"some words to embed here")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)

    with pytest.raises(EmbeddingDriftError) as caught:
        await ServerIngestor(
            engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
        ).ingest(plan)
    assert "was fake/othermodel, now fake/fakemodel" in str(caught.value)
    # The message names the action that releases the guard, because nothing a
    # retry can do will help.
    assert "Re-index this knowledge base" in str(caught.value)


async def test_a_knowledge_base_with_no_recorded_model_is_not_guarded(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A KB last ingested before model recording has recorded nothing, and inventing a
    value for it would be a claim about vectors nobody can re-derive. Unguarded
    until its next successful ingest, guarded from then on."""
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"some words to embed here")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    assert plan.embed_model == ""
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    assert result.chunk_count > 0


async def _ledger_rows(admin: AsyncEngine, ws: str) -> list[Any]:
    async with admin.connect() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT run_id, node_id, provider, model, tokens_in, tokens_out, cost_usd"
                        " FROM usage_ledger WHERE workspace_id = :ws"
                    ),
                    {"ws": ws},
                )
            ).all()
        )


class _PricedBatch:
    """An `EmbeddingBatch`-shaped stand-in that actually bought tokens.

    Needed because the `fake` provider deliberately reports `tokens=0` — an
    in-process embedding buys nothing from anyone, and a fabricated count would
    put a cost against a call that never left the worker. So the ledger's SQL
    (including the NULL-`run_id` dedupe that gated this task) is exercised
    directly, and the zero-token path is asserted separately below.
    """

    provider = "openai"
    model = "text-embedding-3-small"
    tokens = 1200
    dim = 8


async def test_an_ingest_ledgers_its_embedding_spend(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Embedding tokens had always been computed and thrown away, making
    ingestion the one model-calling path that cost money and reported nothing."""
    ws, _kb, doc = await _seed(admin_engine)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )
    await ingestor._ledger_embedding(plan, _PricedBatch())

    rows = await _ledger_rows(admin_engine, ws)
    assert len(rows) == 1
    row = rows[0]
    # NULL run_id is the whole point of migration 0075: ingestion has no run.
    assert row.run_id is None
    assert row.node_id == f"kb-ingest:{doc}"
    assert row.provider == "openai"
    assert row.tokens_in == 1200
    # Embedding is input-only; 0 states that rather than leaving a reader to
    # wonder whether output tokens went unrecorded.
    assert row.tokens_out == 0


async def test_reingesting_a_document_does_not_double_count_its_spend(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """⛔ The finding that gated this task. Both writers deduped with
    `run_id = :run_id`, which is never true for NULL — so the guard silently
    stopped working for exactly these rows, and the ingest activity retries
    three times. A ledger that over-counts is worse than one that under-counts,
    because the kill-switch acts on it."""
    ws, _kb, doc = await _seed(admin_engine)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )

    for _ in range(3):  # the activity's retry budget
        await ingestor._ledger_embedding(plan, _PricedBatch())

    rows = await _ledger_rows(admin_engine, ws)
    assert len(rows) == 1, "three ingests of one document must ledger once"


async def test_two_documents_ledger_separately(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The dedupe key is per document, so it must not collapse a KB's whole
    corpus into one row — which keying on the NULL run_id alone would have."""
    ws, kb, first = await _seed(admin_engine)
    second = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config)"
                " VALUES (:id, :ws, :kb, 'upload', CAST(:cfg AS jsonb))"
            ),
            {"id": second, "ws": ws, "kb": kb, "cfg": '{"content_ref": "REF2"}'},
        )
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )
    kb_store = PostgresKbStore(engine_role_engine)
    await ingestor._ledger_embedding(await kb_store.prepare_ingest(ws, first), _PricedBatch())
    await ingestor._ledger_embedding(await kb_store.prepare_ingest(ws, second), _PricedBatch())

    rows = await _ledger_rows(admin_engine, ws)
    assert {row.node_id for row in rows} == {f"kb-ingest:{first}", f"kb-ingest:{second}"}


async def test_ingest_spend_counts_against_the_workspace_budget(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """From the ⛔ audit: every budget path sums over the workspace without
    joining `runs`, so a NULL-run_id row is included — which is correct, and is
    why the dedupe fix above matters rather than being cosmetic."""
    ws, _kb, doc = await _seed(admin_engine)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )._ledger_embedding(plan, _PricedBatch())

    async with admin_engine.connect() as conn:
        counted = (
            await conn.execute(
                text(
                    "SELECT COALESCE(SUM(tokens_in), 0) FROM usage_ledger"
                    " WHERE workspace_id = :ws AND created_at >= date_trunc('month', now())"
                ),
                {"ws": ws},
            )
        ).scalar_one()
    assert counted == 1200


async def test_an_embedding_that_bought_no_tokens_ledgers_nothing(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The `fake` provider and the in-process ones (the fastembed) report
    zero tokens on purpose: nothing was bought. A zero-token, zero-cost row
    would be noise in a table the kill-switch reads."""
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"some words to embed here")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    assert result.chunk_count > 0  # it really did ingest
    assert await _ledger_rows(admin_engine, ws) == []


# -- Structured documents ingest as records ------------------------------

_PRODUCTS = b"""sku,name,body,country
A1,Kettle,Boils water fast.,LK
B2,Toaster,Browns bread evenly.,LK
C3,Blender,Crushes ice well.,AU
"""


async def _seed_mapped(
    admin: AsyncEngine, *, mime: str, field_map: dict[str, Any] | None
) -> tuple[str, str, str]:
    """A KB whose single document is a CSV, optionally with a field map."""
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    config: dict[str, Any] = {
        "content_ref": "REF",
        "mime_type": mime,
        "filename": "products.csv",
    }
    if field_map is not None:
        config["field_map"] = field_map
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                    " chunk_target_tokens, chunk_overlap_pct)"
                    " VALUES (:id, :ws, 'KB', 'fake', 800, 15)"
                )
            ),
            {"id": kb, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, mime_type)"
                " VALUES (:id, :ws, :kb, 'upload', CAST(:cfg AS jsonb), 'products.csv', :mime)"
            ),
            {"id": doc, "ws": ws, "kb": kb, "cfg": json.dumps(config), "mime": mime},
        )
    return ws, kb, doc


async def test_a_mapped_csv_indexes_as_records_and_filters_by_field(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """End to end: the chosen fields are what gets embedded, the rest is
    what gets filtered on, and `country = AU` returns that row's chunk only."""
    ws, kb, doc = await _seed_mapped(
        admin_engine,
        mime="text/csv",
        field_map={"embed": ["name", "body"], "metadata": ["country"]},
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _PRODUCTS)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    # Two LK rows share a chunk (identical metadata, well under the target); the
    # AU row cannot join them without making its own `country` unfilterable.
    assert result.chunk_count == 2

    adapter = current_memory_store()
    hits = await adapter.keyword_search(ws, kb, "ice", k=10, filters={"country": "AU"})
    assert len(hits) == 1
    assert hits[0].chunk.metadata["country"] == "AU"
    assert hits[0].chunk.text == "name: Blender\nbody: Crushes ice well."
    # The unchosen column is in neither the text nor the metadata: picking
    # fields is what the picker is for, and everything else is left behind.
    assert "sku" not in hits[0].chunk.text and "sku" not in hits[0].chunk.metadata

    # The document-level facts still ride along — the record path adds to
    # them rather than replacing them.
    assert hits[0].chunk.metadata["source_kind"] == "upload"
    assert hits[0].chunk.metadata["title"] == "products.csv"

    lk = await adapter.keyword_search(ws, kb, "kettle", k=10, filters={"country": "LK"})
    assert len(lk) == 1 and "Toaster" in lk[0].chunk.text  # packed with the other LK row
    assert doc  # the document row is the one that was planned


async def test_a_unique_metadata_field_is_a_packing_veto(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Filtering only for keys that identify one record — a sku, an id — costs
    every record its own chunk, because two records with different metadata
    must not share one. Worth knowing before picking `id` as a filter field: it
    is not wrong, it is just an embedding call per row.
    """
    ws, _kb, doc = await _seed_mapped(
        admin_engine,
        mime="text/csv",
        field_map={"embed": ["name"], "metadata": ["sku", "country"]},
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _PRODUCTS)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    assert result.chunk_count == 3


async def test_an_unmapped_structured_file_still_indexes_as_prose(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A CSV uploaded before field maps has none, and takes exactly the
    path it took then — the record route is opt-in, not a reinterpretation of
    every structured file already in a knowledge base."""
    ws, kb, doc = await _seed_mapped(admin_engine, mime="text/csv", field_map=None)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _PRODUCTS)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    rows = memory_chunks(kb)
    # One prose chunk holding the raw file, with no per-record metadata on it.
    assert len(rows) == 1
    assert "sku,name,body,country" in rows[0].text
    assert "country" not in _as_json(rows[0].metadata)
    assert doc


async def test_a_field_map_on_a_file_that_is_not_records_takes_the_prose_path(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The record route needs a map *and* a format. Reinterpreting a markdown
    file because a stale map is on the row would cost a whole re-ingest to
    notice, so the format is the veto."""
    ws, kb, doc = await _seed_mapped(
        admin_engine, mime="text/markdown", field_map={"embed": ["name"]}
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _HANDBOOK)

    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    texts = [row.text for row in memory_chunks(kb)]
    assert any("Claim within 30 days." in body for body in texts)
    assert not any(body.startswith("name: ") for body in texts)
    assert doc


# -- Change detection ---------------------------------------------


class CountingModels(FakeModels):
    """`FakeModels` that records how often a profile was resolved.

    Resolution happens immediately before `embed_texts`, on the one path the
    skip is meant to avoid, so counting it is a proxy for "did this ingest
    embed anything" that needs no hook into the AI package.
    """

    def __init__(self) -> None:
        self.resolved = 0

    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        self.resolved += 1
        return await super().resolve_profile(workspace_id, name)


async def _sync_state(admin: AsyncEngine, doc: str) -> tuple[str, str]:
    async with admin.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT content_hash, config_fingerprint FROM kb_documents WHERE id = :d"),
                {"d": doc},
            )
        ).first()
    assert row is not None
    return str(row.content_hash), str(row.config_fingerprint)


async def test_unchanged_bytes_and_config_skip_the_whole_pipeline(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The point: a scheduled sync over a document nobody touched must
    not pay to embed it again. The chunks stay exactly where they were."""
    ws, kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(100))).encode())
    models = CountingModels()
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=models
    )
    kb_store = PostgresKbStore(engine_role_engine)

    first = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert not first.skipped
    assert models.resolved == 1
    # `KbIngestWorkflow` runs this straight after `run_ingest`, and it is what
    # puts the count on the row. A skipped ingest reports that stored count back
    # rather than recomputing one, so the test has to follow the same sequence.
    await kb_store.complete_ingest(ws, doc, chunk_count=first.chunk_count)
    stored_hash, stored_fingerprint = await _sync_state(admin_engine, doc)
    assert stored_hash and stored_fingerprint

    # A fresh plan — the second sweep re-reads the row, which is where the
    # recorded hash comes from.
    second = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert second.skipped
    assert second.chunk_count == first.chunk_count
    assert models.resolved == 1, "a skipped ingest must not resolve a profile or embed"

    total = len(memory_chunks(document_id=doc))
    assert total == first.chunk_count
    assert (stored_hash, stored_fingerprint) == await _sync_state(admin_engine, doc)
    assert kb


async def test_changed_bytes_take_the_full_path(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(100))).encode())
    models = CountingModels()
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=models
    )
    kb_store = PostgresKbStore(engine_role_engine)

    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    before_hash, _ = await _sync_state(admin_engine, doc)

    await store.put_bytes("REF", (" ".join(f"other{i}" for i in range(120))).encode())
    second = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))

    assert not second.skipped
    assert models.resolved == 2
    after_hash, _ = await _sync_state(admin_engine, doc)
    assert after_hash != before_hash


async def test_changed_config_takes_the_full_path_on_identical_bytes(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The fingerprint is the half that catches a settings change: the bytes
    are byte-identical, but the chunks they produce would not be."""
    ws, kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(100))).encode())
    models = CountingModels()
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=models
    )
    kb_store = PostgresKbStore(engine_role_engine)

    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    _, before_fingerprint = await _sync_state(admin_engine, doc)

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET chunk_target_tokens = 15 WHERE id = :kb"),
            {"kb": kb},
        )
    second = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))

    assert not second.skipped
    assert models.resolved == 2
    _, after_fingerprint = await _sync_state(admin_engine, doc)
    assert after_fingerprint != before_fingerprint


async def test_a_tag_edit_is_not_swallowed_by_the_skip(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Copies tags onto every chunk, so tags are part of what the bytes
    *become* and belong in the fingerprint. Left out, a re-ingest triggered to
    apply a tag edit would be skipped and the edit silently discarded."""
    ws, kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(60))).encode())
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    kb_store = PostgresKbStore(engine_role_engine)
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET tags = CAST(:tags AS jsonb) WHERE id = :d"),
            {"tags": '["policy"]', "d": doc},
        )
    second = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert not second.skipped

    metadata = [_as_json(row.metadata) for row in memory_chunks(kb)]
    assert metadata and all(entry.get("tags") == ["policy"] for entry in metadata)


async def test_documents_ingested_before_skip_tracking_are_never_skipped(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """An empty stored hash means "nothing recorded", not "hash of nothing" —
    so a document that predates this release re-ingests once and records both
    values, which is the whole backfill story."""
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(40))).encode())
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    kb_store = PostgresKbStore(engine_role_engine)
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))

    # Wind the row back to how finds a pre-existing document.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE kb_documents SET content_hash = '', config_fingerprint = '' WHERE id = :d"
            ),
            {"d": doc},
        )
    result = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert not result.skipped
    recorded_hash, recorded_fingerprint = await _sync_state(admin_engine, doc)
    assert recorded_hash and recorded_fingerprint


# -- DOM scoping, warnings and child reconciliation ----------------

_SITE_PAGE = b"""
<html><body>
  <nav>Home Docs Support</nav>
  <main><h1>Refunds</h1><p>Claim a refund within thirty days of purchase.</p></main>
  <footer>Copyright 2026 Example</footer>
</body></html>
"""


async def _seed_html(admin: AsyncEngine, *, source_config: dict[str, Any]) -> tuple[str, str, str]:
    """A KB whose single document is an HTML page with DOM-scoping config."""
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                    " chunk_target_tokens, chunk_overlap_pct)"
                    " VALUES (:id, :ws, 'KB', 'fake', 800, 15)"
                )
            ),
            {"id": kb, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, mime_type)"
                " VALUES (:id, :ws, :kb, 'upload', CAST(:cfg AS jsonb),"
                " 'https://docs.test/refunds', 'text/html')"
            ),
            {"id": doc, "ws": ws, "kb": kb, "cfg": json.dumps(source_config)},
        )
    return ws, kb, doc


async def _chunk_texts(admin: AsyncEngine, kb_id: str) -> list[str]:
    return [str(row.text) for row in memory_chunks(kb_id)]


async def _warning_of(admin: AsyncEngine, document_id: str) -> str:
    async with admin.connect() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT warning FROM kb_documents WHERE id = :d"), {"d": document_id}
                )
            ).scalar_one()
        )


async def test_dom_scoping_keeps_the_page_boilerplate_out_of_the_chunks(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb, doc = await _seed_html(
        admin_engine,
        source_config={
            "content_ref": "REF",
            "mime_type": "text/html",
            "content_selector": "main",
        },
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _SITE_PAGE)
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    body = " ".join(await _chunk_texts(admin_engine, kb))
    assert "Claim a refund within thirty days" in body
    assert "Home Docs Support" not in body
    assert "Copyright 2026" not in body
    assert await _warning_of(admin_engine, doc) == ""


async def test_a_selector_matching_nothing_indexes_the_page_and_warns_on_the_row(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The document is `ready` and searchable — it is just not scoped the way it
    was set up, which is exactly what `warning` exists to say and what `error`
    would say wrongly."""
    ws, kb, doc = await _seed_html(
        admin_engine,
        source_config={
            "content_ref": "REF",
            "mime_type": "text/html",
            "content_selector": "#missing",
        },
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _SITE_PAGE)
    kb_store = PostgresKbStore(engine_role_engine)
    plan = await kb_store.prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    await kb_store.complete_ingest(ws, doc, chunk_count=result.chunk_count)

    body = " ".join(await _chunk_texts(admin_engine, kb))
    assert "Home Docs Support" in body, "fell back to the whole page"
    warning = await _warning_of(admin_engine, doc)
    assert "#missing" in warning

    async with admin_engine.connect() as conn:
        status = (
            await conn.execute(
                text("SELECT status, error FROM kb_documents WHERE id = :d"), {"d": doc}
            )
        ).first()
    assert status is not None
    assert (status.status, status.error) == ("ready", "")


async def test_a_fixed_selector_clears_the_previous_warning(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A warning that outlives its cause teaches people to ignore the field."""
    ws, _kb, doc = await _seed_html(
        admin_engine,
        source_config={
            "content_ref": "REF",
            "mime_type": "text/html",
            "content_selector": "#missing",
        },
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _SITE_PAGE)
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert await _warning_of(admin_engine, doc) != ""

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET source_config = CAST(:cfg AS jsonb) WHERE id = :d"),
            {
                "cfg": json.dumps(
                    {"content_ref": "REF", "mime_type": "text/html", "content_selector": "main"}
                ),
                "d": doc,
            },
        )
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert await _warning_of(admin_engine, doc) == ""


async def test_changing_a_selector_defeats_the_hash_skip(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Selectors change the text that gets embedded, so they belong in the
    config fingerprint exactly as the chunking knobs do — otherwise the next
    sync would skip the very document whose scoping just changed."""
    ws, _kb, doc = await _seed_html(
        admin_engine,
        source_config={
            "content_ref": "REF",
            "mime_type": "text/html",
            "content_selector": "main",
        },
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _SITE_PAGE)
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    first = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    await kb_store.complete_ingest(ws, doc, chunk_count=first.chunk_count)
    # Ingest 2 is *not* skipped, and that is the documented title wrinkle rather
    # than a bug: ingest 1 extracted "Refunds" and wrote it back, so this plan's
    # `title` differs from the one the fingerprint was taken over. It converges
    # here and stays converged — see `_config_fingerprint`.
    second = await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert not second.skipped
    await kb_store.complete_ingest(ws, doc, chunk_count=second.chunk_count)
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE kb_documents SET source_config = CAST(:cfg AS jsonb) WHERE id = :d"),
            {
                "cfg": json.dumps(
                    {
                        "content_ref": "REF",
                        "mime_type": "text/html",
                        "content_selector": "main",
                        "exclude_selectors": ["h1"],
                    }
                ),
                "d": doc,
            },
        )
    assert not (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped


class StubDiscoverySource:
    """A knowledge source that discovers `urls` and fetches nothing.

    Stands in for the crawl at the *ingestor* level: what matters here is the
    platform's half — child rows, reconciliation, and the content hash of a
    fetch that produced no bytes — not how a sitemap is parsed (that is tested
    against the real source in `packages/nodes`).
    """

    kind = "stub-discovery"
    name = "stub-discovery"

    def __init__(self, urls: list[str]) -> None:
        self.urls = urls

    async def fetch(self, config: dict[str, Any], ctx: Any) -> Any:
        for url in self.urls:
            await ctx.emit_child(
                SourceDocument(uri=url, mime_type="text/html", content_ref=None, source_kind="url")
            )

        async def generate() -> Any:
            return
            yield

        return generate()


def _discovery_registry(engine: AsyncEngine, urls: list[str]) -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    # `knowledge_sources()` hands back a copy, so registering has to go through
    # the real path — which also means the stub is checked against the
    # `KnowledgeSource` Protocol exactly as a plugin would be.
    reg.register(
        GROUP_KNOWLEDGE_SOURCES, "stub-discovery", StubDiscoverySource(urls), plugin="tests"
    )
    return reg


async def _seed_discovery(admin: AsyncEngine) -> tuple[str, str, str]:
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile)"
                    " VALUES (:id, :ws, 'KB', 'fake')"
                )
            ),
            {"id": kb, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, mime_type)"
                " VALUES (:id, :ws, :kb, 'stub-discovery', CAST('{}' AS jsonb),"
                " 'https://docs.test/', 'text/html')"
            ),
            {"id": doc, "ws": ws, "kb": kb},
        )
    return ws, kb, doc


async def _child_uris(admin: AsyncEngine, parent: str) -> list[str]:
    async with admin.connect() as conn:
        return [
            str(row.uri)
            for row in (
                await conn.execute(
                    text("SELECT uri FROM kb_documents WHERE parent_document_id = :p ORDER BY uri"),
                    {"p": parent},
                )
            ).all()
        ]


async def test_a_discovery_run_creates_a_child_per_url_and_no_chunks(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    ws, kb, doc = await _seed_discovery(admin_engine)
    registry = _discovery_registry(
        engine_role_engine, ["https://docs.test/a", "https://docs.test/b"]
    )
    result = await ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    ).ingest(await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc))

    # The parent is a discovery record, not a document: zero chunks is the
    # correct outcome, not an empty ingest.
    assert result.chunk_count == 0
    assert await _child_uris(admin_engine, doc) == [
        "https://docs.test/a",
        "https://docs.test/b",
    ]
    assert await _chunk_texts(admin_engine, kb) == []


async def test_re_discovery_prunes_children_that_vanished_from_the_source(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """A page dropped from the sitemap must leave the KB, or it keeps answering
    questions — a confidently-cited dead link is worse than a gap."""
    ws, _kb, doc = await _seed_discovery(admin_engine)
    store = InMemoryObjectStore()
    kb_store = PostgresKbStore(engine_role_engine)

    await ServerIngestor(
        engine=engine_role_engine,
        registry=_discovery_registry(
            engine_role_engine, ["https://docs.test/a", "https://docs.test/gone"]
        ),
        object_store=store,
        models=FakeModels(),
    ).ingest(await kb_store.prepare_ingest(ws, doc))
    assert len(await _child_uris(admin_engine, doc)) == 2

    await ServerIngestor(
        engine=engine_role_engine,
        registry=_discovery_registry(
            engine_role_engine, ["https://docs.test/a", "https://docs.test/new"]
        ),
        object_store=store,
        models=FakeModels(),
    ).ingest(await kb_store.prepare_ingest(ws, doc))

    assert await _child_uris(admin_engine, doc) == [
        "https://docs.test/a",
        "https://docs.test/new",
    ]


async def test_a_discovery_run_is_not_skipped_by_an_empty_fetch_hash(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The trap discovery had to close. A discovery source fetches nothing, so its
    `fetched` list is empty and the hash of an empty list is a *constant* —
    without folding the discovered URIs in, every crawl after the first would
    have matched it and skipped, and a site would have been enumerated once and
    never again."""
    ws, _kb, doc = await _seed_discovery(admin_engine)
    store = InMemoryObjectStore()
    kb_store = PostgresKbStore(engine_role_engine)

    await ServerIngestor(
        engine=engine_role_engine,
        registry=_discovery_registry(engine_role_engine, ["https://docs.test/a"]),
        object_store=store,
        models=FakeModels(),
    ).ingest(await kb_store.prepare_ingest(ws, doc))

    grown = await ServerIngestor(
        engine=engine_role_engine,
        registry=_discovery_registry(
            engine_role_engine, ["https://docs.test/a", "https://docs.test/b"]
        ),
        object_store=store,
        models=FakeModels(),
    ).ingest(await kb_store.prepare_ingest(ws, doc))

    assert not grown.skipped, "a changed page set must re-run discovery"
    assert await _child_uris(admin_engine, doc) == [
        "https://docs.test/a",
        "https://docs.test/b",
    ]


async def test_an_unchanged_page_set_skips(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The other half of the same rule: re-discovering the same URLs is a
    no-op, so a nightly sweep over a static site costs one sitemap fetch."""
    ws, _kb, doc = await _seed_discovery(admin_engine)
    store = InMemoryObjectStore()
    kb_store = PostgresKbStore(engine_role_engine)
    for _ in range(2):
        await ServerIngestor(
            engine=engine_role_engine,
            registry=_discovery_registry(engine_role_engine, ["https://docs.test/a"]),
            object_store=store,
            models=FakeModels(),
        ).ingest(await kb_store.prepare_ingest(ws, doc))

    again = await ServerIngestor(
        engine=engine_role_engine,
        registry=_discovery_registry(engine_role_engine, ["https://docs.test/a"]),
        object_store=store,
        models=FakeModels(),
    ).ingest(await kb_store.prepare_ingest(ws, doc))
    assert again.skipped


async def test_a_source_that_emits_nothing_prunes_nothing(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Prune-on-empty is the more literal reading of "reconcile" and the wrong
    one: a transient sitemap 404 that still parsed would silently empty the KB.
    A crawl that finds zero pages leaves its children alone, and each one then
    fails on its own next sync — visible, and reversible."""
    ws, _kb, doc = await _seed_discovery(admin_engine)
    store = InMemoryObjectStore()
    kb_store = PostgresKbStore(engine_role_engine)
    await ServerIngestor(
        engine=engine_role_engine,
        registry=_discovery_registry(engine_role_engine, ["https://docs.test/a"]),
        object_store=store,
        models=FakeModels(),
    ).ingest(await kb_store.prepare_ingest(ws, doc))

    await ServerIngestor(
        engine=engine_role_engine,
        registry=_discovery_registry(engine_role_engine, []),
        object_store=store,
        models=FakeModels(),
    ).ingest(await kb_store.prepare_ingest(ws, doc))

    assert await _child_uris(admin_engine, doc) == ["https://docs.test/a"]


# -- Ingest stages ------------------------------------------------


async def _stage_of(admin: AsyncEngine, document_id: str) -> str:
    async with admin.connect() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT ingest_stage FROM kb_documents WHERE id = :d"),
                    {"d": document_id},
                )
            ).scalar_one()
        )


async def test_ingest_records_each_stage_it_passes_through(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The stages are what makes polling feel live: without them the UI
    can only say "Processing" for however long an embed takes."""
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", (" ".join(f"word{i}" for i in range(60))).encode())

    seen: list[str] = []
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    original = ingestor._object_store.get_bytes

    async def watched(key: str) -> bytes | None:
        seen.append(await _stage_of(admin_engine, doc))
        return await original(key)

    ingestor._object_store.get_bytes = watched  # type: ignore[method-assign]
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ingestor.ingest(plan)

    # Sampled at the one point the test can hook cheaply — the fetch read —
    # which proves the *first* stage is written before any work happens.
    assert seen == ["fetching"]
    # And the last one written is the final phase, not a stale earlier value.
    assert await _stage_of(admin_engine, doc) == "indexing"


async def test_a_terminal_status_clears_the_stage(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Written in the same statement as the status. Two statements would leave a
    window where the row says both `ready` and `indexing`, and the polling UI
    reads them together."""
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"a short document")
    kb_store = PostgresKbStore(engine_role_engine)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(await kb_store.prepare_ingest(ws, doc))

    assert await _stage_of(admin_engine, doc) != ""
    await kb_store.complete_ingest(ws, doc, chunk_count=result.chunk_count)
    assert await _stage_of(admin_engine, doc) == ""


async def test_a_failed_ingest_clears_the_stage_too(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Otherwise a failed document would sit at `Failed` while still claiming to
    be embedding."""
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"content")
    kb_store = PostgresKbStore(engine_role_engine)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(await kb_store.prepare_ingest(ws, doc))
    assert await _stage_of(admin_engine, doc) != ""

    await kb_store.fail_ingest(ws, doc, error="something broke")
    assert await _stage_of(admin_engine, doc) == ""


# -- Local_volume through the real ingest pipeline ----------------


def _volume_registry(engine: AsyncEngine, roots: tuple[Path, ...]) -> PluginRegistry:
    """A registry serving `local_volume` for `roots`.

    Registered directly rather than through the env var so the roots are the
    test's own tmp_path: `tamtree_server.knowledge.local_volume.register` is what reads the
    environment, and it has its own tests. What matters here is the source
    running inside the real pipeline.
    """
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    reg.register(
        GROUP_KNOWLEDGE_SOURCES,
        "local_volume",
        LocalVolumeKnowledgeSource(roots=roots),
        plugin="tests",
    )
    return reg


async def _seed_volume(admin: AsyncEngine, source_config: dict[str, Any]) -> tuple[str, str, str]:
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile)"
                    " VALUES (:id, :ws, 'KB', 'fake')"
                )
            ),
            {"id": kb, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, mime_type)"
                " VALUES (:id, :ws, :kb, 'local_volume', CAST(:cfg AS jsonb), :uri, 'text/plain')"
            ),
            {
                "id": doc,
                "ws": ws,
                "kb": kb,
                "cfg": json.dumps(source_config),
                "uri": str(source_config["path"]),
            },
        )
    return ws, kb, doc


async def test_a_folder_discovers_a_child_per_file_and_holds_no_chunks(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, tmp_path: Path
) -> None:
    """The same shape a crawl produces, from a filesystem: per-file status rows
    and incremental re-sync, instead of one document holding a whole tree."""
    root = tmp_path / "vol"
    (root / "sub").mkdir(parents=True)
    (root / "a.md").write_text("alpha content")
    (root / "sub" / "b.md").write_text("beta content")
    ws, _kb, doc = await _seed_volume(admin_engine, {"path": str(root)})

    result = await ServerIngestor(
        engine=engine_role_engine,
        registry=_volume_registry(engine_role_engine, (root.resolve(),)),
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    ).ingest(await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc))

    assert result.chunk_count == 0, "a folder is a discovery record, not a document"
    assert await _child_uris(admin_engine, doc) == ["a.md", str(Path("sub") / "b.md")]
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT source_kind, status, source_config FROM kb_documents"
                    " WHERE parent_document_id = :p"
                ),
                {"p": doc},
            )
        ).all()
    for row in rows:
        assert row.source_kind == "local_volume", "the child is read by the same source"
        assert row.status == "pending", "discovered, not yet read"
        assert "content_ref" not in _as_json(row.source_config), "discovery must not fetch"


async def test_a_discovered_child_ingests_into_real_chunks(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, tmp_path: Path
) -> None:
    """The other half of the round trip: what discovery wrote is a plan the same
    source can execute."""
    root = tmp_path / "vol"
    root.mkdir()
    (root / "note.md").write_text(" ".join(f"word{i}" for i in range(60)))
    ws, kb, doc = await _seed_volume(admin_engine, {"path": str(root)})
    registry = _volume_registry(engine_role_engine, (root.resolve(),))
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))

    async with admin_engine.connect() as conn:
        child = (
            await conn.execute(
                text("SELECT id FROM kb_documents WHERE parent_document_id = :p"), {"p": doc}
            )
        ).scalar_one()

    result = await ingestor.ingest(await kb_store.prepare_ingest(ws, str(child)))

    assert result.chunk_count >= 1
    assert result.embed_dim == 8
    texts = await _chunk_texts(admin_engine, kb)
    assert any("word5" in chunk for chunk in texts)


async def test_files_escaping_the_roots_are_skipped_and_reported_on_the_parent(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, tmp_path: Path
) -> None:
    """The checkpoint decision, end to end: the sync completes, the escape is
    not indexed, and `kb_documents.warning` says so — the field carrying a
    source's own note for the first time."""
    root = tmp_path / "vol"
    root.mkdir()
    (root / "fine.md").write_text("ordinary content")
    outside = tmp_path / "outside.md"
    outside.write_text("secrets")
    (root / "escape.md").symlink_to(outside)
    ws, _kb, doc = await _seed_volume(admin_engine, {"path": str(root)})

    await ServerIngestor(
        engine=engine_role_engine,
        registry=_volume_registry(engine_role_engine, (root.resolve(),)),
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    ).ingest(await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc))

    assert await _child_uris(admin_engine, doc) == ["fine.md"]
    warning = await _warning_of(admin_engine, doc)
    assert "outside the folders" in warning
    assert "secrets" not in warning, "a warning must not quote what it refused to read"


async def test_an_unchanged_folder_skips_on_the_next_sync(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, tmp_path: Path
) -> None:
    """The empty-fetch fix carries this: a discovery source fetches nothing,
    so its content hash is folded from the URIs it emitted. Without that every
    folder would re-enumerate forever, or skip forever."""
    root = tmp_path / "vol"
    root.mkdir()
    (root / "a.md").write_text("alpha")
    ws, _kb, doc = await _seed_volume(admin_engine, {"path": str(root)})
    registry = _volume_registry(engine_role_engine, (root.resolve(),))
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )

    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is False
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is True

    (root / "b.md").write_text("beta")
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is False
    assert await _child_uris(admin_engine, doc) == ["a.md", "b.md"]


async def test_a_deleted_file_prunes_its_child(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, tmp_path: Path
) -> None:
    """Inherited from rather than reimplemented — reconciliation is keyed
    off `emit_child`, so every discovery source gets it."""
    root = tmp_path / "vol"
    root.mkdir()
    (root / "a.md").write_text("alpha")
    (root / "b.md").write_text("beta")
    ws, _kb, doc = await _seed_volume(admin_engine, {"path": str(root)})
    registry = _volume_registry(engine_role_engine, (root.resolve(),))
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert await _child_uris(admin_engine, doc) == ["a.md", "b.md"]

    (root / "b.md").unlink()
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))

    assert await _child_uris(admin_engine, doc) == ["a.md"]


# -- A declarative API source through the real pipeline -----------

_API_SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "response": {"record_path": "data.items"},
    },
    "records": {
        "id_key": "id",
        "embed_keys": ["subject", "body"],
        "metadata_keys": ["status"],
        "uri_key": "html_url",
    },
}

_TICKETS = [
    {
        "id": 1,
        "subject": "Refund not received",
        "body": "The refund was promised in five days.",
        "status": "open",
        "html_url": "https://acme.example/t/1",
    },
    {
        "id": 2,
        "subject": "Login loop",
        "body": "Signing in bounces back to the form.",
        "status": "closed",
        "html_url": "https://acme.example/t/2",
    },
]


class _ApiStubHttp:
    """One page of records, and a record of how often it was asked for."""

    def __init__(self, tickets: list[dict[str, Any]]) -> None:
        self.tickets = tickets
        self.calls = 0

    async def request(self, *_args: Any, **_kwargs: Any) -> Any:
        import httpx

        self.calls += 1
        return httpx.Response(200, json={"data": {"items": self.tickets}})

    async def get(self, *args: Any, **kwargs: Any) -> Any:
        return await self.request(*args, **kwargs)

    async def aclose(self) -> None:
        return None


async def _seed_api_source(
    admin: AsyncEngine, *, spec: dict[str, Any] | None = None
) -> tuple[str, str, str]:
    """A workspace with the declarative source installed and one document on it."""
    from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES as _GROUP
    from tamtree_server.declarative_extensions import upsert_declarative_extension

    payload = spec or _API_SPEC
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        await upsert_declarative_extension(
            conn, workspace_id=ws, family=_GROUP, name=payload["kind"], spec=payload
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile)"
                    " VALUES (:id, :ws, 'KB', 'fake')"
                )
            ),
            {"id": kb, "ws": ws},
        )
        await conn.execute(
            text(
                # A title is set here so the skip converges on the *second*
                # ingest rather than the third: an extracted title moves the
                # config fingerprint exactly once, which is real
                # behaviour and not what these tests are about.
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, mime_type, title)"
                " VALUES (:id, :ws, :kb, :kind, CAST(:cfg AS jsonb), :kind,"
                " 'application/x-ndjson', 'Acme tickets')"
            ),
            {
                "id": doc,
                "ws": ws,
                "kb": kb,
                "kind": payload["kind"],
                "cfg": json.dumps({"project": "SUP"}),
            },
        )
    return ws, kb, doc


async def test_an_api_source_indexes_its_records_as_key_value_lines(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The declared `records:` block routes through the shared mapping.

    The field names are in the indexed text on purpose — a bare "open" retrieves
    for nothing, "status: open" retrieves for a question about status — and that
    format is the one an uploaded CSV already gets. Two implementations of this
    would be two answers to "why does the same data search differently here".
    """
    http = _ApiStubHttp(_TICKETS)
    monkeypatch.setattr("tamtree_server.declarative_extensions.SafeHttpClient", lambda **_kw: http)
    ws, kb, doc = await _seed_api_source(admin_engine)

    result = await ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    ).ingest(await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc))

    assert result.chunk_count >= 1
    texts = await _chunk_texts(admin_engine, kb)
    joined = "\n".join(texts)
    assert "subject: Refund not received" in joined
    assert "body: The refund was promised in five days." in joined
    # metadata_keys are filterable, never embedded — the same rule the picker
    # enforces for an uploaded file.
    assert "status: open" not in joined

    metadata = _as_json(memory_chunks(kb)[0].metadata)
    assert metadata["status"] == "open"
    # id_key and uri_key ride in metadata: both are how a chunk is traced back
    # to the record it came from.
    assert metadata["id"] == 1
    assert metadata["html_url"] == "https://acme.example/t/1"


async def test_small_records_are_packed_rather_than_embedded_one_by_one(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One document per source is what makes packing possible. Per-record
    documents would mean one embedding call per ticket forever."""
    http = _ApiStubHttp(_TICKETS)
    monkeypatch.setattr("tamtree_server.declarative_extensions.SafeHttpClient", lambda **_kw: http)
    ws, _kb, doc = await _seed_api_source(admin_engine)

    result = await ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    ).ingest(await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc))

    # Two tickets, different `status` — records_to_pieces packs only records
    # whose metadata matches, because a packed chunk can carry one value and a
    # filter on the other would then miss text it contains.
    assert result.chunk_count == 2
    assert http.calls == 1, "one page, one request"


async def test_unchanged_records_skip_the_re_embed(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sweep-integrated change detection (6.1) over the normalized records."""
    http = _ApiStubHttp(_TICKETS)
    monkeypatch.setattr("tamtree_server.declarative_extensions.SafeHttpClient", lambda **_kw: http)
    ws, _kb, doc = await _seed_api_source(admin_engine)
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )

    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is False
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is True

    # A vendor reordering its JSON fields is not a change — the records are
    # serialized with sorted keys precisely so this does not re-embed.
    http.tickets = [dict(reversed(list(ticket.items()))) for ticket in _TICKETS]
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is True

    http.tickets = [*_TICKETS, {"id": 3, "subject": "New", "body": "Fresh", "status": "open"}]
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is False


async def test_a_bumped_spec_version_forces_a_re_embed(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The trap this closes: an author rewrites `embed_keys`, bumps `version`,
    and the vendor returns byte-identical records — so the content hash matches
    and the skip would leave the new mapping unapplied, looking like the edit
    did nothing."""
    from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_SOURCES as _GROUP
    from tamtree_server.declarative_extensions import upsert_declarative_extension

    http = _ApiStubHttp(_TICKETS)
    monkeypatch.setattr("tamtree_server.declarative_extensions.SafeHttpClient", lambda **_kw: http)
    ws, kb, doc = await _seed_api_source(admin_engine)
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine,
        registry=registry,
        object_store=InMemoryObjectStore(),
        models=FakeModels(),
    )
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is True

    edited = {
        **_API_SPEC,
        "version": 2,
        "records": {**_API_SPEC["records"], "embed_keys": ["body"]},
    }
    async with admin_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        await upsert_declarative_extension(
            conn, workspace_id=ws, family=_GROUP, name=edited["kind"], spec=edited
        )

    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is False
    joined = "\n".join(await _chunk_texts(admin_engine, kb))
    assert "subject:" not in joined, "the edited mapping is what got indexed"
    assert "body: The refund was promised in five days." in joined


# -- Redact, summarize, code ------------------------------

_SECRET_DOC = (
    "Contact billing at finance@acme.example about invoice 88.\n\n"
    "The card on file is 4111 1111 1111 1111 and the API key is "
    "sk_live_9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c3d2e1f0a."
)


async def _seed_prep(
    admin: AsyncEngine,
    *,
    prep: dict[str, Any],
    body: bytes = _SECRET_DOC.encode(),
    mime: str = "text/markdown",
) -> tuple[str, str, str]:
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
        await conn.execute(
            text(
                memory_kb_sql(
                    "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile, prep)"
                    " VALUES (:id, :ws, 'KB', 'fake', CAST(:prep AS jsonb))"
                )
            ),
            {"id": kb, "ws": ws, "prep": json.dumps(prep)},
        )
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind, source_config,"
                " uri, mime_type, title)"
                " VALUES (:id, :ws, :kb, 'upload', CAST(:cfg AS jsonb), 'notes.md', :mime,"
                " 'Notes')"
            ),
            {
                "id": doc,
                "ws": ws,
                "kb": kb,
                "mime": mime,
                "cfg": json.dumps({"content_ref": "REF", "mime_type": mime}),
            },
        )
    return ws, kb, doc


def _prep_store(body: bytes = _SECRET_DOC.encode()) -> InMemoryObjectStore:
    store = InMemoryObjectStore()

    async def put() -> None:
        await store.put_bytes("REF", body)

    import asyncio

    asyncio.get_event_loop()
    return store


async def _ingest_prep(
    engine: AsyncEngine,
    admin: AsyncEngine,
    registry: PluginRegistry,
    *,
    prep: dict[str, Any],
    body: bytes = _SECRET_DOC.encode(),
) -> tuple[str, str, str, Any]:
    ws, kb, doc = await _seed_prep(admin, prep=prep, body=body)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", body)
    result = await ServerIngestor(
        engine=engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(await PostgresKbStore(engine).prepare_ingest(ws, doc))
    return ws, kb, doc, result


async def _chunk_metadata(admin: AsyncEngine, kb_id: str) -> dict[str, Any]:
    return _as_json(memory_chunks(kb_id)[0].metadata)


async def test_redaction_removes_secrets_before_they_are_stored(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The whole point: the runtime guardrail already redacts at the model
    boundary, but the secret is still *stored and embedded* — and the playground,
    the search endpoint and chunk display have no middleware at all."""
    _ws, kb, _doc, result = await _ingest_prep(
        engine_role_engine, admin_engine, registry, prep={"redact": True}
    )

    assert result.chunk_count >= 1
    stored = "\n".join(await _chunk_texts(admin_engine, kb))
    assert "finance@acme.example" not in stored
    assert "4111 1111 1111 1111" not in stored
    assert "sk_live_9f8a7b6c5d4e3f2a1b0c9d8e7f6a5b4c3d2e1f0a" not in stored
    # Replaced, not deleted: the reader needs to know something was there.
    assert "[REDACTED:email]" in stored
    # And the surrounding text is untouched — redaction is not summarization.
    assert "invoice 88" in stored


async def test_redaction_records_counts_and_never_values(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    _ws, kb, _doc, _result = await _ingest_prep(
        engine_role_engine, admin_engine, registry, prep={"redact": True}
    )

    metadata = await _chunk_metadata(admin_engine, kb)
    redactions = metadata["redactions"]
    assert redactions["email"] >= 1
    # Counts only. A provenance record that quotes what it removed has not
    # removed it.
    assert "finance@acme.example" not in json.dumps(metadata)


async def test_a_redacting_ingest_writes_one_unattributed_guardrail_event(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Through the same gateway the middleware writes to, so ingest redactions
    appear in the one guardrail log. `run_id IS NULL` — an ingest has no run,
    which is exactly what that column is optional for."""
    ws, _kb, _doc, _result = await _ingest_prep(
        engine_role_engine, admin_engine, registry, prep={"redact": True}
    )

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
    assert len(rows) == 1
    assert rows[0].run_id is None
    assert rows[0].detector == "pii"
    assert rows[0].action == "redact"
    assert "email" in (rows[0].detail or "")
    assert "finance@acme.example" not in (rows[0].detail or "")


async def test_a_non_redacting_ingest_writes_no_guardrail_event(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, _kb, _doc, _result = await _ingest_prep(engine_role_engine, admin_engine, registry, prep={})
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


async def test_summarize_replaces_the_indexed_text(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    _ws, kb, _doc, result = await _ingest_prep(
        engine_role_engine,
        admin_engine,
        registry,
        prep={"mode": "summarize", "output": "replace"},
        body=b"# Refunds\n\nRefunds are issued within five working days of approval.",
    )

    assert result.chunk_count == 1
    stored = "\n".join(await _chunk_texts(admin_engine, kb))
    assert stored.startswith("Summary:"), "the summary is what got indexed"
    assert "five working days" not in stored


async def test_an_abstract_keeps_the_full_text_and_rides_along(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    _ws, kb, _doc, _result = await _ingest_prep(
        engine_role_engine,
        admin_engine,
        registry,
        prep={"mode": "summarize", "output": "abstract"},
        body=b"# Refunds\n\nRefunds are issued within five working days of approval.",
    )

    stored = "\n".join(await _chunk_texts(admin_engine, kb))
    assert "five working days" in stored, "abstract keeps the document"
    metadata = await _chunk_metadata(admin_engine, kb)
    assert metadata["abstract"].startswith("Summary:")


async def test_redaction_runs_before_the_model_sees_anything(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The ordering redaction exists for: a secret must not reach a remote
    summarizer. Asserted through the fake summarizer, which echoes the first
    line of what it was given."""
    _ws, kb, _doc, _result = await _ingest_prep(
        engine_role_engine,
        admin_engine,
        registry,
        prep={"redact": True, "mode": "summarize", "output": "replace"},
        body=b"finance@acme.example approved the refund.",
    )

    stored = "\n".join(await _chunk_texts(admin_engine, kb))
    assert "finance@acme.example" not in stored
    assert "[REDACTED:email]" in stored, "the model was handed the redacted text"


async def test_prep_config_joins_the_fingerprint(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Toggling redaction must force a re-embed, or the stored vectors keep the
    secrets the user just asked to remove."""
    ws, _kb, doc = await _seed_prep(admin_engine, prep={})
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _SECRET_DOC.encode())
    kb_store = PostgresKbStore(engine_role_engine)
    ingestor = ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    )
    await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))
    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is True

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET prep = CAST(:p AS jsonb) WHERE workspace_id = :ws"),
            {"p": json.dumps({"redact": True}), "ws": ws},
        )

    assert (await ingestor.ingest(await kb_store.prepare_ingest(ws, doc))).skipped is False


async def test_preparing_nothing_hashes_exactly_as_it_did_before(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """`prep` is only folded into the fingerprint when something is
    configured, so no existing document re-embeds for having gained the field."""
    from tamtree_nodes.prep import PrepConfig
    from tamtree_server.knowledge.ingest import _config_fingerprint

    ws, _kb, doc = await _seed_prep(admin_engine, prep={})
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    assert _config_fingerprint(plan) == _config_fingerprint(plan, prep=PrepConfig())
    assert _config_fingerprint(plan) != _config_fingerprint(plan, prep=PrepConfig(redact=True))


async def test_redaction_without_a_detector_refuses_rather_than_indexing_secrets(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The one outcome nobody would accept if they could see it: redaction
    switched on, no detector installed, secrets indexed, success reported."""
    bare = PluginRegistry()
    bare.discover()
    install_memory_store(bare)
    # Everything else installed, the detector pack absent — which is the real
    # shape of the deployment this guards, not an empty registry.
    monkeypatch.setattr(bare, "guardrails", dict)
    ws, _kb, doc = await _seed_prep(admin_engine, prep={"redact": True})
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _SECRET_DOC.encode())

    with pytest.raises(RuntimeError, match="no PII detector"):
        await ServerIngestor(
            engine=engine_role_engine, registry=bare, object_store=store, models=FakeModels()
        ).ingest(await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc))


async def test_code_prep_is_refused_where_code_nodes_are(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Keyed off the *existing* Code-node predicate, never a tier name
    and never a second flag — so a change to what hosted permits moves both."""
    monkeypatch.setenv("TAMTREE_DEPLOYMENT_PROFILE", "hosted")
    ws, _kb, doc = await _seed_prep(
        admin_engine, prep={"mode": "code", "script": "items[0]['json']['text'] = 'x'"}
    )
    store = InMemoryObjectStore()
    await store.put_bytes("REF", _SECRET_DOC.encode())

    with pytest.raises(RuntimeError, match="custom code isn't available"):
        await ServerIngestor(
            engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
        ).ingest(await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc))


async def test_code_prep_transforms_the_document(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The script sees `{text, metadata, mime}` and returns `{text, metadata}` —
    the shape the spec names, not the Code node's item shape. A prep script is a
    different job from a flow script and should not be a different thing to
    learn."""
    script = (
        "item = items[0]['json']\n"
        "items = [{'json': {'text': item['text'].upper(),"
        " 'metadata': {'prepared_by': 'script'}}}]\n"
    )
    _ws, kb, _doc, result = await _ingest_prep(
        engine_role_engine,
        admin_engine,
        registry,
        prep={"mode": "code", "script": script},
        body=b"refunds take five days",
    )

    assert result.chunk_count == 1
    stored = "\n".join(await _chunk_texts(admin_engine, kb))
    assert stored == "REFUNDS TAKE FIVE DAYS"
    assert (await _chunk_metadata(admin_engine, kb))["prepared_by"] == "script"


async def test_a_failing_prep_script_fails_the_document_with_its_message(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A prep step that silently passed the original text through would index a
    document the user believes was transformed."""
    with pytest.raises(RuntimeError, match="preparation script"):
        await _ingest_prep(
            engine_role_engine,
            admin_engine,
            registry,
            prep={"mode": "code", "script": "raise ValueError('nope')"},
            body=b"anything",
        )


async def test_code_prep_output_is_redacted_again(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A script can reintroduce raw values it read from metadata. Redaction is
    deterministic and idempotent, so re-running it costs nothing and closes the
    one hole a user-supplied transform could open."""
    script = "items = [{'json': {'text': 'reply to finance@acme.example', 'metadata': {}}}]\n"
    _ws, kb, _doc, _result = await _ingest_prep(
        engine_role_engine,
        admin_engine,
        registry,
        prep={"redact": True, "mode": "code", "script": script},
        body=b"nothing sensitive here",
    )

    stored = "\n".join(await _chunk_texts(admin_engine, kb))
    assert "finance@acme.example" not in stored
    assert "[REDACTED:email]" in stored


# -- No knowledge content rests in Tamtree ------------


async def test_the_original_is_deleted_once_ingest_is_terminal(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """An uploaded file is held only while an ingest might still need it: after
    `ready` (or `error` after the last retry) the object store holds no copy,
    and Tamtree's database holds no chunk text — the store is the only copy."""
    ws, kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"# Handbook\n\n" + b"word " * 80)
    kb_store = PostgresKbStore(engine_role_engine, store)
    plan = await kb_store.prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    assert await store.get_bytes("REF") is not None, "held until the ingest is terminal"

    await kb_store.complete_ingest(ws, doc, chunk_count=result.chunk_count)

    assert await store.get_bytes("REF") is None
    assert memory_chunks(kb), "the chunks live in the store"
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT chunk_count, token_count, metadata_keys FROM kb_documents WHERE id = :d"
                ),
                {"d": doc},
            )
        ).one()
    assert row.chunk_count == result.chunk_count
    assert row.token_count > 0
    assert "title" in row.metadata_keys, "key names only, never their values"


async def test_a_failed_ingest_drops_the_original_too(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """`fail_ingest` runs only after the workflow's last retry, so nothing will
    read the file again; keeping it would be content resting in Tamtree."""
    ws, _kb, doc = await _seed(admin_engine)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"anything")
    kb_store = PostgresKbStore(engine_role_engine, store)
    await kb_store.prepare_ingest(ws, doc)
    await kb_store.fail_ingest(ws, doc, error="boom")
    assert await store.get_bytes("REF") is None


# -- The per-KB pipeline ----------------------------------


class _Prefixer:
    """A test enricher: steers what is embedded, never what is shown."""

    name: ClassVar[str] = "prefixer"

    async def enrich(
        self, doc: Any, chunks: list[Any], ctx: Any, params: dict[str, Any]
    ) -> list[Any]:
        from tamtree_plugin_sdk.pipeline import ChunkDraft

        return [
            ChunkDraft(
                text=c.text, embed_text=f"About {doc.title}: {c.text}", metadata=dict(c.metadata)
            )
            for c in chunks
        ]


class _BrokenParser:
    name: ClassVar[str] = "broken"
    mime_types: ClassVar[tuple[str, ...]] = ("*/*",)

    async def parse(self, data: bytes, mime_type: str, filename: str, ctx: Any) -> list[Any]:
        raise ConnectionError("layout service unreachable")


async def _set_pipeline(admin: AsyncEngine, kb: str, pipeline: dict[str, Any]) -> None:
    async with admin.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET pipeline = CAST(:p AS jsonb) WHERE id = :id"),
            {"p": json.dumps(pipeline), "id": kb},
        )


async def _ingest_markdown(
    engine_role: AsyncEngine, admin: AsyncEngine, registry: PluginRegistry
) -> tuple[str, str, str, Any]:
    ws, kb, doc = await _seed(admin)
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"# Policy\n\nClaim within 30 days.")
    plan = await PostgresKbStore(engine_role).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    return ws, kb, doc, result


async def test_an_enricher_changes_what_is_embedded_not_what_is_shown(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Batch C acceptance: contextual retrieval in miniature."""
    from tamtree_ai.providers.embeddings import fake_embedding
    from tamtree_plugin_sdk.groups import GROUP_CHUNK_ENRICHERS

    registry.register(GROUP_CHUNK_ENRICHERS, "prefixer", _Prefixer(), plugin="tests")
    ws, kb, doc = await _seed(admin_engine)
    await _set_pipeline(admin_engine, kb, {"enrichers": [{"name": "prefixer"}]})
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"Claim within 30 days.")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)

    (chunk,) = memory_chunks(kb)
    assert chunk.text == "Claim within 30 days.", "the stored text is the document's"
    assert chunk.embedding == fake_embedding(
        f"About {chunk.metadata.get('title', '')}: {chunk.text}"
    )
    assert chunk.embedding != fake_embedding(chunk.text)


async def test_a_failing_parser_falls_back_to_the_built_in_and_says_so(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    from tamtree_plugin_sdk.groups import GROUP_DOCUMENT_PARSERS

    registry.register(GROUP_DOCUMENT_PARSERS, "broken", _BrokenParser(), plugin="tests")
    ws, kb, doc = await _seed(admin_engine)
    await _set_pipeline(admin_engine, kb, {"parser": {"name": "broken"}})
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"# Policy\n\nClaim within 30 days.")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    assert result.chunk_count > 0, "the built-in parsed it"
    warning = await _warning_of(admin_engine, doc)
    assert "parser 'broken' unavailable (ConnectionError)" in warning


async def test_under_fail_a_failing_parser_fails_the_document(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    from tamtree_plugin_sdk.groups import GROUP_DOCUMENT_PARSERS

    registry.register(GROUP_DOCUMENT_PARSERS, "broken", _BrokenParser(), plugin="tests")
    ws, kb, doc = await _seed(admin_engine)
    await _set_pipeline(admin_engine, kb, {"parser": {"name": "broken"}, "on_error": "fail"})
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"text")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    with pytest.raises(ConnectionError):
        await ServerIngestor(
            engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
        ).ingest(plan)


async def test_an_enricher_this_instance_lacks_is_skipped_with_a_warning(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, kb, doc = await _seed(admin_engine)
    await _set_pipeline(admin_engine, kb, {"enrichers": [{"name": "uninstalled"}]})
    store = InMemoryObjectStore()
    await store.put_bytes("REF", b"Claim within 30 days.")
    plan = await PostgresKbStore(engine_role_engine).prepare_ingest(ws, doc)
    result = await ServerIngestor(
        engine=engine_role_engine, registry=registry, object_store=store, models=FakeModels()
    ).ingest(plan)
    assert result.chunk_count == 1
    assert "enricher 'uninstalled' is not installed" in await _warning_of(admin_engine, doc)


def test_a_pipeline_moves_the_fingerprint_and_the_default_does_not() -> None:
    from tamtree_server.knowledge.ingest import _config_fingerprint
    from tamtree_server.knowledge.pipeline import parse_pipeline

    plan = IngestPlan(
        workspace_id="ws",
        kb_id="kb",
        document_id="d",
        embed_profile="fake",
        chunk_target_tokens=800,
        chunk_overlap_pct=15,
        source_kind="upload",
    )
    base = _config_fingerprint(plan)
    assert _config_fingerprint(plan, pipeline=parse_pipeline(None)) == base
    assert _config_fingerprint(plan, pipeline=parse_pipeline({"on_error": "fail"})) == base
    custom = parse_pipeline({"enrichers": [{"name": "prefixer"}]})
    assert _config_fingerprint(plan, pipeline=custom) != base
