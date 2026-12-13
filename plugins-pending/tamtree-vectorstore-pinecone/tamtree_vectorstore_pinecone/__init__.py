"""Pinecone adapter: knowledge bases in the customer's own Pinecone index.

Bring-your-own Pinecone (knowledge indexing Phase 7). A connection is one
index, made by the customer, whose dimension and metric are fixed at creation.
Each knowledge base, and each index generation of one, is a **namespace** in
it: `tt-` plus a hash of `(workspace, key)`. A registry namespace records
which namespaces Tamtree made, so `describe` can tell "empty" from "never
made".

Pinecone keeps no text, only vectors and flat metadata, so a passage travels
in its metadata: `tt_text`, `tt_doc`, `tt_ord`, and `tt_meta` (the passage's
metadata as JSON, to come back whole). Scalar metadata is also copied flat
under `m_<key>`, which is what a filter matches.

Pinecone scores no text on its own, so keyword search runs here over the
namespace's passages (filter-grade, `native_keyword=False`), and core reports
hybrid on Pinecone as meaning-only.

Everything below talks to `_Index`, a small interface over one index, so the
adapter's logic is tested against a faithful in-memory index (the SDK's suites)
and `_PineconeIndex` is the only code that touches the vendor client.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any, ClassVar, Protocol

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
    ScoredChunk,
    StoreProbe,
    VectorStoreAdapterBase,
)
from tamtree_plugin_sdk.vectorstore import attached_chunk

__all__ = ["PineconeAdapter", "register"]

#: Pinecone's metric names and the platform's.
_METRIC_OF = {"cosine": "cosine", "dotproduct": "dot", "euclidean": "l2"}
_REGISTRY = "tt-registry"
#: The most matches one query returns (Pinecone's own cap).
_TOP_K_MAX = 10_000
#: The most passages keyword search reads from one namespace.
_KEYWORD_SCAN = 5_000
_WORD = re.compile(r"\w+")
_RESERVED = ("tt_text", "tt_doc", "tt_ord", "tt_meta")


class _Index(Protocol):
    """One Pinecone index, reduced to what the adapter needs, in plain data."""

    async def shape(self) -> tuple[int, str]:
        """The index's dimension and its metric (platform vocabulary)."""
        ...

    async def upsert(self, namespace: str, vectors: list[dict[str, Any]]) -> None: ...

    async def query(
        self,
        namespace: str,
        vector: list[float],
        top_k: int,
        filter: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Matches as `{"id", "score", "metadata"}`, best first."""
        ...

    async def fetch(self, namespace: str, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """`id -> {"values", "metadata"}` for the ids that exist."""
        ...

    async def delete(
        self, namespace: str, ids: Sequence[str] | None = None, delete_all: bool = False
    ) -> None: ...

    def list_ids(self, namespace: str) -> AsyncIterator[list[str]]:
        """Every id in the namespace, a page at a time."""
        ...

    async def counts(self) -> dict[str, int]:
        """Vectors per namespace."""
        ...

    async def close(self) -> None: ...


class _PineconeIndex:
    """`_Index` over the Pinecone client. Resolves the index's host once."""

    def __init__(self, api_key: str, index_name: str) -> None:
        self._api_key = api_key
        self._name = index_name
        self._client: Any = None
        self._index: Any = None
        self._shape: tuple[int, str] | None = None
        self._lock = asyncio.Lock()

    async def _ready(self) -> Any:
        async with self._lock:
            if self._index is None:
                from pinecone import PineconeAsyncio

                self._client = PineconeAsyncio(api_key=self._api_key)
                model = await self._client.describe_index(self._name)
                self._shape = (
                    int(_attr(model, "dimension") or 0),
                    _METRIC_OF.get(str(_attr(model, "metric") or "cosine"), "cosine"),
                )
                self._index = self._client.IndexAsyncio(host=str(_attr(model, "host")))
        return self._index

    async def shape(self) -> tuple[int, str]:
        await self._ready()
        assert self._shape is not None
        return self._shape

    async def upsert(self, namespace: str, vectors: list[dict[str, Any]]) -> None:
        index = await self._ready()
        for start in range(0, len(vectors), 100):
            await index.upsert(
                vectors=vectors[start : start + 100], namespace=namespace, show_progress=False
            )

    async def query(
        self,
        namespace: str,
        vector: list[float],
        top_k: int,
        filter: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        index = await self._ready()
        response = await index.query(
            vector=vector,
            top_k=top_k,
            namespace=namespace,
            filter=filter or None,
            include_metadata=True,
        )
        return [
            {
                "id": str(_attr(match, "id")),
                "score": float(_attr(match, "score") or 0.0),
                "metadata": dict(_attr(match, "metadata") or {}),
            }
            for match in _attr(response, "matches") or []
        ]

    async def fetch(self, namespace: str, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        index = await self._ready()
        found: dict[str, dict[str, Any]] = {}
        for start in range(0, len(ids), 100):
            response = await index.fetch(ids=list(ids[start : start + 100]), namespace=namespace)
            for key, vector in dict(_attr(response, "vectors") or {}).items():
                found[str(key)] = {
                    "values": list(_attr(vector, "values") or []),
                    "metadata": dict(_attr(vector, "metadata") or {}),
                }
        return found

    async def delete(
        self, namespace: str, ids: Sequence[str] | None = None, delete_all: bool = False
    ) -> None:
        index = await self._ready()
        if delete_all:
            with contextlib.suppress(Exception):  # an absent namespace is already empty
                await index.delete(delete_all=True, namespace=namespace)
            return
        for start in range(0, len(ids or []), 1000):
            await index.delete(ids=list((ids or [])[start : start + 1000]), namespace=namespace)

    async def list_ids(self, namespace: str) -> AsyncIterator[list[str]]:
        index = await self._ready()
        token: str | None = None
        while True:
            page = await index.list_paginated(
                namespace=namespace, limit=100, pagination_token=token
            )
            ids = [str(_attr(item, "id")) for item in _attr(page, "vectors") or []]
            if ids:
                yield ids
            token = _attr(_attr(page, "pagination"), "next")
            if not token:
                return

    async def counts(self) -> dict[str, int]:
        index = await self._ready()
        stats = await index.describe_index_stats()
        return {
            str(name): int(_attr(summary, "vector_count") or 0)
            for name, summary in dict(_attr(stats, "namespaces") or {}).items()
        }

    async def close(self) -> None:
        if self._index is not None:
            await self._index.close()
        if self._client is not None:
            await self._client.close()


def _attr(value: Any, name: str) -> Any:
    """A field of a Pinecone response, whether it is an object or a mapping."""
    if value is None:
        return None
    if isinstance(value, dict):
        return value.get(name)
    return getattr(value, name, None)


async def _close(index: Any) -> None:
    await index.close()


#: One index client per (event loop, key, index), shared by every adapter bound
#: to it: `for_connection` runs per ingest and per search.
_INDEXES: ClientCache[Any] = ClientCache(close=_close)


def _metadata(chunk: Chunk) -> dict[str, Any]:
    """A passage as Pinecone metadata: the reserved fields, plus each scalar
    (or list of strings) metadata value flat under `m_<key>` for filters."""
    flat: dict[str, Any] = {
        "tt_text": chunk.text,
        "tt_doc": chunk.document_id,
        "tt_ord": chunk.ord,
        "tt_meta": json.dumps(chunk.metadata, default=str),
    }
    for key, value in chunk.metadata.items():
        if isinstance(value, (str, int, float, bool)) or (
            isinstance(value, list) and all(isinstance(item, str) for item in value)
        ):
            flat[f"m_{key}"] = value
    return flat


def _chunk(vector_id: str, metadata: dict[str, Any]) -> Chunk:
    raw = metadata.get("tt_meta")
    return Chunk(
        id=vector_id,
        document_id=str(metadata.get("tt_doc") or ""),
        ord=int(metadata.get("tt_ord") or 0),
        text=str(metadata.get("tt_text") or ""),
        embedding=None,
        metadata=json.loads(raw) if isinstance(raw, str) and raw else {},
    )


def _filter(filters: dict[str, Any] | None, **more: Any) -> dict[str, Any] | None:
    clauses = {f"m_{key}": {"$eq": value} for key, value in (filters or {}).items()}
    clauses.update(more)
    return clauses or None


def _score(metric: str, value: float) -> float:
    """Higher-is-better: Pinecone returns a distance for euclidean."""
    return 1.0 / (1.0 + value) if metric == "l2" else value


def register(registry: PluginRegistrar) -> None:
    """Register the unbound adapter, or nothing when `pinecone` is absent."""
    try:
        import pinecone  # noqa: F401
    except ImportError:
        return
    registry.register(GROUP_VECTOR_STORES, "pinecone", PineconeAdapter())


class PineconeAdapter(VectorStoreAdapterBase):
    """Pinecone adapter: one namespace per (workspace, key) in one index."""

    name = "pinecone"
    # The metric is the index's, fixed at its creation; keyword search is
    # filter-grade, run here, so hybrid is reported as meaning-only.
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=False, fixed_metric=True)

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="pinecone",
        display_name="Pinecone",
        description="Your own Pinecone index. Each knowledge base is a namespace in it.",
        group_label="Bring your own",
        params=[
            ParamField(
                name="index",
                label="Index",
                type="string",
                required=True,
                description=(
                    "An index you created in Pinecone. Its dimension must match your"
                    " embedding model."
                ),
            ),
        ],
        credentials=[CredentialRequirement(type="api_key", label="API key", required=True)],
        supports_probe=True,
    )

    def __init__(self, index_name: str = "", *, api_key: str = "", index: Any = None) -> None:
        self._index_name = index_name
        self._api_key = api_key
        #: Injected by tests (an in-memory `_Index`); otherwise leased lazily.
        self._index_obj: Any = index
        self._registered: set[str] = set()

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> PineconeAdapter:
        """A new adapter bound to one connection, never this one changed."""
        return PineconeAdapter(
            str(params.get("index") or ""), api_key=credential.get("api_key", "")
        )

    def _index(self) -> _Index:
        if self._index_obj is None:
            if not self._index_name or not self._api_key:
                raise ValueError(
                    "this Pinecone adapter has no index — it is the registry's template;"
                    " call for_connection() to bind one"
                )
            parts = (str(id(asyncio.get_running_loop())), self._api_key, self._index_name)
            self._index_obj = _INDEXES.lease(
                parts, lambda: _PineconeIndex(self._api_key, self._index_name), holder=self
            )
        index: _Index = self._index_obj
        return index

    @staticmethod
    def _namespace(workspace_id: str, key: str) -> str:
        return "tt-" + hashlib.sha256(f"{workspace_id}\0{key}".encode()).hexdigest()[:40]

    async def _probe_vector(self) -> list[float]:
        """A unit vector of the index's width: a query that needs a vector but
        selects by filter (Pinecone has no filter-only read)."""
        dim, _ = await self._index().shape()
        return [1.0] + [0.0] * (dim - 1)

    async def _exists(self, namespace: str) -> bool:
        if namespace in self._registered:
            return True
        found = await self._index().fetch(_REGISTRY, [namespace])
        if namespace in found:
            self._registered.add(namespace)
            return True
        return False

    # -- collections (CollectionLifecycle) ------------------------------------

    async def create(self, workspace_id: str, key: str, dim: int, metric: str) -> None:
        """A namespace takes the index's width and metric; another is refused,
        because the index cannot change them (a new width needs a new index)."""
        namespace = self._namespace(workspace_id, key)
        index_dim, index_metric = await self._index().shape()
        if dim != index_dim:
            raise CollectionWidthError(namespace, stored_dim=index_dim, requested_dim=dim)
        if metric != index_metric:
            raise CollectionMetricError(
                namespace, stored_metric=index_metric, requested_metric=metric
            )
        if not await self._exists(namespace):
            await self._index().upsert(
                _REGISTRY,
                [
                    {
                        "id": namespace,
                        "values": await self._probe_vector(),
                        "metadata": {"workspace_id": workspace_id, "key": key},
                    }
                ],
            )
            self._registered.add(namespace)

    async def drop(self, workspace_id: str, key: str) -> None:
        namespace = self._namespace(workspace_id, key)
        await self._index().delete(namespace, delete_all=True)
        await self._index().delete(_REGISTRY, ids=[namespace])
        self._registered.discard(namespace)

    async def count(self, workspace_id: str, key: str) -> int:
        return (await self._index().counts()).get(self._namespace(workspace_id, key), 0)

    async def describe(self, workspace_id: str, key: str) -> CollectionInfo | None:
        namespace = self._namespace(workspace_id, key)
        if not await self._exists(namespace):
            return None
        dim, metric = await self._index().shape()
        return CollectionInfo(
            dim=dim,
            metric=metric,
            count=await self.count(workspace_id, key),
            fields=["document_id", "ord", "text", "metadata"],
        )

    # -- the data plane -------------------------------------------------------

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        index_dim, index_metric = await self._index().shape()
        if dim != index_dim:
            raise CollectionWidthError(
                self._namespace(workspace_id, kb_id), stored_dim=index_dim, requested_dim=dim
            )
        await self.create(workspace_id, kb_id, dim, index_metric)

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        await self._index().upsert(
            self._namespace(workspace_id, kb_id),
            [
                {
                    "id": chunk.id,
                    "values": list(chunk.embedding or []),
                    "metadata": _metadata(chunk),
                }
                for chunk in chunks
            ],
        )

    async def _document_ids(self, namespace: str, document_id: str) -> list[str]:
        matches = await self._index().query(
            namespace,
            await self._probe_vector(),
            _TOP_K_MAX,
            {"tt_doc": {"$eq": document_id}},
        )
        return [match["id"] for match in matches]

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        namespace = self._namespace(workspace_id, kb_id)
        if document_id is None and chunk_ids is None:
            await self._index().delete(namespace, delete_all=True)
            return
        if document_id is not None:
            ids = await self._document_ids(namespace, document_id)
            if ids:
                await self._index().delete(namespace, ids=ids)
        if chunk_ids:
            await self._index().delete(namespace, ids=list(chunk_ids))

    async def delete_document_except(
        self, workspace_id: str, kb_id: str, document_id: str, keep_chunk_ids: Sequence[str]
    ) -> None:
        """`DocumentPrunable` (1.7): the document's other chunks."""
        namespace = self._namespace(workspace_id, kb_id)
        keep = set(keep_chunk_ids)
        drop = [i for i in await self._document_ids(namespace, document_id) if i not in keep]
        if drop:
            await self._index().delete(namespace, ids=drop)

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
        """Nearest first, with the index's own metric (`fixed_metric`)."""
        _, index_metric = await self._index().shape()
        matches = await self._index().query(
            self._namespace(workspace_id, kb_id), list(embedding), k, _filter(filters)
        )
        return [
            ScoredChunk(
                chunk=_chunk(match["id"], match["metadata"]),
                score=_score(index_metric, match["score"]),
            )
            for match in matches
        ]

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """Filter-grade keyword search, run here: Pinecone scores no text. Each
        query word weighs by how rare it is among the namespace's passages
        (read up to `_KEYWORD_SCAN` of them)."""
        words = set(_WORD.findall(query.lower()))
        if not words:
            return []
        passages = []
        async for chunk in self._read(self._namespace(workspace_id, kb_id), _KEYWORD_SCAN):
            if all(chunk.metadata.get(key) == value for key, value in (filters or {}).items()):
                passages.append((chunk, set(_WORD.findall(chunk.text.lower()))))
        total = len(passages) or 1
        weight = {
            word: math.log(1 + total / (1 + sum(word in bag for _, bag in passages)))
            for word in words
        }
        scored = [
            ScoredChunk(chunk=chunk, score=sum(weight[word] for word in words & bag))
            for chunk, bag in passages
            if words & bag
        ]
        scored.sort(key=lambda hit: (-hit.score, hit.chunk.id))
        return scored[:k]

    async def _read(self, namespace: str, limit: int) -> AsyncIterator[Chunk]:
        seen = 0
        async for ids in self._index().list_ids(namespace):
            for vector_id, vector in (await self._index().fetch(namespace, ids)).items():
                yield _chunk(vector_id, vector["metadata"])
                seen += 1
                if seen >= limit:
                    return

    # -- optional capabilities ------------------------------------------------

    async def get_neighbors(
        self, workspace_id: str, kb_id: str, document_id: str, ord: int, radius: int
    ) -> list[Chunk]:
        """`NeighborSearchable` (D-K4): the window around `ord`, without it."""
        if radius <= 0:
            return []
        matches = await self._index().query(
            self._namespace(workspace_id, kb_id),
            await self._probe_vector(),
            2 * radius + 1,
            {
                "tt_doc": {"$eq": document_id},
                "tt_ord": {"$gte": ord - radius, "$lte": ord + radius, "$ne": ord},
            },
        )
        chunks = [_chunk(match["id"], match["metadata"]) for match in matches]
        return sorted(chunks, key=lambda chunk: chunk.ord)

    async def get_chunks(
        self, workspace_id: str, kb_id: str, chunk_ids: Sequence[str]
    ) -> list[Chunk]:
        """`ChunkFetchable`: these chunks of this KB; ids it does not hold drop."""
        if not chunk_ids:
            return []
        found = await self._index().fetch(self._namespace(workspace_id, kb_id), list(chunk_ids))
        return [_chunk(i, found[i]["metadata"]) for i in chunk_ids if i in found]

    async def iter_chunks(
        self, workspace_id: str, kb_id: str, *, document_id: str | None = None
    ) -> AsyncIterator[Chunk]:
        """`ChunkIterable` (3.5a): every chunk in `(document_id, ord)` order.
        Pinecone lists ids in no useful order, so positions are read first
        (never the text), sorted, and the passages fetched in that order."""
        namespace = self._namespace(workspace_id, kb_id)
        positions: list[tuple[str, int, str]] = []
        async for ids in self._index().list_ids(namespace):
            for vector_id, vector in (await self._index().fetch(namespace, ids)).items():
                metadata = vector["metadata"]
                doc = str(metadata.get("tt_doc") or "")
                if document_id is None or doc == document_id:
                    positions.append((doc, int(metadata.get("tt_ord") or 0), vector_id))
        positions.sort()
        for start in range(0, len(positions), 100):
            ids = [position[2] for position in positions[start : start + 100]]
            found = await self._index().fetch(namespace, ids)
            for vector_id in ids:
                if vector_id in found:
                    yield _chunk(vector_id, found[vector_id]["metadata"])

    # -- health and probe -----------------------------------------------------

    async def health(self) -> ProviderHealth:
        try:
            await self._index().counts()
        except Exception as error:
            return ProviderHealth(ok=False, detail=type(error).__name__)
        return ProviderHealth(ok=True)

    async def probe(
        self, config: dict[str, Any], *, credential: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Test settings before they are saved (`StoreProbe`): find the index,
        then write, find and delete a point in a namespace of its own."""
        found = StoreProbe(ok=False, keyword="filter")
        if not str(config.get("index") or "") or not (credential or {}).get("api_key"):
            return found.model_copy(
                update={"detail": "An index name and an API key are required."}
            ).model_dump()
        adapter = self.for_connection(params=config, credential=credential or {})
        try:
            dim, metric = await adapter._index().shape()
        except Exception as error:
            message = str(error).lower()
            denied = "401" in message or "unauthor" in message or "api key" in message
            return found.model_copy(
                update={
                    "reachable": denied,
                    "authenticated": False if denied else None,
                    "detail": "Pinecone refused the API key."
                    if denied
                    else f"Couldn't find the index ({type(error).__name__}).",
                }
            ).model_dump()
        found = found.model_copy(
            update={"reachable": True, "authenticated": True, "max_dims": dim, "metrics": [metric]}
        )
        namespace = f"tt-probe-{id(adapter)}"
        try:
            vector = await adapter._probe_vector()
            await adapter._index().upsert(
                namespace, [{"id": "probe", "values": vector, "metadata": {"tt_text": "probe"}}]
            )
            fetched = await adapter._index().fetch(namespace, ["probe"])
            round_trip = "probe" in fetched
        except Exception as error:
            return found.model_copy(
                update={"round_trip": False, "detail": f"Couldn't write a test point: {error}"}
            ).model_dump()
        finally:
            with contextlib.suppress(Exception):
                await adapter._index().delete(namespace, delete_all=True)
        return found.model_copy(
            update={
                "ok": round_trip,
                "round_trip": round_trip,
                "detail": (
                    f"Connected: {dim}-d {metric}. Knowledge bases here need an embedding"
                    f" model of {dim} dimensions."
                    if round_trip
                    else "A test point could not be read back."
                ),
            }
        ).model_dump()

    # -- attached namespaces (ADR D3) -----------------------------------------

    async def list_collections(self, workspace_id: str) -> list[str]:
        """Namespaces Tamtree did not make (a namespace is Pinecone's collection
        here; the index is the connection)."""
        counts = await self._index().counts()
        return sorted(name for name in counts if not name.startswith("tt-"))

    async def describe_collection(self, workspace_id: str, name: str) -> CollectionInfo | None:
        counts = await self._index().counts()
        if name not in counts:
            return None
        dim, metric = await self._index().shape()
        fields: set[str] = set()
        async for ids in self._index().list_ids(name):
            for vector in (await self._index().fetch(name, ids[:20])).values():
                fields |= set(vector["metadata"])
            break
        return CollectionInfo(dim=dim, metric=metric, count=counts[name], fields=sorted(fields))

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
        _, metric = await self._index().shape()
        where = {key: {"$eq": value} for key, value in (filters or {}).items()}
        matches = await self._index().query(name, list(query_vector), k, where or None)
        hits: list[ScoredChunk] = []
        for match in matches:
            chunk = attached_chunk(match["id"], match["metadata"], mapping)
            if chunk is not None:
                hits.append(ScoredChunk(chunk=chunk, score=_score(metric, match["score"])))
        return hits
