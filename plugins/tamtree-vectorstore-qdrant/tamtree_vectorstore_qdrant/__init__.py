"""Qdrant `VectorStoreAdapter` (§17.5) — the code tier's worked reference (G11).

An external, horizontally-scalable vector store a workspace can point a KB at
instead of the built-in pgvector. It lives in its own distribution rather than in
`packages/server` to prove the §17.8 contracts are sufficient: everything it
needs — settings, and a place to be discovered — it gets through the SDK and
`registry.host`, and import-linter Rule 7 forbids the core from reaching back.

This is a **move, not a rewrite.** Behaviour is identical to the in-server
version, and the existing `test_vectorstore_conformance.py` parametrization —
including `test_tenant_leakage_impossible` — runs against it with no change to
any assertion. That is the acceptance criterion: if the contracts had been
insufficient, the suite would have needed edits.

**Installed as an extra**, not by default: `pip install tamtree-server[qdrant]`.

**Connection-only** (knowledge-plugins A6, ADR D1). Every knowledge base names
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

Capabilities (3.5b): `native_hybrid=True`, `native_keyword=True`. Every
collection built since contracts 2.17.0 carries a `bm25` sparse vector (term
weights here, IDF applied by Qdrant), so keyword search is scored BM25 and
hybrid fuses dense and sparse with Qdrant's RRF at core's k. A weighted or
explained hybrid search fuses in-process instead. An older collection, with no
sparse vector, keeps the paths below until a rebuild. There, keyword is
**approximate BM25** over the full-text payload index on `text`, which gives
unscored matches only: stop words are dropped from the query; each remaining
term's document frequency comes from a `count` on the index; candidates are
fetched for the rarest terms first, up to `_KEYWORD_CANDIDATES` points; and
the candidates are ranked in Python by BM25 with those frequencies. A chunk
that matches only very common terms past the candidate budget is not seen,
which costs little since BM25 ranks such chunks low anyway.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import suppress
from typing import TYPE_CHECKING, Any, ClassVar, cast

from tamtree_plugin_sdk import (
    GROUP_VECTOR_STORES,
    AdapterCapabilities,
    AttachedMapping,
    Chunk,
    ClientCache,
    CollectionInfo,
    CollectionMetricError,
    CollectionWidthError,
    CredentialRequirement,
    ExtensionManifest,
    ParamField,
    PluginRegistrar,
    ProviderHealth,
    RequiredService,
    ScoredChunk,
    StoreProbe,
    VectorStoreAdapterBase,
)
from tamtree_plugin_sdk.vectorstore import attached_chunk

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
#: 3.5a: collections whose lookup indexes this process has already ensured.
_INDEXED: set[str] = set()
#: Points per scroll page in `iter_chunks`.
_SCROLL_PAGE = 256

#: 2.17.0: a KB distance metric ↔ Qdrant's `Distance` value.
_DISTANCES: dict[str, str] = {"cosine": "Cosine", "dot": "Dot", "l2": "Euclid"}
_METRICS: dict[str, str] = {value: key for key, value in _DISTANCES.items()}
#: A collection's Qdrant distance, once seen in this process. Search reads it to
#: turn a Euclid *distance* (lower is nearer) into a higher-is-better score.
_DISTANCE_OF: dict[str, str] = {}

#: 3.5b: the sparse vector every collection built since 2.17.0 carries: BM25
#: term weights, with Qdrant applying the IDF half itself (`Modifier.IDF`).
_SPARSE = "bm25"
#: BM25's average document length, fixed rather than measured: Qdrant holds
#: the IDF statistics, not the lengths, so the length norm needs a constant
#: (fastembed's BM25 makes the same choice).
_BM25_AVGDL = 256.0
#: A collection's sparse support, once seen in this process. A collection made
#: before 3.5b has none and keeps the filter-grade keyword path until a
#: rebuild builds a new generation with it.
_SPARSE_OF: dict[str, bool] = {}
#: RRF's constant, the same as core's in-process fusion, so a relevance floor
#: means the same thing whichever side fused.
_RRF_K = 60

#: 3.5a: one client per connection, shared by every adapter bound to it.
_CLIENTS: ClientCache[Any] = ClientCache(close=lambda client: client.close())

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
    # away from what the store is actually computing (D-K2).
    # 3.5b: hybrid and keyword search are native (BM25 sparse vectors fused
    # with dense by Qdrant's RRF) on every collection built since 2.17.0. One
    # built before keeps the filter-grade keyword path and in-process fusion
    # until a rebuild gives it the sparse vector.
    capabilities = AdapterCapabilities(native_hybrid=True, native_keyword=True, fixed_metric=True)
    # §17.8: what the inventory and the connection form render. `native_keyword`
    # is False and the badge says so — a filter-grade keyword path is not BM25,
    # and a user choosing a store deserves to know that before they index.
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="qdrant",
        display_name="Qdrant",
        description=(
            "External vector store. Dense, BM25 keyword and hybrid search all run "
            "in Qdrant (hybrid fuses the two with RRF). A knowledge base indexed "
            "before this needs a rebuild for native keyword and hybrid search."
        ),
        group_label="Bring your own",
        badges=["native hybrid (RRF)", "BM25 keyword"],
        # 3.3: Test connection does the whole job on a temporary collection.
        supports_probe=True,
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
        # 3.3: the connection form's quick start. Compose's `qdrant` profile
        # serves it at http://qdrant:6333.
        requires_service=RequiredService(
            docker_profile="qdrant",
            cloud_docs_url="https://qdrant.tech/documentation/cloud/",
        ),
    )

    def __init__(self, url: str, api_key: str | None) -> None:
        self._url = url
        self._api_key = api_key
        self._client_obj: AsyncQdrantClient | None = None

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> QdrantAdapter:
        """An adapter bound to one connection (D-K12). A new instance, never a
        mutated one: one process serves every workspace."""
        return QdrantAdapter(str(params.get("url") or ""), credential.get("api_key") or None)

    @property
    def _client(self) -> AsyncQdrantClient:
        """The client for this connection, shared through `_CLIENTS` (3.5a).

        An adapter is bound per search and per ingest, and one client each time
        was a connection pool each time, never closed."""
        if self._client_obj is None:
            self._client_obj = _CLIENTS.lease(
                (self._url, self._api_key or ""), self._build_client, holder=self
            )
        return self._client_obj

    def _build_client(self) -> AsyncQdrantClient:
        from qdrant_client import AsyncQdrantClient

        return AsyncQdrantClient(url=self._url, api_key=self._api_key)

    async def probe(
        self, config: dict[str, Any], *, credential: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Test a candidate connection before it is saved (3.3, `StoreProbe`).

        Reach the store, then do the whole job through this adapter's own code
        on a temporary collection — create it, write a point, find it again —
        and remove it whatever happened. "It answered" was all the old check
        said, and a key that can read but not create collections passed it and
        failed at the first ingest."""
        url = str(config.get("url") or "").strip()
        api_key = (credential or {}).get("api_key") or None
        found = StoreProbe(
            ok=False,
            # Qdrant's own limits: 65,536 dimensions, and these three metrics.
            max_dims=65_536,
            metrics=["cosine", "dot", "l2"],
            keyword="scored",
            hybrid=True,
        )
        if not url:
            return found.model_copy(update={"detail": "Enter the Qdrant URL."}).model_dump()
        adapter = QdrantAdapter(url, api_key)
        # Its own client, not a cached one: it is closed below, and a cached
        # client is shared with every search on that connection.
        adapter._client_obj = adapter._build_client()
        client = adapter._client_obj
        try:
            try:
                await client.get_collections()
            except Exception as error:
                if getattr(error, "status_code", None) in (401, 403):
                    update = {
                        "reachable": True,
                        "authenticated": False,
                        "detail": "Qdrant refused this API key.",
                    }
                else:
                    reason = type(error).__name__
                    update = {"detail": f"Could not reach Qdrant at that address ({reason})."}
                return found.model_copy(update=update).model_dump()
            version: str | None = None
            with suppress(Exception):  # older servers answer without a version
                version = str((await client.info()).version)
            found = found.model_copy(
                update={
                    "reachable": True,
                    "authenticated": True if api_key else None,
                    "version": version,
                }
            )
            label = f"Qdrant {version}" if version else "Qdrant"
            workspace, kb = "probe", uuid.uuid4().hex
            try:
                await adapter.ensure_collection(workspace, kb, 4)
                marker = Chunk(
                    id=str(uuid.uuid4()),
                    document_id="probe",
                    ord=0,
                    text="tamtree connection probe",
                    embedding=[1.0, 0.0, 0.0, 0.0],
                )
                await adapter.upsert(workspace, kb, [marker])
                hits = await adapter.dense_search(workspace, kb, [1.0, 0.0, 0.0, 0.0], 1)
            except Exception as error:
                return found.model_copy(
                    update={
                        "round_trip": False,
                        "detail": (
                            f"Reached {label}, but could not create, write and search a test"
                            f" collection ({type(error).__name__}). Check this key may manage"
                            " collections."
                        ),
                    }
                ).model_dump()
            finally:
                with suppress(Exception):
                    await client.delete_collection(self._collection(workspace, kb))
            if [hit.chunk.id for hit in hits] != [marker.id]:
                return found.model_copy(
                    update={
                        "round_trip": False,
                        "detail": f"Reached {label}, but a test point written to it was not found.",
                    }
                ).model_dump()
            return found.model_copy(
                update={
                    "ok": True,
                    "round_trip": True,
                    "detail": (
                        f"Connected to {label}. Created, wrote to, searched and removed a test"
                        " collection."
                    ),
                }
            ).model_dump()
        finally:
            with suppress(Exception):
                await client.close()

    async def health(self) -> ProviderHealth:
        """B5: a cheap reachability probe — list collections, search nothing.

        The SDK's `HealthCheckable`, which a vector-store adapter may implement
        as a provider does. A connection with no URL is not healthy, it is unset.
        """
        if not self._url:
            return ProviderHealth(ok=False, detail="no URL configured")
        started = time.monotonic()
        try:
            await self._client.get_collections()
        except Exception as error:
            # 3.1: what to do, not the client's raw text, which can quote an
            # internal address or a response body.
            status = getattr(error, "status_code", None)
            if status in (401, 403):
                return ProviderHealth(
                    ok=False, detail="The store refused this connection's API key."
                )
            return ProviderHealth(
                ok=False,
                detail=f"Could not reach the store at that address ({type(error).__name__}).",
            )
        return ProviderHealth(ok=True, latency_ms=(time.monotonic() - started) * 1000)

    @staticmethod
    def _collection(workspace_id: str, kb_id: str) -> str:
        return f"tt-{workspace_id}-{kb_id}"

    @staticmethod
    def _point_id(chunk_id: str) -> str:
        return str(uuid.uuid5(_POINT_NS, chunk_id))

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        """Create the KB's collection (cosine) if missing.

        A collection of another width raises `CollectionWidthError` and is
        never dropped, not even an empty one (2.17.0): the width only changes
        with the embedding model, dropping a populated one would delete every
        other document's vectors to index this one, and core drops a
        collection it means to replace through `drop`."""
        coll = self._collection(workspace_id, kb_id)
        if await self._client.collection_exists(coll):
            size, _distance = await self._shape(coll)
            if size != dim:
                raise CollectionWidthError(coll, stored_dim=int(size or 0), requested_dim=dim)
            # 3.5a: a collection made before the lookup indexes existed
            # gets them on its next write, once per process.
            await self._ensure_lookup_indexes(coll)
            return
        await self._create(coll, dim, "cosine")

    # -- CollectionLifecycle (2.17.0) ----------------------------------------

    async def create(self, workspace_id: str, key: str, dim: int, metric: str) -> None:
        """Create the collection at `dim` with `metric`, idempotently. Qdrant
        binds the distance at creation, which is why it is honoured here and
        not per search."""
        coll = self._collection(workspace_id, key)
        if await self._client.collection_exists(coll):
            await self._check_shape(coll, dim, metric)
            await self._ensure_lookup_indexes(coll)
            return
        await self._create(coll, dim, metric)

    async def drop(self, workspace_id: str, key: str) -> None:
        coll = self._collection(workspace_id, key)
        if await self._client.collection_exists(coll):
            await self._client.delete_collection(coll)
        _INDEXED.discard(coll)
        _DISTANCE_OF.pop(coll, None)
        _SPARSE_OF.pop(coll, None)

    async def count(self, workspace_id: str, key: str) -> int:
        coll = self._collection(workspace_id, key)
        if not await self._client.collection_exists(coll):
            return 0
        return int((await self._client.count(coll, exact=True)).count)

    async def describe(self, workspace_id: str, key: str) -> CollectionInfo | None:
        coll = self._collection(workspace_id, key)
        if not await self._client.collection_exists(coll):
            return None
        info = await self._client.get_collection(coll)
        vectors = info.config.params.vectors
        distance = getattr(getattr(vectors, "distance", None), "value", None)
        return CollectionInfo(
            dim=int(getattr(vectors, "size", 0) or 0),
            metric=_METRICS.get(str(distance)) if distance is not None else None,
            count=await self.count(workspace_id, key),
            fields=sorted((info.payload_schema or {}).keys()),
        )

    # -- 2.18.0 (ADR D3): attached collections, read through a mapping ------

    async def list_collections(self, workspace_id: str) -> list[str]:
        """Collections Tamtree did not make: its own `tt-…` ones are managed
        knowledge bases, which attaching would read twice (and an attach
        would never be told when a rebuild swapped them out)."""
        response = await self._client.get_collections()
        return sorted(
            collection.name
            for collection in response.collections
            if not collection.name.startswith("tt-")
        )

    async def describe_collection(self, workspace_id: str, name: str) -> CollectionInfo | None:
        if not await self._client.collection_exists(name):
            return None
        info = await self._client.get_collection(name)
        vectors = info.config.params.vectors
        # One unnamed vector, or a dict of named ones (the first sets the width).
        named = dict(vectors) if isinstance(vectors, dict) else {}
        first = next(iter(named.values()), None) if named else vectors
        distance = getattr(getattr(first, "distance", None), "value", None)
        _DISTANCE_OF[name] = str(distance) if distance is not None else ""
        # Payload fields from a sample of points: an existing collection rarely
        # has a payload index for every field it stores.
        sample, _ = await self._client.scroll(name, limit=20, with_payload=True)
        fields = {key for point in sample for key in (point.payload or {})}
        fields |= set((info.payload_schema or {}).keys())
        return CollectionInfo(
            dim=int(getattr(first, "size", 0) or 0),
            metric=_METRICS.get(str(distance)) if distance is not None else None,
            count=int((await self._client.count(name, exact=True)).count),
            fields=sorted(fields),
            vectors=sorted(named),
        )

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
        from qdrant_client import models as qm

        if not await self._client.collection_exists(name):
            return []
        conditions = [
            qm.FieldCondition(key=key, match=qm.MatchValue(value=value))
            for key, value in (filters or {}).items()
        ]
        resp = await self._client.query_points(
            name,
            query=list(query_vector),
            using=mapping.vector or None,
            limit=k,
            with_payload=True,
            query_filter=qm.Filter(must=list(conditions)) if conditions else None,
        )
        if name not in _DISTANCE_OF:
            # Learned from the collection itself: its vectors may be named,
            # which the managed path's `_shape` does not expect.
            await self.describe_collection(workspace_id, name)
        euclid = _DISTANCE_OF.get(name) == _DISTANCES["l2"]
        hits: list[ScoredChunk] = []
        for point in resp.points:
            chunk = attached_chunk(str(point.id), dict(point.payload or {}), mapping)
            if chunk is not None:
                score = 1.0 / (1.0 + float(point.score)) if euclid else float(point.score)
                hits.append(ScoredChunk(chunk=chunk, score=score))
        return hits

    async def scroll_attached(
        self,
        workspace_id: str,
        name: str,
        mapping: AttachedMapping,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[Chunk], str | None]:
        if not await self._client.collection_exists(name):
            return [], None
        offset: int | str | None = None
        if cursor:
            offset = int(cursor) if cursor.isdigit() else cursor
        points, after = await self._client.scroll(
            name, limit=limit, offset=offset, with_payload=True
        )
        chunks = [
            chunk
            for point in points
            if (chunk := attached_chunk(str(point.id), dict(point.payload or {}), mapping))
        ]
        return chunks, (str(after) if after is not None else None)

    async def _create(self, coll: str, dim: int, metric: str) -> None:
        from qdrant_client import models as qm

        distance = _DISTANCES.get(metric, _DISTANCES["cosine"])
        try:
            await self._client.create_collection(
                coll,
                vectors_config=qm.VectorParams(size=dim, distance=qm.Distance(distance)),
                sparse_vectors_config={_SPARSE: qm.SparseVectorParams(modifier=qm.Modifier.IDF)},
            )
        except Exception:
            # Raced: another worker created it between the check and here.
            # Success if it has the shape asked for, else the shape error.
            if not await self._client.collection_exists(coll):
                raise
            await self._check_shape(coll, dim, metric)
        _DISTANCE_OF[coll] = distance
        _SPARSE_OF[coll] = True
        # Full-text index over `text` powers the filter-grade keyword candidate fetch.
        await self._client.create_payload_index(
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
        await self._ensure_lookup_indexes(coll)

    async def _shape(self, coll: str) -> tuple[int | None, str | None]:
        info = await self._client.get_collection(coll)
        vectors = info.config.params.vectors
        size = getattr(vectors, "size", None)
        distance = getattr(getattr(vectors, "distance", None), "value", None)
        if distance is not None:
            _DISTANCE_OF[coll] = str(distance)
        _SPARSE_OF[coll] = _SPARSE in (getattr(info.config.params, "sparse_vectors", None) or {})
        return (None if size is None else int(size)), (None if distance is None else str(distance))

    async def _check_shape(self, coll: str, dim: int, metric: str) -> None:
        size, distance = await self._shape(coll)
        if size != dim:
            raise CollectionWidthError(coll, stored_dim=int(size or 0), requested_dim=dim)
        wanted = _DISTANCES.get(metric, _DISTANCES["cosine"])
        if distance is not None and distance != wanted:
            raise CollectionMetricError(
                coll, stored_metric=_METRICS.get(distance, distance), requested_metric=metric
            )

    async def _distance(self, coll: str) -> str | None:
        if coll not in _DISTANCE_OF:
            await self._shape(coll)
        return _DISTANCE_OF.get(coll)

    async def _sparse(self, coll: str) -> bool:
        """3.5b: whether this collection carries the BM25 sparse vector."""
        if coll not in _SPARSE_OF:
            await self._shape(coll)
        return _SPARSE_OF.get(coll, False)

    async def _ensure_lookup_indexes(self, coll: str) -> None:
        """3.5a: `document_id` (keyword) and `ord` (integer) payload indexes.

        Deleting or reading one document filtered on `document_id` scanned the
        whole collection without the first; `iter_chunks` orders by `ord`,
        which Qdrant only does on an indexed field. Creating an index that
        exists is a no-op in Qdrant, and `_INDEXED` saves even that round trip
        after the first time in this process."""
        if coll in _INDEXED:
            return
        from qdrant_client import models as qm

        await self._client.create_payload_index(
            coll, field_name="document_id", field_schema=qm.PayloadSchemaType.KEYWORD
        )
        await self._client.create_payload_index(
            coll, field_name="ord", field_schema=qm.PayloadSchemaType.INTEGER
        )
        _INDEXED.add(coll)

    async def iter_chunks(
        self, workspace_id: str, kb_id: str, *, document_id: str | None = None
    ) -> AsyncIterator[Chunk]:
        """`ChunkIterable` (3.5a): every chunk of the KB, or of one document, in
        `(document_id, ord)` order, without vectors, streamed a page at a time.

        Qdrant orders a scroll by one indexed field, not by a pair. So one
        document is a scroll ordered by `ord`; the whole KB first gathers only
        its document ids, then streams each document in turn — what is held is
        a list of ids, never the text."""
        coll = self._collection(workspace_id, kb_id)
        if not await self._client.collection_exists(coll):
            return
        await self._ensure_lookup_indexes(coll)
        documents = [document_id] if document_id is not None else await self._document_ids(coll)
        for document in documents:
            async for chunk in self._scroll_document(coll, document):
                yield chunk

    async def _document_ids(self, coll: str) -> list[str]:
        ids: set[str] = set()
        offset: Any = None
        while True:
            points, offset = await self._client.scroll(
                coll,
                limit=_SCROLL_PAGE,
                offset=offset,
                with_payload=["document_id"],
                with_vectors=False,
            )
            ids.update(str((point.payload or {}).get("document_id", "")) for point in points)
            if offset is None:
                break
        return sorted(ids - {""})

    async def _scroll_document(self, coll: str, document_id: str) -> AsyncIterator[Chunk]:
        from qdrant_client import models as qm

        only = qm.Filter(
            must=[qm.FieldCondition(key="document_id", match=qm.MatchValue(value=document_id))]
        )
        # Ordered scrolls page by the order value, not by an offset id: start
        # past the last `ord` seen. One document's `ord`s are unique.
        after: int | None = None
        while True:
            points, _ = await self._client.scroll(
                coll,
                scroll_filter=only,
                limit=_SCROLL_PAGE,
                with_payload=True,
                with_vectors=False,
                order_by=qm.OrderBy(
                    key="ord",
                    direction=qm.Direction.ASC,
                    start_from=None if after is None else after + 1,
                ),
            )
            for point in points:
                yield _chunk_from_payload(point.payload)
            if len(points) < _SCROLL_PAGE:
                return
            after = int((points[-1].payload or {})["ord"])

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
        # this caller (e.g. a forged kb_id): no-op, never auto-create (§7.1).
        if not await client.collection_exists(coll):
            return
        if await self._sparse(coll):
            # 3.5b: the dense vector under the default (unnamed) name, and the
            # chunk's BM25 term weights beside it.
            sparse = {
                chunk.id: _sparse_document(chunk.text)
                for chunk in chunks
                if chunk.embedding is not None
            }
            points = [
                qm.PointStruct(
                    id=point.id,
                    vector={
                        "": [float(value) for value in cast("list[float]", point.vector)],
                        _SPARSE: sparse[str((point.payload or {})["chunk_id"])],
                    },
                    payload=point.payload,
                )
                for point in points
            ]
        # wait=True so a subsequent search in the same request sees the writes.
        await client.upsert(coll, points=points, wait=True)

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

    async def delete_document_except(
        self, workspace_id: str, kb_id: str, document_id: str, keep_chunk_ids: Sequence[str]
    ) -> None:
        """`DocumentPrunable` (2.16.0): the document's points minus the ones
        just written, so a re-index upserts first and prunes after."""
        from qdrant_client import models as qm

        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if not await client.collection_exists(coll):
            return
        keep: list[int | str | uuid.UUID] = [self._point_id(cid) for cid in keep_chunk_ids]
        selector = qm.FilterSelector(
            filter=qm.Filter(
                must=[qm.FieldCondition(key="document_id", match=qm.MatchValue(value=document_id))],
                must_not=[qm.HasIdCondition(has_id=keep)] if keep else None,
            )
        )
        await client.delete(coll, points_selector=selector, wait=True)

    async def get_neighbors(
        self,
        workspace_id: str,
        kb_id: str,
        document_id: str,
        ord: int,
        radius: int,
    ) -> list[Chunk]:
        """The chunks either side of a hit, within one document (D-K4).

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
        """The named chunks, for graph expansion (D-K13, P10.2).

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
        collection is created (`create` honours the KB's, 2.17.0), so a
        per-search metric would mean answering a dot-product query with cosine
        neighbours. Declaring the limitation lets core refuse the change on a
        populated KB up front instead."""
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
        # 2.17.0: a Euclid collection answers with distances, nearest first;
        # the contract is higher-is-better whatever the metric.
        euclid = await self._distance(coll) == _DISTANCES["l2"]
        return [
            ScoredChunk(
                chunk=_chunk_from_payload(p.payload),
                score=1.0 / (1.0 + float(p.score)) if euclid else float(p.score),
            )
            for p in resp.points
        ]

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
        metric: str = "cosine",
    ) -> list[ScoredChunk]:
        """3.5b: dense and BM25 sparse fused by Qdrant (Query API prefetch,
        RRF at core's k), in one round trip. A weighted (`alpha`) or explained
        search, and a collection without the sparse vector, fuse in-process as
        the base class does, so their rankings are exactly what they were."""
        from qdrant_client import models as qm

        coll = self._collection(workspace_id, kb_id)
        if not await self._client.collection_exists(coll):
            return []
        tokens = _keyword_terms(query)
        if alpha is not None or explain or not tokens or not await self._sparse(coll):
            return await self._fused_in_process(
                workspace_id, kb_id, query, embedding, k, filters, alpha, explain, metric
            )
        conditions = _metadata_conditions(filters)
        only = qm.Filter(must=conditions) if conditions else None
        resp = await self._client.query_points(
            coll,
            prefetch=[
                qm.Prefetch(query=list(embedding), limit=k, filter=only),
                qm.Prefetch(query=_sparse_query(tokens), using=_SPARSE, limit=k, filter=only),
            ],
            query=qm.RrfQuery(rrf=qm.Rrf(k=_RRF_K)),
            limit=k,
            with_payload=True,
        )
        return [
            ScoredChunk(chunk=_chunk_from_payload(p.payload), score=float(p.score))
            for p in resp.points
        ]

    async def _fused_in_process(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        embedding: list[float],
        k: int,
        filters: dict[str, Any] | None,
        alpha: float | None,
        explain: bool,
        metric: str,
    ) -> list[ScoredChunk]:
        """The base class's weighted RRF. It refuses to run for an adapter
        declaring `native_hybrid`, which this one does, so it is reached
        through a copy of the capabilities that says otherwise."""
        original = self.capabilities
        try:
            self.capabilities = original.model_copy(update={"native_hybrid": False})
            return await super().hybrid_search(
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
        finally:
            self.capabilities = original

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """BM25. Native on a collection with the sparse vector (3.5b);
        approximate on an older one (see the module docstring)."""
        from qdrant_client import models as qm

        coll = self._collection(workspace_id, kb_id)
        client = self._client
        if not await client.collection_exists(coll):
            return []
        tokens = _keyword_terms(query)
        if not tokens:
            return []
        metadata = _metadata_conditions(filters)
        if await self._sparse(coll):
            # 3.5b: scored BM25, natively: the query's terms against the
            # chunks' sparse weights, with Qdrant's IDF.
            resp = await client.query_points(
                coll,
                query=_sparse_query(tokens),
                using=_SPARSE,
                limit=k,
                with_payload=True,
                query_filter=qm.Filter(must=metadata) if metadata else None,
            )
            return [
                ScoredChunk(chunk=_chunk_from_payload(p.payload), score=float(p.score))
                for p in resp.points
                if p.score > 0
            ]

        def matching(token: str) -> Any:
            # The token condition is *required* alongside the P6.7 metadata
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


def _term_id(term: str) -> int:
    """A term's sparse index: a stable 31-bit hash, the same in every process
    and release, since it is stored with every chunk."""
    return int.from_bytes(hashlib.blake2b(term.encode(), digest_size=4).digest(), "little") & (
        0x7FFFFFFF
    )


def _sparse_document(text: str) -> Any:
    """3.5b: a chunk's BM25 term weights (the TF half; Qdrant's IDF modifier
    supplies the rest), over the same tokens and stop words keyword search
    uses."""
    from qdrant_client import models as qm

    terms = [t for t in _tokenize(text) if 2 <= len(t) <= 30 and t not in _STOP_WORDS]
    counts: dict[int, int] = {}
    for term in terms:
        index = _term_id(term)
        counts[index] = counts.get(index, 0) + 1
    norm = _BM25_K1 * (1 - _BM25_B + _BM25_B * len(terms) / _BM25_AVGDL)
    indices = sorted(counts)
    return qm.SparseVector(
        indices=indices,
        values=[counts[i] * (_BM25_K1 + 1) / (counts[i] + norm) for i in indices],
    )


def _sparse_query(tokens: Sequence[str]) -> Any:
    """3.5b: a query's terms, each weighted once."""
    from qdrant_client import models as qm

    indices = sorted({_term_id(token) for token in tokens})
    return qm.SparseVector(indices=indices, values=[1.0] * len(indices))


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
    """`FieldCondition`s for a metadata equality filter (P6.7). Chunk metadata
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
