"""Retrieval-quality gate: on a labeled corpus, reciprocal-rank
fusion (hybrid) must recall at least as well as dense-only and keyword-only.

The corpus is built so each modality alone has a blind spot: for every query one
relevant chunk is a *lexical* match with a far embedding (only keyword finds it)
and another is a *semantic* match with no shared terms (only dense finds it).
RRF, seeing both ranked lists, recovers both — so recall@k(hybrid) exceeds each
single modality. Deterministic (fixed 4-d embeddings), so the inequality is a
hard assertion, not a flaky benchmark.

Runs on the in-memory reference store, which scores
dense by cosine and keyword by term frequency like a full-text rank — the
property under test is the fusion, which lives in `VectorStoreAdapterBase`.
"""

import uuid

from tamtree_plugin_sdk.vectorstore import Chunk
from tamtree_testkit.vectorstore import InMemoryVectorStore

# Chunk id -> (text, embedding). Dim 4 (outside the HNSW set -> exact scan).
# dim-2 is the "earnings/finance" axis, dim-4 the "annual/summary" axis.
_CORPUS: dict[str, tuple[str, list[float]]] = {
    "A": ("widget pricing table", [1.0, 0.0, 0.0, 0.0]),
    "B": ("quarterly earnings brief", [0.0, 1.0, 0.0, 0.0]),
    "C": ("gadget catalog listing", [0.0, 0.0, 1.0, 0.0]),
    "D": ("annual revenue summary", [0.0, 0.0, 0.0, 1.0]),
    "E": ("market overview memo", [0.2, 0.6, 0.2, 0.2]),
    "F": ("product roadmap notes", [0.3, 0.5, 0.3, 0.3]),
}

# (query_text, query_embedding, relevant chunk labels).: "widget" is lexical
# for A but A's vector is far from the query, whose vector points at B; the second query is the
# mirror image on the C/D axis.
_QUERIES: list[tuple[str, list[float], set[str]]] = [
    ("widget", [0.1, 1.0, 0.1, 0.1], {"A", "B"}),
    ("gadget", [0.1, 0.1, 0.1, 1.0], {"C", "D"}),
]

_K = 2


def _recall(hits: list[str], relevant: set[str]) -> float:
    return len(set(hits) & relevant) / len(relevant)


async def test_hybrid_recall_beats_dense_and_keyword_only() -> None:
    adapter = InMemoryVectorStore()
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    ids = {label: str(uuid.uuid4()) for label in _CORPUS}
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(
        ws,
        kb,
        [
            Chunk(id=ids[label], document_id=doc, ord=i, text=txt, embedding=emb)
            for i, (label, (txt, emb)) in enumerate(_CORPUS.items())
        ],
    )
    label_of = {cid: label for label, cid in ids.items()}

    async def recall_for(mode: str, query: str, emb: list[float], relevant: set[str]) -> float:
        if mode == "dense":
            scored = await adapter.dense_search(ws, kb, emb, _K)
        elif mode == "keyword":
            scored = await adapter.keyword_search(ws, kb, query, _K)
        else:
            scored = await adapter.hybrid_search(ws, kb, query, emb, _K)
        return _recall([label_of[s.chunk.id] for s in scored], relevant)

    totals = {"dense": 0.0, "keyword": 0.0, "hybrid": 0.0}
    for query, emb, relevant in _QUERIES:
        for mode in totals:
            totals[mode] += await recall_for(mode, query, emb, relevant)
    means = {mode: total / len(_QUERIES) for mode, total in totals.items()}

    # The accept line: RRF >= dense-only and >= FTS-only on recall@k …
    assert means["hybrid"] >= means["dense"], means
    assert means["hybrid"] >= means["keyword"], means
    # … and, on this corpus, strictly better than either single modality — proof
    # the fusion is actually recovering each modality's blind spot.
    assert means["hybrid"] > means["dense"], means
    assert means["hybrid"] > means["keyword"], means


# -- Query variants on a golden set ------------------------------

# Keyword search alone, so a passage phrased unlike the question is invisible to
# it: "refunds" never matches "money back". The variants are what a multi-query
# model returns for each question, scripted so the inequality is a hard
# assertion; what is under test is the engine fanning them out and fusing them.
_GOLDEN_CORPUS = {
    "R1": "refunds are paid within thirty days",
    "R2": "money back guarantee on annual plans",
    "S1": "shipping is free above fifty dollars",
    "S2": "delivery takes five working days",
    "X": "office opening hours and holidays",
}
_GOLDEN: list[tuple[str, list[str], set[str]]] = [
    ("refunds", ["money back"], {"R1", "R2"}),
    ("shipping", ["delivery time"], {"S1", "S2"}),
]


async def test_multi_query_recall_is_at_least_the_question_alone() -> None:
    from typing import Any, ClassVar

    from tamtree_kernel import PluginRegistry
    from tamtree_kernel.breaker import BreakerBoard
    from tamtree_plugin_sdk.groups import GROUP_QUERY_TRANSFORMS
    from tamtree_plugin_sdk.knowledge_provider import ProviderCapabilities, RetrievalRequest
    from tamtree_plugin_sdk.pipeline import QueryVariant
    from tamtree_plugin_sdk.retrieval import RetrievalPayload, RetrievalUsed, RetrievedChunk
    from tamtree_server.knowledge.pipeline import StageRef
    from tamtree_server.knowledge.providers import KbRetrievalConfig
    from tamtree_server.knowledge.retrieval_budget import RetrievalBudget
    from tamtree_server.knowledge.retrieval_pipeline import RetrievalCall, RetrievalPipeline, Source

    adapter = InMemoryVectorStore()
    ws, kb, doc = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    await adapter.ensure_collection(ws, kb, 4)
    await adapter.upsert(
        ws,
        kb,
        [
            Chunk(id=label, document_id=doc, ord=i, text=text, embedding=[1.0, 0, 0, 0])
            for i, (label, text) in enumerate(_GOLDEN_CORPUS.items())
        ],
    )

    class KeywordSource:
        name: ClassVar[str] = "keyword"
        capabilities = ProviderCapabilities()

        async def search(self, request: RetrievalRequest) -> RetrievalPayload:
            scored = await adapter.keyword_search(ws, kb, request.query, request.k)
            chunks = [
                RetrievedChunk(
                    id=s.chunk.id,
                    document_id=doc,
                    document_title="Help centre",
                    ord=s.chunk.ord,
                    text=s.chunk.text,
                    score=s.score,
                )
                for s in scored
            ]
            return RetrievalPayload(
                chunks=chunks,
                chunk_ids=[c.id for c in chunks],
                used=RetrievalUsed(mode="keyword", k=request.k, alpha=None),
            )

    class Scripted:
        name: ClassVar[str] = "multi_query"

        async def transform(
            self, query: str, history: Any, ctx: Any, params: Any
        ) -> list[QueryVariant]:
            rewrites = next(r for q, r, _ in _GOLDEN if q == query)
            return [QueryVariant(text=query, kind="original")] + [
                QueryVariant(text=text) for text in rewrites
            ]

    registry = PluginRegistry()
    registry.register(GROUP_QUERY_TRANSFORMS, "multi_query", Scripted(), plugin="test")
    config = KbRetrievalConfig(
        backing="vector_store",
        embed_profile="",
        mode="keyword",
        top_k=_K,
        min_score=None,
        filters={},
        alpha=None,
        distance_metric="cosine",
        vector_store="memory",
        vector_store_connection_id=None,
        neighbor_radius=0,
        rerank_profile="",
        rerank_top_n=None,
    )

    async def resolve(workspace_id: str, kb_id: str) -> Source:
        return Source(kb_id=kb_id, config=config, provider=KeywordSource())

    pipeline = RetrievalPipeline(
        engine=None,  # type: ignore[arg-type]
        registry=registry,
        models=None,  # type: ignore[arg-type]
        breakers=BreakerBoard(),
        budget=RetrievalBudget(),
        resolve_source=resolve,
    )

    async def mean_recall(transforms: list[StageRef]) -> float:
        total = 0.0
        for query, _, relevant in _GOLDEN:
            payload = await pipeline.run(
                ws, [kb], RetrievalCall(query, k=_K, transforms=transforms)
            )
            total += _recall([c.id for c in payload.chunks], relevant)
        return total / len(_GOLDEN)

    without = await mean_recall([])
    with_variants = await mean_recall([StageRef(name="multi_query")])
    # The D-batch accept line: recall@k with multi_query >= without it …
    assert with_variants >= without, (with_variants, without)
    # … and here strictly better: each question's paraphrase is found only by
    # its rewording.
    assert with_variants > without, (with_variants, without)
