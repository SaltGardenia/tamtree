"""`KnowledgeRetrievalService` — the one place retrieval happens.

Extracted from `KnowledgeSearchRuntime.execute`, which until now was the only
route to a KB's chunks. That made retrieval reachable *only* by an agent calling
a tool, so the search endpoint, the RAG flow node, agent auto-wiring and
neighbour expansion each faced the same choice: duplicate the config
resolution, or thread an unrelated ToolRuntime through. Both answers end with
several subtly different definitions of "search this KB", which is precisely the
bug a retrieval system cannot afford.

So the config resolution, the mode dispatch and the post-filter live here, and
`KnowledgeSearchRuntime` becomes a thin adapter from tool arguments to this
call. Later phases widen `search()` rather than forking it: `neighbor_radius`
and `rerank` arrive as parameters.

The search itself now sits behind a
`KnowledgeProvider`, chosen by the KB's `backing`. A vector-store KB is searched
by `VectorStoreProvider` (`knowledge_providers.py`), which holds the pipeline
that used to live here; a provider KB by the registered provider it names. What
stays here is what every backing shares: reading the KB row, merging the
caller's `k`, filters and threshold over its defaults, and flattening the
provider's payload into the shape the HTTP API, the agent tool and the flow node
all read.

**The chunk_ids capture is a compatibility contract.** The groundedness guardrail consumes the
per-step chunk_ids the tool result carries, so `RetrievalResult.chunk_ids` is
part of a live contract rather than a convenience: it is the ids of the ranked
hits, in rank order, after the score floor is applied — exactly the set the
model was shown. `test_knowledge_search.py` pins it and must stay green
unmodified.
"""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import ModelResolver
from tamtree_kernel import PluginRegistry
from tamtree_kernel.breaker import BreakerBoard
from tamtree_plugin_sdk.knowledge_provider import KnowledgeProvider
from tamtree_plugin_sdk.pipeline import ConversationTurn, PipelineContext, QueryVariant
from tamtree_plugin_sdk.retrieval import Citation, StageTrace
from tamtree_plugin_sdk.retrieval import RetrievalPayload as SdkRetrievalPayload
from tamtree_plugin_sdk.retrieval import RetrievalUsed as SdkRetrievalUsed
from tamtree_plugin_sdk.retrieval import RetrievedChunk as SdkRetrievedChunk
from tamtree_plugin_sdk.vectorstore import DEFAULT_DISTANCE_METRIC, Chunk

from tamtree_server.agents.context_packing import PackOrder
from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge.pipeline import StageRef, parse_query_pipeline
from tamtree_server.knowledge.providers import (
    MAX_NEIGHBOR_RADIUS,
    KbRetrievalConfig,
    UnknownKnowledgeProviderError,
    VectorStoreProvider,
    as_radius,
    resolve_provider,
)
from tamtree_server.knowledge.retrieval_budget import RetrievalBudget
from tamtree_server.knowledge.retrieval_pipeline import (
    MAX_K,
    MIN_K,
    RetrievalCall,
    RetrievalPipeline,
    Source,
)

#: Breakers for a registry with no host (an ephemeral registry, a test).
_LOCAL_BREAKERS = BreakerBoard()

__all__ = [
    "MAX_K",
    "MAX_NEIGHBOR_RADIUS",
    "MIN_K",
    "EngineRetriever",
    "KnowledgeBaseDraftError",
    "KnowledgeBaseNotFoundError",
    "KnowledgeBaseRestrictedError",
    "KnowledgeBaseUnboundError",
    "KnowledgeRetrievalService",
    "RetrievalResult",
    "RetrievedChunk",
    "UnknownKnowledgeProviderError",
    "UsedConfig",
]

logger = logging.getLogger(__name__)


class KnowledgeBaseNotFoundError(LookupError):
    """No KB with that id in this workspace.

    A distinct type because the two callers must answer it differently: the HTTP
    endpoint owes a 404, while the tool runtime owes a tool-level failure that
    the agent can read and recover from. Neither is a crash.
    """


class KnowledgeBaseRestrictedError(PermissionError):
    """A restricted knowledge base that cannot be searched as asked — no
    end user to search for, or a source that cannot filter by who is asking.
    Refused before anything is searched."""


class KnowledgeBaseUnboundError(RuntimeError):
    """The KB has no backing yet: it arrived from a template, which
    never decides where a customer's data goes. Ingest and search refuse until
    someone chooses a store; the API answers `409 needs_storage`."""


class KnowledgeBaseDraftError(RuntimeError):
    """The KB is still a draft — its setup wizard has not been finished.
    Nothing may use a draft: search, the agent tool, workflow nodes and index
    steps all refuse it, and the API answers `409 draft`."""


@dataclass(frozen=True)
class RetrievedChunk:
    """One ranked hit, flattened for transport.

    `dense_rank` / `keyword_rank` are populated only when the call asked to
    explain itself; `None` there means either "not explained" or "absent from
    that candidate list", which the caller disambiguates by whether it asked.
    """

    id: str
    document_id: str
    document_title: str
    ord: int
    text: str
    score: float
    metadata: dict[str, Any] = field(default_factory=dict)
    dense_rank: int | None = None
    keyword_rank: int | None = None
    #: This chunk was pulled in as surrounding context, not because
    #: it matched. Its `score` is 0 and means nothing — a context chunk was
    #: never ranked, so a UI that renders a match percentage here would be
    #: inventing one.
    is_context: bool = False
    #: Where it came from (every chunk carries one) and which of a
    #: federated search's knowledge bases.
    citation: Citation | None = None
    kb_id: str = ""


@dataclass(frozen=True)
class UsedConfig:
    """What the search actually ran with, after per-call args were merged over
    the KB's defaults. The playground shows this because "why did I get these
    results" is usually answered by a setting the user forgot they had set on
    the KB rather than by the ranking itself."""

    mode: str
    k: int
    alpha: float | None
    distance_metric: str
    embed_profile: str
    vector_store: str
    #: How far either side of each hit context was pulled from, 0 = none.
    neighbor_radius: int = 0
    #: Whether a second pass actually ran. `False` covers "not asked for"
    #: and "asked for but no re-ranker could run" alike, deliberately — the
    #: playground's question is what happened, not what was intended.
    reranked: bool = False
    #: Set to `"dense-only"` when hybrid was asked for and the
    #: store cannot do lexical scoring. Read from the adapter's declared
    #: capabilities, never from its name, so it holds for adapters that do not
    #: exist yet. `None` means the search ran as configured.
    degraded: str | None = None
    #: The same, one tag per shortfall (`embed_unavailable:keyword`,
    #: `rerank_unavailable`, `context_unavailable`, `dense-only`). The agent tool
    #: hands these to the model so it can say results may be incomplete.
    degradations: list[str] = field(default_factory=list)
    #: Each retrieval stage that ran, in order.
    stages: list[StageTrace] = field(default_factory=list)
    #: The knowledge bases searched.
    kb_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class RetrievalResult:
    chunks: list[RetrievedChunk]
    chunk_ids: list[str]
    used: UsedConfig


class KnowledgeRetrievalService:
    """Search a knowledge base. The single seam every retrieval path goes
    through — agent tool, HTTP endpoint, flow node, agent wiring."""

    def __init__(
        self, *, engine: AsyncEngine, registry: PluginRegistry, models: ModelResolver
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._models = models
        # The process's breakers and the deployment's budget, from the
        # host; an ephemeral registry (no host) gets this module's own.
        host = getattr(registry, "host", None)
        self._breakers: BreakerBoard = getattr(host, "breakers", None) or _LOCAL_BREAKERS
        self._budget: RetrievalBudget = getattr(host, "retrieval_budget", None) or RetrievalBudget()
        self._pipeline = RetrievalPipeline(
            engine=engine,
            registry=registry,
            models=models,
            breakers=self._breakers,
            budget=self._budget,
            resolve_source=self._source,
        )

    async def search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        *,
        kb_ids: list[str] | None = None,
        k: int | None = None,
        mode: str | None = None,
        alpha: float | None = None,
        filters: dict[str, Any] | None = None,
        threshold: float | None = None,
        neighbor_radius: int | None = None,
        rerank: bool | None = None,
        explain: bool = False,
        variants: list[QueryVariant] | None = None,
        transforms: list[str] | list[StageRef] | None = None,
        history: list[ConversationTurn] | None = None,
        token_budget: int | None = None,
        budget_profile: str | None = None,
        order: PackOrder = "rank",
        full_context: bool | None = None,
        max_rounds: int | None = None,
        principal: str | None = None,
    ) -> RetrievalResult:
        """Retrieve `k` chunks for `query`, per-call args overriding KB defaults.

        `kb_ids` searches several knowledge bases as one fused list; when
        given, `kb_id` is ignored. Raises `KnowledgeBaseNotFoundError` for a KB
        outside this workspace and `KnowledgeBaseUnboundError` for one with no
        backing, and lets store failures propagate — each caller decides how
        to surface them. The stages themselves are `RetrievalPipeline`'s.

        `transforms` overrides the KB's query transforms — names, or
        `StageRef`s with params; `[]` runs none. `history` is the conversation
        so far, for `condense`. `token_budget` / `budget_profile`, `order`
        and `full_context` say what the context is for and how to pack it.
        `max_rounds` above 1 is a deep search: rounds of retrieval, each
        judged by a model for whether it is enough. `principal` is the end
        user the search is for; a restricted KB refuses without one
        (`KnowledgeBaseRestrictedError`).
        """
        bases = list(dict.fromkeys(str(kb) for kb in kb_ids if kb)) if kb_ids else [kb_id]
        call = RetrievalCall(
            query=query,
            k=k,
            mode=mode,
            alpha=alpha,
            filters=_as_filters(filters),
            threshold=threshold,
            neighbor_radius=neighbor_radius,
            rerank=rerank,
            explain=explain,
            variants=list(variants or []),
            transforms=_as_refs(transforms),
            history=list(history or []),
            token_budget=token_budget,
            budget_profile=budget_profile,
            order=order,
            full_context=full_context,
            principal=principal or None,
        )
        if max_rounds is not None and max_rounds > 1:
            payload = await self._pipeline.deep(workspace_id, bases, call, max_rounds=max_rounds)
        else:
            payload = await self._pipeline.run(workspace_id, bases, call)
        return _to_result(payload)

    async def chunks(self, workspace_id: str, kb_id: str) -> AsyncIterator[Chunk] | None:
        """The KB's chunks from its store, or `None` when its store (or
        provider) cannot list them."""
        source = await self._source(workspace_id, kb_id)
        if isinstance(source.provider, VectorStoreProvider):
            return await source.provider.iter_chunks(workspace_id, kb_id)
        return None

    def model_context(self, workspace_id: str, kb_id: str) -> PipelineContext:
        """A model call ledgered as this KB's query spend, as the query
        transforms make it."""
        return self._pipeline.query_context(workspace_id, kb_id)

    async def _source(self, workspace_id: str, kb_id: str) -> Source:
        config = await self._load_config(workspace_id, kb_id)
        return Source(
            kb_id=kb_id,
            config=config,
            provider=await self._provider(workspace_id, config),
            weight=parse_query_pipeline(config.query_pipeline).weight,
        )

    async def _provider(self, workspace_id: str, config: KbRetrievalConfig) -> KnowledgeProvider:
        """The `KnowledgeProvider` behind this KB's backing."""
        if config.backing is None:
            raise KnowledgeBaseUnboundError("choose where this knowledge lives before searching it")
        if config.backing == "vector_store":
            return VectorStoreProvider(
                engine=self._engine,
                registry=self._registry,
                models=self._models,
                config=config,
                breakers=self._breakers,
                budget=self._budget,
            )
        return await resolve_provider(
            self._registry, workspace_id, config.provider or "", config.provider_config
        )

    async def _load_config(self, workspace_id: str, kb_id: str) -> KbRetrievalConfig:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT backing, provider, provider_config,"
                        " embed_profile, retriever_mode, retriever_top_k,"
                        " retriever_min_score, retriever_filters, retriever_hybrid_alpha,"
                        " distance_metric, vector_store, vector_store_connection_id,"
                        " retriever_neighbor_radius, rerank_profile, rerank_top_n,"
                        " query_pipeline, restricted, status,"
                        " (SELECT count(*) FROM kb_documents d WHERE d.kb_id = knowledge_bases.id)"
                        " AS corpus_documents,"
                        " (SELECT coalesce(sum(d.token_count), 0) FROM kb_documents d"
                        "  WHERE d.kb_id = knowledge_bases.id) AS corpus_tokens"
                        " FROM knowledge_bases WHERE id = :kb AND workspace_id = :ws"
                    ),
                    {"kb": kb_id, "ws": workspace_id},
                )
            ).first()
        if row is None:
            raise KnowledgeBaseNotFoundError(f"knowledge base {kb_id!r} not found")
        if row.status == "draft":
            raise KnowledgeBaseDraftError(
                "this knowledge base is a draft; finish setting it up before it can be used"
            )
        return KbRetrievalConfig(
            backing=row.backing,
            provider=str(row.provider) if row.provider is not None else None,
            provider_config=_as_filters(row.provider_config),
            embed_profile=str(row.embed_profile or ""),
            mode=str(row.retriever_mode),
            top_k=row.retriever_top_k,
            min_score=row.retriever_min_score,
            filters=_as_filters(row.retriever_filters),
            alpha=(
                float(row.retriever_hybrid_alpha)
                if row.retriever_hybrid_alpha is not None
                else None
            ),
            distance_metric=str(row.distance_metric or DEFAULT_DISTANCE_METRIC),
            vector_store=str(row.vector_store or ""),
            vector_store_connection_id=(
                str(row.vector_store_connection_id)
                if row.vector_store_connection_id is not None
                else None
            ),
            neighbor_radius=as_radius(None, row.retriever_neighbor_radius),
            rerank_profile=str(row.rerank_profile or ""),
            rerank_top_n=int(row.rerank_top_n) if row.rerank_top_n is not None else None,
            query_pipeline=row.query_pipeline,
            restricted=bool(row.restricted),
            corpus_documents=int(row.corpus_documents or 0),
            corpus_tokens=int(row.corpus_tokens or 0),
        )


def _to_result(payload: SdkRetrievalPayload) -> RetrievalResult:
    """The pipeline's payload, flattened into the service's own shape."""
    used = payload.used
    return RetrievalResult(
        chunks=[
            RetrievedChunk(
                id=chunk.id,
                document_id=chunk.document_id,
                document_title=chunk.document_title,
                ord=chunk.ord,
                text=chunk.text,
                score=chunk.score,
                metadata=dict(chunk.metadata),
                dense_rank=chunk.dense_rank,
                keyword_rank=chunk.keyword_rank,
                is_context=chunk.is_context,
                citation=chunk.citation,
                kb_id=chunk.kb_id,
            )
            for chunk in payload.chunks
        ],
        chunk_ids=list(payload.chunk_ids),
        used=UsedConfig(
            mode=used.mode,
            k=used.k,
            alpha=used.alpha,
            distance_metric=used.distance_metric,
            embed_profile=used.embed_profile,
            vector_store=used.vector_store,
            neighbor_radius=used.neighbor_radius,
            reranked=used.reranked,
            degraded=", ".join(used.degraded) or None,
            degradations=list(used.degraded),
            stages=list(used.stages),
            kb_ids=list(used.kb_ids),
        ),
    )


def _as_refs(value: list[str] | list[StageRef] | None) -> list[StageRef] | None:
    """Per-call transforms as stage references; `None` keeps the KB's own."""
    if value is None:
        return None
    return [ref if isinstance(ref, StageRef) else StageRef(name=str(ref)) for ref in value if ref]


def _as_filters(value: object) -> dict[str, Any]:
    """A metadata-filter map, defensively coerced. A non-dict (or a jsonb column
    that arrived as a str) yields an empty filter rather than a crash — the
    search never fails over a malformed filter."""
    if isinstance(value, dict):
        return {str(key): item for key, item in value.items()}
    return {}


class EngineRetriever:
    """Adapts `KnowledgeRetrievalService` to the SDK's `Retriever` seam.

    Two things this thin class buys, which is why it exists rather than making
    the service satisfy the Protocol directly:

    - **The engine and nodes never see server types.** `RetrievalResult` grows
      fields as later phases land (neighbour context, rerank provenance); the
      node-facing `RetrievalPayload` grows only when a node actually needs one.
      Translating here keeps that choice available instead of exporting the
      service's shape by accident.
    - **`KnowledgeBaseNotFoundError` becomes a plain `LookupError`.** A node
      cannot import the server, so it cannot catch the specific type —
      but it can catch `LookupError`, which the error already is a subclass of.
      Re-raising as the base type makes that contract explicit rather than
      leaving the node to depend on an inheritance detail.
    """

    def __init__(self, service: KnowledgeRetrievalService) -> None:
        self._service = service

    async def search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        *,
        kb_ids: list[str] | None = None,
        k: int | None = None,
        mode: str | None = None,
        alpha: float | None = None,
        filters: dict[str, Any] | None = None,
        threshold: float | None = None,
        neighbor_radius: int | None = None,
        rerank: bool | None = None,
        explain: bool = False,
        max_rounds: int | None = None,
    ) -> SdkRetrievalPayload:
        try:
            result = await self._service.search(
                workspace_id,
                kb_id,
                query,
                kb_ids=kb_ids,
                max_rounds=max_rounds,
                k=k,
                mode=mode,
                alpha=alpha,
                filters=filters,
                threshold=threshold,
                neighbor_radius=neighbor_radius,
                rerank=rerank,
                explain=explain,
            )
        except KnowledgeBaseNotFoundError as error:
            raise LookupError(str(error)) from error
        return SdkRetrievalPayload(
            chunks=[
                SdkRetrievedChunk(
                    id=chunk.id,
                    document_id=chunk.document_id,
                    document_title=chunk.document_title,
                    ord=chunk.ord,
                    text=chunk.text,
                    score=chunk.score,
                    metadata=dict(chunk.metadata),
                    dense_rank=chunk.dense_rank,
                    keyword_rank=chunk.keyword_rank,
                    is_context=chunk.is_context,
                    citation=chunk.citation,
                    kb_id=chunk.kb_id,
                )
                for chunk in result.chunks
            ],
            chunk_ids=list(result.chunk_ids),
            used=SdkRetrievalUsed(
                mode=result.used.mode,
                k=result.used.k,
                alpha=result.used.alpha,
                distance_metric=result.used.distance_metric,
                embed_profile=result.used.embed_profile,
                vector_store=result.used.vector_store,
                neighbor_radius=result.used.neighbor_radius,
                reranked=result.used.reranked,
                stages=list(result.used.stages),
                degraded=list(result.used.degradations),
                kb_ids=list(result.used.kb_ids),
            ),
        )
