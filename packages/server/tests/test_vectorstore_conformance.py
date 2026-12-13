"""P6.3 shared `VectorStoreAdapter` conformance suite (§17.5).

One behavioral suite every adapter must pass, run once per registered store via
the parametrized `harness` fixture. A new adapter (Chroma / OpenSearch at v1.1)
plugs in by subclassing `VectorStoreHarness` — supplying `make_adapter` and a
`make_tenant` that does whatever store-specific seeding the adapter's writes
require — and adding its name to the fixture's `params`.

The load-bearing property is tenant isolation (§7.1): tenant B armed with tenant
A's kb_id must retrieve nothing, through every search mode.

knowledge-plugins A6: the built-in pgvector knowledge store is gone (ADR D1);
the suite runs against the in-memory reference store and Qdrant.
"""

import uuid
from abc import ABC, abstractmethod
from typing import Any

import pytest
from tamtree_plugin_sdk.testing import AttachableCollectionsContract, CollectionLifecycleContract
from tamtree_plugin_sdk.vectorstore import (
    Chunk,
    ChunkFetchable,
    ChunkIterable,
    CollectionLifecycle,
    CollectionWidthError,
    DocumentPrunable,
    NeighborSearchable,
    VectorStoreAdapter,
)
from tamtree_testkit.vectorstore import InMemoryVectorStore

# G11 moved this out of `packages/server` into its own distribution. The import
# path is the only line in this file that changed — no assertion did, which is
# the acceptance criterion for the extraction.
from tamtree_vectorstore_qdrant import QdrantAdapter


class VectorStoreHarness(ABC):
    """Per-store fixtures the shared suite needs: an adapter instance and a
    freshly-seeded tenant it may write to."""

    name: str

    @abstractmethod
    def make_adapter(self) -> VectorStoreAdapter: ...

    @abstractmethod
    async def make_tenant(self) -> tuple[str, str, str]:
        """Seed and return a (workspace_id, kb_id, document_id) the adapter can
        write to (satisfying any store-specific referential constraints)."""

    async def established_dim(self, workspace_id: str, kb_id: str) -> int | None:
        """The dim `ensure_collection` recorded, or None when the store keeps no
        separately-observable record (then that assertion is skipped)."""
        return None


class MemoryHarness(VectorStoreHarness):
    name = "memory"

    def __init__(self) -> None:
        self._adapter = InMemoryVectorStore()

    def make_adapter(self) -> VectorStoreAdapter:
        return self._adapter

    async def make_tenant(self) -> tuple[str, str, str]:
        # Fresh ids are a complete tenant: isolation is by (workspace, kb).
        return str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())


class QdrantHarness(VectorStoreHarness):
    name = "qdrant"

    def __init__(self, url: str) -> None:
        self._adapter = QdrantAdapter(url, None)

    def make_adapter(self) -> VectorStoreAdapter:
        return self._adapter

    async def make_tenant(self) -> tuple[str, str, str]:
        # No referential seeding: the per-(workspace, kb) collection namespace
        # IS the tenancy model, so fresh ids are a complete tenant.
        return str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())

    async def established_dim(self, workspace_id: str, kb_id: str) -> int | None:
        info = await self._adapter._client.get_collection(
            QdrantAdapter._collection(workspace_id, kb_id)
        )
        # Single unnamed vector → VectorParams; anything else would be a bug.
        size = getattr(info.config.params.vectors, "size", None)
        return None if size is None else int(size)


@pytest.fixture(params=["memory", "qdrant"])
def harness(request: pytest.FixtureRequest) -> VectorStoreHarness:
    if request.param == "memory":
        return MemoryHarness()
    if request.param == "qdrant":
        # Lazy lookup: a memory-only run (e.g. -k memory) never starts Qdrant.
        url: str = request.getfixturevalue("qdrant_container")
        return QdrantHarness(url)
    raise AssertionError(f"no harness for {request.param!r}")


def _chunk(doc: str, ordinal: int, txt: str, embedding: list[float]) -> Chunk:
    return Chunk(
        id=str(uuid.uuid4()),
        document_id=doc,
        ord=ordinal,
        text=txt,
        embedding=embedding,
        metadata={"ord": ordinal},
    )


# A dim-4 corpus (outside the HNSW set → exact scan): distinct one-hot vectors
# and disjoint keyword content so each mode has one unambiguous best hit.
_CAT = "the cat sat on the warm mat"
_DOG = "a dog barked loudly at the moon"
_REV = "quarterly revenue exceeded every forecast"


async def _seed_corpus(
    harness: VectorStoreHarness,
) -> tuple[VectorStoreAdapter, str, str, str, list[Chunk]]:
    adapter = harness.make_adapter()
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    chunks = [
        _chunk(doc, 0, _CAT, [1.0, 0.0, 0.0, 0.0]),
        _chunk(doc, 1, _DOG, [0.0, 1.0, 0.0, 0.0]),
        _chunk(doc, 2, _REV, [0.0, 0.0, 1.0, 0.0]),
    ]
    await adapter.upsert(ws, kb, chunks)
    return adapter, ws, kb, doc, chunks


async def test_keyword_search_finds_the_best_match_among_many_common_word_matches(
    harness: VectorStoreHarness,
) -> None:
    """A question full of common words still ranks the one chunk about its
    subject first, however many chunks share only the common words, and
    wherever that chunk sits in the store's own order."""
    adapter = harness.make_adapter()
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    filler = [
        _chunk(
            doc, n, f"this is the note for day {n} and it is the usual policy", [0.0, 0.0, 0.0, 1.0]
        )
        for n in range(150)
    ]
    refund = _chunk(
        doc, 150, "how a refund works: our refund policy for returns", [1.0, 0.0, 0.0, 0.0]
    )
    await adapter.upsert(ws, kb, [*filler, refund])

    hits = await adapter.keyword_search(ws, kb, "what is the refund policy", 5)

    assert hits and hits[0].chunk.id == refund.id


async def test_dense_keyword_hybrid_find_the_right_chunk(harness: VectorStoreHarness) -> None:
    adapter, ws, kb, _doc, chunks = await _seed_corpus(harness)

    dense = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 3)
    assert dense and dense[0].chunk.id == chunks[0].id
    assert dense[0].score >= dense[-1].score  # sane descending order

    keyword = await adapter.keyword_search(ws, kb, "revenue forecast", 5)
    assert keyword and keyword[0].chunk.id == chunks[2].id

    hybrid = await adapter.hybrid_search(ws, kb, "cat", [1.0, 0.0, 0.0, 0.0], 3)
    assert hybrid and hybrid[0].chunk.id == chunks[0].id


async def test_ensure_collection_records_dim(harness: VectorStoreHarness) -> None:
    adapter = harness.make_adapter()
    ws, kb, _doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    recorded = await harness.established_dim(ws, kb)
    if recorded is not None:
        assert recorded == 4


async def test_a_populated_collection_is_never_dropped_for_another_width(
    harness: VectorStoreHarness,
) -> None:
    """Indexing one document at a new width used to drop the collection, and
    every other document's vectors with it. A populated collection refuses."""
    adapter = harness.make_adapter()
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    kept = _chunk(doc, 0, "kept text", [1.0, 0.0, 0.0, 0.0])
    await adapter.upsert(ws, kb, [kept])

    with pytest.raises(CollectionWidthError) as refused:
        await adapter.ensure_collection(ws, kb, 8)

    assert (refused.value.stored_dim, refused.value.requested_dim) == (4, 8)
    hits = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)
    assert [hit.chunk.id for hit in hits] == [kept.id]


async def test_an_empty_collection_is_dropped_to_take_a_new_width(
    harness: VectorStoreHarness,
) -> None:
    """2.17.0: `ensure_collection` refuses even an empty collection of another
    width. A re-index that switches models drops it (`CollectionLifecycle`)."""
    adapter = harness.make_adapter()
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(ws, kb, [_chunk(doc, 0, "old", [1.0, 0.0, 0.0, 0.0])])
    await adapter.delete(ws, kb)
    with pytest.raises(CollectionWidthError):
        await adapter.ensure_collection(ws, kb, 8)

    assert isinstance(adapter, CollectionLifecycle)
    await adapter.drop(ws, kb)
    await adapter.ensure_collection(ws, kb, 8)
    new = _chunk(doc, 0, "new", [0.0] * 7 + [1.0])
    await adapter.upsert(ws, kb, [new])

    hits = await adapter.dense_search(ws, kb, [0.0] * 7 + [1.0], 5)
    assert [hit.chunk.id for hit in hits] == [new.id]
    recorded = await harness.established_dim(ws, kb)
    if recorded is not None:
        assert recorded == 8


async def test_pruning_keeps_what_was_just_written_and_nothing_else(
    harness: VectorStoreHarness,
) -> None:
    """1.7 (`DocumentPrunable`): a re-index upserts the new chunks, then deletes
    the document's others. Another document's chunks are never touched."""
    adapter = harness.make_adapter()
    assert isinstance(adapter, DocumentPrunable)
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    old = _chunk(doc, 0, "old wording", [1.0, 0.0, 0.0, 0.0])
    new = _chunk(doc, 0, "new wording", [0.0, 1.0, 0.0, 0.0])
    other = _chunk("another-document", 0, "unrelated", [0.0, 0.0, 1.0, 0.0])
    await adapter.upsert(ws, kb, [old, other])
    await adapter.upsert(ws, kb, [new])

    await adapter.delete_document_except(ws, kb, doc, [new.id])

    hits = await adapter.dense_search(ws, kb, [0.5, 0.5, 0.5, 0.0], 10)
    assert sorted(hit.chunk.id for hit in hits) == sorted([new.id, other.id])


async def test_upsert_twice_updates_not_duplicates(harness: VectorStoreHarness) -> None:
    adapter = harness.make_adapter()
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    chunk = _chunk(doc, 0, "original text", [1.0, 0.0, 0.0, 0.0])
    await adapter.upsert(ws, kb, [chunk])
    # Same id, new content — an update, not a second row.
    updated = chunk.model_copy(update={"text": "revised text"})
    await adapter.upsert(ws, kb, [updated])
    results = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 10)
    assert len(results) == 1
    assert results[0].chunk.text == "revised text"


async def test_delete_by_document_id(harness: VectorStoreHarness) -> None:
    adapter, ws, kb, doc, _chunks = await _seed_corpus(harness)
    await adapter.delete(ws, kb, document_id=doc)
    assert await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5) == []


async def test_delete_by_chunk_ids(harness: VectorStoreHarness) -> None:
    adapter, ws, kb, _doc, chunks = await _seed_corpus(harness)
    await adapter.delete(ws, kb, chunk_ids=[chunks[0].id])
    remaining = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)
    assert all(r.chunk.id != chunks[0].id for r in remaining)
    assert len(remaining) == 2


async def test_tenant_leakage_impossible(harness: VectorStoreHarness) -> None:
    adapter, ws_a, kb_a, _doc, _chunks = await _seed_corpus(harness)
    ws_b, _kb_b, _doc_b = await harness.make_tenant()
    # Tenant A retrieves its own chunk.
    assert await adapter.dense_search(ws_a, kb_a, [1.0, 0.0, 0.0, 0.0], 5)
    # Tenant B, armed with A's kb_id, gets nothing through any mode.
    assert await adapter.dense_search(ws_b, kb_a, [1.0, 0.0, 0.0, 0.0], 5) == []
    assert await adapter.keyword_search(ws_b, kb_a, "cat revenue", 5) == []
    assert await adapter.hybrid_search(ws_b, kb_a, "cat", [1.0, 0.0, 0.0, 0.0], 5) == []


async def test_empty_kb_returns_empty(harness: VectorStoreHarness) -> None:
    adapter = harness.make_adapter()
    ws, kb, _doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    assert await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5) == []
    assert await adapter.keyword_search(ws, kb, "anything", 5) == []
    assert await adapter.hybrid_search(ws, kb, "anything", [1.0, 0.0, 0.0, 0.0], 5) == []


async def test_hybrid_respects_k(harness: VectorStoreHarness) -> None:
    adapter, ws, kb, _doc, _chunks = await _seed_corpus(harness)
    fused = await adapter.hybrid_search(ws, kb, "cat dog revenue", [1.0, 0.0, 0.0, 0.0], 2)
    assert len(fused) <= 2


# -- P1.1 / D-K1: weighted hybrid, once per registered adapter -----------------
#
# These live in the shared suite rather than in the pgvector-specific file on
# purpose: every store inherits them the moment it joins the `harness` params,
# whether it fuses natively in its own query language or falls back to the base
# class's Python RRF. A `connectors/` sub-project adding an adapter gets the
# alpha contract checked for free, which is the point of writing them here.


async def test_alpha_none_is_ranking_identical_to_no_alpha(harness: VectorStoreHarness) -> None:
    """BC1 at the adapter boundary: an existing KB has a NULL alpha, and passing
    that through must not perturb a single position of the ranking."""
    adapter, ws, kb, _doc, _chunks = await _seed_corpus(harness)
    query, embedding = "cat revenue", [1.0, 0.0, 0.0, 0.0]

    legacy = await adapter.hybrid_search(ws, kb, query, embedding, 3)
    explicit_none = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=None)
    assert [s.chunk.id for s in explicit_none] == [s.chunk.id for s in legacy]


async def test_alpha_extremes_match_single_mode_orderings(harness: VectorStoreHarness) -> None:
    """alpha=1 collapses hybrid onto the dense ordering, alpha=0 onto keyword.

    Asserted as a prefix rather than an equality, because at an extreme the
    zero-weighted list still contributes *candidates* — scored 0, but present —
    that the corresponding single-mode search never returns at all. What has to
    agree is the weighted part of the ranking: everything a user actually reads
    at the top of the list.

    The query vector deliberately has a distinct component per corpus chunk.
    The suite's usual one-hot probe is equidistant from the two chunks it does
    not name, and `dense_search` breaks that tie by whatever order the store
    hands back, so a comparison against it would be asserting on chance rather
    than on the weighting.
    """
    adapter, ws, kb, _doc, _chunks = await _seed_corpus(harness)
    query, embedding = "cat revenue", [1.0, 0.5, 0.25, 0.0]

    dense = await adapter.dense_search(ws, kb, embedding, 3)
    dense_weighted = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=1.0)
    assert [s.chunk.id for s in dense_weighted][: len(dense)] == [s.chunk.id for s in dense]

    keyword = await adapter.keyword_search(ws, kb, query, 3)
    keyword_weighted = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=0.0)
    assert [s.chunk.id for s in keyword_weighted][: len(keyword)] == [s.chunk.id for s in keyword]


async def test_explain_populates_ranks_and_is_off_by_default(
    harness: VectorStoreHarness,
) -> None:
    adapter, ws, kb, _doc, _chunks = await _seed_corpus(harness)
    query, embedding = "cat revenue", [1.0, 0.0, 0.0, 0.0]

    plain = await adapter.hybrid_search(ws, kb, query, embedding, 3)
    assert all(s.debug is None for s in plain)

    explained = await adapter.hybrid_search(ws, kb, query, embedding, 3, explain=True)
    assert explained
    for scored in explained:
        assert scored.debug is not None
        dense_rank = scored.debug["dense_rank"]
        keyword_rank = scored.debug["keyword_rank"]
        # A chunk in the fused result matched at least one list, and any rank it
        # does carry is a real 1-based position — never 0, never a sentinel.
        assert dense_rank is not None or keyword_rank is not None
        assert all(rank is None or rank >= 1 for rank in (dense_rank, keyword_rank))


async def test_tuning_params_do_not_break_tenant_isolation(harness: VectorStoreHarness) -> None:
    """The tuning params are not a way around §7.1 — re-run the leakage check
    with each of them set."""
    adapter, ws_a, kb_a, _doc, _chunks = await _seed_corpus(harness)
    ws_b, _kb_b, _doc_b = await harness.make_tenant()
    # Tenant A still retrieves through the tuned path, so an empty result for
    # tenant B below is isolation rather than the params breaking the search.
    assert await adapter.hybrid_search(
        ws_a, kb_a, "cat", [1.0, 0.0, 0.0, 0.0], 5, alpha=0.5, explain=True
    )
    for alpha in (0.0, 0.5, 1.0):
        assert (
            await adapter.hybrid_search(
                ws_b, kb_a, "cat", [1.0, 0.0, 0.0, 0.0], 5, alpha=alpha, explain=True
            )
            == []
        )
    assert await adapter.dense_search(ws_b, kb_a, [1.0, 0.0, 0.0, 0.0], 5, metric="l2") == []


async def _seed_labeled_corpus(
    harness: VectorStoreHarness,
) -> tuple[VectorStoreAdapter, str, str]:
    """Four chunks sharing the keyword `annual` (so keyword matches all four),
    split across a `lang` metadata tag — two `en`, two `fr`. Each has a distinct
    one-hot embedding so dense has a defined order."""
    adapter = harness.make_adapter()
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    labels = [
        ("en", "annual report summary", [1.0, 0.0, 0.0, 0.0]),
        ("en", "annual budget outline", [0.0, 1.0, 0.0, 0.0]),
        ("fr", "annual rapport global", [0.0, 0.0, 1.0, 0.0]),
        ("fr", "annual document final", [0.0, 0.0, 0.0, 1.0]),
    ]
    chunks = [
        Chunk(
            id=str(uuid.uuid4()),
            document_id=doc,
            ord=i,
            text=txt,
            embedding=emb,
            metadata={"lang": lang},
        )
        for i, (lang, txt, emb) in enumerate(labels)
    ]
    await adapter.upsert(ws, kb, chunks)
    return adapter, ws, kb


async def test_metadata_filter_narrows_every_mode(harness: VectorStoreHarness) -> None:
    """A `{lang: en}` filter restricts dense, keyword, and hybrid to en chunks —
    even when the nearest vector / a matching keyword is on an fr chunk."""
    adapter, ws, kb = await _seed_labeled_corpus(harness)
    en = {"lang": "en"}

    # Dense query points straight at an fr chunk; the filter still returns en only.
    dense = await adapter.dense_search(ws, kb, [0.0, 0.0, 1.0, 0.0], 5, en)
    assert dense and all(s.chunk.metadata.get("lang") == "en" for s in dense)

    keyword = await adapter.keyword_search(ws, kb, "annual", 5, en)
    assert len(keyword) == 2 and all(s.chunk.metadata.get("lang") == "en" for s in keyword)

    hybrid = await adapter.hybrid_search(ws, kb, "annual", [0.0, 0.0, 1.0, 0.0], 5, en)
    assert hybrid and all(s.chunk.metadata.get("lang") == "en" for s in hybrid)

    # Sanity: without the filter, fr chunks are reachable (the filter is doing work).
    unfiltered = await adapter.keyword_search(ws, kb, "annual", 5)
    assert any(s.chunk.metadata.get("lang") == "fr" for s in unfiltered)


# -- P3.2 (D-K4): neighbour expansion, an optional capability ------------------


async def _seed_ordered_document(
    harness: VectorStoreHarness,
) -> tuple[VectorStoreAdapter, str, str]:
    """Five chunks of one document at ords 0-4, so a window can be asked for
    anywhere including both edges."""
    adapter = harness.make_adapter()
    ws, kb, doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(
        ws,
        kb,
        [_chunk(doc, i, f"piece number {i}", [1.0, 0.0, 0.0, 0.0]) for i in range(5)],
    )
    return adapter, ws, kb


async def test_get_neighbors_returns_the_window_without_the_hit(
    harness: VectorStoreHarness,
) -> None:
    """The caller already has the hit; what it lacks is what sits either side."""
    adapter, ws, kb = await _seed_ordered_document(harness)
    assert isinstance(adapter, NeighborSearchable), f"{harness.name} must declare the capability"
    _, _, doc = await _document_of(adapter, ws, kb)

    neighbors = await adapter.get_neighbors(ws, kb, doc, 2, 1)
    assert [chunk.ord for chunk in neighbors] == [1, 3]


async def test_get_neighbors_clips_at_both_document_edges(harness: VectorStoreHarness) -> None:
    """Asking for context around the first or last chunk must not error or
    wrap — the window is simply shorter there."""
    adapter, ws, kb = await _seed_ordered_document(harness)
    assert isinstance(adapter, NeighborSearchable)
    _, _, doc = await _document_of(adapter, ws, kb)

    assert [c.ord for c in await adapter.get_neighbors(ws, kb, doc, 0, 2)] == [1, 2]
    assert [c.ord for c in await adapter.get_neighbors(ws, kb, doc, 4, 2)] == [2, 3]


async def test_get_neighbors_at_radius_zero_asks_for_nothing(
    harness: VectorStoreHarness,
) -> None:
    adapter, ws, kb = await _seed_ordered_document(harness)
    assert isinstance(adapter, NeighborSearchable)
    _, _, doc = await _document_of(adapter, ws, kb)

    assert await adapter.get_neighbors(ws, kb, doc, 2, 0) == []


async def test_get_neighbors_cannot_cross_a_tenant_boundary(
    harness: VectorStoreHarness,
) -> None:
    """BC3 extended to the new query path. `document_id` reaches this method from
    a chunk that ranking selected, so a forged one must not read another
    tenant's document — this is the leakage suite's rule, applied to expansion."""
    adapter, ws, kb = await _seed_ordered_document(harness)
    assert isinstance(adapter, NeighborSearchable)
    _, _, doc = await _document_of(adapter, ws, kb)

    other_ws, other_kb, _ = await harness.make_tenant()
    await adapter.ensure_collection(other_ws, other_kb, 4)
    assert await adapter.get_neighbors(other_ws, other_kb, doc, 2, 2) == []
    # And the same kb id armed with the other workspace is equally empty.
    assert await adapter.get_neighbors(other_ws, kb, doc, 2, 2) == []


async def _document_of(
    adapter: VectorStoreAdapter, ws: str, kb: str
) -> tuple[VectorStoreAdapter, str, str]:
    """The document id behind the seeded chunks, read back through the adapter
    rather than threaded through — so this suite stays store-agnostic."""
    hits = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 1)
    assert hits, "the seeded corpus must be searchable"
    return adapter, ws, hits[0].chunk.document_id


# -- P10.2 (D-K13): fetch by id, for graph expansion ---------------------------


async def test_get_chunks_returns_exactly_the_ids_asked_for(
    harness: VectorStoreHarness,
) -> None:
    adapter, ws, kb = await _seed_ordered_document(harness)
    assert isinstance(adapter, ChunkFetchable), f"{harness.name} must declare the capability"
    every = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)
    wanted = [hit.chunk.id for hit in every[:2]]

    fetched = await adapter.get_chunks(ws, kb, wanted)
    assert sorted(chunk.id for chunk in fetched) == sorted(wanted)
    assert all(chunk.text for chunk in fetched), "fetched to be read, so text is not optional"


async def test_get_chunks_drops_an_id_the_store_no_longer_has(
    harness: VectorStoreHarness,
) -> None:
    """A graph edge outlives the chunk it points at whenever a document is
    reindexed. That is a stale edge, not a bad request, and failing a search
    over one would make an ordinary reingest look like an outage."""
    adapter, ws, kb = await _seed_ordered_document(harness)
    assert isinstance(adapter, ChunkFetchable)
    every = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 1)

    fetched = await adapter.get_chunks(ws, kb, [every[0].chunk.id, str(uuid.uuid4())])
    assert [chunk.id for chunk in fetched] == [every[0].chunk.id]
    assert await adapter.get_chunks(ws, kb, []) == []


async def test_get_chunks_cannot_cross_a_tenant_boundary(
    harness: VectorStoreHarness,
) -> None:
    """BC3, and it bites harder here than on `get_neighbors`: these ids reach
    the adapter from `kb_chunk_entities`, a table the store knows nothing about,
    so scoping cannot be inherited from whatever selected them."""
    adapter, ws, kb = await _seed_ordered_document(harness)
    assert isinstance(adapter, ChunkFetchable)
    every = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)
    ids = [hit.chunk.id for hit in every]

    other_ws, other_kb, _ = await harness.make_tenant()
    await adapter.ensure_collection(other_ws, other_kb, 4)
    assert await adapter.get_chunks(other_ws, other_kb, ids) == []
    # And the same kb id armed with the other workspace is equally empty.
    assert await adapter.get_chunks(other_ws, kb, ids) == []


async def test_the_qdrant_probe_does_the_whole_job(qdrant_container: str) -> None:
    """3.3: reach the store, then create, write, search and delete a test
    collection — and leave nothing behind."""
    from qdrant_client import AsyncQdrantClient
    from tamtree_plugin_sdk.testing import check_store_probe

    client = AsyncQdrantClient(url=qdrant_container)
    before = {c.name for c in (await client.get_collections()).collections}

    probe = check_store_probe(await QdrantAdapter("", None).probe({"url": qdrant_container}))

    assert probe.keyword == "scored"
    after = {c.name for c in (await client.get_collections()).collections}
    assert after == before, "the probe's test collection was left behind"
    await client.close()


async def test_the_qdrant_probe_says_what_failed_without_echoing_it() -> None:
    result = await QdrantAdapter("", None).probe({"url": "http://127.0.0.1:1"})
    assert result["ok"] is False and result["reachable"] is False
    assert "Could not reach Qdrant" in result["detail"]


# -- knowledge indexing 3.5a: reading a document back ------------------------


async def test_iter_chunks_reads_back_in_document_then_ord_order(
    harness: VectorStoreHarness,
) -> None:
    """`ChunkIterable`, which `full_context`, the golden set and the chunk
    browser (4.3) read through. Written out of order and in pages bigger than
    one scroll, it comes back ordered and whole; another tenant sees nothing."""
    adapter = harness.make_adapter()
    assert isinstance(adapter, ChunkIterable)
    ws, kb, _doc = await harness.make_tenant()
    await adapter.ensure_collection(ws, kb, 4)
    long_doc = [_chunk("doc-b", n, f"b{n}", [1.0, 0.0, 0.0, 0.0]) for n in range(300)]
    short_doc = [_chunk("doc-a", n, f"a{n}", [0.0, 1.0, 0.0, 0.0]) for n in (2, 0, 1)]
    await adapter.upsert(ws, kb, list(reversed(long_doc)) + short_doc)

    everything = [chunk async for chunk in adapter.iter_chunks(ws, kb)]
    assert [(c.document_id, c.ord) for c in everything] == [
        *[("doc-a", n) for n in range(3)],
        *[("doc-b", n) for n in range(300)],
    ]
    assert everything[0].text == "a0"

    one = [chunk async for chunk in adapter.iter_chunks(ws, kb, document_id="doc-a")]
    assert [c.ord for c in one] == [0, 1, 2]

    other_ws, other_kb, _ = await harness.make_tenant()
    assert [chunk async for chunk in adapter.iter_chunks(other_ws, kb)] == []
    assert [chunk async for chunk in adapter.iter_chunks(other_ws, other_kb)] == []


class TestQdrantCollectionLifecycle(CollectionLifecycleContract):
    """`CollectionLifecycle` (2.17.0) against a real Qdrant, including the
    Euclid metric's distance turned into a higher-is-better score."""

    url: str = ""

    @pytest.fixture(autouse=True)
    def _bind(self, qdrant_container: str) -> None:
        self.url = qdrant_container

    def make_adapter(self) -> VectorStoreAdapter:
        return QdrantAdapter(self.url, None)


async def test_qdrant_runs_keyword_and_hybrid_natively_on_a_sparse_collection(
    qdrant_container: str,
) -> None:
    """3.5b: a collection built since 2.17.0 carries BM25 sparse vectors, so
    keyword search is scored by Qdrant and hybrid is fused there."""
    adapter = QdrantAdapter(qdrant_container, None)
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.create(ws, kb, 4, "cosine")
    info = await adapter._client.get_collection(QdrantAdapter._collection(ws, kb))
    assert "bm25" in (info.config.params.sparse_vectors or {})
    chunks = [
        _chunk(doc, 0, _CAT, [1.0, 0.0, 0.0, 0.0]),
        _chunk(doc, 1, _DOG, [0.0, 1.0, 0.0, 0.0]),
        _chunk(doc, 2, _REV, [0.0, 0.0, 1.0, 0.0]),
    ]
    await adapter.upsert(ws, kb, chunks)

    keyword = await adapter.keyword_search(ws, kb, "revenue forecast", 3)
    assert [hit.chunk.text for hit in keyword][:1] == [_REV]
    assert all(hit.score > 0 for hit in keyword)
    assert [hit.score for hit in keyword] == sorted((hit.score for hit in keyword), reverse=True)

    hybrid = await adapter.hybrid_search(ws, kb, "dog barked", [0.0, 1.0, 0.0, 0.0], 3)
    assert hybrid[0].chunk.text == _DOG
    weighted = await adapter.hybrid_search(
        ws, kb, "dog barked", [0.0, 1.0, 0.0, 0.0], 3, alpha=0.8, explain=True
    )
    assert weighted[0].chunk.text == _DOG
    assert weighted[0].debug is not None


async def test_qdrant_a_collection_from_before_keeps_the_filter_grade_path(
    qdrant_container: str,
) -> None:
    """A collection built before 3.5b has no sparse vector. Its keyword and
    hybrid search keep working, in-process, until a rebuild."""
    from qdrant_client import models as qm

    adapter = QdrantAdapter(qdrant_container, None)
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    coll = QdrantAdapter._collection(ws, kb)
    await adapter._client.create_collection(
        coll, vectors_config=qm.VectorParams(size=4, distance=qm.Distance.COSINE)
    )
    await adapter._client.create_payload_index(
        coll,
        field_name="text",
        field_schema=qm.TextIndexParams(
            type=qm.TextIndexType.TEXT,
            tokenizer=qm.TokenizerType.WORD,
            min_token_len=2,
            max_token_len=30,
            lowercase=True,
        ),
    )
    await adapter.upsert(
        ws,
        kb,
        [
            _chunk(doc, 0, _CAT, [1.0, 0.0, 0.0, 0.0]),
            _chunk(doc, 1, _REV, [0.0, 0.0, 1.0, 0.0]),
        ],
    )
    keyword = await adapter.keyword_search(ws, kb, "revenue forecast", 3)
    assert [hit.chunk.text for hit in keyword] == [_REV]
    hybrid = await adapter.hybrid_search(ws, kb, "revenue", [0.0, 0.0, 1.0, 0.0], 3)
    assert hybrid[0].chunk.text == _REV


# -- 2.18.0 (ADR D3): attached collections --------------------------------------


class TestMemoryAttachedCollections(AttachableCollectionsContract):
    """The testkit store, which the server's attached-KB tests stand on."""

    def make_adapter(self) -> VectorStoreAdapter:
        if not hasattr(self, "_store"):
            self._store = InMemoryVectorStore()
        return self._store

    async def make_foreign_collection(
        self, name: str, dim: int, points: list[tuple[str, list[float], dict[str, Any]]]
    ) -> None:
        store = self.make_adapter()
        assert isinstance(store, InMemoryVectorStore)
        store.add_foreign_collection(name, dim, points)


class TestQdrantAttachedCollections(AttachableCollectionsContract):
    """A collection made with the plain Qdrant client, as another tool would:
    its own name, its own payload, UUID point ids."""

    url: str = ""

    @pytest.fixture(autouse=True)
    def _bind(self, qdrant_container: str) -> None:
        self.url = qdrant_container

    def make_adapter(self) -> VectorStoreAdapter:
        return QdrantAdapter(self.url, None)

    async def make_foreign_collection(
        self, name: str, dim: int, points: list[tuple[str, list[float], dict[str, Any]]]
    ) -> None:
        from qdrant_client import AsyncQdrantClient
        from qdrant_client import models as qm

        client = AsyncQdrantClient(url=self.url)
        await client.create_collection(
            name, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE)
        )
        await client.upsert(
            name,
            points=[
                qm.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, pid)), vector=vec, payload=pay)
                for pid, vec, pay in points
            ],
            wait=True,
        )
        await client.close()
