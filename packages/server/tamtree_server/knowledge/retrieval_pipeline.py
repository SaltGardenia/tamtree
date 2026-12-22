"""The retrieval engine every search runs through.

A search is a fixed sequence of stages, and the engine owns the order:

    transform → retrieve (fan out) → fuse → rerank → threshold → expand → pack → cite

Each stage that ran appends a `StageTrace` to `used.stages`, so "why did I get
these results" is answered by which stage dropped or reordered what. A stage
that did not run is absent rather than recorded as zero.

**One knowledge base, one query: the source's answer, untouched.** That is every
search before, and it keeps exactly its behaviour. The source — a vector
store through `VectorStoreProvider`, or a registered provider — re-ranks,
applies the floor and expands context itself, in a settled order, and
the pipeline only labels the result (`kb_id`, citations, the trace).

**Several rankings — knowledge bases (`kb_ids`) or query variants — are fused.**
Every (base, variant) pair is searched in parallel, each inside its own store's
breaker and budget, and the rankings are combined with weighted reciprocal-rank
fusion (`rrf_fuse`, weight = the base's times the variant's). Scores from different
stores are on incomparable scales, which is what RRF exists for: it reads only
rank. Then:

- **rerank, once.** A vector-store base is searched with its re-ranker off and
  over-fetched, and the fused list is re-ranked against the *original* question
  — one re-ranking call, not one per base and variant. Skipped when every source
  is a provider that declares `rerank` (it already did), and when no base asked
  for re-ranking.
- **threshold** stays per source, before fusion: each base's floor is calibrated
  against its own scores, and a fused or re-ranked score is on another scale.
- **expand** stays per source too — a neighbour comes from the store that holds
  the hit — and each context chunk travels through fusion beside its hit.
- **pack** cuts to `k` hits, keeps each hit's context after it, and drops a
  chunk seen twice. (The token budget comes on top.)
- **cite** gives every chunk a `Citation`, built from its metadata when the
  store did not supply one.

**Partial results are results.** When one base of a federated search is
unreachable, the others still answer and `degraded` names the missing one
(`source_unavailable:<kb_id>`). Only when every base fails does the search fail.
A base that does not exist, or is unbound, fails the search outright: that is a
caller's mistake, not an outage.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Any, Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import ModelResolver
from tamtree_kernel import PluginRegistry
from tamtree_kernel.breaker import BreakerBoard
from tamtree_plugin_sdk.knowledge_provider import (
    KnowledgeProvider,
    RetrievalRequest,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.pipeline import ConversationTurn, PipelineContext, QueryVariant
from tamtree_plugin_sdk.retrieval import (
    Citation,
    RetrievalPayload,
    RetrievalUsed,
    RetrievedChunk,
    StageTrace,
)
from tamtree_plugin_sdk.vectorstore import Chunk, ScoredChunk, rrf_fuse

from tamtree_server.agents.context_packing import PackOrder, budget_for_window, pack
from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge.pipeline import (
    ServerPipelineContext,
    StageRef,
    parse_query_pipeline,
)
from tamtree_server.knowledge.providers import (
    KbRetrievalConfig,
    ledger_rerank,
    pick_reranker,
)
from tamtree_server.knowledge.retrieval_budget import RetrievalBudget, guarded, is_transient
from tamtree_server.platform.telemetry import record_soft_failure

__all__ = [
    "MAX_FEDERATED_KBS",
    "MAX_K",
    "MAX_ROUNDS",
    "MIN_K",
    "FullContextReadable",
    "RetrievalCall",
    "RetrievalPipeline",
    "Source",
]

logger = logging.getLogger(__name__)

MIN_K = 1
MAX_K = 50
#: Deep search rounds: each is a search and a model call.
MAX_ROUNDS = 5
#: A federated search fans out one search per base (and per variant); past a
#: handful, more bases is a sign the question was not scoped, not a better one.
MAX_FEDERATED_KBS = 10


@runtime_checkable
class FullContextReadable(Protocol):
    """A source that can hand over its whole corpus (the `full_context`)."""

    async def read_all(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        max_tokens: int,
        count: Callable[[str], int],
    ) -> list[RetrievedChunk] | None:
        """Every chunk in document order, or `None` when it cannot enumerate
        them or they pass `max_tokens`."""
        ...


@dataclass(frozen=True)
class Source:
    """One knowledge base, resolved: its settings and the provider behind it."""

    kb_id: str
    config: KbRetrievalConfig
    provider: KnowledgeProvider
    #: Relative weight in fusion; 1.0 for an ordinary base.
    weight: float = 1.0

    @property
    def self_reranks(self) -> bool:
        """A provider that re-ranks its own results. A vector-store base never
        does: its re-ranker is the engine's, which the pipeline runs."""
        return self.config.backing == "provider" and bool(
            getattr(self.provider.capabilities, "rerank", False)
        )


#: Loads a KB's settings and binds its provider. Raises for a KB that is not
#: in the workspace or not bound to a store.
SourceResolver = Callable[[str, str], Awaitable[Source]]


@dataclass(frozen=True)
class RetrievalCall:
    """The caller's per-call arguments, before they meet any KB's defaults.
    `None` everywhere means "the knowledge base's own setting"."""

    query: str
    k: int | None = None
    mode: str | None = None
    alpha: float | None = None
    filters: dict[str, Any] = field(default_factory=dict)
    threshold: float | None = None
    neighbor_radius: int | None = None
    rerank: bool | None = None
    explain: bool = False
    #: Extra phrasings supplied by the caller. The question is always
    #: searched; these are searched beside it and fused.
    variants: list[QueryVariant] = field(default_factory=list)
    #: The transforms to run, overriding the KB's `query_pipeline`; `None`
    #: for the KB's own, `[]` for none.
    transforms: list[StageRef] | None = None
    #: The conversation so far, oldest first, for `condense`.
    history: list[ConversationTurn] = field(default_factory=list)
    #: The tokens the packed chunks may take, or the model profile (by
    #: name; `""` for the default) whose context window sets it. Neither: no
    #: budget, as before.
    token_budget: int | None = None
    budget_profile: str | None = None
    #: `edges` puts the strongest hits first and last (lost in the middle).
    order: PackOrder = "rank"
    #: Send the whole corpus when it fits the budget. `None` decides by
    #: whether it fits; `False` never; `True` says so when it could not.
    full_context: bool | None = None
    #: The end user this search is for. Restricted bases need one.
    principal: str | None = None


@dataclass
class _Hit:
    """A ranked chunk and the context its source pulled in around it."""

    chunk: RetrievedChunk
    context: list[RetrievedChunk] = field(default_factory=list)


@dataclass
class _Ranking:
    source: Source
    variant: QueryVariant
    payload: RetrievalPayload


class RetrievalPipeline:
    """The stages, bound to one deployment's registry, breakers and budget."""

    def __init__(
        self,
        *,
        engine: AsyncEngine,
        registry: PluginRegistry,
        models: ModelResolver,
        breakers: BreakerBoard,
        budget: RetrievalBudget,
        resolve_source: SourceResolver,
        judge: Judge | None = None,
    ) -> None:
        self._judge = judge or _default_judge
        self._engine = engine
        self._registry = registry
        self._models = models
        self._breakers = breakers
        self._budget = budget
        self._resolve_source = resolve_source

    async def run(
        self, workspace_id: str, kb_ids: Sequence[str], call: RetrievalCall
    ) -> RetrievalPayload:
        if not kb_ids:
            raise ValueError("a search needs at least one knowledge base")
        if len(kb_ids) > MAX_FEDERATED_KBS:
            raise ValueError(f"a search covers at most {MAX_FEDERATED_KBS} knowledge bases")
        stages: list[StageTrace] = []
        sources = [await self._resolve_source(workspace_id, kb_id) for kb_id in kb_ids]
        for source in sources:
            _admit(source, call.principal)

        # Transform. A federated search runs the first base's transforms: the
        # question is transformed once, not once per base.
        query_pipeline = parse_query_pipeline(sources[0].config.query_pipeline)
        refs = call.transforms if call.transforms is not None else query_pipeline.transforms
        started = time.monotonic()
        question, extra, degraded = await self._transform(
            workspace_id, sources[0], call, refs, query_pipeline.profile
        )
        seen = {question.strip().casefold()}
        variants = [QueryVariant(text=question, kind="original")]
        for variant in [*extra, *call.variants]:
            if variant.text.strip() and variant.text.strip().casefold() not in seen:
                seen.add(variant.text.strip().casefold())
                variants.append(variant)
        if refs or call.variants:
            stages.append(
                _trace(
                    "transform",
                    started,
                    1,
                    len(variants),
                    transforms=[ref.name for ref in refs],
                    kinds=[v.kind for v in variants],
                    # What was actually searched, for the playground.
                    queries=[v.text for v in variants],
                    **({"rewritten": question} if question != call.query else {}),
                )
            )
        call = replace(call, query=question)

        # What the context is for. No budget and rank order — every caller
        # before — packs nothing beyond what fusion needs.
        budget = await self._budget_tokens(workspace_id, call)
        payload: RetrievalPayload | None = None
        if budget is not None and call.full_context is not False:
            payload = await self._full_context(workspace_id, sources, budget, stages)
            if payload is None and call.full_context:
                degraded.append("full_context_unavailable")
        fused = len(sources) > 1 or len(variants) > 1
        if payload is None:
            if fused:
                payload = await self._fused(workspace_id, sources, variants, call, stages)
            else:
                payload = await self._single(workspace_id, sources[0], call, stages)
            if fused or budget is not None or call.order != "rank":
                started = time.monotonic()
                packed = pack(payload.chunks, budget=budget, count=count_tokens, order=call.order)
                stages.append(
                    _trace(
                        "pack",
                        started,
                        len(payload.chunks),
                        len(packed.chunks),
                        k=payload.used.k,
                        **({"budget": budget, "tokens": packed.tokens} if budget else {}),
                        **({"duplicates": packed.duplicates} if packed.duplicates else {}),
                        **({"over_budget": packed.dropped} if packed.dropped else {}),
                        **({"order": call.order} if call.order != "rank" else {}),
                    )
                )
                payload = replace(
                    payload, chunks=packed.chunks, chunk_ids=[c.id for c in packed.chunks]
                )

        chunks = _cite(payload.chunks)
        stages.append(StageTrace(name="cite", input_count=len(chunks), output_count=len(chunks)))
        return replace(
            payload,
            chunks=chunks,
            used=replace(
                payload.used,
                stages=[*stages, *payload.used.stages],
                degraded=list(dict.fromkeys([*degraded, *payload.used.degraded])),
            ),
        )

    # -- pack: budget and full context -----------------------------------------------

    async def _budget_tokens(self, workspace_id: str, call: RetrievalCall) -> int | None:
        """The tokens the packed context may take: stated, or derived from the
        model profile it is for; `None` when the caller said neither."""
        if call.token_budget is not None:
            return max(0, call.token_budget)
        if call.budget_profile is None:
            return None
        window: int | None = None
        profile = await self._models.resolve_profile(workspace_id, call.budget_profile or None)
        if profile is not None:
            try:
                from tamtree_ai.providers.models import context_window

                window = context_window(profile)
            except Exception:
                logger.warning("could not read the context window of %r", call.budget_profile)
        return budget_for_window(window)

    async def _full_context(
        self,
        workspace_id: str,
        sources: list[Source],
        budget: int,
        stages: list[StageTrace],
    ) -> RetrievalPayload | None:
        """Every chunk of every base, in document order, when all of it fits.

        Cache-augmented generation: a corpus small enough to send whole beats
        any retrieval over it — nothing relevant can be missed — and the model
        profile's prompt caching makes the repeat cheap. Chosen only when each
        base can enumerate its chunks (`ChunkIterable`, through `read_all`) and
        their recorded token totals fit; the read itself stops the moment the
        budget is passed, since a recorded total is only an estimate. `None`
        means "retrieve as usual"."""
        if any(not isinstance(s.provider, FullContextReadable) for s in sources):
            return None
        documents = sum(s.config.corpus_documents for s in sources)
        if not documents or sum(s.config.corpus_tokens for s in sources) > budget:
            return None
        started = time.monotonic()
        chunks: list[RetrievedChunk] = []
        remaining = budget
        for source in sources:
            reader = source.provider
            assert isinstance(reader, FullContextReadable)
            try:
                part = await reader.read_all(
                    workspace_id, source.kb_id, max_tokens=remaining, count=count_tokens
                )
            except Exception:
                logger.warning(
                    "full context read failed for kb %s; retrieving", source.kb_id, exc_info=True
                )
                return None
            if part is None:
                return None
            chunks.extend(_label(c, source) for c in part)
            remaining -= sum(count_tokens(c.text) for c in part)
        stages.append(
            _trace(
                "full_context",
                started,
                documents,
                len(chunks),
                budget=budget,
                tokens=budget - remaining,
            )
        )
        first = sources[0].config
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[c.id for c in chunks],
            used=RetrievalUsed(
                mode="full_context",
                k=len(chunks),
                alpha=None,
                distance_metric=first.distance_metric,
                embed_profile=first.embed_profile,
                vector_store=first.vector_store,
                kb_ids=[s.kb_id for s in sources],
            ),
        )

    # -- deep search -----------------------------------------------------------

    async def deep(
        self,
        workspace_id: str,
        kb_ids: Sequence[str],
        call: RetrievalCall,
        *,
        max_rounds: int,
    ) -> RetrievalPayload:
        """Retrieval in rounds: search, ask a model whether what was found
        answers the question, and search again for what it says is missing.

        Bounded three ways: `max_rounds` (at most `MAX_ROUNDS`), the retrieval
        budget's time per round, and the loop's own sense — a round that finds
        nothing new, a judge that says "enough", a judge that cannot be
        understood or reached, or follow-ups already tried all stop it. Each
        round is a `round` stage in the trace, so the run view shows what was
        searched, what was new and why it stopped. The hits of every round are
        kept in the order found, then packed and cited once."""
        rounds = max(1, min(int(max_rounds), MAX_ROUNDS))
        primary = await self._resolve_source(workspace_id, kb_ids[0])
        profile = parse_query_pipeline(primary.config.query_pipeline).profile
        ctx = self._query_context(workspace_id, primary.kb_id)
        deadline = time.monotonic() + self._budget.timeout_s * rounds

        collected: dict[str, list[RetrievedChunk]] = {}
        traces: list[StageTrace] = []
        degraded: list[str] = []
        question = call.query
        queries = [call.query]
        tried = {call.query.strip().casefold()}
        last: RetrievalPayload | None = None
        for number in range(1, rounds + 1):
            started = time.monotonic()
            payload = await self.run(
                workspace_id,
                kb_ids,
                replace(
                    call,
                    query=queries[0],
                    variants=[QueryVariant(text=q, kind="sub_question") for q in queries[1:]],
                    # The question is transformed once; follow-ups are already
                    # search queries.
                    transforms=call.transforms if number == 1 else [],
                    token_budget=None,
                    budget_profile=None,
                    order="rank",
                    full_context=False,
                ),
            )
            last = payload
            if number == 1:
                question = _rewritten(payload) or question
            degraded.extend(payload.used.degraded)
            new = 0
            for group in _groups_of(payload.chunks):
                key = _key(group[0].kb_id, group[0].id)
                if key not in collected and len(collected) < MAX_K:
                    collected[key] = group
                    new += 1
            detail: dict[str, Any] = {"round": number, "queries": list(queries), "new": new}
            stop = ""
            if number == rounds:
                stop = "max_rounds"
            elif number > 1 and not new:
                stop = "nothing_new"
            elif time.monotonic() >= deadline:
                stop = "budget"
            if stop:
                traces.append(_trace("round", started, len(queries), new, **detail, stop=stop))
                break
            passages = [group[0].text for group in collected.values()]
            try:
                verdict = await self._budget.run(
                    functools.partial(self._judge, question, passages, ctx, profile), retries=0
                )
            except Exception:
                logger.warning("deep search judge failed; stopping", exc_info=True)
                degraded.append("judge_unavailable")
                traces.append(_trace("round", started, len(queries), new, **detail, stop="judge"))
                break
            follow_up = [
                q for q in getattr(verdict, "follow_up", []) if q.strip().casefold() not in tried
            ]
            if getattr(verdict, "sufficient", True) or not follow_up:
                traces.append(
                    _trace("round", started, len(queries), new, **detail, stop="sufficient")
                )
                break
            traces.append(
                _trace("round", started, len(queries), new, **detail, follow_up=follow_up)
            )
            tried.update(q.strip().casefold() for q in follow_up)
            queries = follow_up

        assert last is not None
        chunks = [chunk for group in collected.values() for chunk in group]
        budget = await self._budget_tokens(workspace_id, call)
        started = time.monotonic()
        packed = pack(chunks, budget=budget, count=count_tokens, order=call.order)
        traces.append(
            _trace(
                "pack",
                started,
                len(chunks),
                len(packed.chunks),
                **({"budget": budget, "tokens": packed.tokens} if budget else {}),
                **({"duplicates": packed.duplicates} if packed.duplicates else {}),
            )
        )
        final = _cite(packed.chunks)
        traces.append(StageTrace(name="cite", input_count=len(final), output_count=len(final)))
        return RetrievalPayload(
            chunks=final,
            chunk_ids=[c.id for c in final],
            used=replace(
                last.used,
                mode=f"deep:{last.used.mode}",
                k=sum(1 for c in final if not c.is_context),
                stages=traces,
                degraded=list(dict.fromkeys(degraded)),
            ),
        )

    # -- transform -------------------------------------------------------------------

    async def _transform(
        self,
        workspace_id: str,
        source: Source,
        call: RetrievalCall,
        refs: Sequence[StageRef],
        profile: str,
    ) -> tuple[str, list[QueryVariant], list[str]]:
        """The question to search and the extra queries beside it.

        Transforms run in order, each on the question as the one before left
        it. One that returns no `original` has *rewritten* the question
        (`condense`), and its first query becomes the question; the rest add
        variants. A transform that is not installed, fails or times out is
        skipped and named in `degraded` — the question as asked is still
        searched, which is never worse than not searching.
        """
        question = call.query
        extra: list[QueryVariant] = []
        degraded: list[str] = []
        if not refs:
            return question, extra, degraded
        installed = self._registry.query_transforms()
        ctx = self._query_context(workspace_id, source.kb_id)
        for ref in refs:
            transform = installed.get(ref.name)
            if transform is None:
                degraded.append(f"transform_unavailable:{ref.name}")
                continue
            params = {"profile": profile, **ref.params}
            try:
                out = await self._budget.run(
                    functools.partial(
                        transform.transform, question, list(call.history), ctx, params
                    ),
                    retries=0,
                )
            except Exception:
                logger.warning("query transform %r failed; skipped", ref.name, exc_info=True)
                degraded.append(f"transform_unavailable:{ref.name}")
                continue
            out = [v for v in out if v.text.strip()]
            if out and not any(v.kind == "original" for v in out):
                question = out[0].text.strip()
                extra.extend(out[1:])
            else:
                extra.extend(v for v in out if v.kind != "original")
        return question, extra, degraded

    def query_context(self, workspace_id: str, kb_id: str) -> ServerPipelineContext:
        """The query-time context, for a caller outside the stages."""
        return self._query_context(workspace_id, kb_id)

    def _query_context(self, workspace_id: str, kb_id: str) -> ServerPipelineContext:
        """`PipelineContext` at query time: the model call ledgered as this KB's
        query spend; stage reports and warnings only logged."""

        async def report(stage: str) -> None:
            return None

        def warn(message: str) -> None:
            logger.info("query transform note for kb %s: %s", kb_id, message)

        async def complete(prompt: str, profile: str, system: str) -> str:
            from tamtree_ai.retrieval.summarize import summarize_document

            resolved = await self._models.resolve_profile(workspace_id, profile or None)
            if resolved is None:
                raise RuntimeError(f"model profile {profile!r} not found")
            result = await summarize_document(
                resolved, prompt, prompt=system or "Follow the instructions exactly."
            )
            await self._ledger_query(workspace_id, kb_id, resolved, result)
            return result.text

        return ServerPipelineContext(
            workspace_id=workspace_id,
            kb_id=kb_id,
            host=getattr(self._registry, "host", None),
            report=report,
            warn=warn,
            complete=complete,
        )

    async def _ledger_query(
        self, workspace_id: str, kb_id: str, profile: dict[str, Any], result: Any
    ) -> None:
        """One `usage_ledger` row per transform call, with its tokens and cost.

        Not deduplicated, unlike the re-rank marker: a transform bills real
        tokens on every search, and collapsing them into one row would hide
        exactly the spend that turning a transform on adds. `node_id` is
        `kb-query:{kb_id}`, so the spend sums per knowledge base. Best-effort:
        a ledger hiccup never fails a search."""
        if not result.prompt_tokens and not result.completion_tokens:
            return
        provider = str(profile.get("provider") or "")
        model = str(profile.get("model") or "")
        try:
            from tamtree_ai.providers.pricing import step_cost_usd

            rates = await self._models.resolve_pricing(provider, model)
            cost = (
                step_cost_usd(
                    result.prompt_tokens,
                    result.completion_tokens,
                    input_per_1k=rates["input_per_1k"],
                    output_per_1k=rates["output_per_1k"],
                )
                if rates is not None
                else Decimal(0)
            )
            async with self._engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                await conn.execute(
                    text(
                        "INSERT INTO usage_ledger (workspace_id, run_id, node_id,"
                        " provider, model, tokens_in, tokens_out, cost_usd)"
                        " VALUES (:ws, NULL, :node_id, :provider, :model, :tin, :tout, :cost)"
                    ),
                    {
                        "ws": workspace_id,
                        "node_id": f"kb-query:{kb_id}",
                        "provider": provider,
                        "model": model,
                        "tin": result.prompt_tokens,
                        "tout": result.completion_tokens,
                        "cost": cost,
                    },
                )
        except Exception:
            logger.warning("could not ledger query-transform spend for kb %s", kb_id, exc_info=True)
            record_soft_failure("money.query_transform_spend")

    # -- one base, one query ---------------------------------------------------------

    async def _single(
        self, workspace_id: str, source: Source, call: RetrievalCall, stages: list[StageTrace]
    ) -> RetrievalPayload:
        started = time.monotonic()
        request = self._request(workspace_id, source, call.query, call)
        payload = await self._search(source, request)
        hits = [c for c in payload.chunks if not c.is_context]
        stages.append(
            _trace(
                "retrieve",
                started,
                1,
                len(hits),
                kb_ids=[source.kb_id],
                reranked=payload.used.reranked,
            )
        )
        if request.threshold is not None:
            stages.append(
                StageTrace(name="threshold", detail={"min": request.threshold, "by": "source"})
            )
        context = len(payload.chunks) - len(hits)
        if context:
            stages.append(StageTrace(name="expand", output_count=context, detail={"by": "source"}))
        used = payload.used
        return RetrievalPayload(
            chunks=[_label(c, source) for c in payload.chunks],
            chunk_ids=list(payload.chunk_ids),
            used=replace(
                used,
                vector_store=used.vector_store or (source.config.provider or ""),
                kb_ids=[source.kb_id],
            ),
        )

    # -- several rankings --------------------------------------------------------------

    async def _fused(  # noqa: C901
        self,
        workspace_id: str,
        sources: list[Source],
        variants: list[QueryVariant],
        call: RetrievalCall,
        stages: list[StageTrace],
    ) -> RetrievalPayload:
        primary = sources[0]
        k = _as_k(call.k, primary.config.top_k)
        wants_rerank = (
            call.rerank
            if call.rerank is not None
            else any(s.config.rerank_profile for s in sources)
        )
        engine_reranks = wants_rerank and not all(s.self_reranks for s in sources)
        fetch_k = max(k * 3, 20) if engine_reranks else k

        # Fan out: every (base, variant), in parallel. The vector-store bases'
        # own re-rankers are off — the fused list is re-ranked once, below.
        started = time.monotonic()
        jobs = [(s, v) for s in sources for v in variants]
        outcomes = await asyncio.gather(
            *(
                self._search(
                    source,
                    self._request(
                        workspace_id,
                        source,
                        variant.text,
                        call,
                        k=fetch_k,
                        rerank=False if not source.self_reranks else None,
                    ),
                )
                for source, variant in jobs
            ),
            return_exceptions=True,
        )
        rankings: list[_Ranking] = []
        failed: dict[str, BaseException] = {}
        for (source, variant), outcome in zip(jobs, outcomes, strict=True):
            if isinstance(outcome, BaseException):
                if not _is_outage(outcome):
                    raise outcome
                failed.setdefault(source.kb_id, outcome)
                continue
            rankings.append(_Ranking(source, variant, outcome))
        answered = {r.source.kb_id for r in rankings}
        if not rankings:
            raise next(iter(failed.values()))
        missing = [kb for kb in failed if kb not in answered]
        for kb in missing:
            logger.warning("federated search: kb %s unavailable", kb, exc_info=failed[kb])
        stages.append(
            _trace(
                "retrieve",
                started,
                len(jobs),
                sum(len(r.payload.chunk_ids) for r in rankings),
                kb_ids=[s.kb_id for s in sources],
                **({"unavailable": missing} if missing else {}),
            )
        )
        if call.threshold is not None or any(s.config.min_score is not None for s in sources):
            stages.append(StageTrace(name="threshold", detail={"by": "source"}))

        # Fuse.
        started = time.monotonic()
        hits_by_key: dict[str, _Hit] = {}
        lists: list[list[ScoredChunk]] = []
        weights: list[float] = []
        for ranking in rankings:
            scored: list[ScoredChunk] = []
            for hit in _hits(ranking.payload, ranking.source):
                key = _key(ranking.source.kb_id, hit.chunk.id)
                kept = hits_by_key.setdefault(key, hit)
                if kept is not hit:
                    kept.context.extend(hit.context)
                scored.append(_scored(key, hit.chunk))
            lists.append(scored)
            weights.append(ranking.source.weight * ranking.variant.weight)
        fused = rrf_fuse(lists, weights=weights)
        stages.append(
            _trace("fuse", started, sum(len(x) for x in lists), len(fused), rankings=len(lists))
        )

        # Rerank, once, against the question as asked.
        reranked = False
        degraded: list[str] = []
        if engine_reranks and fused:
            started = time.monotonic()
            fused, reranked, failed_rerank = await self._rerank(
                workspace_id, sources, call.query, fused, top_n=k
            )
            if failed_rerank:
                degraded.append("rerank_unavailable")
            stages.append(_trace("rerank", started, len(fused), len(fused), reranked=reranked))
        fused = fused[:k]

        # The hits in rank order, each followed by its own context, every chunk
        # once; `run` packs and cites them.
        chunks: list[RetrievedChunk] = []
        seen: set[str] = set()
        for ranked in fused:
            hit = hits_by_key[ranked.chunk.id]
            for chunk in [replace(hit.chunk, score=ranked.score), *hit.context]:
                key = _key(chunk.kb_id, chunk.id)
                if key in seen:
                    continue
                seen.add(key)
                chunks.append(chunk)
        context = sum(1 for c in chunks if c.is_context)
        if context:
            stages.append(StageTrace(name="expand", output_count=context, detail={"by": "source"}))

        first = rankings[0].payload.used
        for ranking in rankings:
            degraded.extend(ranking.payload.used.degraded)
        degraded.extend(f"source_unavailable:{kb}" for kb in missing)
        return RetrievalPayload(
            chunks=chunks,
            chunk_ids=[c.id for c in chunks],
            used=RetrievalUsed(
                mode=first.mode,
                k=k,
                alpha=first.alpha,
                distance_metric=first.distance_metric,
                embed_profile=first.embed_profile,
                vector_store=first.vector_store or (primary.config.provider or ""),
                neighbor_radius=first.neighbor_radius,
                reranked=reranked or any(r.payload.used.reranked for r in rankings),
                degraded=list(dict.fromkeys(degraded)),
                kb_ids=[s.kb_id for s in sources],
            ),
        )

    async def _rerank(
        self,
        workspace_id: str,
        sources: list[Source],
        query: str,
        fused: list[ScoredChunk],
        *,
        top_n: int,
    ) -> tuple[list[ScoredChunk], bool, bool]:
        """The fused list, re-ranked by the first base that names a re-ranking
        profile (or the workspace's default re-ranker when none does). Like the
        per-base re-ranker, never a reason for the search to fail."""
        owner = next((s for s in sources if s.config.rerank_profile), sources[0])
        profile = (
            await self._models.resolve_profile(workspace_id, owner.config.rerank_profile)
            if owner.config.rerank_profile
            else None
        )
        reranker = pick_reranker(self._registry, profile)
        if reranker is None:
            return fused, False, False
        top_n = owner.config.rerank_top_n or top_n
        try:
            result = await self._budget.run(
                lambda: reranker.rerank(
                    workspace_id, query, list(fused), top_n=top_n, profile=profile
                ),
                retries=0,
            )
        except Exception:
            logger.warning(
                "re-ranking a federated search failed; keeping the fused order", exc_info=True
            )
            return fused, False, True
        if not result:
            return fused, False, False
        await ledger_rerank(self._engine, workspace_id, owner.kb_id, profile)
        return list(result), True, False

    # -- one search against one source -------------------------------------------------

    def _request(
        self,
        workspace_id: str,
        source: Source,
        query: str,
        call: RetrievalCall,
        *,
        k: int | None = None,
        rerank: bool | None = None,
    ) -> RetrievalRequest:
        """The call's arguments merged over this base's defaults.

        Filters merge *over* the KB's (call keys win) rather than replacing
        them — a KB-level filter is a scoping rule, not a suggestion, so a
        caller narrows it without being able to shed it."""
        config = source.config
        return RetrievalRequest(
            workspace_id=workspace_id,
            kb_id=source.kb_id,
            query=query,
            # The end user, for a restricted base (filtered on it) or a
            # provider that filters by who is asking. Nobody else sees it.
            principal=call.principal if _needs_principal(source) else None,
            k=k if k is not None else _as_k(call.k, config.top_k),
            filters={**config.filters, **call.filters},
            threshold=_as_threshold(call.threshold, config.min_score),
            provider_options={
                "mode": call.mode,
                "alpha": call.alpha,
                "neighbor_radius": call.neighbor_radius,
                "rerank": call.rerank if rerank is None else rerank,
                "explain": call.explain,
            },
        )

    async def _search(self, source: Source, request: RetrievalRequest) -> RetrievalPayload:
        if source.config.backing == "provider":
            # A provider is the store; it gets the breaker and budget a
            # vector store gets inside `VectorStoreProvider`.
            config = source.config
            return await guarded(
                self._breakers,
                self._budget.with_overrides(config.provider_config.get("budget")),
                workspace_id=request.workspace_id,
                key=f"provider:{config.provider}",
                target=f"knowledge provider {config.provider}",
                call=lambda: source.provider.search(request),
            )
        return await source.provider.search(request)


def count_tokens(text: str) -> int:
    """The token estimate chunks were sized with at ingest, so a budget here
    means what a chunk size meant there. Imported per call: `tamtree_nodes` is
    a plugin, and the API must boot without paying for it."""
    from tamtree_nodes.knowledge.chunking import count_tokens as estimate

    return estimate(text)


def _groups_of(chunks: Sequence[RetrievedChunk]) -> list[list[RetrievedChunk]]:
    """Each hit with the context chunks that follow it."""
    groups: list[list[RetrievedChunk]] = []
    for chunk in chunks:
        if chunk.is_context and groups:
            groups[-1].append(chunk)
        elif not chunk.is_context:
            groups.append([chunk])
    return groups


def _rewritten(payload: RetrievalPayload) -> str:
    """The question a transform rewrote it to, if one did."""
    for stage in payload.used.stages:
        if stage.name == "transform":
            return str(stage.detail.get("rewritten") or "")
    return ""


class Verdict(Protocol):
    @property
    def sufficient(self) -> bool: ...

    @property
    def follow_up(self) -> list[str]: ...


#: Whether passages answer a question, and what to search next if not.
Judge = Callable[[str, list[str], PipelineContext, str], Awaitable[Verdict]]


async def _default_judge(
    question: str, passages: list[str], ctx: PipelineContext, profile: str
) -> Verdict:
    from tamtree_ai.retrieval.deep_search import judge_sufficiency

    return await judge_sufficiency(question, passages, ctx=ctx, profile=profile)


def _acl_capable(source: Source) -> bool:
    """Whether the source can answer "only what this person may see": a vector
    store filters on chunk metadata; a provider must declare `acl`."""
    if source.config.backing == "vector_store":
        return True
    return bool(getattr(source.provider.capabilities, "acl", False))


def _needs_principal(source: Source) -> bool:
    return source.config.restricted or (
        source.config.backing == "provider"
        and bool(getattr(source.provider.capabilities, "acl", False))
    )


def _admit(source: Source, principal: str | None) -> None:
    """Refuse a restricted base that cannot be searched as asked —
    before anything is searched, never by filtering after."""
    from tamtree_server.knowledge.retrieval import KnowledgeBaseRestrictedError

    if not source.config.restricted:
        return
    if not _acl_capable(source):
        raise KnowledgeBaseRestrictedError(
            f"knowledge base {source.kb_id!r} is restricted, and its provider cannot filter"
            " by who is asking"
        )
    if not principal:
        raise KnowledgeBaseRestrictedError(
            f"knowledge base {source.kb_id!r} is restricted and answers only on behalf of a"
            " known user"
        )


def _is_outage(error: BaseException) -> bool:
    """A store that could not answer, as opposed to a search that was wrong."""
    return isinstance(error, StoreUnavailableError) or (
        isinstance(error, Exception) and is_transient(error)
    )


def _hits(payload: RetrievalPayload, source: Source) -> list[_Hit]:
    """The payload's ranked chunks, each with the context chunks that follow it."""
    hits: list[_Hit] = []
    for chunk in payload.chunks:
        labelled = _label(chunk, source)
        if chunk.is_context and hits:
            hits[-1].context.append(labelled)
        elif not chunk.is_context:
            hits.append(_Hit(labelled))
    return hits


def _label(chunk: RetrievedChunk, source: Source) -> RetrievedChunk:
    return chunk if chunk.kb_id == source.kb_id else replace(chunk, kb_id=source.kb_id)


def _key(kb_id: str, chunk_id: str) -> str:
    # Two stores may well use the same id for different chunks.
    return f"{kb_id}\x1f{chunk_id}"


def _scored(key: str, chunk: RetrievedChunk) -> ScoredChunk:
    """A hit in the shape `rrf_fuse` and the re-rankers read, keyed by base."""
    return ScoredChunk(
        chunk=Chunk(
            id=key,
            document_id=chunk.document_id,
            ord=chunk.ord,
            text=chunk.text,
            embedding=None,
            metadata=dict(chunk.metadata),
        ),
        score=chunk.score,
    )


def _cite(chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
    """Every chunk with a citation: the store's own, or one from its metadata."""
    return [c if c.citation is not None else replace(c, citation=_citation(c)) for c in chunks]


def _citation(chunk: RetrievedChunk) -> Citation:
    metadata = chunk.metadata
    page = metadata.get("page")
    bbox = metadata.get("bbox")
    return Citation(
        uri=str(metadata.get("uri") or metadata.get("source_uri") or ""),
        title=chunk.document_title or str(metadata.get("title") or ""),
        page=page if isinstance(page, int) and not isinstance(page, bool) else None,
        bbox=(
            (float(bbox[0]), float(bbox[1]), float(bbox[2]), float(bbox[3]))
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4
            else None
        ),
    )


def _trace(
    name: str, started: float, input_count: int, output_count: int, **detail: Any
) -> StageTrace:
    return StageTrace(
        name=name,
        duration_ms=round((time.monotonic() - started) * 1000, 2),
        input_count=input_count,
        output_count=output_count,
        detail=detail,
    )


def _as_k(call_value: object, kb_default: object) -> int:
    """The effective result count: the per-call `k` if numeric, else the KB's
    `retriever_top_k`, clamped to [1, 50]. A non-numeric `k` (a bad tool arg)
    falls back to the default rather than raising."""
    for candidate in (call_value, kb_default):
        if isinstance(candidate, (int, float, str)):
            try:
                return min(max(int(candidate), MIN_K), MAX_K)
            except (TypeError, ValueError):
                continue
    return MIN_K


def _as_threshold(call_value: object, kb_value: object) -> float | None:
    """The effective score floor: the per-call `threshold` if given, else the
    KB's `retriever_min_score`, else None (no floor). A non-numeric value is
    ignored rather than failing the search."""
    for candidate in (call_value, kb_value):
        if isinstance(candidate, (int, float)) and not isinstance(candidate, bool):
            return float(candidate)
    return None
