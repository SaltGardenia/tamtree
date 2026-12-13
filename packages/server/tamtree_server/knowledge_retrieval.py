"""P1.2 (D-K10) `KnowledgeRetrievalService` — the one place retrieval happens.

Extracted from `KnowledgeSearchRuntime.execute`, which until now was the only
route to a KB's chunks. That made retrieval reachable *only* by an agent calling
a tool, so the search endpoint, the RAG flow node (P2), agent auto-wiring and
neighbour expansion (P3) each faced the same choice: duplicate the config
resolution, or thread an unrelated ToolRuntime through. Both answers end with
several subtly different definitions of "search this KB", which is precisely the
bug a retrieval system cannot afford.

So the config resolution, the mode dispatch and the post-filter live here, and
`KnowledgeSearchRuntime` becomes a thin adapter from tool arguments to this
call. Later phases widen `search()` rather than forking it: `neighbor_radius`
(P3.2) and `rerank` (P5.2) arrive as parameters.

knowledge-plugins A2 (ADR D1): the search itself now sits behind a
`KnowledgeProvider`, chosen by the KB's `backing`. A vector-store KB is searched
by `VectorStoreProvider` (`knowledge_providers.py`), which holds the pipeline
that used to live here; a provider KB by the registered provider it names. What
stays here is what every backing shares: reading the KB row, merging the
caller's `k`, filters and threshold over its defaults, and flattening the
provider's payload into the shape the HTTP API, the agent tool and the flow node
all read.

**The chunk_ids capture is BC1-grade.** The groundedness guardrail consumes the
per-step chunk_ids the tool result carries, so `RetrievalResult.chunk_ids` is
part of a live contract rather than a convenience: it is the ids of the ranked
hits, in rank order, after the score floor is applied — exactly the set the
model was shown. `test_knowledge_search.py` pins it and must stay green
unmodified.
"""

import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import ModelResolver
from tamtree_kernel import PluginRegistry
from tamtree_kernel.breaker import BreakerBoard
from tamtree_plugin_sdk.context import NodeConfigurationError
from tamtree_plugin_sdk.knowledge_provider import KnowledgeProvider
from tamtree_plugin_sdk.pipeline import ConversationTurn, PipelineContext, QueryVariant
from tamtree_plugin_sdk.retrieval import Citation, StageTrace
from tamtree_plugin_sdk.retrieval import RetrievalPayload as SdkRetrievalPayload
from tamtree_plugin_sdk.retrieval import RetrievalUsed as SdkRetrievalUsed
from tamtree_plugin_sdk.retrieval import RetrievedChunk as SdkRetrievedChunk
from tamtree_plugin_sdk.vectorstore import DEFAULT_DISTANCE_METRIC, Chunk

from tamtree_server.context_packing import PackOrder
from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge_attached_model import attached_mapping
from tamtree_server.knowledge_errors import as_knowledge_error
from tamtree_server.knowledge_generations import index_key
from tamtree_server.knowledge_pipeline import StageRef, parse_query_pipeline
from tamtree_server.knowledge_providers import (
    MAX_NEIGHBOR_RADIUS,
    KbRetrievalConfig,
    UnknownKnowledgeProviderError,
    VectorStoreProvider,
    as_radius,
    resolve_provider,
)
from tamtree_server.retrieval_budget import RetrievalBudget
from tamtree_server.retrieval_pipeline import (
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
    """G2: a restricted knowledge base that cannot be searched as asked — no
    end user to search for, or a source that cannot filter by who is asking.
    Refused before anything is searched."""


class KnowledgeBaseUnboundError(RuntimeError):
    """The KB has no backing yet (ADR D1): it arrived from a template, which
    never decides where a customer's data goes. Ingest and search refuse until
    someone chooses a store; the API answers `409 needs_storage`."""


class KnowledgeBaseDraftError(RuntimeError):
    """H2: the KB is still a draft — its setup wizard has not been finished.
    Nothing may use a draft: search, the agent tool, workflow nodes and index
    steps all refuse it, and the API answers `409 draft`."""


class KnowledgeBaseReadOnlyError(RuntimeError):
    """ADR D3: the KB reads an existing collection and never writes to it. A
    workflow's index step refuses it, as the API's write routes do."""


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
    #: P3.2 (D-K4): this chunk was pulled in as surrounding context, not because
    #: it matched. Its `score` is 0 and means nothing — a context chunk was
    #: never ranked, so a UI that renders a match percentage here would be
    #: inventing one.
    is_context: bool = False
    #: D1: where it came from (every chunk carries one) and, D2, which of a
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
    #: P3.2: how far either side of each hit context was pulled from, 0 = none.
    neighbor_radius: int = 0
    #: P5.2: whether a second pass actually ran. `False` covers "not asked for"
    #: and "asked for but no re-ranker could run" alike, deliberately — the
    #: playground's question is what happened, not what was intended.
    reranked: bool = False
    #: P8.2 (D-K12): set to `"dense-only"` when hybrid was asked for and the
    #: store cannot do lexical scoring. Read from the adapter's declared
    #: capabilities, never from its name, so it holds for adapters that do not
    #: exist yet. `None` means the search ran as configured.
    degraded: str | None = None
    #: B3: the same, one tag per shortfall (`embed_unavailable:keyword`,
    #: `rerank_unavailable`, `context_unavailable`, `dense-only`). The agent tool
    #: hands these to the model so it can say results may be incomplete.
    degradations: list[str] = field(default_factory=list)
    #: D1: each retrieval stage that ran, in order.
    stages: list[StageTrace] = field(default_factory=list)
    #: D2: the knowledge bases searched.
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
        # B1/B2: the process's breakers and the deployment's budget, from the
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
        filters_mode: Literal["merge", "replace"] = "merge",
        no_floor: bool = False,
    ) -> RetrievalResult:
        """Retrieve `k` chunks for `query`, per-call args overriding KB defaults.

        `kb_ids` (D2) searches several knowledge bases as one fused list; when
        given, `kb_id` is ignored. Raises `KnowledgeBaseNotFoundError` for a KB
        outside this workspace and `KnowledgeBaseUnboundError` for one with no
        backing, and lets store failures propagate — each caller decides how
        to surface them. The stages themselves are `RetrievalPipeline`'s.

        `transforms` (D3) overrides the KB's query transforms — names, or
        `StageRef`s with params; `[]` runs none. `history` is the conversation
        so far, for `condense`. `token_budget` / `budget_profile`, `order`
        and `full_context` (D4) say what the context is for and how to pack it.
        `max_rounds` above 1 is a deep search (D5): rounds of retrieval, each
        judged by a model for whether it is enough. `principal` (G2) is the end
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
            filters_mode=filters_mode,
            no_floor=no_floor,
        )
        if max_rounds is not None and max_rounds > 1:
            payload = await self._pipeline.deep(workspace_id, bases, call, max_rounds=max_rounds)
        else:
            payload = await self._pipeline.run(workspace_id, bases, call)
        result = _to_result(payload)
        if not any(not chunk.is_context for chunk in result.chunks):
            # 5.3: nothing found, and the reason may be the base rather than
            # the question: empty, or still indexing. Said in `used`, so an
            # agent answers "still indexing" instead of "no matches".
            why = await self._why_empty(workspace_id, bases)
            if why is not None:
                tags = [*result.used.degradations, why]
                result = replace(
                    result, used=replace(result.used, degradations=tags, degraded=", ".join(tags))
                )
        return result

    async def _why_empty(self, workspace_id: str, bases: list[str]) -> str | None:
        """`kb_empty` when the bases hold no documents, `kb_indexing` when
        none is searchable yet but some are on their way; else `None`."""
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT count(*) AS documents,"
                        " count(*) FILTER (WHERE status IN ('pending', 'ingesting')) AS coming,"
                        " count(*) FILTER (WHERE status = 'ready' AND chunk_count > 0) AS ready,"
                        # ADR D3: an attached base keeps no document rows, so
                        # "no documents" says nothing about it.
                        " (SELECT bool_or(mode = 'attached') FROM knowledge_bases"
                        "  WHERE id = ANY(CAST(:kbs AS uuid[]))) AS attached"
                        " FROM kb_documents WHERE kb_id = ANY(CAST(:kbs AS uuid[]))"
                    ),
                    {"kbs": bases},
                )
            ).one()
        if row.attached:
            return None
        if int(row.documents) == 0:
            return "kb_empty"
        if int(row.ready) == 0 and int(row.coming) > 0:
            return "kb_indexing"
        return None

    async def chunks(self, workspace_id: str, kb_id: str) -> AsyncIterator[Chunk] | None:
        """G1: the KB's chunks from its store, or `None` when its store (or
        provider) cannot list them."""
        source = await self._source(workspace_id, kb_id)
        if isinstance(source.provider, VectorStoreProvider):
            return await source.provider.iter_chunks(workspace_id, kb_id)
        return None

    async def kb_name(self, workspace_id: str, kb_id: str) -> str:
        """The knowledge base's name for a message, or its id when there is
        none to read (5.2)."""
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            name = (
                await conn.execute(
                    text("SELECT name FROM knowledge_bases WHERE id = :kb"), {"kb": kb_id}
                )
            ).scalar()
        return str(name) if name else kb_id

    def model_context(self, workspace_id: str, kb_id: str) -> PipelineContext:
        """G1: a model call ledgered as this KB's query spend, as the query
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
                        # 2.3: what the active generation was built with —
                        # its profile, connection and metric — not the KB's
                        # saved settings, which apply only once a rebuild
                        # swaps. A KB with no generation row uses its own.
                        "SELECT k.backing, k.provider, k.provider_config,"
                        " coalesce(g.embed_profile, k.embed_profile) AS embed_profile,"
                        " k.retriever_mode, k.retriever_top_k,"
                        " k.retriever_min_score, k.retriever_filters, k.retriever_hybrid_alpha,"
                        " coalesce(g.metric, k.distance_metric) AS distance_metric,"
                        " k.vector_store,"
                        " coalesce(g.connection_id, k.vector_store_connection_id)"
                        " AS vector_store_connection_id,"
                        " k.retriever_neighbor_radius, k.rerank_profile, k.rerank_top_n,"
                        " k.query_pipeline, k.restricted, k.status, k.active_generation,"
                        " k.embed_model, k.mode, k.attached,"
                        " (SELECT count(*) FROM kb_documents d WHERE d.kb_id = k.id)"
                        " AS corpus_documents,"
                        " (SELECT coalesce(sum(d.token_count), 0) FROM kb_documents d"
                        "  WHERE d.kb_id = k.id) AS corpus_tokens"
                        " FROM knowledge_bases k LEFT JOIN kb_index_generations g"
                        " ON g.kb_id = k.id AND g.state = 'active'"
                        " WHERE k.id = :kb AND k.workspace_id = :ws"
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
            index_key=index_key(kb_id, int(row.active_generation or 0)),
            embed_model=str(row.embed_model or ""),
            # ADR D3: the collection an attached base reads, and its mapping.
            attached=attached_mapping(row.attached) if row.mode == "attached" else None,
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
    """Adapts `KnowledgeRetrievalService` to the SDK's `Retriever` seam (P2.1).

    Two things this thin class buys, which is why it exists rather than making
    the service satisfy the Protocol directly:

    - **The engine and nodes never see server types.** `RetrievalResult` grows
      fields as later phases land (neighbour context, rerank provenance); the
      node-facing `RetrievalPayload` grows only when a node actually needs one.
      Translating here keeps that choice available instead of exporting the
      service's shape by accident.
    - **`KnowledgeBaseNotFoundError` becomes a plain `LookupError`.** A node
      cannot import the server (§20.2), so it cannot catch the specific type —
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
        except KnowledgeBaseDraftError as error:
            # 5.2: a step pointed at a knowledge base that cannot be searched
            # is the workflow's configuration, worded as the fix. Not
            # retryable: no attempt finishes a setup or picks a store.
            name = await self._service.kb_name(workspace_id, kb_id)
            raise NodeConfigurationError(
                f"“{name}” is still a draft. Finish setting it up under Knowledge, then run"
                " this again."
            ) from error
        except KnowledgeBaseUnboundError as error:
            name = await self._service.kb_name(workspace_id, kb_id)
            raise NodeConfigurationError(
                f"Bind “{name}” to a vector store or a provider in its settings, then run"
                " this again."
            ) from error
        except KnowledgeBaseRestrictedError as error:
            name = await self._service.kb_name(workspace_id, kb_id)
            raise NodeConfigurationError(
                f"“{name}” is restricted to particular people, and this run has no end user"
                f" to search for. {error}"
            ) from error
        except Exception as error:
            # 5.2: a store that is down or refuses the connection's credentials
            # is coded as an ingest's is (1.1): transient, or the credential's
            # to fix, naming the connection. Anything else is left alone.
            coded = as_knowledge_error(error)
            if coded is None:
                raise
            raise coded from error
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
