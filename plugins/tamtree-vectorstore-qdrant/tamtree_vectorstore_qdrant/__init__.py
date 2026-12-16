"""Qdrant `VectorStoreAdapter` — the code tier's worked reference.

An external, horizontally-scalable vector store a workspace can point a KB at
instead of the built-in pgvector. It lives in its own distribution rather than in
`packages/server` to prove the contracts are sufficient: everything it
needs — settings, and a place to be discovered — it gets through the SDK and
`registry.host`, and import-linter Rule 7 forbids the core from reaching back.

This is a **move, not a rewrite.** Behaviour is identical to the in-server
version, and the existing `test_vectorstore_conformance.py` parametrization —
including `test_tenant_leakage_impossible` — runs against it with no change to
any assertion. That is the acceptance criterion: if the contracts had been
insufficient, the suite would have needed edits.

**Installed as an extra**, not by default: `pip install tamtree-server[qdrant]`.

**Connection-only**. Every knowledge base names
its own vector-store connection, so there is no instance-wide Qdrant any more:
`register()` adds one unbound adapter whenever `qdrant-client` is installed, and
`for_connection` binds a connection's URL and API key. The old
`TAMTREE_QDRANT_URL` / `TAMTREE_QDRANT_API_KEY` settings are gone.

**Tenant isolation is by construction.** Postgres RLS does not reach an external
store, so isolation is enforced through the collection namespace: every KB lives
in its own collection `tt-{workspace_id}-{kb_id}`. A caller scoped to workspace B
that forges workspace A's `kb_id` addresses `tt-{B}-{kb_A}`, which was never
created, so every read returns `[]` and every write is a no-op — the same
guarantee RLS gives pgvector, expressed as a naming invariant.

**Point ids.** Qdrant point ids must be an unsigned int or a UUID, so each chunk
id maps deterministically to `uuid5(_POINT_NS, chunk.id)`. The original chunk id,
document id, ord, text and metadata all ride in the point payload; searches
reconstruct `Chunk` from the payload, never from the point id.

Capabilities: `native_hybrid=False`, `native_keyword=False`. Hybrid therefore
uses the base class's RRF (k=60) fallback over dense + keyword. Keyword is
**approximate BM25** over the full-text payload index on `text`, which gives
unscored matches only: stop words are dropped from the query; each remaining
term's document frequency comes from a `count` on the index; candidates are
fetched for the rarest terms first, up to `_KEYWORD_CANDIDATES` points; and
the candidates are ranked in Python by BM25 with those frequencies. A chunk
that matches only very common terms past the candidate budget is not seen,
which costs little since BM25 ranks such chunks low anyway. Exact lexical
scoring needs sparse vectors in the collection (a re-index of every existing
knowledge base); callers wanting it today stay on pgvector's tsvector path.
"""

from __future__ import annotations

import asyncio
import math
import re
import time
import uuid
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar, override

from tamtree_plugin_sdk import (
    GROUP_VECTOR_STORES,
    AdapterCapabilities,
    Chunk,
    CredentialRequirement,
    ExtensionManifest,
    ParamField,
    PluginRegistrar,
    ProviderHealth,
    ScoredChunk,
    VectorStoreAdapterBase,
)

if TYPE_CHECKING:
    from qdrant_client import AsyncQdrantClient

__all__ = ["QdrantAdapter", "register"]

PLUGIN_NAME = "tamtree-vectorstore-qdrant"

# Stable namespace for chunk-id -> Qdrant point-id (uuid5) mapping. Fixed for all
# time: changing it would orphan every previously-written point.
_POINT_NS = uuid.UUID("6f9b8d2e-1c3a-5e47-9a10-7d2f4b8c1e30")

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# Words that match nearly every chunk, so they carry no relevance and, OR'd
# into the candidate filter, made almost any chunk a candidate.
_STOP_WORDS = frozenset(
    [
        "a",
        "about",
        "all",
        "also",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "been",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "may",
        "me",
        "more",
        "most",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "out",
        "so",
        "some",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "up",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    ]
)
# Points ranked per keyword search at most, fetched rarest term first.
_KEYWORD_CANDIDATES = 500
# BM25's usual constants.
_BM25_K1 = 1.2
_BM25_B = 0.75


def register(registry: PluginRegistrar) -> None:
    """Register the unbound adapter, or nothing when `qdrant-client` is absent.

    Unbound because a connection supplies the endpoint (`for_connection`); an
    ImportError at boot would be a worse failure than an absent adapter, since
    `qdrant-client` is the extra's dependency and may legitimately be missing.
    """
    try:  # optional extra — absent in the default install
        import qdrant_client  # noqa: F401
    except ImportError:
        return
    registry.register(GROUP_VECTOR_STORES, "qdrant", QdrantAdapter("", None))


def _tokenize(text: str) -> list[str]:
    """WORD-style tokens (lowercased alphanumerics), matching the Qdrant text
    index's tokenizer closely enough to rank the points it returns."""
    return _TOKEN_RE.findall(text.lower())


class QdrantAdapter(VectorStoreAdapterBase):
    """Qdrant adapter — one collection per (workspace, kb)."""

    name = "qdrant"
    # `fixed_metric=True`: `ensure_collection` binds `Distance.COSINE` when the
    # collection is created and Qdrant cannot change it in place, so core refuses
    # a metric change on a populated KB rather than letting the setting drift
    # away from what the store is actually computing.
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=False, fixed_metric=True)
    # What the inventory and the connection form render. `native_keyword`
    # is False and the badge says so — a filter-grade keyword path is not BM25,
    # and a user choosing a store deserves to know that before they index.
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="qdrant",
        display_name="Qdrant",
        description=(
            "External vector store. Dense search is native; keyword is "
            "filter-grade and hybrid fuses the two with RRF in-process."
        ),
        group_label="Bring your own",
        badges=["local hybrid (RRF)", "filter-grade keyword"],
        params=[
            ParamField(
                name="url",
                label="Endpoint",
                type="string",
                required=True,
                description="The Qdrant URL, e.g. http://qdrant:6333 or a Qdrant Cloud cluster.",
            )
        ],
        # Qdrant Cloud needs an API key; a local container on a trusted network
        # does not, which is a real deployment rather than a misconfiguration.
        credentials=[CredentialRequirement(type="api_key", required=False)],
    )

    def __init__(self, url: str, api_key: str | None) -> None:
        self._url = url
        self._api_key = api_key
        self._client_obj: AsyncQdrantClient | None = None

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> QdrantAdapter:
        """An adapter bound to one connection. A new instance, never a
        mutated one: one process serves every workspace."""
        return QdrantAdapter(str(params.get("url") or ""), credential.get("api_key") or None)

    @property
    def _client(self) -> AsyncQdrantClient:
        """Lazily construct the async client (construction does not connect, so
        this is safe to build once per adapter and reuse)."""
        if self._client_obj is None:
            from qdrant_client import AsyncQdrantClient

            self._client_obj = AsyncQdrantClient(url=self._url, api_key=self._api_key)
        return self._client_obj

    async def health(self) -> ProviderHealth:
        """A cheap reachability probe — list collections, search nothing.

        The SDK's `HealthCheckable`, which a vector-store adapter may implement
        as a provider does. A connection with no URL is not healthy, it is unset.
        """
        if not self._url:
            return ProviderHealth(ok=False, detail="no URL configured")
        started = time.monotonic()
        try:
            await self._client.get_collections()
        except Exception as error:
            return ProviderHealth(ok=False, detail=f"{type(error).__name__}: {error}"[:300])
        return ProviderHealth(ok=True, latency_ms=(time.monotonic() - started) * 1000)

    @staticmethod
    def _collection(workspace_id: str, kb_id: str) -> str:
        return f"tt-{workspace_id}-{kb_id}"

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        return str(uuid.uuid5(_POINT_NS, chunk_id))

    @override
    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        """Create the KB's collection (cosine) if missing. A width change only
        happens on a reindex; drop and recreate so the vector size matches."""
        from qdrant_client import models as qm

        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if await client.collection_exists(coll):
            info = await client.get_collection(coll)
            size = getattr(info.config.params.vectors, "size", None)
            if size == dim:
                return
            await client.delete_collection(coll)
        await client.create_collection(
            coll,
            vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE),
        )
        # Full-text index over `text` powers the filter-grade keyword candidate fetch.
        await client.create_payload_index(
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

    @override
    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        from qdrant_client import models as qm

        points = [
            qm.PointStruct(
                id=self._point_id(chunk.id),
                vector=list(chunk.embedding),
                payload={
                    "chunk_id": chunk.id,
                    "document_id": chunk.document_id,
                    "ord": chunk.ord,
                    "text": chunk.text,
                    "metadata": chunk.metadata,
                },
            )
            for chunk in chunks
            if chunk.embedding is not None  # a vector store has nothing to store otherwise
        ]
        if not points:
            return
        coll = self._collection(workspace_id, kb_id)
        client = self._client
        # Missing collection = a (workspace, kb) that was never established for
        # this caller (e.g. a forged kb_id): no-op, never auto-create.
        if not await client.collection_exists(coll):
            return
        # wait=True so a subsequent search in the same request sees the writes.
        await client.upsert(coll, points=points, wait=True)

    @override
    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        from qdrant_client import models as qm

        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if not await client.collection_exists(coll):
            return
        if chunk_ids is not None:
            selector: Any = qm.PointIdsList(points=[self._point_id(cid) for cid in chunk_ids])
        elif document_id is not None:
            selector = qm.FilterSelector(
                filter=qm.Filter(
                    must=[
                        qm.FieldCondition(key="document_id", match=qm.MatchValue(value=document_id))
                    ]
                )
            )
        else:  # neither filter — purge the whole KB (empty filter matches all points)
            selector = qm.FilterSelector(filter=qm.Filter())
        await client.delete(coll, points_selector=selector, wait=True)

    async def get_neighbors(
        self,
        workspace_id: str,
        kb_id: str,
        document_id: str,
        ord: int,
        radius: int,
    ) -> list[Chunk]:
        """The chunks either side of a hit, within one document.

        `scroll` rather than a search: this is a lookup by position, not by
        similarity, so there is no query vector to supply and no score to throw
        away. `document_id` and `ord` are top-level payload fields (written in
        `upsert`), which is what makes the range expressible — they are
        deliberately not inside `metadata`, so the base class's generic
        `filters=` path could never have reached them.
        """
        from qdrant_client import models as qm

        if radius <= 0:
            return []
        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if not await client.collection_exists(coll):
            return []
        points, _ = await client.scroll(
            coll,
            scroll_filter=qm.Filter(
                must=[
                    qm.FieldCondition(key="document_id", match=qm.MatchValue(value=document_id)),
                    qm.FieldCondition(
                        key="ord", range=qm.Range(gte=ord - radius, lte=ord + radius)
                    ),
                ],
            ),
            # At most 2*radius+1 points, and radius is capped at 2 — so this
            # cannot page. Ask for the bound anyway rather than trusting a
            # default limit that could quietly be smaller.
            limit=2 * radius + 1,
            with_payload=True,
            with_vectors=False,
        )
        chunks = [_chunk_from_payload(point.payload) for point in points]
        # A scroll is not ordered by payload, and the hit itself falls inside the
        # range — both dealt with here so every adapter returns the same shape.
        return sorted((c for c in chunks if c.ord != ord), key=lambda c: c.ord)

    async def get_chunks(
        self, workspace_id: str, kb_id: str, chunk_ids: Sequence[str]
    ) -> list[Chunk]:
        """The named chunks, for graph expansion.

        `retrieve` rather than `scroll`: the ids are already known, so there is
        nothing to filter and nothing to page — this is the operation Qdrant has
        for exactly this. The ids go through `_point_id` for the reason `delete`
        does: a Tamtree chunk id is an arbitrary string and a Qdrant point id is
        a uuid, and the uuid5 mapping is what keeps the two in step both ways.

        An id Qdrant does not hold comes back as an absence rather than an
        error, which is both `retrieve`'s own behaviour and the contract's — a
        chunk deleted since the graph was built is a stale edge.
        """
        if not chunk_ids:
            return []
        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if not await client.collection_exists(coll):
            return []
        points = await client.retrieve(
            coll,
            ids=[self._point_id(cid) for cid in chunk_ids],
            with_payload=True,
            with_vectors=False,
        )
        return [_chunk_from_payload(point.payload) for point in points]

    @override
    async def dense_search(
        self,
        workspace_id: str,
        kb_id: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None = None,
        *,
        metric: str = "cosine",
    ) -> list[ScoredChunk]:
        """`metric` is accepted and ignored — see `fixed_metric` on the
        capabilities above. Qdrant binds the distance function when the
        collection is created, so honouring a per-search metric would mean
        silently answering a dot-product query with cosine neighbours. Declaring
        the limitation lets core refuse the change up front instead."""
        from qdrant_client import models as qm

        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if not await client.collection_exists(coll):
            return []
        conditions = _metadata_conditions(filters)
        resp = await client.query_points(
            coll,
            query=list(embedding),
            limit=k,
            with_payload=True,
            query_filter=qm.Filter(must=conditions) if conditions else None,
        )
        return [
            ScoredChunk(chunk=_chunk_from_payload(p.payload), score=float(p.score))
            for p in resp.points
        ]

    @override
    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """Approximate BM25: see the module docstring for what is approximate."""
        from qdrant_client import models as qm

        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if not await client.collection_exists(coll):
            return []
        tokens = _keyword_terms(query)
        if not tokens:
            return []
        metadata = _metadata_conditions(filters)

        def matching(token: str) -> Any:
            # The token condition is *required* alongside the metadata
            # equality conditions; a top-level `should` next to `must` would
            # go optional.
            return qm.Filter(
                must=[qm.FieldCondition(key="text", match=qm.MatchText(text=token)), *metadata]
            )

        everything, *per_token = await asyncio.gather(
            client.count(coll, count_filter=qm.Filter(must=metadata) if metadata else None),
            *(client.count(coll, count_filter=matching(token)) for token in tokens),
        )
        total = everything.count
        frequency = {token: result.count for token, result in zip(tokens, per_token, strict=True)}
        # Rarest term first: the chunks that match it are the likeliest best
        # matches, and fetching them first is what keeps the candidate budget
        # from filling with whichever common-word matches come first by id.
        candidates: dict[str, Any] = {}
        for token in sorted(tokens, key=lambda t: (frequency[t], t)):
            if frequency[token] == 0:
                continue
            room = _KEYWORD_CANDIDATES - len(candidates)
            if room <= 0:
                break
            points, _next = await client.scroll(
                coll,
                scroll_filter=matching(token),
                limit=room,
                with_payload=True,
                with_vectors=False,
            )
            for point in points:
                candidates.setdefault(_payload_chunk_id(point.payload), point)
        if not candidates:
            return []
        scored = _bm25(list(candidates.values()), tokens, frequency, max(total, 1))
        ranked = sorted(scored, key=lambda pair: (-pair[1], _payload_chunk_id(pair[0].payload)))
        return [
            ScoredChunk(chunk=_chunk_from_payload(point.payload), score=score)
            for point, score in ranked[:k]
            if score > 0
        ]


def _keyword_terms(query: str) -> list[str]:
    """The query's searchable terms: tokenized as the index is (lowercase,
    2 to 30 characters), stop words dropped, each once, in query order. A
    query of nothing but stop words keeps them, rather than finding nothing."""
    indexable = list(dict.fromkeys(t for t in _tokenize(query) if 2 <= len(t) <= 30))
    meaningful = [token for token in indexable if token not in _STOP_WORDS]
    return meaningful or indexable


def _bm25(
    points: Sequence[Any], tokens: Sequence[str], frequency: dict[str, int], total: int
) -> list[tuple[Any, float]]:
    """BM25 over the candidates, with document frequencies from the whole
    collection and the average length from the candidates (the collection's
    is not available without reading it)."""
    texts = [_tokenize(str((point.payload or {}).get("text", ""))) for point in points]
    average = sum(len(text) for text in texts) / len(texts) or 1.0
    idf = {
        token: math.log(1 + (total - frequency[token] + 0.5) / (frequency[token] + 0.5))
        for token in tokens
    }
    scored: list[tuple[Any, float]] = []
    for point, text in zip(points, texts, strict=True):
        counts: dict[str, int] = {}
        for word in text:
            counts[word] = counts.get(word, 0) + 1
        norm = _BM25_K1 * (1 - _BM25_B + _BM25_B * len(text) / average)
        score = sum(
            idf[token] * counts[token] * (_BM25_K1 + 1) / (counts[token] + norm)
            for token in tokens
            if counts.get(token)
        )
        scored.append((point, score))
    return scored


def _metadata_conditions(filters: dict[str, Any] | None) -> list[Any]:
    """`FieldCondition`s for a metadata equality filter. Chunk metadata
    rides in the `metadata` payload sub-object, so keys address `metadata.<key>`;
    each entry is an exact `MatchValue`. Empty/None filter = no conditions."""
    if not filters:
        return []
    from qdrant_client import models as qm

    return [
        qm.FieldCondition(key=f"metadata.{key}", match=qm.MatchValue(value=value))
        for key, value in filters.items()
    ]


def _payload_chunk_id(payload: Any) -> str:
    return str((payload or {}).get("chunk_id", ""))


def _chunk_from_payload(payload: Any) -> Chunk:
    pl = payload or {}
    return Chunk(
        id=str(pl["chunk_id"]),
        document_id=str(pl["document_id"]),
        ord=int(pl["ord"]),
        text=str(pl["text"]),
        embedding=None,
        metadata=pl.get("metadata") or {},
    )
