"""An in-memory vector store, and the connection a test KB needs to use it.

knowledge-plugins A6 (ADR D1): Tamtree has no built-in knowledge store. Every
knowledge base names a vector-store connection, so a test that ingests or
searches needs one too. This is that store — promoted from the kernel's
contract test, where it was the reference `VectorStoreAdapter` — plus the two
helpers that wire it in:

    store = install_memory_store(registry)            # register as "memory"
    columns = await memory_kb_columns(admin, ws)      # backing + connection
    INSERT INTO knowledge_bases (..., backing, vector_store,
                                 vector_store_connection_id) ...

It keeps text and metadata with every vector (the conformance rule A4 added),
supports the optional `NeighborSearchable`, `ChunkFetchable` and `ChunkIterable`,
and filters on metadata containment the way a real store's JSON filter does —
so the retrieval suites that used to run on pgvector run here unchanged in
what they assert.

**One shared state across connections.** `for_connection` returns a new
adapter over the *same* collections: ingest and search each resolve their own
bound adapter, and two disconnected dicts would make every search miss what the
ingest just wrote. Isolation is by `(workspace_id, kb_id)`, as for any store.
"""

from __future__ import annotations

import math
import re
import uuid
from collections.abc import AsyncIterator, Sequence
from typing import Any, ClassVar

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_plugin_sdk import (
    AdapterCapabilities,
    AttachedMapping,
    Chunk,
    CollectionInfo,
    CollectionMetricError,
    CollectionWidthError,
    ExtensionManifest,
    ParamField,
    ScoredChunk,
    VectorStoreAdapterBase,
)
from tamtree_plugin_sdk.groups import GROUP_VECTOR_STORES
from tamtree_plugin_sdk.knowledge_provider import ProviderHealth
from tamtree_plugin_sdk.vectorstore import attached_chunk

__all__ = [
    "MEMORY_STORE",
    "InMemoryVectorStore",
    "api_memory_backing",
    "current_memory_store",
    "install_memory_store",
    "memory_chunks",
    "memory_connection",
    "memory_kb_columns",
    "memory_kb_sql",
]

#: The registered name, and the `vector_store` a test KB carries.
MEMORY_STORE = "memory"

_Collections = dict[tuple[str, str], dict[str, Chunk]]
#: A collection's width and metric, once it was created with them.
_Shapes = dict[tuple[str, str], tuple[int, str]]
#: name -> (dim, metric, [(point id, vector, payload)])
_Foreign = dict[str, tuple[int, str, list[tuple[str, list[float], dict[str, Any]]]]]


_WORD = re.compile(r"\w+")


class InMemoryVectorStore(VectorStoreAdapterBase):
    """A `VectorStoreAdapter` over a dict, with every optional capability."""

    name = MEMORY_STORE
    capabilities = AdapterCapabilities(native_hybrid=False, native_keyword=True)
    manifest: ClassVar[ExtensionManifest] = ExtensionManifest(
        name=MEMORY_STORE,
        display_name="In-memory (tests)",
        description="A test-only vector store. Everything is lost on restart.",
        params=[ParamField(name="label", label="Label", type="string", required=False)],
    )

    def __init__(
        self,
        collections: _Collections | None = None,
        shapes: _Shapes | None = None,
        foreign: _Foreign | None = None,
    ) -> None:
        self._collections: _Collections = collections if collections is not None else {}
        self._shapes: _Shapes = shapes if shapes is not None else {}
        self._foreign: _Foreign = foreign if foreign is not None else {}

    def for_connection(
        self, *, params: dict[str, Any], credential: dict[str, str]
    ) -> InMemoryVectorStore:
        return InMemoryVectorStore(self._collections, self._shapes, self._foreign)

    # -- 2.18.0 (ADR D3): collections Tamtree did not make --------------------

    def add_foreign_collection(
        self,
        name: str,
        dim: int,
        points: list[tuple[str, list[float], dict[str, Any]]],
        *,
        metric: str = "cosine",
    ) -> None:
        """A collection made by some other tool, for attached-KB tests."""
        self._foreign[name] = (dim, metric, list(points))

    async def list_collections(self, workspace_id: str) -> list[str]:
        return sorted(self._foreign)

    async def describe_collection(self, workspace_id: str, name: str) -> CollectionInfo | None:
        found = self._foreign.get(name)
        if found is None:
            return None
        dim, metric, points = found
        fields = sorted({key for _, _, payload in points for key in payload})
        return CollectionInfo(dim=dim, metric=metric, count=len(points), fields=fields)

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
        found = self._foreign.get(name)
        if found is None:
            return []
        _, metric, points = found
        results: list[ScoredChunk] = []
        for point_id, vector, payload in points:
            chunk = attached_chunk(point_id, payload, mapping)
            if chunk is None:
                continue
            if filters and any(chunk.metadata.get(key) != value for key, value in filters.items()):
                continue
            results.append(
                ScoredChunk(chunk=chunk, score=_similarity(query_vector, vector, metric))
            )
        results.sort(key=lambda s: (-s.score, s.chunk.id))
        return results[:k]

    async def scroll_attached(
        self,
        workspace_id: str,
        name: str,
        mapping: AttachedMapping,
        *,
        cursor: str | None = None,
        limit: int = 50,
    ) -> tuple[list[Chunk], str | None]:
        found = self._foreign.get(name)
        if found is None:
            return [], None
        start = int(cursor or 0)
        page = found[2][start : start + limit]
        chunks = [c for c in (attached_chunk(i, p, mapping) for i, _, p in page) if c]
        after = start + limit
        return chunks, (str(after) if after < len(found[2]) else None)

    def _rows(self, workspace_id: str, kb_id: str) -> dict[str, Chunk]:
        return self._collections.setdefault((workspace_id, kb_id), {})

    async def health(self) -> ProviderHealth:
        """B5: always reachable — it is a dict in this process."""
        return ProviderHealth(ok=True, detail="in-memory", latency_ms=0.0)

    def chunks(self, workspace_id: str, kb_id: str) -> list[Chunk]:
        """Test inspection: what this KB holds, in `(document_id, ord)` order."""
        return sorted(self._rows(workspace_id, kb_id).values(), key=_position)

    def set_metadata(
        self, workspace_id: str, kb_id: str, *, document_id: str, metadata: dict[str, Any]
    ) -> None:
        """Test setup: replace one document's chunk metadata in place — what a
        suite used to do with `UPDATE kb_chunks SET metadata = ...`."""
        rows = self._rows(workspace_id, kb_id)
        for chunk_id, chunk in list(rows.items()):
            if chunk.document_id == document_id:
                rows[chunk_id] = chunk.model_copy(update={"metadata": dict(metadata)})

    async def ensure_collection(self, workspace_id: str, kb_id: str, dim: int) -> None:
        """Like a real store, a collection of another width is refused, never
        emptied (`CollectionWidthError`) — since 2.17.0 not even an empty one;
        `drop` is how a collection makes way. One that was never created but
        holds vectors (a suite seeding by `upsert`) has their width."""
        key = (workspace_id, kb_id)
        stored = self._shape(workspace_id, kb_id)
        if stored is not None and stored[0] != dim:
            raise CollectionWidthError(
                f"memory:{workspace_id}/{kb_id}", stored_dim=stored[0], requested_dim=dim
            )
        self._shapes.setdefault(key, (dim, "cosine"))
        self._rows(workspace_id, kb_id)

    def _shape(self, workspace_id: str, kb_id: str) -> tuple[int, str] | None:
        key = (workspace_id, kb_id)
        if key in self._shapes:
            return self._shapes[key]
        rows = self._collections.get(key) or {}
        width = next((len(c.embedding) for c in rows.values() if c.embedding), None)
        return None if width is None else (width, "cosine")

    # -- CollectionLifecycle (2.17.0) ----------------------------------------

    async def create(self, workspace_id: str, key: str, dim: int, metric: str) -> None:
        stored = self._shape(workspace_id, key)
        target = f"memory:{workspace_id}/{key}"
        if stored is not None:
            if stored[0] != dim:
                raise CollectionWidthError(target, stored_dim=stored[0], requested_dim=dim)
            if stored[1] != metric:
                raise CollectionMetricError(
                    target, stored_metric=stored[1], requested_metric=metric
                )
        self._shapes[(workspace_id, key)] = (dim, metric)
        self._rows(workspace_id, key)

    async def drop(self, workspace_id: str, key: str) -> None:
        self._collections.pop((workspace_id, key), None)
        self._shapes.pop((workspace_id, key), None)

    async def count(self, workspace_id: str, key: str) -> int:
        return len(self._collections.get((workspace_id, key)) or {})

    async def describe(self, workspace_id: str, key: str) -> CollectionInfo | None:
        shape = self._shape(workspace_id, key)
        if shape is None:
            return None
        return CollectionInfo(
            dim=shape[0],
            metric=shape[1],
            count=await self.count(workspace_id, key),
            fields=["document_id", "ord", "text"],
        )

    async def upsert(self, workspace_id: str, kb_id: str, chunks: list[Chunk]) -> None:
        rows = self._rows(workspace_id, kb_id)
        for chunk in chunks:
            rows[chunk.id] = chunk

    async def delete_document_except(
        self, workspace_id: str, kb_id: str, document_id: str, keep_chunk_ids: Sequence[str]
    ) -> None:
        """`DocumentPrunable` (2.16.0)."""
        keep = set(keep_chunk_ids)
        rows = self._rows(workspace_id, kb_id)
        for chunk_id, chunk in list(rows.items()):
            if chunk.document_id == document_id and chunk_id not in keep:
                del rows[chunk_id]

    async def delete(
        self,
        workspace_id: str,
        kb_id: str,
        *,
        document_id: str | None = None,
        chunk_ids: list[str] | None = None,
    ) -> None:
        rows = self._rows(workspace_id, kb_id)
        if document_id is None and chunk_ids is None:
            rows.clear()
            return
        for chunk_id in list(rows):
            chunk = rows[chunk_id]
            if (document_id is not None and chunk.document_id == document_id) or (
                chunk_ids is not None and chunk_id in chunk_ids
            ):
                del rows[chunk_id]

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
        # The collection's own metric when it was created with one, as a
        # store that binds it at creation computes whatever the caller says.
        shape = self._shapes.get((workspace_id, kb_id))
        metric = shape[1] if shape is not None else metric
        results = [
            ScoredChunk(chunk=chunk, score=_similarity(embedding, chunk.embedding, metric))
            for chunk in self._matching(workspace_id, kb_id, filters)
            if chunk.embedding is not None
        ]
        results.sort(key=lambda s: (-s.score, s.chunk.id))
        return results[:k]

    async def keyword_search(
        self,
        workspace_id: str,
        kb_id: str,
        query: str,
        k: int,
        filters: dict[str, Any] | None = None,
    ) -> list[ScoredChunk]:
        terms = _words(query)
        candidates = [
            (chunk, _words(chunk.text)) for chunk in self._matching(workspace_id, kb_id, filters)
        ]
        # Each term weighted by how rare it is (inverse document frequency), as
        # every real full-text rank does: a question full of common words
        # ("what is the …") must still rank the chunk about its subject first.
        idf = {
            term: math.log1p(
                len(candidates) / max(1, sum(term in words for _, words in candidates))
            )
            for term in set(terms)
        }
        results: list[ScoredChunk] = []
        for chunk, words in candidates:
            hits = sum(words.count(term) * idf[term] for term in terms)
            if hits:
                # Normalised by length, like a full-text rank, so a long chunk
                # that mentions a term once does not outrank a short one about it.
                results.append(ScoredChunk(chunk=chunk, score=hits / (1 + math.log1p(len(words)))))
        results.sort(key=lambda s: (-s.score, s.chunk.id))
        return results[:k]

    async def get_neighbors(
        self, workspace_id: str, kb_id: str, document_id: str, ord: int, radius: int
    ) -> list[Chunk]:
        if radius <= 0:
            return []
        return sorted(
            (
                chunk
                for chunk in self._rows(workspace_id, kb_id).values()
                if chunk.document_id == document_id
                and chunk.ord != ord
                and abs(chunk.ord - ord) <= radius
            ),
            key=_position,
        )

    async def get_chunks(
        self, workspace_id: str, kb_id: str, chunk_ids: Sequence[str]
    ) -> list[Chunk]:
        rows = self._rows(workspace_id, kb_id)
        return [rows[chunk_id] for chunk_id in chunk_ids if chunk_id in rows]

    async def iter_chunks(
        self, workspace_id: str, kb_id: str, *, document_id: str | None = None
    ) -> AsyncIterator[Chunk]:
        for chunk in self.chunks(workspace_id, kb_id):
            if document_id is None or chunk.document_id == document_id:
                yield chunk

    def _matching(
        self, workspace_id: str, kb_id: str, filters: dict[str, Any] | None
    ) -> list[Chunk]:
        return [
            chunk
            for chunk in self._rows(workspace_id, kb_id).values()
            if all(
                _contains(chunk.metadata.get(key), value) for key, value in (filters or {}).items()
            )
        ]


def _words(text: str) -> list[str]:
    """Lowercased word tokens, punctuation dropped — as a full-text index reads."""
    return _WORD.findall(text.lower())


def _position(chunk: Chunk) -> tuple[str, int]:
    return chunk.document_id, chunk.ord


def _contains(actual: Any, wanted: Any) -> bool:
    """JSON containment, the way `metadata @> filter` reads: a list holds a
    wanted scalar or every element of a wanted list; anything else is equality."""
    if isinstance(actual, list):
        wanted_items = wanted if isinstance(wanted, list) else [wanted]
        return all(item in actual for item in wanted_items)
    return bool(actual == wanted)


def _similarity(a: Sequence[float], b: Sequence[float] | None, metric: str) -> float:
    if b is None:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    if metric == "dot":
        return dot
    if metric == "l2":
        return -math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b, strict=False)))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


#: The store `install_memory_store` registered most recently in this process.
_current: InMemoryVectorStore | None = None

#: What every installed store holds, shared across the process — the way one
#: database was shared when the store was pgvector. A suite that ingests through
#: its own registry and searches through the app's must see one store, not two.
#: Tests stay apart by their fresh workspace and KB ids, as they did then.
_SHARED: _Collections = {}
_SHARED_SHAPES: _Shapes = {}


def install_memory_store(registry: Any) -> InMemoryVectorStore:
    """Register a fresh `InMemoryVectorStore` as `memory` on a `PluginRegistry`."""
    global _current
    store = InMemoryVectorStore(_SHARED, _SHARED_SHAPES)
    registry.register(GROUP_VECTOR_STORES, MEMORY_STORE, store, plugin="tamtree-testkit")
    _current = store
    return store


def current_memory_store() -> InMemoryVectorStore:
    """The running test's store (see `_current`), for seeding chunks directly."""
    if _current is None:
        raise RuntimeError("no memory store installed; call install_memory_store(registry)")
    return _current


def memory_chunks(kb_id: str | None = None, *, document_id: str | None = None) -> list[Chunk]:
    """The current test's chunks for a KB, in `(document_id, ord)` order — what a
    suite used to read with `SELECT ... FROM kb_chunks WHERE kb_id = :kb`.

    Across workspaces, as that query was under the admin engine: the KB id is
    unique on its own, and a test asserting isolation asks the store directly.
    Every index generation of the KB (`{kb_id}-g{n}`) counts as the KB's.
    """
    found = [
        chunk
        for (_, kb), rows in current_memory_store()._collections.items()
        if kb_id is None or kb == kb_id or kb.startswith(f"{kb_id}-g")
        for chunk in rows.values()
        if document_id is None or chunk.document_id == document_id
    ]
    return sorted(found, key=_position)


async def memory_connection(engine: AsyncEngine, workspace_id: str) -> str:
    """A `vector_store_connections` row naming the memory store; returns its id.

    Through an engine that can write the table (a test's admin engine): this is
    fixture setup, not the code under test.
    """
    connection_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO vector_store_connections (id, workspace_id, name, provider)"
                " VALUES (:id, :ws, :name, :provider)"
            ),
            {
                "id": connection_id,
                "ws": workspace_id,
                "name": f"memory-{connection_id[:8]}",
                "provider": MEMORY_STORE,
            },
        )
    return connection_id


async def memory_kb_columns(engine: AsyncEngine, workspace_id: str) -> dict[str, str]:
    """The `knowledge_bases` columns that bind a KB to a fresh memory connection."""
    return {
        "backing": "vector_store",
        "vector_store": MEMORY_STORE,
        "vector_store_connection_id": await memory_connection(engine, workspace_id),
    }


def memory_kb_sql(insert_sql: str, *, workspace_param: str = "ws") -> str:
    """Rewrite `INSERT INTO knowledge_bases (...) VALUES (...)` to bind a memory store.

    For suites that seed KBs with hand-written SQL inside one transaction, where
    a separate connection insert would not see the uncommitted workspace. The
    statement gains a data-modifying CTE that creates a fresh memory connection
    in `:<workspace_param>`, and the KB names it — one statement, no new binds.
    """
    head = "INSERT INTO knowledge_bases ("
    start = insert_sql.index(head)
    columns_end = _closing(insert_sql, start + len(head) - 1)
    values_open = insert_sql.index("(", insert_sql.index("VALUES", columns_end))
    values_end = _closing(insert_sql, values_open)
    return (
        "WITH tt_memory AS ("
        "INSERT INTO vector_store_connections (workspace_id, name, provider)"
        f" VALUES (:{workspace_param}, 'memory-' || gen_random_uuid(), '{MEMORY_STORE}')"
        " RETURNING id) "
        + insert_sql[:columns_end]
        + ", backing, vector_store, vector_store_connection_id"
        + insert_sql[columns_end:values_end]
        + f", 'vector_store', '{MEMORY_STORE}', (SELECT id FROM tt_memory)"
        + insert_sql[values_end:]
    )


def _closing(sql: str, open_index: int) -> int:
    """Index of the `)` matching the `(` at `open_index`."""
    depth = 0
    for index in range(open_index, len(sql)):
        if sql[index] == "(":
            depth += 1
        elif sql[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    raise ValueError("unbalanced parentheses in the INSERT")


async def api_memory_backing(api: Any, *, headers: dict[str, str] | None = None) -> dict[str, str]:
    """The `backing` fields for a KB created through the API (ADR D1).

    Creates a memory-store connection through the API too, so it lands in the
    authenticated workspace; spread the result into the create body:
    `json={**await api_memory_backing(api), "name": ...}`. The API's registry
    must have the memory store installed (`install_memory_store`).
    """
    response = await api.post(
        "/api/vector-store-connections",
        json={"name": f"memory-{uuid.uuid4().hex[:8]}", "provider": MEMORY_STORE, "params": {}},
        headers=headers if headers is not None else {"X-Tamtree-Client": "studio"},
    )
    assert response.status_code == 201, response.text
    return {"backing": "vector_store", "vector_store_connection_id": response.json()["id"]}
