"""The retrieval pipeline's stages, without a database.

Sources here are fakes behind the pipeline's `resolve_source` seam, so what is
under test is the engine's own work: when it passes a source's answer through,
how it fuses several, that it re-ranks once, that a missing base is a partial
result and not a failed search, and that every chunk leaves with a citation.
The single-base path's behaviour against a real store stays pinned by
`test_knowledge_retrieval.py` and `test_knowledge_search.py`, which run through
this pipeline unmodified.
"""

from dataclasses import replace
from typing import Any, ClassVar

import pytest
from tamtree_kernel import PluginRegistry
from tamtree_kernel.breaker import BreakerBoard
from tamtree_plugin_sdk.groups import GROUP_QUERY_TRANSFORMS, GROUP_RERANKERS
from tamtree_plugin_sdk.knowledge_provider import (
    ProviderCapabilities,
    RetrievalRequest,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.pipeline import ConversationTurn, PipelineContext, QueryVariant
from tamtree_plugin_sdk.retrieval import (
    Citation,
    RetrievalPayload,
    RetrievalUsed,
    RetrievedChunk,
)
from tamtree_plugin_sdk.vectorstore import ScoredChunk
from tamtree_server.knowledge.pipeline import StageRef
from tamtree_server.knowledge.providers import KbRetrievalConfig
from tamtree_server.knowledge.retrieval_budget import RetrievalBudget
from tamtree_server.knowledge.retrieval_pipeline import (
    MAX_FEDERATED_KBS,
    RetrievalCall,
    RetrievalPipeline,
    Source,
)

WS = "ws-1"


def _config(**overrides: Any) -> KbRetrievalConfig:
    values: dict[str, Any] = {
        "backing": "vector_store",
        "embed_profile": "fake",
        "mode": "hybrid",
        "top_k": 3,
        "min_score": None,
        "filters": {},
        "alpha": None,
        "distance_metric": "cosine",
        "vector_store": "memory",
        "vector_store_connection_id": None,
        "neighbor_radius": 0,
        "rerank_profile": "",
        "rerank_top_n": None,
    }
    return KbRetrievalConfig(**{**values, **overrides})


def _chunk(chunk_id: str, score: float = 0.5, **fields: Any) -> RetrievedChunk:
    values: dict[str, Any] = {
        "id": chunk_id,
        "document_id": f"doc-{chunk_id}",
        "document_title": f"Doc {chunk_id}",
        "ord": 0,
        "text": f"text of {chunk_id}",
        "score": score,
    }
    return RetrievedChunk(**{**values, **fields})


class FakeSource:
    """A store whose answers are scripted per query; records what it was asked."""

    name: ClassVar[str] = "fake"

    def __init__(
        self,
        answers: dict[str, list[RetrievedChunk]] | None = None,
        *,
        rerank: bool = False,
        down: bool = False,
    ) -> None:
        self._answers = answers or {}
        self.capabilities = ProviderCapabilities(rerank=rerank)
        self.down = down
        self.requests: list[RetrievalRequest] = []

    async def search(self, request: RetrievalRequest) -> RetrievalPayload:
        self.requests.append(request)
        if self.down:
            raise StoreUnavailableError("fake store", "down for the test")
        chunks = list(self._answers.get(request.query, []))
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[c.id for c in chunks],
            used=RetrievalUsed(mode="hybrid", k=request.k, alpha=None, vector_store="memory"),
        )


class CountingReranker:
    """Reverses the order it is given, so a re-ranked result is unmistakable."""

    name: ClassVar[str] = "llm"

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def rerank(
        self,
        workspace_id: str,
        query: str,
        candidates: list[ScoredChunk],
        *,
        top_n: int,
        profile: dict[str, Any] | None,
    ) -> list[ScoredChunk]:
        self.calls.append((query, len(candidates)))
        ranked = list(reversed(candidates))
        return [
            ScoredChunk(chunk=c.chunk, score=float(len(ranked) - i)) for i, c in enumerate(ranked)
        ][:top_n]


class NoModels:
    async def resolve_profile(self, workspace_id: str, name: str | None = None) -> None:
        return None


class Scripted:
    """A query transform that returns what it was given, and records the
    question it saw — so a test can tell what each transform was handed."""

    def __init__(self, name: str, *variants: QueryVariant, fail: bool = False) -> None:
        self.name = name
        self._variants = list(variants)
        self._fail = fail
        self.seen: list[tuple[str, int, dict[str, Any]]] = []

    async def transform(
        self,
        query: str,
        history: list[ConversationTurn],
        ctx: PipelineContext,
        params: dict[str, Any],
    ) -> list[QueryVariant]:
        self.seen.append((query, len(history), params))
        if self._fail:
            raise RuntimeError("the model is down")
        return list(self._variants)


def _pipeline(
    sources: dict[str, tuple[FakeSource, KbRetrievalConfig]],
    *,
    judge: Any = None,
    reranker: CountingReranker | None = None,
    transforms: list[Scripted] = (),  # type: ignore[assignment]
) -> RetrievalPipeline:
    registry = PluginRegistry()
    if reranker is not None:
        registry.register(GROUP_RERANKERS, "llm", reranker, plugin="test")
    for transform in transforms:
        registry.register(GROUP_QUERY_TRANSFORMS, transform.name, transform, plugin="test")

    async def resolve(workspace_id: str, kb_id: str) -> Source:
        if kb_id not in sources:
            raise LookupError(f"knowledge base {kb_id!r} not found")
        provider, config = sources[kb_id]
        return Source(kb_id=kb_id, config=config, provider=provider)

    return RetrievalPipeline(
        engine=None,  # type: ignore[arg-type]  # only the rerank ledger touches it, best-effort
        registry=registry,
        models=NoModels(),  # type: ignore[arg-type]
        breakers=BreakerBoard(),
        budget=RetrievalBudget(timeout_s=5, retries=0),
        resolve_source=resolve,
        judge=judge,
    )


def _stages(payload: RetrievalPayload) -> list[str]:
    return [stage.name for stage in payload.used.stages]


# -- one base, one query -----------------------------------------------------------------


async def test_one_base_is_the_sources_answer_labelled_and_cited() -> None:
    source = FakeSource({"q": [_chunk("a", 0.9), _chunk("b", 0.4)]})
    payload = await _pipeline({"kb1": (source, _config())}).run(WS, ["kb1"], RetrievalCall("q"))

    assert [c.id for c in payload.chunks] == ["a", "b"]
    assert [c.score for c in payload.chunks] == [0.9, 0.4]  # not re-scored
    assert {c.kb_id for c in payload.chunks} == {"kb1"}
    assert all(c.citation is not None for c in payload.chunks)
    assert payload.used.kb_ids == ["kb1"]
    assert _stages(payload) == ["retrieve", "cite"]
    # The source does its own re-ranking and floor, as it always did.
    (request,) = source.requests
    assert request.k == 3 and request.provider_options["rerank"] is None


async def test_a_citation_is_built_from_the_chunk_metadata_when_the_store_gave_none() -> None:
    chunk = _chunk("a", metadata={"page": 4, "uri": "s3://handbook.pdf", "bbox": [1, 2, 3, 4]})
    kept = _chunk("b", citation=Citation(uri="vendor://doc/7", provider_doc_id="7"))
    payload = await _pipeline({"kb1": (FakeSource({"q": [chunk, kept]}), _config())}).run(
        WS, ["kb1"], RetrievalCall("q")
    )
    built, theirs = (c.citation for c in payload.chunks)
    assert built == Citation(
        uri="s3://handbook.pdf", title="Doc a", page=4, bbox=(1.0, 2.0, 3.0, 4.0)
    )
    assert theirs == Citation(uri="vendor://doc/7", provider_doc_id="7")


# -- federated ---------------------------------------------------------------------------


async def test_two_bases_fuse_into_one_ranked_list_cut_to_k() -> None:
    one = FakeSource({"q": [_chunk("a1", 0.9), _chunk("a2", 0.8), _chunk("a3", 0.7)]})
    two = FakeSource({"q": [_chunk("b1", 55.0), _chunk("b2", 40.0)]})
    payload = await _pipeline({"kb1": (one, _config()), "kb2": (two, _config())}).run(
        WS, ["kb1", "kb2"], RetrievalCall("q", k=4)
    )

    # RRF reads rank, not score: the two bases' firsts tie and break on id,
    # then their seconds — the 55.0 does not swamp the 0.9.
    assert [(c.kb_id, c.id) for c in payload.chunks] == [
        ("kb1", "a1"),
        ("kb2", "b1"),
        ("kb1", "a2"),
        ("kb2", "b2"),
    ]
    assert payload.used.kb_ids == ["kb1", "kb2"]
    assert payload.used.k == 4
    assert _stages(payload) == ["retrieve", "fuse", "pack", "cite"]
    assert all(c.citation is not None for c in payload.chunks)


async def test_the_same_chunk_id_in_two_bases_is_two_chunks() -> None:
    one = FakeSource({"q": [_chunk("same", text="one base's passage")]})
    two = FakeSource({"q": [_chunk("same", text="another base's passage")]})
    payload = await _pipeline({"kb1": (one, _config()), "kb2": (two, _config())}).run(
        WS, ["kb1", "kb2"], RetrievalCall("q")
    )
    assert sorted((c.kb_id, c.id) for c in payload.chunks) == [("kb1", "same"), ("kb2", "same")]


async def test_a_base_that_is_down_is_a_partial_result_not_a_failed_search() -> None:
    up = FakeSource({"q": [_chunk("a")]})
    down = FakeSource(down=True)
    payload = await _pipeline({"kb1": (up, _config()), "kb2": (down, _config())}).run(
        WS, ["kb1", "kb2"], RetrievalCall("q")
    )
    assert [c.id for c in payload.chunks] == ["a"]
    assert payload.used.degraded == ["source_unavailable:kb2"]
    assert payload.used.stages[0].detail["unavailable"] == ["kb2"]


async def test_every_base_down_fails_the_search() -> None:
    pipeline = _pipeline(
        {"kb1": (FakeSource(down=True), _config()), "kb2": (FakeSource(down=True), _config())}
    )
    with pytest.raises(StoreUnavailableError):
        await pipeline.run(WS, ["kb1", "kb2"], RetrievalCall("q"))


async def test_an_unknown_base_fails_the_search_rather_than_being_skipped() -> None:
    pipeline = _pipeline({"kb1": (FakeSource({"q": [_chunk("a")]}), _config())})
    with pytest.raises(LookupError):
        await pipeline.run(WS, ["kb1", "nope"], RetrievalCall("q"))


async def test_a_search_names_at_most_the_federation_cap() -> None:
    sources = {f"kb{i}": (FakeSource(), _config()) for i in range(MAX_FEDERATED_KBS + 1)}
    with pytest.raises(ValueError, match="at most"):
        await _pipeline(sources).run(WS, list(sources), RetrievalCall("q"))


async def test_context_travels_with_its_hit_and_appears_once() -> None:
    def context(chunk_id: str) -> RetrievedChunk:
        return _chunk(chunk_id, 0.0, is_context=True)

    one = FakeSource({"q": [_chunk("a"), context("a-next"), _chunk("b"), context("a-next")]})
    two = FakeSource({"q": [_chunk("c")]})
    payload = await _pipeline({"kb1": (one, _config()), "kb2": (two, _config())}).run(
        WS, ["kb1", "kb2"], RetrievalCall("q", k=3)
    )
    ids = [c.id for c in payload.chunks]
    assert ids.index("a-next") == ids.index("a") + 1
    assert ids.count("a-next") == 1
    assert "expand" in _stages(payload)
    assert payload.chunk_ids == ids


# -- variants ----------------------------------------------------------------------------


async def test_variants_are_searched_beside_the_question_and_fused() -> None:
    source = FakeSource(
        {
            "q": [_chunk("x"), _chunk("both")],
            "rewrite": [_chunk("both"), _chunk("y")],
        }
    )
    payload = await _pipeline({"kb1": (source, _config())}).run(
        WS,
        ["kb1"],
        RetrievalCall("q", variants=[QueryVariant(text="rewrite"), QueryVariant(text="q")]),
    )
    # Found by both phrasings, so it leads; the duplicate of the question is
    # not searched twice.
    assert payload.chunks[0].id == "both"
    assert sorted(r.query for r in source.requests) == ["q", "rewrite"]
    assert _stages(payload)[:2] == ["transform", "retrieve"]


# -- re-ranking ----------------------------------------------------------------------------


async def test_a_federated_search_reranks_once_against_the_question() -> None:
    reranker = CountingReranker()
    one = FakeSource({"q": [_chunk("a1"), _chunk("a2")]})
    two = FakeSource({"q": [_chunk("b1")]})
    configured = _config(rerank_profile="rr")
    payload = await _pipeline(
        {"kb1": (one, configured), "kb2": (two, configured)}, reranker=reranker
    ).run(WS, ["kb1", "kb2"], RetrievalCall("q", k=2))

    assert reranker.calls == [("q", 3)]
    assert payload.used.reranked is True
    assert "rerank" in _stages(payload)
    assert len([c for c in payload.chunks if not c.is_context]) == 2
    # The bases' own re-rankers were off, and they were over-fetched for it.
    for source in (one, two):
        (request,) = source.requests
        assert request.provider_options["rerank"] is False
        assert request.k == 20


async def test_no_rerank_when_every_source_already_reranks() -> None:
    reranker = CountingReranker()
    provider = _config(backing="provider", provider="vendor", rerank_profile="rr")
    payload = await _pipeline(
        {
            "kb1": (FakeSource({"q": [_chunk("a")]}, rerank=True), provider),
            "kb2": (FakeSource({"q": [_chunk("b")]}, rerank=True), provider),
        },
        reranker=reranker,
    ).run(WS, ["kb1", "kb2"], RetrievalCall("q"))
    assert reranker.calls == []
    assert "rerank" not in _stages(payload)


async def test_no_rerank_when_no_base_asked_for_one() -> None:
    reranker = CountingReranker()
    payload = await _pipeline(
        {
            "kb1": (FakeSource({"q": [_chunk("a")]}), _config()),
            "kb2": (FakeSource({"q": [_chunk("b")]}), _config()),
        },
        reranker=reranker,
    ).run(WS, ["kb1", "kb2"], RetrievalCall("q"))
    assert reranker.calls == []
    assert payload.used.reranked is False


# -- query transforms ----------------------------------------------------------------


async def test_the_kbs_transforms_run_and_their_variants_are_searched() -> None:
    rewrites = Scripted("multi", QueryVariant(text="q", kind="original"), QueryVariant(text="r"))
    source = FakeSource({"q": [_chunk("a")], "r": [_chunk("b")]})
    config = _config(
        query_pipeline={"transforms": [{"name": "multi", "params": {"n": 2}}], "profile": "fast"}
    )
    payload = await _pipeline({"kb1": (source, config)}, transforms=[rewrites]).run(
        WS, ["kb1"], RetrievalCall("q")
    )
    assert sorted(r.query for r in source.requests) == ["q", "r"]
    assert {c.id for c in payload.chunks} == {"a", "b"}
    (seen,) = rewrites.seen
    assert seen[2] == {"profile": "fast", "n": 2}
    transform = payload.used.stages[0]
    assert transform.name == "transform" and transform.detail["transforms"] == ["multi"]


async def test_condense_replaces_the_question_the_next_transform_sees() -> None:
    condense = Scripted("condense", QueryVariant(text="standalone", kind="rewrite"))
    after = Scripted("after", QueryVariant(text="standalone", kind="original"))
    source = FakeSource({"standalone": [_chunk("a")]})
    history = [ConversationTurn(role="user", text="earlier")]
    payload = await _pipeline({"kb1": (source, _config())}, transforms=[condense, after]).run(
        WS,
        ["kb1"],
        RetrievalCall(
            "and that?",
            transforms=[StageRef(name="condense"), StageRef(name="after")],
            history=history,
        ),
    )
    assert condense.seen[0][:2] == ("and that?", 1)
    assert after.seen[0][0] == "standalone"
    # Only the rewrite is searched: the follow-up as asked would match nothing.
    assert [r.query for r in source.requests] == ["standalone"]
    assert payload.used.stages[0].detail["rewritten"] == "standalone"


async def test_a_per_call_empty_list_turns_the_kbs_transforms_off() -> None:
    rewrites = Scripted("multi", QueryVariant(text="r"))
    source = FakeSource({"q": [_chunk("a")]})
    config = _config(query_pipeline={"transforms": [{"name": "multi"}]})
    payload = await _pipeline({"kb1": (source, config)}, transforms=[rewrites]).run(
        WS, ["kb1"], RetrievalCall("q", transforms=[])
    )
    assert rewrites.seen == []
    assert _stages(payload) == ["retrieve", "cite"]


async def test_a_failing_or_missing_transform_searches_the_question_and_says_so() -> None:
    broken = Scripted("broken", fail=True)
    source = FakeSource({"q": [_chunk("a")]})
    payload = await _pipeline({"kb1": (source, _config())}, transforms=[broken]).run(
        WS,
        ["kb1"],
        RetrievalCall("q", transforms=[StageRef(name="broken"), StageRef(name="absent")]),
    )
    assert [c.id for c in payload.chunks] == ["a"]
    assert payload.used.degraded == [
        "transform_unavailable:broken",
        "transform_unavailable:absent",
    ]


async def test_a_kbs_weight_counts_in_fusion() -> None:
    one = FakeSource({"q": [_chunk("a1")]})
    two = FakeSource({"q": [_chunk("b1")]})

    async def run(weight: float) -> list[str]:
        pipeline = _pipeline({"kb1": (one, _config()), "kb2": (two, _config())})
        resolve = pipeline._resolve_source

        async def weighted(workspace_id: str, kb_id: str) -> Source:
            source = await resolve(workspace_id, kb_id)
            return replace(source, weight=weight) if kb_id == "kb2" else source

        pipeline._resolve_source = weighted
        payload = await pipeline.run(WS, ["kb1", "kb2"], RetrievalCall("q"))
        return [c.kb_id for c in payload.chunks]

    # Tied ranks break on id (kb1 first) until kb2 weighs more.
    assert await run(1.0) == ["kb1", "kb2"]
    assert await run(2.0) == ["kb2", "kb1"]


# -- packing and full context ---------------------------------------------------------


class WholeCorpus(FakeSource):
    """A source that can also hand over its whole corpus."""

    def __init__(self, corpus: list[RetrievedChunk], **kwargs: Any) -> None:
        super().__init__({"q": corpus[:1]}, **kwargs)
        self.corpus = corpus
        self.reads = 0

    async def read_all(
        self, workspace_id: str, kb_id: str, *, max_tokens: int, count: Any
    ) -> list[RetrievedChunk] | None:
        self.reads += 1
        if sum(count(c.text) for c in self.corpus) > max_tokens:
            return None
        return list(self.corpus)


def _corpus(documents: int) -> list[RetrievedChunk]:
    return [
        _chunk(f"d{d}c{c}", document_id=f"doc-{d}", ord=c, text=f"document {d} part {c} body")
        for d in range(documents)
        for c in range(2)
    ]


async def test_full_context_is_chosen_automatically_when_a_small_corpus_fits() -> None:
    corpus = _corpus(30)
    source = WholeCorpus(corpus)
    config = _config(corpus_documents=30, corpus_tokens=400)
    payload = await _pipeline({"kb1": (source, config)}).run(
        WS, ["kb1"], RetrievalCall("q", token_budget=2_000)
    )
    assert payload.used.mode == "full_context"
    assert [c.id for c in payload.chunks] == [c.id for c in corpus]  # document order
    assert source.requests == []  # nothing was searched
    assert _stages(payload) == ["full_context", "cite"]
    assert all(c.citation is not None and c.kb_id == "kb1" for c in payload.chunks)


async def test_a_corpus_too_big_for_the_budget_is_retrieved_as_usual() -> None:
    source = WholeCorpus(_corpus(30))
    config = _config(corpus_documents=30, corpus_tokens=50_000)
    payload = await _pipeline({"kb1": (source, config)}).run(
        WS, ["kb1"], RetrievalCall("q", token_budget=2_000)
    )
    assert payload.used.mode == "hybrid"
    assert source.reads == 0  # the recorded total ruled it out without a read
    assert "pack" in _stages(payload)


async def test_no_budget_never_sends_the_whole_corpus() -> None:
    source = WholeCorpus(_corpus(3))
    config = _config(corpus_documents=3, corpus_tokens=10)
    payload = await _pipeline({"kb1": (source, config)}).run(WS, ["kb1"], RetrievalCall("q"))
    assert payload.used.mode == "hybrid" and source.reads == 0


async def test_asking_for_full_context_where_it_cannot_run_says_so() -> None:
    source = FakeSource({"q": [_chunk("a")]})  # cannot enumerate its chunks
    payload = await _pipeline({"kb1": (source, _config(corpus_documents=1))}).run(
        WS, ["kb1"], RetrievalCall("q", token_budget=1_000, full_context=True)
    )
    assert [c.id for c in payload.chunks] == ["a"]
    assert payload.used.degraded == ["full_context_unavailable"]


async def test_a_budget_packs_a_single_base_search() -> None:
    long = " ".join(["word"] * 300)
    source = FakeSource({"q": [_chunk("big", text=long), _chunk("small", text="a b c")]})
    payload = await _pipeline({"kb1": (source, _config())}).run(
        WS, ["kb1"], RetrievalCall("q", token_budget=50, full_context=False)
    )
    assert [c.id for c in payload.chunks] == ["small"]
    (packed,) = [s for s in payload.used.stages if s.name == "pack"]
    assert packed.detail["budget"] == 50 and packed.detail["over_budget"] == 1


# -- deep search ----------------------------------------------------------------------


class ScriptedJudge:
    """Answers from a script, one verdict per call; records what it read."""

    def __init__(self, *verdicts: tuple[bool, list[str]], fail: bool = False) -> None:
        self._verdicts = list(verdicts)
        self._fail = fail
        self.read: list[tuple[str, list[str]]] = []

    async def __call__(self, question: str, passages: list[str], ctx: Any, profile: str) -> Any:
        self.read.append((question, list(passages)))
        if self._fail:
            raise RuntimeError("judge down")
        sufficient, follow_up = self._verdicts.pop(0)

        class V:
            pass

        verdict = V()
        verdict.sufficient = sufficient  # type: ignore[attr-defined]
        verdict.follow_up = follow_up  # type: ignore[attr-defined]
        return verdict


def _rounds(payload: RetrievalPayload) -> list[dict[str, Any]]:
    return [s.detail for s in payload.used.stages if s.name == "round"]


async def test_deep_search_follows_up_until_the_judge_is_satisfied() -> None:
    source = FakeSource({"q": [_chunk("a")], "missing piece": [_chunk("b")]})
    judge = ScriptedJudge((False, ["missing piece"]), (True, []))
    payload = await _pipeline({"kb1": (source, _config())}, judge=judge).deep(
        WS, ["kb1"], RetrievalCall("q"), max_rounds=3
    )
    assert [c.id for c in payload.chunks] == ["a", "b"]
    assert [r.query for r in source.requests] == ["q", "missing piece"]
    rounds = _rounds(payload)
    assert [(r["round"], r["new"]) for r in rounds] == [(1, 1), (2, 1)]
    assert rounds[0]["follow_up"] == ["missing piece"] and rounds[1]["stop"] == "sufficient"
    assert judge.read[1] == ("q", ["text of a", "text of b"])  # the question, all found so far
    assert payload.used.mode == "deep:hybrid"
    assert all(c.citation is not None for c in payload.chunks)


async def test_deep_search_stops_at_max_rounds_and_when_nothing_is_new() -> None:
    source = FakeSource({"q": [_chunk("a")], "again": [_chunk("a")]})
    judge = ScriptedJudge((False, ["again"]), (False, ["more"]))
    payload = await _pipeline({"kb1": (source, _config())}, judge=judge).deep(
        WS, ["kb1"], RetrievalCall("q"), max_rounds=5
    )
    assert [r.get("stop") for r in _rounds(payload)] == [None, "nothing_new"]

    capped = await _pipeline(
        {"kb1": (FakeSource({"q": [_chunk("a")], "x": [_chunk("b")]}), _config())},
        judge=ScriptedJudge((False, ["x"])),
    ).deep(WS, ["kb1"], RetrievalCall("q"), max_rounds=2)
    assert [r.get("stop") for r in _rounds(capped)] == [None, "max_rounds"]


async def test_a_judge_that_fails_ends_the_search_with_what_was_found() -> None:
    source = FakeSource({"q": [_chunk("a")]})
    payload = await _pipeline({"kb1": (source, _config())}, judge=ScriptedJudge(fail=True)).deep(
        WS, ["kb1"], RetrievalCall("q"), max_rounds=3
    )
    assert [c.id for c in payload.chunks] == ["a"]
    assert payload.used.degraded == ["judge_unavailable"]
    assert _rounds(payload)[0]["stop"] == "judge"


# -- permission passthrough -------------------------------------------------------


async def test_a_restricted_base_is_refused_without_someone_to_search_for() -> None:
    from tamtree_server.knowledge.retrieval import KnowledgeBaseRestrictedError

    source = FakeSource({"q": [_chunk("a")]})
    with pytest.raises(KnowledgeBaseRestrictedError, match="known user"):
        await _pipeline({"kb1": (source, _config(restricted=True))}).run(
            WS, ["kb1"], RetrievalCall("q")
        )
    assert source.requests == []  # refused, never searched


async def test_a_restricted_provider_that_cannot_filter_by_user_is_refused() -> None:
    from tamtree_server.knowledge.retrieval import KnowledgeBaseRestrictedError

    source = FakeSource({"q": [_chunk("a")]})
    provider = _config(backing="provider", provider="vendor", restricted=True)
    with pytest.raises(KnowledgeBaseRestrictedError, match="cannot filter"):
        await _pipeline({"kb1": (source, provider)}).run(
            WS, ["kb1"], RetrievalCall("q", principal="alice")
        )
    assert source.requests == []


async def test_the_principal_reaches_only_sources_that_use_it() -> None:
    restricted = FakeSource({"q": [_chunk("a")]})
    open_base = FakeSource({"q": [_chunk("b")]})
    acl_provider = FakeSource({"q": [_chunk("c")]})
    acl_provider.capabilities = ProviderCapabilities(acl=True)
    await _pipeline(
        {
            "kb1": (restricted, _config(restricted=True)),
            "kb2": (open_base, _config()),
            "kb3": (acl_provider, _config(backing="provider", provider="vendor")),
        }
    ).run(WS, ["kb1", "kb2", "kb3"], RetrievalCall("q", principal="alice"))
    assert [r.principal for r in restricted.requests] == ["alice"]
    assert [r.principal for r in open_base.requests] == [None]
    assert [r.principal for r in acl_provider.requests] == ["alice"]
