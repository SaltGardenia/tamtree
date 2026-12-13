"""§17.5 Vector store adapter — tenant isolation is unbypassable by construction.

Every method takes `workspace_id` and `kb_id`; an adapter that ignores them
fails the contract-test tenant-leakage suite. `VectorStoreAdapterBase`
provides the hybrid fallback: dense + keyword fused with RRF (k=60) when
`capabilities.native_hybrid` is False.

Retrieval tuning (D-K1/D-K2) rides on three additive params, all defaulted so a
pre-existing adapter and a pre-existing KB behave exactly as before (BC1/BC4):
`hybrid_search(alpha=...)` weights the lexical/neural balance, `explain=True`
asks for per-list ranks in `ScoredChunk.debug`, and `dense_search(metric=...)`
names the distance metric the KB chose.
"""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Sequence
from typing import Any, ClassVar, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from tamtree_plugin_sdk.knowledge_provider import KnowledgeProviderError

RRF_K = 60

#: The distance metrics a KB may choose (D-K2). An adapter honours what it can
#: and documents the rest; `cosine` is the default every store supports.
DISTANCE_METRICS: tuple[str, ...] = ("cosine", "dot", "l2")
DEFAULT_DISTANCE_METRIC = "cosine"


class Chunk(BaseModel):
    id: str
    document_id: str
    ord: int
    text: str
    embedding: list[float] | None
    metadata: dict[str, Any] = Field(default_factory=dict)


class ScoredChunk(BaseModel):
    chunk: Chunk
    score: float
    #: Set only when a search was asked to `explain` itself: for a hybrid
    #: search, `{"dense_rank": int | None, "keyword_rank": int | None}` — the
    #: chunk's position in each candidate list before fusion, `None` where that
    #: list did not match it at all. Diagnostic; never part of the ranking.
    debug: dict[str, Any] | None = None


class AdapterCapabilities(BaseModel):
    native_hybrid: bool = False
    native_keyword: bool = False
    #: True when the store binds its distance metric at collection-creation
    #: time and cannot change it in place. Core reads this — never a store
    #: name — to decide whether changing a populated KB's metric needs a
    #: reindex first (D-K2).
    fixed_metric: bool = False


class StoreProbe(BaseModel):
    """What a vector store's connection probe found (2.16.0, knowledge indexing
    3.3). Returned, as a dict, by an adapter that declares `supports_probe`.

    "Connected." from a `GET /` said only that something answered. A probe
    answers the questions that decide whether a knowledge base can live there:
    could it be reached, did it accept the credential, and could Tamtree do
    the whole job — create a collection, write, search, delete — on a
    temporary one that is removed again. Then what it can hold: the widest
    vectors, the distance metrics, and whether keyword and hybrid search are
    native. `ok` is the verdict; the rest is why.
    """

    ok: bool
    detail: str = ""
    reachable: bool = False
    #: `None` when the store asks for no credential.
    authenticated: bool | None = None
    version: str | None = None
    #: The create → write → search → delete round trip, `None` if not reached.
    round_trip: bool | None = None
    max_dims: int | None = None
    #: In `DISTANCE_METRICS`' vocabulary.
    metrics: list[str] = Field(default_factory=list)
    #: `scored` ranks by relevance (BM25 or close to it), `filter` only
    #: matches, `none` has no keyword search.
    keyword: Literal["none", "filter", "scored"] = "none"
    hybrid: bool = False


class CollectionWidthError(KnowledgeProviderError):
    """`ensure_collection` found the KB's collection holding vectors of another
    width, and refused to drop it.

    A width change means the KB's embedding model changed. Dropping a populated
    collection to make room for the new width would delete every other
    document's vectors as a side effect of indexing one, so an adapter only ever
    recreates an **empty** collection (2.16.0). The caller that wants the switch
    — a re-index of the whole knowledge base — purges the KB first with
    `delete(workspace_id, kb_id)`, and the next `ensure_collection` then finds it
    empty. Not retryable: the same write fails the same way until someone acts.
    """

    retryable: ClassVar[bool] = False

    def __init__(self, target: str, *, stored_dim: int, requested_dim: int) -> None:
        self.target = target
        self.stored_dim = stored_dim
        self.requested_dim = requested_dim
        super().__init__(
            f"collection {target!r} holds vectors {stored_dim} wide; refusing to drop it"
            f" for vectors {requested_dim} wide"
        )


class CollectionMetricError(KnowledgeProviderError):
    """`CollectionLifecycle.create` found the collection already there with
    another distance metric (2.17.0). A store binds its metric at creation, so
    the only way to change it is a new collection: a new index generation.
    Not retryable."""

    retryable: ClassVar[bool] = False

    def __init__(self, target: str, *, stored_metric: str, requested_metric: str) -> None:
        self.target = target
        self.stored_metric = stored_metric
        self.requested_metric = requested_metric
        super().__init__(
            f"collection {target!r} uses the {stored_metric} metric, not {requested_metric}"
        )


class CollectionInfo(BaseModel):
    """What `CollectionLifecycle.describe` found (2.17.0).

    `metric` is in `DISTANCE_METRICS`' vocabulary, `None` when the store keeps
    a distance the platform has no name for. `fields` names the payload fields
    the store indexes, for the attach-an-existing-collection flow to map."""

    dim: int
    metric: str | None = None
    count: int = 0
    fields: list[str] = Field(default_factory=list)
    #: 2.18.0: the collection's named vectors, empty when it has one unnamed
    #: vector. An attached KB picks one.
    vectors: list[str] = Field(default_factory=list)


class AttachedMapping(BaseModel):
    """How an existing collection's points read as passages (2.18.0, ADR D3).

    A collection Tamtree did not make has its own payload shape. This names
    the fields that hold what a passage needs; everything else is left out.
    `id_field` groups points into documents (citations, the chunk browser);
    empty uses the point's own id."""

    #: The vector to search, empty for the collection's one unnamed vector.
    vector: str = ""
    text_field: str
    id_field: str = ""
    title_field: str = ""
    uri_field: str = ""
    #: Payload fields kept as the passage's metadata (filters, citations).
    metadata_fields: list[str] = Field(default_factory=list)


@runtime_checkable
class VectorStoreAdapter(Protocol):
    capabilities: AdapterCapabilities

    #: Create the KB's collection at `dim`, or leave it if it already has that
    #: width. A collection of another width is never dropped — raise
    #: `CollectionWidthError` (2.16.0). Since 2.17.0 not even an empty one:
    #: core drops a collection it means to replace through `CollectionLifecycle`.
    #: An adapter written for 2.16.0 that still recreates an empty one keeps
    #: working, because core only asks for another width on an empty collection.
    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None: ...

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None: ...

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None: ...

    async def dense_search(
        self,
        workspace_id: str,
        kb_id: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        metric: str = DEFAULT_DISTANCE_METRIC,
    ) -> list[ScoredChunk]: ...

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]: ...

    async def hybrid_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        alpha: float | None = None,
        explain: bool = False,
        metric: str = DEFAULT_DISTANCE_METRIC,
    ) -> list[ScoredChunk]: ...


@runtime_checkable
class NeighborSearchable(Protocol):
    """Optional capability: fetch chunks by position within a document (D-K4).

    **Deliberately a second Protocol rather than a member of
    `VectorStoreAdapter`.** That Protocol is `runtime_checkable` and the registry
    refuses anything that does not satisfy it, so a new member is not additive at
    all — it would reject every already-installed adapter at boot, which is the
    trap BC4 exists to prevent. (Verified rather than assumed: adding it there
    first made four registry tests fail with "missing: get_neighbors".)

    So neighbour expansion is asked for with `isinstance(adapter,
    NeighborSearchable)`, and an adapter without it degrades to no surrounding
    context — the same shape as `native_keyword=False` degrading hybrid search
    to dense-only.

    **`VectorStoreAdapterBase` deliberately supplies no default.** A stub
    returning `[]` on the base would make every subclass satisfy this Protocol
    structurally, so `isinstance` could no longer tell an adapter that
    implements expansion from one that merely inherited a shrug — the check
    would pass for everyone and the capability would mean nothing. Without the
    stub the answer is honest, and an adapter opts in by writing the method.
    (Also found by running it: with the stub in place, the generated-scaffold
    adapter and the in-memory contract fake both claimed the capability and then
    returned nothing for it.)
    """

    async def get_neighbors(
        self,
        workspace_id: str,
        kb_id: str,
        document_id: str,
        ord: int,
        radius: int,
    ) -> list[Chunk]:
        """Chunks in `[ord-radius, ord+radius]` of the same document, **excluding
        `ord` itself** (the caller already has it), in position order.

        Embeddings may be omitted — a neighbour is fetched to be read, not to be
        compared. `radius <= 0` returns nothing.
        """
        ...


@runtime_checkable
class ChunkFetchable(Protocol):
    """Optional capability: fetch chunks by id (D-K13, P10.2).

    Graph expansion traverses `kb_chunk_entities`, which are core Postgres rows,
    and comes back holding **chunk ids** — but the chunk *bodies* belong to
    whichever store the knowledge base uses, and `VectorStoreAdapter` has no way
    to ask for one by id. Retrieval by id is not search: there is no query and no
    ranking, so none of the three search methods can express it.

    A third optional Protocol rather than a member of `VectorStoreAdapter`, for
    exactly the reason `NeighborSearchable` records: that Protocol is
    `runtime_checkable` and the registry refuses anything failing it, so a new
    member rejects every installed adapter at boot instead of being additive.

    An adapter without it degrades to no graph expansion — the same posture
    `NeighborSearchable` takes for surrounding context, and the same reasoning: a
    knowledge base whose store cannot do this is still perfectly searchable, and
    failing the search over a missing *optional* capability is the worse trade.

    **`VectorStoreAdapterBase` supplies no default**, so `isinstance` keeps
    telling an adapter that implements this from one that inherited a shrug.
    """

    async def get_chunks(
        self, workspace_id: str, kb_id: str, chunk_ids: Sequence[str]
    ) -> list["Chunk"]:
        """The named chunks of this KB, in any order, silently dropping ids that
        do not exist or belong elsewhere.

        Dropping rather than raising because the caller's ids come from a graph
        built at index time: a chunk deleted since is a stale edge, not a bad
        request. Embeddings may be omitted — these are fetched to be read.
        """
        ...


@runtime_checkable
class DocumentPrunable(Protocol):
    """Optional capability (2.16.0): delete a document's chunks *except* the
    ones just written (knowledge indexing 1.7).

    Re-indexing a document used to delete all its chunks and then upsert the
    new ones, which left a window — the whole embed-and-upsert of a large
    document — in which a search found nothing from it, and left nothing at all
    when the upsert failed. With this, core upserts first and then prunes, so
    the old version answers until the new one is in place, and a failed upsert
    leaves the old one.

    The chunks to keep are named by id rather than the old ones listed: core
    does not know the ids an earlier write used (they were random before chunk
    ids became deterministic), and must not keep a copy of them (ADR 0032).

    A separate Protocol for the reason `NeighborSearchable` records. An adapter
    without it keeps delete-then-upsert.
    """

    async def delete_document_except(
        self, workspace_id: str, kb_id: str, document_id: str, keep_chunk_ids: Sequence[str]
    ) -> None:
        """Delete every chunk of `document_id` in this KB whose id is not in
        `keep_chunk_ids`. Other documents are untouched."""
        ...


@runtime_checkable
class ChunkIterable(Protocol):
    """Optional capability: read back every chunk of a KB, or of one document (2.14.0).

    knowledge-plugins A4 (ADR D1): chunk text lives only in the store, so the
    features that need *all* of a KB's text — `full_context` (CAG) mode, which
    hands the whole corpus to the model, and the eval golden-set helper, which
    samples chunks to write questions about — read it from here rather than
    from a table Tamtree no longer keeps.

    Optional for the reason `NeighborSearchable` records, and with no default on
    `VectorStoreAdapterBase` for the same reason: `isinstance` must keep telling
    a store that can enumerate from one that inherited a shrug. A KB whose store
    lacks it shows those two features as unavailable.
    """

    def iter_chunks(
        self, workspace_id: str, kb_id: str, *, document_id: str | None = None
    ) -> AsyncIterator["Chunk"]:
        """Every chunk of the KB (or of `document_id`), with its text and
        metadata, in `(document_id, ord)` order. Embeddings may be omitted —
        these are read to be read. Streams, so a large KB is never held whole."""
        ...


@runtime_checkable
class CollectionLifecycle(Protocol):
    """Optional capability (2.17.0): manage a collection as a whole.

    A knowledge base's index is versioned (index generations, ADR "build new,
    then swap"). Core addresses a generation by passing an opaque **index key**
    in the `kb_id` slot of every call — the KB's id for its first generation,
    `{kb_id}-g{n}` after — so search, upsert and delete need no change. What
    they cannot express is building a collection at a chosen width *and
    metric*, and removing one, which is what a rebuild does. This is that.

    Every method still takes `workspace_id` first: the tenancy namespace is
    unchanged, and a key that belongs to another workspace addresses a
    collection that does not exist.

    Optional for the reason `NeighborSearchable` records. Without it core
    keeps `ensure_collection`, never builds a second generation in the store,
    and refuses a rebuild rather than rebuilding in place.
    """

    async def create(self, workspace_id: str, key: str, dim: int, metric: str) -> None:
        """Create the collection at `dim` with `metric` (in `DISTANCE_METRICS`).

        Idempotent: if it exists with the same width and metric, that is
        success, and two callers racing to create it both succeed. If it exists
        with another width raise `CollectionWidthError`, with another metric
        `CollectionMetricError`; never drop it."""
        ...

    async def drop(self, workspace_id: str, key: str) -> None:
        """Remove the collection and everything in it. A missing one is a no-op."""
        ...

    async def count(self, workspace_id: str, key: str) -> int:
        """How many chunks the collection holds; 0 when it does not exist."""
        ...

    async def describe(self, workspace_id: str, key: str) -> CollectionInfo | None:
        """The collection's width, metric, count and indexed fields, or `None`
        when it does not exist."""
        ...


def attached_chunk(
    point_id: str, payload: dict[str, Any], mapping: AttachedMapping
) -> Chunk | None:
    """One point of an attached collection read through `mapping` (2.18.0,
    ADR D3), or `None` when it holds no text. Shared by every adapter, so a
    mapping reads the same in every store."""
    text_value = payload.get(mapping.text_field)
    if not isinstance(text_value, str) or not text_value.strip():
        return None
    metadata: dict[str, Any] = {
        field: payload[field] for field in mapping.metadata_fields if field in payload
    }
    if mapping.title_field and payload.get(mapping.title_field):
        metadata["title"] = payload[mapping.title_field]
    if mapping.uri_field and payload.get(mapping.uri_field):
        metadata["uri"] = payload[mapping.uri_field]
    document = payload.get(mapping.id_field) if mapping.id_field else None
    return Chunk(
        id=str(point_id),
        document_id=str(document) if document not in (None, "") else str(point_id),
        ord=0,
        text=text_value,
        embedding=None,
        metadata=metadata,
    )


@runtime_checkable
class AttachableCollections(Protocol):
    """Optional capability (2.18.0, ADR D3): read a collection Tamtree did not
    make, through an `AttachedMapping`, without ever writing to it.

    Every other method addresses a KB's own collection by key; these take the
    store's **own collection name**, because an attached collection was named
    by whoever made it. `workspace_id` is kept for tenancy and logging only: a
    connection is already one workspace's, and its credential decides what it
    can see. Nothing here creates, writes or deletes.
    """

    async def list_collections(self, workspace_id: str) -> list[str]:
        """The collections this connection can see, by name, for a picker."""
        ...

    async def describe_collection(self, workspace_id: str, name: str) -> CollectionInfo | None:
        """The named collection's width, metric, count, named vectors, and the
        payload fields seen on a sample of its points; `None` if it does not
        exist."""
        ...

    async def search_attached(
        self,
        workspace_id: str,
        name: str,
        query_vector: list[float],
        k: int,
        mapping: AttachedMapping,
        *,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """Dense search of the named collection. Each hit is a `Chunk` read
        through `mapping`: `id` the point id, `text` from `text_field`,
        `document_id` from `id_field` (else the point id), `ord` 0, and the
        mapped metadata plus `title`/`uri` when mapped. A point with no text is
        skipped. `filters` match mapped metadata fields exactly."""
        ...


@runtime_checkable
class AttachedScrollable(Protocol):
    """Optional (2.18.0): page through an attached collection's points, for
    the chunk browser. Without it the browser says the store cannot list."""

    async def scroll_attached(
        self,
        workspace_id: str,
        name: str,
        mapping: AttachedMapping,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[Chunk], str | None]:
        """Up to `limit` points read through `mapping`, and the cursor for the
        next page (`None` at the end)."""
        ...


@runtime_checkable
class ConnectionConfigurable(Protocol):
    """Optional capability: build a per-connection instance of this adapter (D-K12).

    A registered adapter is one object built at boot. That is right for the
    built-in store, which has exactly one configuration, and wrong for a
    bring-your-own store, where each workspace has its own endpoint, credential
    and index. This is how an adapter says "I can be configured per connection"
    and hands back an instance bound to one.

    **A second Protocol rather than a member of `VectorStoreAdapter`**, for the
    reason `NeighborSearchable` is: that Protocol is `runtime_checkable` and the
    registry refuses anything failing it, so a new member would reject every
    installed adapter at boot rather than being additive. Asked for with
    `isinstance`; an adapter without it simply cannot back a connection, and the
    API says so at write time instead of failing at search time.

    `credential` is the decrypted §7 secret, or `{}` where the connection binds
    none — a local container on a trusted network is a real deployment. `params`
    has already been validated against this adapter's own `manifest.params`, so
    an implementation may read its declared keys without re-checking them.
    """

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> "VectorStoreAdapter":
        """An adapter bound to one connection's configuration.

        Returns a *new* instance rather than mutating: one process serves every
        workspace on the instance, and an adapter that reconfigured itself in
        place would answer the wrong endpoint for whichever request lost the
        race. Cheap by contract — this runs per ingest and per search, so a
        client with a connection pool belongs behind a cache keyed on the
        params, not rebuilt here.
        """
        ...


def rrf_fuse(
    rankings: list[list[ScoredChunk]],
    *,
    k: int = RRF_K,
    top_k: int | None = None,
    weights: Sequence[float] | None = None,
) -> list[ScoredChunk]:
    """Reciprocal-rank fusion: score(c) = Σ over rankings w_i/(k + rank_c), rank starting at 1.

    `weights` gives one weight per ranked list, defaulting to 1.0 each — the
    unweighted fusion this function has always computed. Weighting is how D-K1
    expresses the lexical↔neural balance without touching the underlying
    scores, which live on incomparable scales.

    Note that a *uniform* weight is ranking-identical to no weight at all: it
    scales every fused score by the same factor and so preserves order exactly.
    That is what makes alpha=0.5 a safe default for pre-existing KBs (BC1).

    Ties break deterministically on chunk id.
    """
    if weights is not None and len(weights) != len(rankings):
        raise ValueError(f"weights has {len(weights)} entries for {len(rankings)} rankings")
    scores: dict[str, float] = {}
    chunks: dict[str, Chunk] = {}
    for index, ranking in enumerate(rankings):
        weight = 1.0 if weights is None else float(weights[index])
        for rank, scored in enumerate(ranking, start=1):
            scores[scored.chunk.id] = scores.get(scored.chunk.id, 0.0) + weight / (k + rank)
            chunks.setdefault(scored.chunk.id, scored.chunk)
    fused = [ScoredChunk(chunk=chunks[cid], score=score) for cid, score in scores.items()]
    fused.sort(key=lambda s: (-s.score, s.chunk.id))
    return fused if top_k is None else fused[:top_k]


class VectorStoreAdapterBase(ABC):
    """Base class adapters may extend; supplies the RRF hybrid fallback."""

    capabilities: AdapterCapabilities = AdapterCapabilities()

    @abstractmethod
    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None: ...

    @abstractmethod
    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None: ...

    @abstractmethod
    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None: ...

    @abstractmethod
    async def dense_search(
        self,
        workspace_id: str,
        kb_id: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        metric: str = DEFAULT_DISTANCE_METRIC,
    ) -> list[ScoredChunk]:
        """Nearest neighbours by `metric` (D-K2).

        An adapter honours the metrics it can and ignores the rest — a store
        that binds its metric at collection creation declares
        `capabilities.fixed_metric` and treats this argument as advisory, which
        keeps it conformant. Scores are always "higher is better" whatever the
        metric, so callers can threshold uniformly.
        """

    @abstractmethod
    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]: ...

    async def hybrid_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        alpha: float | None = None,
        explain: bool = False,
        metric: str = DEFAULT_DISTANCE_METRIC,
    ) -> list[ScoredChunk]:
        """Weighted RRF over the two candidate lists (D-K1).

        `alpha` is the neural weight in [0, 1]: the dense list is weighted
        `alpha` and the keyword list `1 - alpha`. `None` means "unweighted",
        which fuses exactly as this method always has.
        """
        if self.capabilities.native_hybrid:
            raise NotImplementedError(
                "adapter declares native_hybrid=True; it must override hybrid_search()"
            )
        dense = await self.dense_search(workspace_id, kb_id, embedding, k, filters, metric=metric)
        # P8.2 (D-K12) asked for hybrid to *degrade to dense-only* here when
        # `native_keyword` is False — skipping the keyword call rather than
        # fusing it. It is deliberately not implemented, and the conformance
        # suite is why: `native_keyword=False` means "no lexical **scoring**",
        # not "no keyword capability at all", and at least one shipped adapter
        # returns real filter-grade matches under that flag. Skipping the call
        # discarded a signal that was ranking results, which
        # `test_alpha_extremes_match_single_mode_orderings` caught immediately —
        # a BC1 break disguised as a capability check. The degradation is
        # surfaced instead (`RetrievalResult.used.degraded == "dense-only"`), so
        # a user learns their hybrid search is meaning-weighted without the
        # platform silently throwing away results to prove it.
        keyword = await self.keyword_search(workspace_id, kb_id, query, k, filters)
        # Ranking order is unchanged from before alpha existed ([dense, keyword]),
        # so the weights are given in that same order: alpha for dense,
        # 1-alpha for keyword.
        weights = None if alpha is None else [alpha, 1.0 - alpha]
        fused = rrf_fuse([dense, keyword], top_k=k, weights=weights)
        if explain:
            _attach_ranks(fused, keyword=keyword, dense=dense)
        return fused


def _attach_ranks(
    fused: list[ScoredChunk], *, keyword: list[ScoredChunk], dense: list[ScoredChunk]
) -> None:
    """Populate `ScoredChunk.debug` with each chunk's pre-fusion rank per list.

    Ranks are 1-based, and a chunk absent from a list gets `None` there rather
    than a sentinel rank — "no keyword match at all" and "matched last" are
    different facts and the playground renders them differently.
    """
    dense_ranks = {scored.chunk.id: rank for rank, scored in enumerate(dense, start=1)}
    keyword_ranks = {scored.chunk.id: rank for rank, scored in enumerate(keyword, start=1)}
    for scored in fused:
        scored.debug = {
            "dense_rank": dense_ranks.get(scored.chunk.id),
            "keyword_rank": keyword_ranks.get(scored.chunk.id),
        }
