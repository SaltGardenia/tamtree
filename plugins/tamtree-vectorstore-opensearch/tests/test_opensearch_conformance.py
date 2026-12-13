"""The full vector-store matrix against a real single-node OpenSearch.

Two suites in one file. `TestOpenSearchAdapter` is the SDK's own
`VectorStoreAdapterContract` — the family conformance suite every adapter must
pass, run here from the plugin's own `tests/` exactly as a third party would run
it. The functions below it are the rest of the matrix the shared server-side
suite covers for pgvector and Qdrant: dedup upsert, delete by document and by
chunk, metadata filters, neighbours, and tenant leakage.

**One test here cannot be written for any other bring-your-own store.** This is
the only remote adapter with *scored* keyword search, so it is the only place the
BC1 property — hybrid at alpha=0.5 is ranking-equivalent to unweighted RRF — can
be checked on a remote store rather than only on pgvector. That is
`test_alpha_half_is_ranking_identical_to_unweighted_fusion`, and it is the reason
this adapter was called the remote-hybrid flagship.

Requires Docker. The container is session-scoped and started lazily, so a run
that selects none of these tests never starts it.
"""

import uuid
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
import tamtree_vectorstore_opensearch as plugin
from tamtree_plugin_sdk import Chunk, CollectionWidthError
from tamtree_plugin_sdk.testing import (
    AttachableCollectionsContract,
    CollectionLifecycleContract,
    VectorStoreAdapterContract,
)
from tamtree_plugin_sdk.vectorstore import ChunkFetchable, NeighborSearchable, VectorStoreAdapter
from tamtree_vectorstore_opensearch import OpenSearchAdapter

# Security is disabled in the container, so any credential is accepted and
# ignored. One is supplied anyway because the adapter refuses a mode without
# one — which is itself worth exercising on the real path.
CREDENTIAL = {"username": "admin", "password": "not-checked"}

# Pinned rather than `latest`: the k-NN mapping this adapter writes is
# version-sensitive (the default engine changed between 2.x and 3.x), so a
# floating tag would turn an upstream release into a mystery CI failure.
IMAGE = "opensearchproject/opensearch:2.19.1"


@pytest.fixture(scope="session")
def opensearch_url() -> Iterator[str]:
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import HttpWaitStrategy

    container = (
        DockerContainer(IMAGE)
        .with_env("discovery.type", "single-node")
        .with_env("DISABLE_SECURITY_PLUGIN", "true")
        .with_env("DISABLE_INSTALL_DEMO_CONFIG", "true")
        # A test cluster indexing a handful of dim-4 vectors needs no heap at
        # all; the default is a fraction of the host's RAM, which on a laptop is
        # gigabytes taken for nothing.
        .with_env("OPENSEARCH_JAVA_OPTS", "-Xms512m -Xmx512m")
        .with_exposed_ports(9200)
        # Waiting on the REST endpoint rather than on a log line. OpenSearch logs
        # a bare `started` from the node long before its plugins finish
        # initializing, and a log pattern that matched it would hand back a
        # cluster that 503s the first request. A boot takes a minute or two on a
        # cold cache, hence the generous timeout.
        .waiting_for(HttpWaitStrategy(9200).for_status_code(200).with_startup_timeout(300))
    )
    container.start()
    try:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(9200)
        yield f"http://{host}:{port}"
    finally:
        container.stop()


@pytest.fixture(autouse=True)
async def _close_cached_clients() -> AsyncIterator[None]:
    """Close each test's clients rather than only dropping them.

    The cache holds one live aiohttp session per configuration for the life of
    the process, which is right in a server and wrong in a test run — every test
    here uses a fresh index prefix, so every test mints a new cache entry and
    would leave its session dangling.
    """
    yield
    await plugin._CLIENTS.aclose()


def _adapter(url: str, prefix: str) -> OpenSearchAdapter:
    """One connection's adapter, exactly as the platform builds it (D-K12): a
    template instance, then `for_connection` with a validated params dict."""
    return OpenSearchAdapter().for_connection(
        params={"url": url, "auth_mode": "basic", "index_prefix": prefix},
        credential=CREDENTIAL,
    )


def _prefix() -> str:
    """A fresh index prefix per test, so tests cannot see each other's writes
    while still exercising the real `{prefix}_{workspace}_{kb}` naming."""
    return f"tt{uuid.uuid4().hex[:10]}"


class TestOpenSearchAdapter(VectorStoreAdapterContract):
    """The family conformance suite, run from the plugin's own tests.

    Subclassing is the whole interface: pytest collects the inherited tests and
    they hold this adapter to the same contract pgvector and Qdrant are held to,
    including the optional `NeighborSearchable` and `ChunkFetchable` blocks,
    which this adapter opts into and is therefore checked on rather than skipped.
    """

    url: str = ""

    @pytest.fixture(autouse=True)
    def _bind(self, opensearch_url: str) -> None:
        self.url = opensearch_url
        self.prefix = _prefix()

    def make_adapter(self) -> VectorStoreAdapter:
        return _adapter(self.url, self.prefix)


class TestOpenSearchCollectionLifecycle(CollectionLifecycleContract):
    """`CollectionLifecycle` (2.17.0) against a real cluster."""

    url: str = ""

    @pytest.fixture(autouse=True)
    def _bind(self, opensearch_url: str) -> None:
        self.url = opensearch_url
        self.prefix = _prefix()

    def make_adapter(self) -> VectorStoreAdapter:
        return _adapter(self.url, self.prefix)


class TestOpenSearchAttachedCollections(AttachableCollectionsContract):
    """2.18.0 (ADR D3): an index made with the plain client, as another tool
    would, with its own vector field and payload."""

    url: str = ""

    @pytest.fixture(autouse=True)
    def _bind(self, opensearch_url: str) -> None:
        self.url = opensearch_url
        self.prefix = _prefix()

    def make_adapter(self) -> VectorStoreAdapter:
        return _adapter(self.url, self.prefix)

    async def make_foreign_collection(
        self, name: str, dim: int, points: list[tuple[str, list[float], dict[str, Any]]]
    ) -> None:
        from opensearchpy import AsyncOpenSearch

        client = AsyncOpenSearch(hosts=[self.url], http_auth=("admin", "admin"))
        await client.indices.create(
            index=name,
            body={
                "settings": {"index": {"knn": True}},
                "mappings": {
                    "properties": {
                        "vec": {
                            "type": "knn_vector",
                            "dimension": dim,
                            "method": {"name": "hnsw", "space_type": "cosinesimil"},
                        },
                        "body": {"type": "text"},
                        "page_title": {"type": "keyword"},
                        "lang": {"type": "keyword"},
                    }
                },
            },
        )
        for point_id, vector, payload in points:
            await client.index(index=name, id=point_id, body={"vec": vector, **payload})
        await client.indices.refresh(index=name)
        await client.close()


# -- the rest of the matrix ---------------------------------------------------

_CAT = "the cat sat on the warm mat"
_DOG = "a dog barked loudly at the moon"
_REV = "quarterly revenue exceeded every forecast"


def _chunk(doc: str, ordinal: int, text: str, embedding: list[float]) -> Chunk:
    return Chunk(
        id=str(uuid.uuid4()),
        document_id=doc,
        ord=ordinal,
        text=text,
        embedding=embedding,
        metadata={"ord": ordinal},
    )


async def _seed(url: str) -> tuple[OpenSearchAdapter, str, str, str, list[Chunk]]:
    """A dim-4 corpus with one-hot vectors and disjoint keyword content, so each
    mode has one unambiguous best hit — the shared suite's corpus."""
    adapter = _adapter(url, _prefix())
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    chunks = [
        _chunk(doc, 0, _CAT, [1.0, 0.0, 0.0, 0.0]),
        _chunk(doc, 1, _DOG, [0.0, 1.0, 0.0, 0.0]),
        _chunk(doc, 2, _REV, [0.0, 0.0, 1.0, 0.0]),
    ]
    await adapter.upsert(ws, kb, chunks)
    return adapter, ws, kb, doc, chunks


async def test_each_mode_finds_the_chunk_it_should(opensearch_url: str) -> None:
    adapter, ws, kb, _doc, chunks = await _seed(opensearch_url)

    dense = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 3)
    assert dense and dense[0].chunk.id == chunks[0].id
    assert dense[0].score >= dense[-1].score

    keyword = await adapter.keyword_search(ws, kb, "revenue forecast", 5)
    assert keyword and keyword[0].chunk.id == chunks[2].id

    hybrid = await adapter.hybrid_search(ws, kb, "cat", [1.0, 0.0, 0.0, 0.0], 3)
    assert hybrid and hybrid[0].chunk.id == chunks[0].id


async def test_keyword_scores_are_real_and_discriminate(opensearch_url: str) -> None:
    """The badge, checked. A filter-grade keyword path returns matches with no
    usable ordering between them; BM25 ranks the chunk carrying both query terms
    above the chunk carrying one, and that difference is what makes this store's
    hybrid worth the round trip."""
    adapter, ws, kb, doc = (await _seed(opensearch_url))[:4]
    await adapter.upsert(
        ws,
        kb,
        [
            _chunk(doc, 3, "revenue revenue revenue forecast", [0.0, 0.0, 0.0, 1.0]),
            _chunk(doc, 4, "a forecast of something else entirely", [0.0, 0.0, 0.5, 0.5]),
        ],
    )
    hits = await adapter.keyword_search(ws, kb, "revenue forecast", 5)
    assert len(hits) >= 2
    assert hits[0].score > hits[-1].score, "BM25 must separate a strong match from a weak one"
    assert "revenue" in hits[0].chunk.text


async def test_ensure_collection_records_the_width(opensearch_url: str) -> None:
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    assert (await adapter._mapped_shape(adapter._index(ws, kb)))[0] == 4


async def test_a_populated_index_is_never_dropped_for_another_width(opensearch_url: str) -> None:
    """Indexing one document at a new width used to drop the index, and every
    other document's vectors with it. A populated index refuses instead."""
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(ws, kb, [_chunk("doc", 0, "text", [1.0, 0.0, 0.0, 0.0])])
    with pytest.raises(CollectionWidthError):
        await adapter.ensure_collection(ws, kb, 8)
    assert (await adapter._mapped_shape(adapter._index(ws, kb)))[0] == 4
    assert len(await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)) == 1


async def test_an_emptied_index_is_dropped_not_rebuilt_in_place(opensearch_url: str) -> None:
    """OpenSearch will not alter a `knn_vector` dimension in place. Since
    2.17.0 `ensure_collection` refuses even an empty index of another width:
    core drops the index it means to replace (`CollectionLifecycle.drop`)."""
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(ws, kb, [_chunk("doc", 0, "text", [1.0, 0.0, 0.0, 0.0])])
    await adapter.delete(ws, kb)
    with pytest.raises(CollectionWidthError):
        await adapter.ensure_collection(ws, kb, 8)
    await adapter.drop(ws, kb)
    await adapter.ensure_collection(ws, kb, 8)
    assert (await adapter._mapped_shape(adapter._index(ws, kb)))[0] == 8


async def test_create_writes_the_kbs_metric_into_the_mapping(opensearch_url: str) -> None:
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.create(ws, kb, 4, "l2")
    assert await adapter._mapped_shape(adapter._index(ws, kb)) == (4, "l2")


async def test_upsert_twice_updates_rather_than_duplicates(opensearch_url: str) -> None:
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    chunk = _chunk(doc, 0, "original text", [1.0, 0.0, 0.0, 0.0])
    await adapter.upsert(ws, kb, [chunk])
    await adapter.upsert(ws, kb, [chunk.model_copy(update={"text": "revised text"})])
    results = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 10)
    assert len(results) == 1
    assert results[0].chunk.text == "revised text"


async def test_delete_by_document_id(opensearch_url: str) -> None:
    adapter, ws, kb, doc, _chunks = await _seed(opensearch_url)
    await adapter.delete(ws, kb, document_id=doc)
    assert await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5) == []


async def test_delete_by_chunk_ids(opensearch_url: str) -> None:
    adapter, ws, kb, _doc, chunks = await _seed(opensearch_url)
    await adapter.delete(ws, kb, chunk_ids=[chunks[0].id])
    remaining = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)
    assert len(remaining) == 2
    assert all(hit.chunk.id != chunks[0].id for hit in remaining)


async def test_delete_with_no_filter_purges_the_knowledge_base(opensearch_url: str) -> None:
    """The purge core runs before a KB is deleted or repointed at another store."""
    adapter, ws, kb, _doc, _chunks = await _seed(opensearch_url)
    await adapter.delete(ws, kb)
    assert await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5) == []


async def test_tenant_leakage_impossible(opensearch_url: str) -> None:
    """The load-bearing one (§7.1). RLS does not reach an external cluster, so
    tenant B armed with tenant A's kb_id must come back empty through every mode
    — here because `{prefix}_{B}_{kb_A}` was never created, and because every
    query filters both ids anyway."""
    adapter, ws_a, kb_a, _doc, _chunks = await _seed(opensearch_url)
    ws_b = str(uuid.uuid4())

    assert await adapter.dense_search(ws_a, kb_a, [1.0, 0.0, 0.0, 0.0], 5)
    assert await adapter.dense_search(ws_b, kb_a, [1.0, 0.0, 0.0, 0.0], 5) == []
    assert await adapter.keyword_search(ws_b, kb_a, "cat revenue", 5) == []
    assert await adapter.hybrid_search(ws_b, kb_a, "cat", [1.0, 0.0, 0.0, 0.0], 5) == []


async def test_a_forged_tenant_cannot_be_written_into_existence(opensearch_url: str) -> None:
    """OpenSearch auto-creates an index on write by default. If it did so here, a
    forged kb_id would become a real tenant with real data in it."""
    adapter, _ws_a, kb_a, doc, _chunks = await _seed(opensearch_url)
    ws_b = str(uuid.uuid4())
    await adapter.upsert(ws_b, kb_a, [_chunk(doc, 0, "smuggled", [1.0, 0.0, 0.0, 0.0])])
    assert not await adapter._exists(adapter._index(ws_b, kb_a))


async def test_an_empty_knowledge_base_answers_empty(opensearch_url: str) -> None:
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    assert await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5) == []
    assert await adapter.keyword_search(ws, kb, "anything", 5) == []
    assert await adapter.hybrid_search(ws, kb, "anything", [1.0, 0.0, 0.0, 0.0], 5) == []


# -- weighted hybrid (D-K1), on a store whose keyword half is scored ----------


async def test_alpha_half_is_ranking_identical_to_unweighted_fusion(
    opensearch_url: str,
) -> None:
    """BC1's property, checked on a **remote** store for the first time.

    A uniform weight scales every fused score by the same factor and so cannot
    reorder anything — which is what makes alpha=0.5 a safe default for KBs that
    predate alpha. The other bring-your-own stores cannot make this check mean
    much: their keyword list is unscored, so both sides of the comparison are
    fused from the same arbitrary ordering. Here both lists are genuinely ranked,
    so an equality is evidence rather than a tautology.
    """
    adapter, ws, kb, _doc, _chunks = await _seed(opensearch_url)
    query, embedding = "cat revenue", [1.0, 0.5, 0.25, 0.0]

    unweighted = await adapter.hybrid_search(ws, kb, query, embedding, 3)
    half = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=0.5)
    assert [hit.chunk.id for hit in half] == [hit.chunk.id for hit in unweighted]


async def test_alpha_extremes_collapse_onto_the_single_mode_orderings(
    opensearch_url: str,
) -> None:
    """alpha=1 onto dense, alpha=0 onto keyword — asserted as a prefix, because
    at an extreme the zero-weighted list still contributes candidates scored 0
    that the single-mode search never returns at all."""
    adapter, ws, kb, _doc, _chunks = await _seed(opensearch_url)
    query, embedding = "cat revenue", [1.0, 0.5, 0.25, 0.0]

    dense = await adapter.dense_search(ws, kb, embedding, 3)
    dense_weighted = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=1.0)
    assert [h.chunk.id for h in dense_weighted][: len(dense)] == [h.chunk.id for h in dense]

    keyword = await adapter.keyword_search(ws, kb, query, 3)
    keyword_weighted = await adapter.hybrid_search(ws, kb, query, embedding, 3, alpha=0.0)
    assert [h.chunk.id for h in keyword_weighted][: len(keyword)] == [h.chunk.id for h in keyword]


async def test_explain_reports_the_pre_fusion_ranks(opensearch_url: str) -> None:
    adapter, ws, kb, _doc, _chunks = await _seed(opensearch_url)
    plain = await adapter.hybrid_search(ws, kb, "cat revenue", [1.0, 0.0, 0.0, 0.0], 3)
    assert all(hit.debug is None for hit in plain)

    explained = await adapter.hybrid_search(
        ws, kb, "cat revenue", [1.0, 0.0, 0.0, 0.0], 3, explain=True
    )
    assert explained
    for hit in explained:
        assert hit.debug is not None
        ranks = (hit.debug["dense_rank"], hit.debug["keyword_rank"])
        assert any(rank is not None for rank in ranks)
        assert all(rank is None or rank >= 1 for rank in ranks)


async def test_the_tuning_params_are_not_a_way_around_isolation(opensearch_url: str) -> None:
    adapter, ws_a, kb_a, _doc, _chunks = await _seed(opensearch_url)
    ws_b = str(uuid.uuid4())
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


# -- metadata filters (P6.7) --------------------------------------------------


async def _seed_labeled(opensearch_url: str) -> tuple[OpenSearchAdapter, str, str]:
    """Four chunks all matching `annual`, split across a `lang` tag."""
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    labels = [
        ("en", "annual report summary", [1.0, 0.0, 0.0, 0.0]),
        ("en", "annual budget outline", [0.0, 1.0, 0.0, 0.0]),
        ("fr", "annual rapport global", [0.0, 0.0, 1.0, 0.0]),
        ("fr", "annual document final", [0.0, 0.0, 0.0, 1.0]),
    ]
    await adapter.upsert(
        ws,
        kb,
        [
            Chunk(
                id=str(uuid.uuid4()),
                document_id=doc,
                ord=index,
                text=text,
                embedding=embedding,
                metadata={"lang": lang},
            )
            for index, (lang, text, embedding) in enumerate(labels)
        ],
    )
    return adapter, ws, kb


async def test_a_metadata_filter_narrows_every_mode(opensearch_url: str) -> None:
    adapter, ws, kb = await _seed_labeled(opensearch_url)
    en: dict[str, Any] = {"lang": "en"}

    # The dense query points straight at an `fr` chunk; the filter still wins.
    dense = await adapter.dense_search(ws, kb, [0.0, 0.0, 1.0, 0.0], 5, en)
    assert dense and all(hit.chunk.metadata.get("lang") == "en" for hit in dense)

    keyword = await adapter.keyword_search(ws, kb, "annual", 5, en)
    assert len(keyword) == 2 and all(hit.chunk.metadata.get("lang") == "en" for hit in keyword)

    hybrid = await adapter.hybrid_search(ws, kb, "annual", [0.0, 0.0, 1.0, 0.0], 5, en)
    assert hybrid and all(hit.chunk.metadata.get("lang") == "en" for hit in hybrid)

    unfiltered = await adapter.keyword_search(ws, kb, "annual", 5)
    assert any(hit.chunk.metadata.get("lang") == "fr" for hit in unfiltered)


async def test_a_multi_word_metadata_value_still_matches_exactly(
    opensearch_url: str,
) -> None:
    """The reason the index carries a dynamic template mapping metadata strings
    to `keyword`. Against the default text mapping a `term` filter on "annual
    report" would be analyzed into two tokens and match nothing — silently."""
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(
        ws,
        kb,
        [
            Chunk(
                id=str(uuid.uuid4()),
                document_id=doc,
                ord=0,
                text="the body",
                embedding=[1.0, 0.0, 0.0, 0.0],
                metadata={"section": "annual report"},
            )
        ],
    )
    hits = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5, {"section": "annual report"})
    assert len(hits) == 1


# -- neighbours (D-K4) and fetch by id (D-K13) --------------------------------


async def _seed_ordered(opensearch_url: str) -> tuple[OpenSearchAdapter, str, str, str]:
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(
        ws, kb, [_chunk(doc, i, f"piece number {i}", [1.0, 0.0, 0.0, 0.0]) for i in range(5)]
    )
    return adapter, ws, kb, doc


async def test_get_neighbors_returns_the_window_without_the_hit(opensearch_url: str) -> None:
    adapter, ws, kb, doc = await _seed_ordered(opensearch_url)
    assert isinstance(adapter, NeighborSearchable)
    assert [chunk.ord for chunk in await adapter.get_neighbors(ws, kb, doc, 2, 1)] == [1, 3]


async def test_get_neighbors_clips_at_both_edges(opensearch_url: str) -> None:
    adapter, ws, kb, doc = await _seed_ordered(opensearch_url)
    assert [c.ord for c in await adapter.get_neighbors(ws, kb, doc, 0, 2)] == [1, 2]
    assert [c.ord for c in await adapter.get_neighbors(ws, kb, doc, 4, 2)] == [2, 3]
    assert await adapter.get_neighbors(ws, kb, doc, 2, 0) == []


async def test_get_neighbors_cannot_cross_a_tenant_boundary(opensearch_url: str) -> None:
    """`document_id` reaches this method from a chunk that ranking chose, so a
    forged one must not read another tenant's document (BC3)."""
    adapter, _ws, kb, doc = await _seed_ordered(opensearch_url)
    other_ws, other_kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(other_ws, other_kb, 4)
    assert await adapter.get_neighbors(other_ws, other_kb, doc, 2, 2) == []
    assert await adapter.get_neighbors(other_ws, kb, doc, 2, 2) == []


async def test_get_chunks_returns_exactly_the_ids_asked_for(opensearch_url: str) -> None:
    adapter, ws, kb, _doc = await _seed_ordered(opensearch_url)
    assert isinstance(adapter, ChunkFetchable)
    every = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)
    wanted = [hit.chunk.id for hit in every[:2]]

    fetched = await adapter.get_chunks(ws, kb, wanted)
    assert sorted(chunk.id for chunk in fetched) == sorted(wanted)
    assert all(chunk.text for chunk in fetched)


async def test_get_chunks_drops_an_id_the_store_no_longer_has(opensearch_url: str) -> None:
    """A graph edge outlives the chunk it points at whenever a document is
    reindexed. That is a stale edge, not a bad request."""
    adapter, ws, kb, _doc = await _seed_ordered(opensearch_url)
    every = await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 1)
    fetched = await adapter.get_chunks(ws, kb, [every[0].chunk.id, str(uuid.uuid4())])
    assert [chunk.id for chunk in fetched] == [every[0].chunk.id]
    assert await adapter.get_chunks(ws, kb, []) == []


async def test_get_chunks_cannot_cross_a_tenant_boundary(opensearch_url: str) -> None:
    """Harder than the neighbour case: these ids arrive from `kb_chunk_entities`,
    a table the cluster knows nothing about, so no scoping is inherited from
    whatever selected them."""
    adapter, ws, kb, _doc = await _seed_ordered(opensearch_url)
    ids = [hit.chunk.id for hit in await adapter.dense_search(ws, kb, [1.0, 0.0, 0.0, 0.0], 5)]
    other_ws, other_kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(other_ws, other_kb, 4)
    assert await adapter.get_chunks(other_ws, other_kb, ids) == []
    assert await adapter.get_chunks(other_ws, kb, ids) == []


# -- the probe, against something real ----------------------------------------


async def test_the_probe_reports_the_cluster_it_reached(opensearch_url: str) -> None:
    result = await OpenSearchAdapter().probe(
        {"url": opensearch_url, "auth_mode": "basic"}, credential=CREDENTIAL
    )
    assert result["ok"] is True
    assert "OpenSearch" in result["detail"]


async def test_the_probe_fails_on_an_endpoint_that_is_not_a_cluster() -> None:
    result = await OpenSearchAdapter().probe(
        {"url": "http://127.0.0.1:1", "auth_mode": "basic"}, credential=CREDENTIAL
    )
    assert result["ok"] is False


async def test_pruning_keeps_what_was_just_written(opensearch_url: str) -> None:
    """1.7 (`DocumentPrunable`): upsert first, then delete the document's other
    chunks; another document's are untouched."""
    from tamtree_plugin_sdk.vectorstore import DocumentPrunable

    adapter = _adapter(opensearch_url, _prefix())
    assert isinstance(adapter, DocumentPrunable)
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    old = _chunk("doc", 0, "old wording", [1.0, 0.0, 0.0, 0.0])
    other = _chunk("other", 0, "unrelated", [0.0, 0.0, 1.0, 0.0])
    await adapter.upsert(ws, kb, [old, other])
    new = _chunk("doc", 1, "new wording", [0.0, 1.0, 0.0, 0.0])
    await adapter.upsert(ws, kb, [new])

    await adapter.delete_document_except(ws, kb, "doc", [new.id])

    hits = await adapter.dense_search(ws, kb, [0.5, 0.5, 0.5, 0.0], 10)
    assert sorted(hit.chunk.id for hit in hits) == sorted([new.id, other.id])


async def test_the_probe_does_the_whole_job_on_a_real_cluster(opensearch_url: str) -> None:
    """3.3: reach, authenticate, then create, write, search and delete a test
    index, which is gone again afterwards."""
    from tamtree_plugin_sdk.testing import check_store_probe

    result = await OpenSearchAdapter().probe(
        {"url": opensearch_url, "auth_mode": "basic", "index_prefix": _prefix()},
        credential=CREDENTIAL,
    )
    probe = check_store_probe(result)
    assert probe.authenticated is True and probe.version


async def test_iter_chunks_pages_past_one_search(opensearch_url: str) -> None:
    """3.5a: `search_after` paging, ordered by `(document_id, ord)`."""
    adapter = _adapter(opensearch_url, _prefix())
    ws, kb = str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    chunks = [_chunk("doc-b", n, f"b{n}", [1.0, 0.0, 0.0, 0.0]) for n in range(520)]
    chunks += [_chunk("doc-a", n, f"a{n}", [0.0, 1.0, 0.0, 0.0]) for n in (1, 0)]
    await adapter.upsert(ws, kb, chunks)

    read = [chunk async for chunk in adapter.iter_chunks(ws, kb)]
    assert [(c.document_id, c.ord) for c in read] == [
        ("doc-a", 0),
        ("doc-a", 1),
        *[("doc-b", n) for n in range(520)],
    ]
    one = [chunk async for chunk in adapter.iter_chunks(ws, kb, document_id="doc-a")]
    assert [c.text for c in one] == ["a0", "a1"]
