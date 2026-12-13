# mypy: disable-error-code="import-untyped"
# (pymilvus ships no type information.)
"""Milvus adapter: a knowledge base's passages in the customer's own Milvus.

Bring-your-own Milvus (knowledge indexing Phase 7), 2.5 or later. Each
knowledge base, and each index generation of one, is a collection named `tt_`
plus a hash of `(workspace, key)`. Its schema carries the passage (`text`,
analysed), `document_id`, `ord`, `metadata` (JSON), the dense `embedding`, and
a `sparse` vector that a BM25 *function* fills from the text on the server, so
keyword search is scored by Milvus itself. Hybrid is fused in Tamtree.

Collections are created with `Strong` consistency: a search right after an
ingest sees what was written, which is what a knowledge base promises.

An existing collection can be attached read-only (ADR D3), read through an
`AttachedMapping` of its fields.

Filter expressions are built only from values passed through `json.dumps`,
and field names from validated identifiers.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
from collections.abc import AsyncIterator, Sequence
from typing import Any, ClassVar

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
from tamtree_plugin_sdk.vectorstore import DEFAULT_DISTANCE_METRIC, attached_chunk

__all__ = ["MilvusAdapter", "register"]

_METRIC_TYPE = {"cosine": "COSINE", "dot": "IP", "l2": "L2"}
_METRIC_OF = {value: key for key, value in _METRIC_TYPE.items()}
_FIELDS = ["id", "document_id", "ord", "text", "metadata"]
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,254}$")
#: Milvus's widest float vector.
_MAX_DIMS = 32768
_PAGE = 1000


async def _close(client: Any) -> None:
    await client.close()


#: One client per connection configuration and event loop (a gRPC channel
#: belongs to the loop that opened it), shared by every adapter bound to it.
_CLIENTS: ClientCache[Any] = ClientCache(close=_close)


def _expr_key(name: str) -> str:
    if not _IDENT.match(name):
        raise ValueError(f"{name!r} is not a usable Milvus field name")
    return name


def _metadata_expr(filters: dict[str, Any] | None) -> str:
    """Metadata containment as a Milvus expression over the JSON field."""
    return " and ".join(
        f"metadata[{json.dumps(str(key))}] == {json.dumps(value)}"
        for key, value in (filters or {}).items()
    )


def _and(*parts: str) -> str:
    return " and ".join(f"({part})" for part in parts if part)


def _score(metric: str, distance: float) -> float:
    """Higher-is-better: Milvus returns a similarity for COSINE and IP, and a
    distance for L2."""
    return 1.0 / (1.0 + distance) if metric == "l2" else distance


def register(registry: PluginRegistrar) -> None:
    """Register the unbound adapter, or nothing when `pymilvus` is absent."""
    try:
        import pymilvus  # noqa: F401
    except ImportError:
        return
    registry.register(GROUP_VECTOR_STORES, "milvus", MilvusAdapter())


class MilvusAdapter(VectorStoreAdapterBase):
    """Milvus adapter: one collection per (workspace, key)."""

    name = "milvus"
    # The metric is bound to the collection's index at creation (`fixed_metric`);
    # keyword search is Milvus's BM25; hybrid is fused in Tamtree.
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=True, fixed_metric=True)

    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name="milvus",
        display_name="Milvus",
        description="Your own Milvus (2.5 or later), or Zilliz Cloud.",
        group_label="Bring your own",
        params=[
            ParamField(
                name="uri",
                label="URI",
                type="string",
                required=True,
                description="http://host:19530, or your Zilliz Cloud endpoint.",
            ),
            ParamField(name="database", label="Database", type="string", default="default"),
        ],
        credentials=[
            CredentialRequirement(
                type="api_key",
                label="Token",
                required=False,
            )
        ],
        supports_probe=True,
    )

    def __init__(self, uri: str = "", *, database: str = "default", token: str = "") -> None:
        self._uri = uri
        self._database = database or "default"
        self._token = token
        self._client_obj: Any = None
        #: collection -> (dim, metric), once seen in this process.
        self._shapes: dict[str, tuple[int, str]] = {}

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> MilvusAdapter:
        """A new adapter bound to one connection, never this one changed."""
        return MilvusAdapter(
            str(params.get("uri") or ""),
            database=str(params.get("database") or "default"),
            token=credential.get("api_key", ""),
        )

    def _client(self) -> Any:
        if self._client_obj is None:
            if not self._uri:
                raise ValueError(
                    "this Milvus adapter has no endpoint — it is the registry's template;"
                    " call for_connection() to bind one"
                )
            parts = (
                str(id(asyncio.get_running_loop())),
                self._uri,
                self._database,
                self._token,
            )
            self._client_obj = _CLIENTS.lease(parts, self._build_client, holder=self)
        return self._client_obj

    def _build_client(self) -> Any:
        from pymilvus import AsyncMilvusClient

        return AsyncMilvusClient(uri=self._uri, token=self._token, db_name=self._database)

    @staticmethod
    def _collection(workspace_id: str, key: str) -> str:
        return "tt_" + hashlib.sha256(f"{workspace_id}\0{key}".encode()).hexdigest()[:40]

    # -- shape ----------------------------------------------------------------

    async def _shape(self, name: str) -> tuple[int, str] | None:
        if name in self._shapes:
            return self._shapes[name]
        client = self._client()
        if not await client.has_collection(name):
            return None
        info = await client.describe_collection(name)
        dim = 0
        for field in info.get("fields", []):
            if field.get("name") == "embedding":
                dim = int((field.get("params") or {}).get("dim") or 0)
        index = await client.describe_index(name, "embedding")
        metric = _METRIC_OF.get(
            str((index or {}).get("metric_type") or ""), DEFAULT_DISTANCE_METRIC
        )
        self._shapes[name] = (dim, metric)
        return self._shapes[name]

    # -- collections (CollectionLifecycle) ------------------------------------

    async def create(self, workspace_id: str, key: str, dim: int, metric: str) -> None:
        name = self._collection(workspace_id, key)
        metric = metric if metric in _METRIC_TYPE else DEFAULT_DISTANCE_METRIC
        shape = await self._shape(name)
        if shape is None:
            try:
                await self._create(name, dim, metric)
            except Exception:
                # Raced: another caller created it. Success if it has this shape.
                self._shapes.pop(name, None)
                if await self._shape(name) is None:
                    raise
            shape = await self._shape(name)
        assert shape is not None
        if shape[0] != dim:
            raise CollectionWidthError(name, stored_dim=shape[0], requested_dim=dim)
        if shape[1] != metric:
            raise CollectionMetricError(name, stored_metric=shape[1], requested_metric=metric)

    async def _create(self, name: str, dim: int, metric: str) -> None:
        from pymilvus import DataType, Function, FunctionType, MilvusClient

        schema = MilvusClient.create_schema(auto_id=False, enable_dynamic_field=False)
        schema.add_field("id", DataType.VARCHAR, is_primary=True, max_length=512)
        schema.add_field("document_id", DataType.VARCHAR, max_length=512)
        schema.add_field("ord", DataType.INT64)
        schema.add_field("text", DataType.VARCHAR, max_length=65535, enable_analyzer=True)
        schema.add_field("metadata", DataType.JSON)
        schema.add_field("embedding", DataType.FLOAT_VECTOR, dim=dim)
        schema.add_field("sparse", DataType.SPARSE_FLOAT_VECTOR)
        schema.add_function(
            Function(
                name="bm25",
                function_type=FunctionType.BM25,
                input_field_names=["text"],
                output_field_names=["sparse"],
            )
        )
        index = MilvusClient.prepare_index_params()
        index.add_index(
            field_name="embedding", index_type="AUTOINDEX", metric_type=_METRIC_TYPE[metric]
        )
        index.add_index(field_name="sparse", index_type="SPARSE_INVERTED_INDEX", metric_type="BM25")
        index.add_index(field_name="document_id", index_type="INVERTED")
        client = self._client()
        await client.create_collection(
            name, schema=schema, index_params=index, consistency_level="Strong"
        )
        await client.load_collection(name)
        self._shapes[name] = (dim, metric)

    async def drop(self, workspace_id: str, key: str) -> None:
        name = self._collection(workspace_id, key)
        client = self._client()
        if await client.has_collection(name):
            await client.drop_collection(name)
        self._shapes.pop(name, None)

    async def count(self, workspace_id: str, key: str) -> int:
        name = self._collection(workspace_id, key)
        if await self._shape(name) is None:
            return 0
        rows = await self._client().query(name, filter="", output_fields=["count(*)"])
        return int(rows[0]["count(*)"]) if rows else 0

    async def describe(self, workspace_id: str, key: str) -> CollectionInfo | None:
        shape = await self._shape(self._collection(workspace_id, key))
        if shape is None:
            return None
        return CollectionInfo(
            dim=shape[0],
            metric=shape[1],
            count=await self.count(workspace_id, key),
            fields=["document_id", "ord", "text", "metadata"],
        )

    # -- the data plane -------------------------------------------------------

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        name = self._collection(workspace_id, kb_id)
        shape = await self._shape(name)
        if shape is not None:
            if shape[0] != dim:
                raise CollectionWidthError(name, stored_dim=shape[0], requested_dim=dim)
            return
        await self.create(workspace_id, kb_id, dim, DEFAULT_DISTANCE_METRIC)

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        if not chunks:
            return
        await self._client().upsert(
            self._collection(workspace_id, kb_id),
            [
                {
                    "id": chunk.id,
                    "document_id": chunk.document_id,
                    "ord": chunk.ord,
                    "text": chunk.text,
                    "metadata": chunk.metadata,
                    "embedding": list(chunk.embedding or []),
                }
                for chunk in chunks
            ],
        )

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        name = self._collection(workspace_id, kb_id)
        if await self._shape(name) is None:
            return
        client = self._client()
        if document_id is None and chunk_ids is None:
            await client.delete(name, filter='id != ""')  # purge; the collection stays
            return
        if document_id is not None:
            await client.delete(name, filter=f"document_id == {json.dumps(document_id)}")
        if chunk_ids:
            await client.delete(name, ids=list(chunk_ids))

    async def delete_document_except(
        self, workspace_id: str, kb_id: str, document_id: str, keep_chunk_ids: Sequence[str]
    ) -> None:
        """`DocumentPrunable` (1.7): the document's other chunks."""
        name = self._collection(workspace_id, kb_id)
        if await self._shape(name) is None:
            return
        keep = f"id not in {json.dumps(list(keep_chunk_ids))}" if keep_chunk_ids else ""
        await self._client().delete(
            name, filter=_and(f"document_id == {json.dumps(document_id)}", keep)
        )

    @staticmethod
    def _chunk(row: dict[str, Any]) -> Chunk:
        metadata = row.get("metadata")
        return Chunk(
            id=str(row["id"]),
            document_id=str(row["document_id"]),
            ord=int(row["ord"]),
            text=str(row["text"]),
            embedding=None,
            metadata=dict(metadata) if isinstance(metadata, dict) else {},
        )

    @staticmethod
    def _entity(hit: Any) -> dict[str, Any]:
        entity = hit.get("entity") if isinstance(hit, dict) else getattr(hit, "entity", None)
        return dict(entity or {})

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
        """Nearest first, with the collection's own metric (`fixed_metric`)."""
        name = self._collection(workspace_id, kb_id)
        shape = await self._shape(name)
        if shape is None:
            return []
        results = await self._client().search(
            name,
            data=[list(embedding)],
            anns_field="embedding",
            limit=k,
            filter=_metadata_expr(filters),
            output_fields=_FIELDS,
        )
        hits = results[0] if results else []
        return [
            ScoredChunk(
                chunk=self._chunk(self._entity(hit)),
                score=_score(shape[1], float(hit["distance"])),
            )
            for hit in hits
        ]

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        """BM25, scored by Milvus over the analysed text."""
        name = self._collection(workspace_id, kb_id)
        if not query.strip() or await self._shape(name) is None:
            return []
        results = await self._client().search(
            name,
            data=[query],
            anns_field="sparse",
            limit=k,
            filter=_metadata_expr(filters),
            output_fields=_FIELDS,
            search_params={"metric_type": "BM25"},
        )
        hits = results[0] if results else []
        return [
            ScoredChunk(chunk=self._chunk(self._entity(hit)), score=float(hit["distance"]))
            for hit in hits
            if float(hit["distance"]) > 0
        ]

    # -- optional capabilities ------------------------------------------------

    async def get_neighbors(
        self, workspace_id: str, kb_id: str, document_id: str, ord: int, radius: int
    ) -> list[Chunk]:
        """`NeighborSearchable` (D-K4): the window around `ord`, without it."""
        name = self._collection(workspace_id, kb_id)
        if radius <= 0 or await self._shape(name) is None:
            return []
        rows = await self._client().query(
            name,
            filter=_and(
                f"document_id == {json.dumps(document_id)}",
                f"ord >= {int(ord) - int(radius)}",
                f"ord <= {int(ord) + int(radius)}",
                f"ord != {int(ord)}",
            ),
            output_fields=_FIELDS,
        )
        return sorted((self._chunk(row) for row in rows), key=lambda chunk: chunk.ord)

    async def get_chunks(
        self, workspace_id: str, kb_id: str, chunk_ids: Sequence[str]
    ) -> list[Chunk]:
        """`ChunkFetchable`: these chunks of this KB; ids it does not hold drop."""
        name = self._collection(workspace_id, kb_id)
        if not chunk_ids or await self._shape(name) is None:
            return []
        rows = await self._client().query(name, ids=list(chunk_ids), output_fields=_FIELDS)
        return [self._chunk(row) for row in rows]

    async def iter_chunks(
        self, workspace_id: str, kb_id: str, *, document_id: str | None = None
    ) -> AsyncIterator[Chunk]:
        """`ChunkIterable` (3.5a): every chunk in `(document_id, ord)` order.

        Milvus does not sort a query, so the positions are read first (ids and
        positions only, never the text), sorted, and the passages fetched a
        page at a time in that order."""
        name = self._collection(workspace_id, kb_id)
        if await self._shape(name) is None:
            return
        client = self._client()
        where = f"document_id == {json.dumps(document_id)}" if document_id else 'id != ""'
        positions: list[tuple[str, int, str]] = []
        offset = 0
        while True:
            rows = await client.query(
                name,
                filter=where,
                output_fields=["id", "document_id", "ord"],
                limit=_PAGE,
                offset=offset,
            )
            positions.extend((str(r["document_id"]), int(r["ord"]), str(r["id"])) for r in rows)
            if len(rows) < _PAGE:
                break
            offset += _PAGE
        positions.sort()
        for start in range(0, len(positions), 256):
            ids = [position[2] for position in positions[start : start + 256]]
            fetched = {
                str(row["id"]): self._chunk(row)
                for row in await client.query(name, ids=ids, output_fields=_FIELDS)
            }
            for chunk_id in ids:
                if chunk_id in fetched:
                    yield fetched[chunk_id]

    # -- health and probe -----------------------------------------------------

    async def health(self) -> ProviderHealth:
        try:
            await self._client().list_collections()
        except Exception as error:
            return ProviderHealth(ok=False, detail=type(error).__name__)
        return ProviderHealth(ok=True)

    async def probe(
        self, config: dict[str, Any], *, credential: dict[str, str] | None = None
    ) -> dict[str, Any]:
        """Test settings before they are saved (`StoreProbe`): reach the server,
        then create a collection, write, search and drop it again."""
        found = StoreProbe(
            ok=False, max_dims=_MAX_DIMS, metrics=list(_METRIC_TYPE), keyword="scored"
        )
        if not str(config.get("uri") or ""):
            return found.model_copy(update={"detail": "A URI is required."}).model_dump()
        adapter = self.for_connection(params=config, credential=credential or {})
        try:
            await adapter._client().list_collections()
        except Exception as error:
            message = str(error).lower()
            denied = "auth" in message or "token" in message or "permission" in message
            detail = (
                "The server refused the token."
                if denied
                else f"Couldn't reach the server ({type(error).__name__})."
            )
            return found.model_copy(
                update={
                    "reachable": denied,
                    "authenticated": False if denied else None,
                    "detail": detail,
                }
            ).model_dump()
        found = found.model_copy(update={"reachable": True, "authenticated": True})
        workspace, key = "probe", f"probe-{id(adapter)}"
        try:
            await adapter.create(workspace, key, 2, "cosine")
            await adapter.upsert(
                workspace,
                key,
                [Chunk(id="probe", document_id="probe", ord=0, text="probe", embedding=[1.0, 0.0])],
            )
            hits = await adapter.dense_search(workspace, key, [1.0, 0.0], 1)
            round_trip = bool(hits) and hits[0].chunk.id == "probe"
        except Exception as error:
            return found.model_copy(
                update={
                    "round_trip": False,
                    "detail": f"Couldn't create a test collection: {error}",
                }
            ).model_dump()
        finally:
            with contextlib.suppress(Exception):
                await adapter.drop(workspace, key)
        return found.model_copy(
            update={
                "ok": round_trip,
                "round_trip": round_trip,
                "detail": "Connected." if round_trip else "A test search did not find its point.",
            }
        ).model_dump()

    # -- attached collections (ADR D3) ----------------------------------------

    async def _attached_shape(self, name: str) -> tuple[dict[str, int], list[str], str] | None:
        """A collection's float-vector fields (name -> dim), its other fields,
        and its primary key; `None` if it does not exist."""
        from pymilvus import DataType

        if not _IDENT.match(name):
            return None  # not a name Milvus can hold, so no such collection
        client = self._client()
        if not await client.has_collection(name):
            return None
        info = await client.describe_collection(name)
        vectors: dict[str, int] = {}
        others: list[str] = []
        primary = ""
        for field in info.get("fields", []):
            kind = field.get("type")
            if kind == DataType.FLOAT_VECTOR:
                vectors[str(field["name"])] = int((field.get("params") or {}).get("dim") or 0)
            elif kind != DataType.SPARSE_FLOAT_VECTOR:
                others.append(str(field["name"]))
            if field.get("is_primary"):
                primary = str(field["name"])
        return vectors, others, primary

    async def list_collections(self, workspace_id: str) -> list[str]:
        names = await self._client().list_collections()
        return sorted(str(name) for name in names if not str(name).startswith("tt_"))

    async def describe_collection(self, workspace_id: str, name: str) -> CollectionInfo | None:
        shape = await self._attached_shape(name)
        if shape is None or not shape[0]:
            return None
        vectors, others, _ = shape
        first = next(iter(vectors))
        index = await self._client().describe_index(name, first)
        rows = await self._client().query(name, filter="", output_fields=["count(*)"])
        return CollectionInfo(
            dim=vectors[first],
            metric=_METRIC_OF.get(str((index or {}).get("metric_type") or "")),
            count=int(rows[0]["count(*)"]) if rows else 0,
            fields=others,
            vectors=sorted(vectors) if len(vectors) > 1 else [],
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
        shape = await self._attached_shape(name)
        if shape is None:
            return []
        vectors, others, primary = shape
        field = mapping.vector or (next(iter(vectors)) if len(vectors) == 1 else "")
        if field not in vectors:
            return []
        index = await self._client().describe_index(name, field)
        metric = _METRIC_OF.get(str((index or {}).get("metric_type") or ""), "cosine")
        expr = " and ".join(
            f"{_expr_key(key)} == {json.dumps(value)}"
            for key, value in (filters or {}).items()
            if key in others
        )
        results = await self._client().search(
            name,
            data=[list(query_vector)],
            anns_field=field,
            limit=k,
            filter=expr,
            output_fields=others,
        )
        hits: list[ScoredChunk] = []
        for hit in results[0] if results else []:
            payload = self._entity(hit)
            point = str(payload.get(primary) or hit.get("id"))
            chunk = attached_chunk(point, payload, mapping)
            if chunk is not None:
                hits.append(ScoredChunk(chunk=chunk, score=_score(metric, float(hit["distance"]))))
        return hits
