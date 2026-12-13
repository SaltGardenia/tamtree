"""knowledge-plugins A2 (ADR D1): a KB's backing, as a `KnowledgeProvider`.

Every knowledge base names where its knowledge lives (`knowledge_bases.backing`):

- `vector_store` — Tamtree chunks and embeds, and a vector-DB connection holds
  the result. `VectorStoreProvider` wraps that connection as a
  `KnowledgeProvider`, so the retrieval engine has one interface to call
  whichever backing a KB has.
- `provider` — a registered `KnowledgeProvider` owns storage and retrieval.

`VectorStoreProvider.search` is the body `KnowledgeRetrievalService.search` had
until now, moved rather than rewritten: mode dispatch, query embedding,
re-ranking and neighbour expansion, in the order D-K15 fixed. What the service
keeps is the part that is the same for every backing — loading the KB row and
merging the caller's `k`, filters and threshold over its defaults.

The vector-store knobs (mode, alpha, neighbour radius, re-ranking, explain) ride
in `RetrievalRequest.provider_options`, which is exactly what that field is for:
options only one backing understands. `None` there means "the KB's own setting".

Graph expansion did not move. The built-in graph is removed (ADR D1, decision
2); graph retrieval comes from the `graph-lightrag` provider plugin.
"""

import logging
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import ModelResolver
from tamtree_kernel import PluginRegistry
from tamtree_kernel.breaker import BreakerBoard
from tamtree_plugin_sdk.groups import GROUP_KNOWLEDGE_PROVIDERS
from tamtree_plugin_sdk.knowledge_provider import (
    KnowledgeProvider,
    ProviderCapabilities,
    ProviderConfigurable,
    RetrievalRequest,
    StoreUnavailableError,
)
from tamtree_plugin_sdk.registrar import PluginRegistrar
from tamtree_plugin_sdk.retrieval import (
    RetrievalPayload,
    RetrievalUsed,
    RetrievedChunk,
    StageTrace,
)
from tamtree_plugin_sdk.vectorstore import (
    AttachableCollections,
    AttachedMapping,
    Chunk,
    ChunkIterable,
    NeighborSearchable,
    ScoredChunk,
    VectorStoreAdapter,
)

from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge_http import HttpKnowledgeProvider
from tamtree_server.knowledge_mcp import McpKnowledgeProvider
from tamtree_server.retrieval_budget import RetrievalBudget, guarded, is_transient
from tamtree_server.telemetry import record_soft_failure
from tamtree_server.vector_store_resolution import resolve_kb_adapter
from tamtree_server.vectorstores import quarantine_hint

__all__ = [
    "MAX_NEIGHBOR_RADIUS",
    "Backing",
    "KbRetrievalConfig",
    "UnknownKnowledgeProviderError",
    "VectorStoreProvider",
    "as_radius",
    "ledger_rerank",
    "pick_reranker",
    "register",
    "resolve_provider",
]

logger = logging.getLogger(__name__)

Backing = Literal["vector_store", "provider"]

#: D-K4 caps the radius at 2. Beyond that a "little surrounding context" becomes
#: most of the document, at which point the KB should have been chunked
#: differently rather than expanded harder at query time.
MAX_NEIGHBOR_RADIUS = 2


@dataclass(frozen=True)
class KbRetrievalConfig:
    """The KB row's retrieval settings, coerced once."""

    #: `None` for a KB that arrived unbound from a template (ADR D1): it refuses
    #: search until someone chooses where its knowledge lives.
    backing: Backing | None
    embed_profile: str
    mode: str
    top_k: object
    min_score: object
    filters: dict[str, Any]
    alpha: float | None
    distance_metric: str
    vector_store: str
    #: P8.1 (D-K12): the per-workspace connection this KB's vectors live in.
    vector_store_connection_id: str | None
    neighbor_radius: int
    #: P5.2: the KB's re-ranking defaults. An empty profile name means "no
    #: re-ranking", which is what every KB has until someone turns it on (BC1).
    rerank_profile: str
    rerank_top_n: int | None
    #: The registered `KnowledgeProvider` name when `backing == "provider"`.
    provider: str | None = None
    provider_config: dict[str, Any] = field(default_factory=dict)
    #: D3: the KB's `query_pipeline` row, unparsed (`None` = no transforms).
    query_pipeline: Any = None
    #: D4: the KB's documents and their recorded token total, for deciding
    #: whether the whole corpus fits a context (`full_context`).
    corpus_documents: int = 0
    corpus_tokens: int = 0
    #: G2: searched only for a known end user, through a source that can
    #: filter by them.
    restricted: bool = False
    #: 2.2: the active generation's index key (`index_key(kb_id, n)`), which
    #: is what goes in the adapter's `kb_id` slot; empty means the KB's id.
    index_key: str = ""
    #: 2.2: the model the active generation's vectors were made with. A query
    #: embedded by another is refused rather than compared against them.
    embed_model: str = ""
    #: ADR D3: for an attached KB, the collection it reads and its mapping;
    #: `None` for every KB Tamtree manages.
    attached: tuple[str, AttachedMapping] | None = None


def _guard_query_model(indexed_with: str, profile: dict[str, Any]) -> None:
    """Refuse a query embedded by another model than the one that made the
    knowledge base's vectors (2.2).

    Comparing a question from one embedding space with passages from another
    returns results, and they are noise: nothing errors, so nothing tells
    anyone. The write side has refused this since P3.4; this is the read side.
    It fires when the KB's embedding profile now resolves to another model
    than its vectors came from, such as when the workspace's default
    embedding model changed or a profile was pointed at another model. Silent
    when the KB has recorded no model yet."""
    if not indexed_with:
        return
    resolved = f"{profile.get('provider', '')}/{profile.get('model', '')}"
    if resolved == indexed_with:
        return
    from tamtree_server.knowledge_indexing import EmbeddingDriftError

    raise EmbeddingDriftError(
        f"This knowledge base was indexed with {indexed_with}, but its embedding model is"
        f" now {resolved}, so a search would compare questions and passages from two"
        " different models. Re-index the knowledge base, or set its embedding model back."
    )


def register(registry: PluginRegistrar) -> None:
    """Core's two generic providers (A5): `http` for any service speaking
    `schemas/knowledge-http.yaml`, `mcp` for one tool on an MCP server.
    Every vendor-specific provider is a plugin."""
    host = registry.host
    registry.register(
        GROUP_KNOWLEDGE_PROVIDERS,
        HttpKnowledgeProvider.name,
        HttpKnowledgeProvider(http=host.http if host is not None else None),
    )
    registry.register(GROUP_KNOWLEDGE_PROVIDERS, McpKnowledgeProvider.name, McpKnowledgeProvider())


class UnknownKnowledgeProviderError(LookupError):
    """The KB names a provider no installed plugin registers — typically a
    plugin that was uninstalled, or one that failed to load."""


async def resolve_provider(
    registry: PluginRegistry, workspace_id: str, name: str, config: dict[str, Any]
) -> KnowledgeProvider:
    """The registered provider `name`, bound to one KB's `provider_config`.

    The one resolver for a provider-backed KB, so search, ingest and erase all
    reach the same instance. `config["credential_id"]` names the §7 credential
    the KB binds; it is decrypted here through `registry.host` — the only place
    that may — and handed to the provider as `credential`, never left in the
    config it sees.
    """
    provider = registry.knowledge_providers().get(name)
    if provider is None:
        # B4 (ADR D3): fail closed, and say why when a plugin was quarantined.
        why = quarantine_hint(registry, "knowledge_provider")
        raise UnknownKnowledgeProviderError(
            f"knowledge provider {name!r} is not installed on this instance"
            + (f" ({why})" if why else "")
        )
    if not isinstance(provider, ProviderConfigurable):
        return provider
    options = dict(config)
    credential_id = options.pop("credential_id", None)
    credential: dict[str, str] = {}
    host = getattr(registry, "host", None)
    if credential_id and host is not None:
        credential = await host.credential(workspace_id, str(credential_id))
    return provider.for_config(config=options, credential=credential)


#: How many candidates to fetch before re-ranking: enough for the re-ranker to
#: have something to reorder, since re-ranking the same `k` the caller asked for
#: can only permute a list retrieval already chose. Floored at 20 because a
#: k of 3 would otherwise over-fetch 9, which is not a candidate pool.
def _overfetch(k: int) -> int:
    return max(k * 3, 20)


class VectorStoreProvider:
    """Core's `KnowledgeProvider` over one KB's vector-store connection.

    Bound to one KB's settings at construction — the service has already read
    the row to learn the backing, and reading it again here would be a second
    round trip per search for nothing. Cheap to build; one per search.
    """

    name: ClassVar[str] = "vector_store"

    def __init__(
        self,
        *,
        engine: AsyncEngine,
        registry: PluginRegistry,
        models: ModelResolver,
        config: KbRetrievalConfig,
        breakers: BreakerBoard | None = None,
        budget: RetrievalBudget | None = None,
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._models = models
        self._config = config
        # B1/B2: the store is called behind its connection's breaker and inside
        # the KB's budget; the embedder and re-ranker inside the budget alone.
        self._breakers = breakers or BreakerBoard()
        self._budget = (budget or RetrievalBudget()).with_overrides(
            config.provider_config.get("budget")
        )
        self.capabilities = ProviderCapabilities(filters=True, rerank=True)

    async def search(self, request: RetrievalRequest) -> RetrievalPayload:
        """Retrieve `request.k` chunks. Lets adapter failures propagate — each
        caller decides how to surface them."""
        config = self._config
        options = request.provider_options
        workspace_id, kb_id, query = request.workspace_id, request.kb_id, request.query

        effective_mode = str(options.get("mode") or config.mode)
        effective_k = request.k
        effective_filters = dict(request.filters)
        if config.restricted and request.principal:
            # G2: a restricted base answers only with chunks this principal is
            # allowed — their `allowed_principals` metadata lists them. A chunk
            # with no list is not shown: restriction fails closed.
            effective_filters["allowed_principals"] = request.principal
        effective_threshold = request.threshold
        alpha = options.get("alpha")
        effective_alpha = float(alpha) if isinstance(alpha, (int, float)) else config.alpha
        effective_radius = as_radius(options.get("neighbor_radius"), config.neighbor_radius)
        explain = bool(options.get("explain", False))
        # B3: what ran short of what was asked, in the order it happened. Never
        # silent — the agent tool and the playground both show it.
        degraded: list[str] = []
        if config.attached is not None:
            # ADR D3: an attached collection is searched by meaning only (no
            # keyword scoring over someone else's payload yet), and it has no
            # passage order to pull neighbours along.
            if effective_mode != "dense":
                # Its own tag: the store may well score keywords; it is the
                # attached collection that is searched by meaning only, and the
                # notice has to say which.
                degraded.append("attached:dense-only")
            effective_mode = "dense"
            effective_radius = 0

        # P5.2: re-ranking on means fetching a candidate pool rather than the
        # answer. `rerank=None` inherits the KB's setting, which is off unless a
        # profile was configured — so an untouched KB retrieves exactly as it did
        # (BC1).
        rerank = options.get("rerank")
        wants_rerank = config.rerank_profile != "" if rerank is None else bool(rerank)
        rerank_profile: dict[str, Any] | None = None
        if wants_rerank and config.rerank_profile:
            rerank_profile = await self._models.resolve_profile(workspace_id, config.rerank_profile)
        reranker = self._reranker(rerank_profile) if wants_rerank else None
        fetch_k = _overfetch(effective_k) if reranker is not None else effective_k

        adapter = await self._adapter(workspace_id)
        # 2.2: the active generation's collection, not necessarily the KB id.
        key = config.index_key or kb_id
        embedding: list[float] | None = None
        if effective_mode != "keyword":
            try:
                embedding = await self._budget.run(
                    lambda: self._embed_query(
                        workspace_id, config.embed_profile, query, indexed_with=config.embed_model
                    )
                )
            except Exception as error:
                if not is_transient(error):
                    raise
                # The embedder is down. A store that scores keywords itself can
                # still answer, worse but honestly labelled; one that cannot has
                # nothing to search with.
                if config.attached is not None or not adapter.capabilities.native_keyword:
                    raise StoreUnavailableError(
                        f"embedding model {config.embed_profile or '(workspace default)'}",
                        "unreachable, and this store cannot search by keyword alone",
                    ) from error
                logger.warning("embedding unavailable for kb %s; keyword only", kb_id)
                effective_mode = "keyword"
                degraded.append("embed_unavailable:keyword")
        scored = await guarded(
            self._breakers,
            self._budget,
            workspace_id=workspace_id,
            key=self._store_key(),
            target=self._store_target(),
            call=lambda: (
                self._search_attached(
                    adapter, workspace_id, embedding, fetch_k, effective_filters or None
                )
                if config.attached is not None
                else self._dispatch(
                    adapter,
                    workspace_id,
                    key,
                    query,
                    k=fetch_k,
                    mode=effective_mode,
                    embedding=embedding,
                    filters=effective_filters or None,
                    alpha=effective_alpha,
                    metric=config.distance_metric,
                    explain=explain,
                )
            ),
        )

        # Order matters and is the whole of D-K15's integration note: over-fetch
        # → rerank → cut to k → expand context → apply the floor.
        #
        # Re-ranking *before* the floor because the floor is calibrated against
        # fusion scores, and a re-ranker's scores are on a different scale
        # entirely (0-10 for the LLM one) — applying a 0.02 RRF floor to those
        # would either drop everything or nothing. Context expands after the cut
        # so neighbours are pulled around the hits the caller actually gets.
        reranked = False
        if reranker is not None and scored:
            scored, reranked, rerank_failed = await self._rerank(
                reranker,
                workspace_id,
                kb_id,
                query,
                scored,
                top_n=config.rerank_top_n or effective_k,
                profile=rerank_profile,
            )
            if rerank_failed:
                degraded.append("rerank_unavailable")
        if not reranked:
            scored = scored[:effective_k]
        floor: list[StageTrace] = []
        if effective_threshold is not None:
            before = len(scored)
            scored = [s for s in scored if s.score >= effective_threshold]
            # 4.5: what the floor took, so the playground can say "the floor
            # removed 4" instead of leaving an empty result to guesswork.
            floor.append(
                StageTrace(
                    name="threshold",
                    input_count=before,
                    output_count=len(scored),
                    detail={"min": effective_threshold},
                )
            )

        # After the score floor, deliberately: context is expanded around the
        # hits the caller is actually getting. Expanding first would pull
        # neighbours around chunks that are then thrown away.
        seen = {s.chunk.id for s in scored}
        try:
            context = await self._budget.run(
                lambda: self._neighbors(adapter, workspace_id, key, scored, effective_radius, seen),
                retries=0,
            )
        except Exception as error:
            if not is_transient(error):
                raise
            # The hits are already in hand; losing their surroundings makes the
            # answer thinner, not wrong.
            context = {}
            degraded.append("context_unavailable")

        titles = (
            # ADR D3: an attached collection keeps no document rows; its
            # mapping put the title (or link) on each hit.
            {
                s.chunk.document_id: str(
                    s.chunk.metadata.get("title") or s.chunk.metadata.get("uri") or ""
                )
                for s in scored
            }
            if config.attached is not None
            else await self._document_titles(
                workspace_id,
                kb_id,
                {s.chunk.document_id for s in scored}
                | {chunk.document_id for group in context.values() for chunk in group},
            )
        )
        # Each hit is followed by its own context, rather than every hit and
        # then every neighbour: the point of a context chunk is that it sits
        # beside a particular result, and a flat appendix loses which one.
        chunks: list[RetrievedChunk] = []
        for hit in scored:
            chunks.append(_to_retrieved(hit, titles))
            chunks.extend(_as_context(chunk, titles) for chunk in context.get(hit.chunk.id, []))
        return RetrievalPayload(
            chunks=chunks,
            # Rank order, post-threshold, context included. The groundedness
            # guardrail judges against this set, so it has to be everything the
            # model was shown — a context chunk is text the model read, and
            # omitting it would make grounded answers look ungrounded (D-K4).
            chunk_ids=[chunk.id for chunk in chunks],
            used=RetrievalUsed(
                mode=effective_mode,
                k=effective_k,
                alpha=effective_alpha,
                distance_metric=config.distance_metric,
                embed_profile=config.embed_profile,
                vector_store=config.vector_store,
                neighbor_radius=effective_radius,
                reranked=reranked,
                stages=floor,
                # P8.2 (D-K12): read from the adapter's declared capabilities,
                # never from its name, so it holds for adapters that do not
                # exist yet.
                degraded=(
                    ["dense-only"]
                    if effective_mode == "hybrid" and not adapter.capabilities.native_keyword
                    else []
                )
                + degraded,
            ),
        )

    def _reranker(self, profile: dict[str, Any] | None) -> Any | None:
        return pick_reranker(self._registry, profile)

    async def _rerank(
        self,
        reranker: Any,
        workspace_id: str,
        kb_id: str,
        query: str,
        scored: list[ScoredChunk],
        *,
        top_n: int,
        profile: dict[str, Any] | None,
    ) -> tuple[list[ScoredChunk], bool, bool]:
        """Second pass, and never a reason for the search to fail.

        A re-ranker exists to improve an ordering that was already usable, so
        every failure path — an unresolvable profile, a provider error, a
        reranker that returned nothing — falls back to the retrieval order. The
        first boolean says whether it reordered, because "re-ranking was on and
        did nothing" and "re-ranking reordered these" look identical in the
        results; the second whether it *failed* (B3), which the result records.

        B2: inside the budget's timeout and never retried — a slow re-ranker is
        the one stage whose answer the search can do without.
        """
        try:
            result = await self._budget.run(
                lambda: reranker.rerank(
                    workspace_id, query, list(scored), top_n=top_n, profile=profile
                ),
                retries=0,
            )
        except Exception:
            logger.warning(
                "re-ranking failed for kb %s; keeping the retrieval order", kb_id, exc_info=True
            )
            return scored[:top_n], False, True
        if not result:
            return scored[:top_n], False, False
        await self._ledger_rerank(workspace_id, kb_id, profile)
        return list(result)[:top_n], True, False

    async def _ledger_rerank(
        self, workspace_id: str, kb_id: str, profile: dict[str, Any] | None
    ) -> None:
        await ledger_rerank(self._engine, workspace_id, kb_id, profile)

    async def _neighbors(
        self,
        adapter: VectorStoreAdapter,
        workspace_id: str,
        kb_id: str,
        scored: list[ScoredChunk],
        radius: int,
        seen: set[str],
    ) -> dict[str, list[Chunk]]:
        """Per hit, the chunks surrounding it — deduped against the hits and
        against context already claimed by an earlier hit.

        Both kinds of overlap are real: two adjacent hits are each other's
        neighbours, and two hits three chunks apart share one. Left alone, the
        same text would appear twice in the answer and be counted twice by the
        groundedness judge. First hit in rank order claims a shared neighbour,
        which keeps the assignment deterministic.

        Sequential rather than gathered: `radius` is at most 2 and `k` at most
        50, so this is a bounded number of small indexed lookups — firing fifty
        concurrent queries at the store to save milliseconds is a good way to
        turn one search into a load spike.
        """
        if radius <= 0 or not scored:
            return {}
        if not isinstance(adapter, NeighborSearchable):
            # A store that cannot enumerate by position gives no context rather
            # than wrong context. Not an error: the KB is still searchable, and
            # failing the search over a missing *optional* capability would be
            # the worse trade.
            return {}
        collected: dict[str, list[Chunk]] = {}
        for hit in scored:
            group: list[Chunk] = []
            for chunk in await adapter.get_neighbors(
                workspace_id, kb_id, hit.chunk.document_id, hit.chunk.ord, radius
            ):
                if chunk.id in seen:
                    continue
                seen.add(chunk.id)
                group.append(chunk)
            if group:
                collected[hit.chunk.id] = group
        return collected

    async def _adapter(self, workspace_id: str) -> VectorStoreAdapter:
        """The KB's store, through its connection (P8.1, D-K12; ADR D1)."""
        config = self._config
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            return await resolve_kb_adapter(
                conn,
                self._registry,
                workspace_id=workspace_id,
                vector_store=config.vector_store,
                connection_id=config.vector_store_connection_id,
            )

    async def _dispatch(
        self,
        adapter: VectorStoreAdapter,
        workspace_id: str,
        kb_id: str,
        query: str,
        *,
        k: int,
        mode: str,
        embedding: list[float] | None,
        filters: dict[str, Any] | None,
        alpha: float | None,
        metric: str,
        explain: bool,
    ) -> list[ScoredChunk]:
        if mode == "keyword" or embedding is None:
            # No embedding call at all: keyword-only search must not cost a
            # round trip to an embedding provider, nor fail when one is absent.
            return await adapter.keyword_search(workspace_id, kb_id, query, k, filters)
        if mode == "dense":
            return await adapter.dense_search(
                workspace_id, kb_id, embedding, k, filters, metric=metric
            )
        return await adapter.hybrid_search(
            workspace_id,
            kb_id,
            query,
            embedding,
            k,
            filters,
            alpha=alpha,
            explain=explain,
            metric=metric,
        )

    async def _search_attached(
        self,
        adapter: Any,
        workspace_id: str,
        embedding: list[float] | None,
        k: int,
        filters: dict[str, Any] | None,
    ) -> list[ScoredChunk]:
        """ADR D3: the attached collection, read through its mapping."""
        assert self._config.attached is not None
        if not isinstance(adapter, AttachableCollections):
            raise StoreUnavailableError(
                f"vector store {self._config.vector_store!r}",
                "can no longer read an attached collection",
            )
        collection, mapping = self._config.attached
        return await adapter.search_attached(
            workspace_id, collection, list(embedding or []), k, mapping, filters=filters
        )

    async def _embed_query(
        self, workspace_id: str, embed_profile: str, query: str, *, indexed_with: str = ""
    ) -> list[float]:
        from tamtree_ai.embeddings import embed_texts

        profile = (
            await self._models.resolve_profile(workspace_id, embed_profile)
            if embed_profile
            else await self._models.resolve_builtin(workspace_id, "embedding")
        )
        if profile is None:
            raise RuntimeError(
                f"embedding profile {embed_profile!r} not found"
                if embed_profile
                else "no embedding model configured — add one to the Embedding collection"
            )
        _guard_query_model(indexed_with, profile)
        # P5.1: the registry is what makes a *registered* embedding provider
        # reachable (D-G7). Without it the in-process branch inside `embed_texts`
        # is dead code in production, and — worse for retrieval — a KB indexed by
        # an in-process provider would have its queries embedded by a different
        # route than its chunks. Both sides must resolve the same way.
        # B2: LiteLLM is told the budget's timeout and not to retry — the budget
        # owns retries, and two retry loops stacked multiply the wait.
        batch = await embed_texts(
            profile,
            [query],
            registry=self._registry,
            timeout=self._budget.timeout_s,
            num_retries=0,
        )
        return batch.vectors[0]

    async def iter_chunks(self, workspace_id: str, kb_id: str) -> AsyncIterator[Chunk] | None:
        """Every chunk of the KB from its store, streamed (G1's golden-set
        sampler), or `None` when the store cannot enumerate them."""
        adapter = await self._adapter(workspace_id)
        if not isinstance(adapter, ChunkIterable):
            return None
        return adapter.iter_chunks(workspace_id, self._config.index_key or kb_id)

    async def read_all(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        max_tokens: int,
        count: Callable[[str], int],
    ) -> list[RetrievedChunk] | None:
        """Every chunk of the KB in document order (D4, `full_context`), or
        `None` when the store cannot enumerate them (`ChunkIterable`) or they
        pass `max_tokens` — the read stops there rather than holding a corpus
        that was never going to be sent. Behind the store's breaker and budget
        like any search."""
        adapter = await self._adapter(workspace_id)
        if not isinstance(adapter, ChunkIterable):
            return None

        async def read() -> list[Chunk] | None:
            chunks: list[Chunk] = []
            used = 0
            async for chunk in adapter.iter_chunks(workspace_id, self._config.index_key or kb_id):
                used += count(chunk.text)
                if used > max_tokens:
                    return None
                chunks.append(chunk)
            return chunks

        chunks = await guarded(
            self._breakers,
            self._budget,
            workspace_id=workspace_id,
            key=self._store_key(),
            target=self._store_target(),
            call=read,
        )
        if chunks is None:
            return None
        titles = await self._document_titles(
            workspace_id, kb_id, {chunk.document_id for chunk in chunks}
        )
        return [_to_retrieved(ScoredChunk(chunk=chunk, score=0.0), titles) for chunk in chunks]

    def _store_key(self) -> str:
        """The breaker key: the connection, so KBs sharing one share a circuit."""
        return f"connection:{self._config.vector_store_connection_id or self._config.vector_store}"

    def _store_target(self) -> str:
        """What a `StoreUnavailableError` names."""
        return f"{self._config.vector_store} connection {self._config.vector_store_connection_id}"

    async def _document_titles(
        self, workspace_id: str, kb_id: str, document_ids: set[str]
    ) -> dict[str, str]:
        """Display names for the documents behind the hits.

        The document's `title` since P3.3, falling back to the uri (a filename
        for an upload, a URL for a fetched page). The fallback lives here rather
        than in the column so `title = ''` keeps meaning "nothing extracted yet"
        and a later reingest can still fill it in.

        Scoped by kb_id as well as workspace so a forged document id cannot name
        a row in another KB (BC3).
        """
        if not document_ids or self._config.attached is not None:
            return {}
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, uri, title FROM kb_documents"
                        " WHERE kb_id = :kb AND workspace_id = :ws AND id = ANY(:ids)"
                    ),
                    {"kb": kb_id, "ws": workspace_id, "ids": list(document_ids)},
                )
            ).all()
        return {str(row.id): str(row.title or "") or str(row.uri or "") for row in rows}


def pick_reranker(registry: PluginRegistry, profile: dict[str, Any] | None) -> Any | None:
    """The re-ranker to use, by registry lookup (D-K5: there is no
    `resolve_reranker` helper, so this is the lookup).

    Chosen from the profile's **modality**, not from whether one exists.
    The KB's re-ranking setting deliberately accepts a chat profile — that
    is the fallback tier, and most workspaces have never set up a dedicated
    re-ranking model — so keying on presence would hand a chat model to the
    rerank-endpoint implementation, which would call `arerank` against a
    provider that has no such endpoint and fail every time.

    Either implementation may be absent (a deployment can ship without
    `packages/ai`), and absence means no re-ranking rather than a failed
    search: the results without it were already correct.
    """
    rerankers = registry.rerankers()
    wanted = "litellm" if (profile or {}).get("modality") == "rerank" else "llm"
    return rerankers.get(wanted) or rerankers.get("llm")


async def ledger_rerank(
    engine: AsyncEngine, workspace_id: str, kb_id: str, profile: dict[str, Any] | None
) -> None:
    """One `usage_ledger` row per re-ranked search (BC's cost rule).

    Tokens are **not** fabricated. `arerank` reports no token usage and the
    chat fallback's usage is not threaded back through the Protocol, so what
    is recorded is that the call happened, priced at zero — which is the same
    rule P3.4 set for zero-token embeddings: ledger what was actually bought,
    never a guess. A row with a provider and no tokens is honest; a row with
    an invented token count is not.

    `run_id` is NULL (0075) and `node_id` is `kb-rerank:{kb_id}`, so repeated
    searches of one KB collapse into one row rather than one per query —
    deliberate: this is an activity marker, not a per-call meter.
    """
    if profile is None:
        return
    try:
        async with engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            await conn.execute(
                text(
                    "INSERT INTO usage_ledger (workspace_id, run_id, node_id,"
                    " provider, model, tokens_in, tokens_out, cost_usd)"
                    " SELECT :ws, NULL, :node_id, :provider, :model, 0, 0, 0"
                    " WHERE NOT EXISTS (SELECT 1 FROM usage_ledger"
                    " WHERE run_id IS NULL AND node_id = :node_id AND workspace_id = :ws)"
                ),
                {
                    "ws": workspace_id,
                    "node_id": f"kb-rerank:{kb_id}",
                    "provider": str(profile.get("provider") or ""),
                    "model": str(profile.get("model") or ""),
                },
            )
    except Exception:
        logger.warning("could not ledger rerank spend for kb %s", kb_id, exc_info=True)
        record_soft_failure("money.rerank_spend")  # R8


def _to_retrieved(scored: ScoredChunk, titles: dict[str, str]) -> RetrievedChunk:
    debug = scored.debug or {}
    return RetrievedChunk(
        id=scored.chunk.id,
        document_id=scored.chunk.document_id,
        document_title=titles.get(scored.chunk.document_id, ""),
        ord=scored.chunk.ord,
        text=scored.chunk.text,
        score=scored.score,
        metadata=dict(scored.chunk.metadata),
        dense_rank=_as_rank(debug.get("dense_rank")),
        keyword_rank=_as_rank(debug.get("keyword_rank")),
    )


def _as_context(chunk: Chunk, titles: dict[str, str]) -> RetrievedChunk:
    """A neighbour, flattened into the same shape as a hit.

    Same shape on purpose — a caller that ignores `is_context` gets the
    surrounding text as ordinary chunks, which is exactly what an LLM prompt
    wants. Only a UI drawing a match percentage needs to know the difference,
    and `score=0.0` here is a placeholder for "never ranked", never a bad score.
    """
    return RetrievedChunk(
        id=chunk.id,
        document_id=chunk.document_id,
        document_title=titles.get(chunk.document_id, ""),
        ord=chunk.ord,
        text=chunk.text,
        score=0.0,
        metadata=dict(chunk.metadata),
        is_context=True,
    )


def as_radius(call_value: object, kb_default: object) -> int:
    """The effective neighbour radius, clamped to [0, 2].

    Clamped rather than rejected, like `k`: an out-of-range radius is a caller
    asking for more context than the design offers, and failing the search over
    it teaches nothing the clamp does not. Non-numeric falls through to the KB's
    own setting and then to 0 — no expansion, which is the pre-P3.2 behaviour
    and therefore the safe end of the range.
    """
    for candidate in (call_value, kb_default):
        if isinstance(candidate, bool) or not isinstance(candidate, (int, float, str)):
            continue
        try:
            return min(max(int(candidate), 0), MAX_NEIGHBOR_RADIUS)
        except (TypeError, ValueError):
            continue
    return 0


def _as_rank(value: object) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None
