"""The Pinecone adapter held to the SDK's suites, against an in-memory index.

Pinecone is cloud-only, so these run the adapter's logic against `FakeIndex`,
a faithful stand-in for one index: a fixed width and metric, namespaces,
flat metadata with Pinecone's filter operators, euclidean answered as a
distance. `_PineconeIndex`, the thin layer over the vendor client, is the one
part this does not reach; a live run needs a Pinecone API key.

A Pinecone index has one width and one metric. Each test gets a fresh index
shaped for what that test writes, and the three contract tests that put two
widths in one store are replaced by what Pinecone does instead: refuse.
"""

from __future__ import annotations

import math
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest
from tamtree_plugin_sdk import Chunk, CollectionWidthError
from tamtree_plugin_sdk.testing import (
    AttachableCollectionsContract,
    CollectionLifecycleContract,
    VectorStoreAdapterContract,
)
from tamtree_plugin_sdk.vectorstore import VectorStoreAdapter
from tamtree_vectorstore_pinecone import PineconeAdapter

#: Tests whose data is four wide; everything else is two wide unless noted.
_FOUR = {
    "test_alpha_extremes_match_single_mode_orderings",
    "test_alpha_none_is_ranking_identical_to_no_alpha",
    "test_dense_keyword_hybrid_find_the_right_chunk",
    "test_empty_kb_returns_empty",
    "test_ensure_collection_records_dim",
    "test_explain_populates_ranks_and_is_off_by_default",
    "test_hybrid_respects_k",
    "test_keyword_search_finds_the_best_match_among_many_common_word_matches",
    "test_metadata_filter_narrows_every_mode",
    "test_pruning_keeps_what_was_just_written_and_nothing_else",
    "test_tuning_params_do_not_break_tenant_isolation",
    "test_upsert_twice_updates_not_duplicates",
    "test_a_populated_collection_is_never_dropped_for_another_width",
    "test_an_empty_collection_is_dropped_to_take_a_new_width",
}
_THREE = {"test_create_then_describe", "test_create_is_idempotent_even_when_raced"}


class FakeIndex:
    """One Pinecone index in memory, behind the adapter's `_Index` interface."""

    def __init__(self, dim: int, metric: str = "cosine") -> None:
        self.dim, self.metric = dim, metric
        self.namespaces: dict[str, dict[str, tuple[list[float], dict[str, Any]]]] = {}

    async def shape(self) -> tuple[int, str]:
        # The `_Index` interface speaks the platform's metric names, as the
        # real wrapper does after reading Pinecone's own.
        return self.dim, {"cosine": "cosine", "dotproduct": "dot", "euclidean": "l2"}[self.metric]

    async def upsert(self, namespace: str, vectors: list[dict[str, Any]]) -> None:
        rows = self.namespaces.setdefault(namespace, {})
        for vector in vectors:
            assert len(vector["values"]) == self.dim, "Pinecone refuses another width"
            for value in vector["metadata"].values():
                assert not isinstance(value, dict), "Pinecone metadata is flat"
            rows[vector["id"]] = (list(vector["values"]), dict(vector["metadata"]))

    @staticmethod
    def _holds(value: Any, op: str, operand: Any) -> bool:
        if op == "$eq":
            return bool(value == operand)
        if op == "$ne":
            return bool(value != operand)
        if value is None:
            return False
        return bool(value >= operand) if op == "$gte" else bool(value <= operand)

    def _matches(self, metadata: dict[str, Any], where: dict[str, Any] | None) -> bool:
        for key, condition in (where or {}).items():
            ops = condition if isinstance(condition, dict) else {"$eq": condition}
            if not all(self._holds(metadata.get(key), op, arg) for op, arg in ops.items()):
                return False
        return True

    def _similarity(self, left: list[float], right: list[float]) -> float:
        if self.metric == "euclidean":
            return math.dist(left, right)
        dot = sum(a * b for a, b in zip(left, right, strict=True))
        if self.metric == "dotproduct":
            return dot
        norm = math.hypot(*left) * math.hypot(*right)
        return dot / norm if norm else 0.0

    async def query(
        self,
        namespace: str,
        vector: list[float],
        top_k: int,
        filter: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        rows = self.namespaces.get(namespace, {})
        scored: list[dict[str, Any]] = [
            {"id": key, "score": self._similarity(vector, values), "metadata": dict(meta)}
            for key, (values, meta) in rows.items()
            if self._matches(meta, filter)
        ]
        # Euclidean answers with distances, nearest first; the others, best first.
        scored.sort(
            key=lambda m: (m["score"] if self.metric == "euclidean" else -m["score"], m["id"])
        )
        return scored[:top_k]

    async def fetch(self, namespace: str, ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        rows = self.namespaces.get(namespace, {})
        return {i: {"values": rows[i][0], "metadata": dict(rows[i][1])} for i in ids if i in rows}

    async def delete(
        self, namespace: str, ids: Sequence[str] | None = None, delete_all: bool = False
    ) -> None:
        if delete_all:
            self.namespaces.pop(namespace, None)
            return
        rows = self.namespaces.get(namespace, {})
        for key in ids or []:
            rows.pop(key, None)

    async def list_ids(self, namespace: str) -> AsyncIterator[list[str]]:
        ids = sorted(self.namespaces.get(namespace, {}))
        for start in range(0, len(ids), 100):
            yield ids[start : start + 100]

    async def counts(self) -> dict[str, int]:
        return {name: len(rows) for name, rows in self.namespaces.items() if rows}

    async def close(self) -> None:
        return None


_METRIC = {"cosine": "cosine", "dot": "dotproduct", "l2": "euclidean"}


class _Faked:
    index: FakeIndex

    @pytest.fixture(autouse=True)
    def _index(self, request: pytest.FixtureRequest) -> None:
        name = request.node.originalname
        dim = 4 if name in _FOUR else 3 if name in _THREE else 2
        callspec = getattr(request.node, "callspec", None)
        metric = callspec.params.get("metric", "cosine") if callspec else "cosine"
        self.index = FakeIndex(dim, _METRIC[metric])

    def make_adapter(self) -> VectorStoreAdapter:
        return PineconeAdapter("test-index", api_key="key", index=self.index)


class TestPineconeAdapter(_Faked, VectorStoreAdapterContract):
    async def established_dim(self, workspace_id: str, kb_id: str) -> int | None:
        return self.index.dim

    async def test_an_empty_collection_is_dropped_to_take_a_new_width(self) -> None:
        """Pinecone instead: the index has one width, so even an emptied or
        dropped namespace refuses another; a new width needs a new index."""
        adapter = self.make_adapter()
        ws, kb, doc = await self.make_tenant()
        await adapter.ensure_collection(ws, kb, 4)
        await adapter.upsert(ws, kb, [self._corpus_chunk(doc, 0, "old", [1.0, 0.0, 0.0, 0.0])])
        await adapter.delete(ws, kb)
        assert isinstance(adapter, PineconeAdapter)
        await adapter.drop(ws, kb)
        with pytest.raises(CollectionWidthError):
            await adapter.ensure_collection(ws, kb, 8)


class TestPineconeCollectionLifecycle(_Faked, CollectionLifecycleContract):
    async def test_drop_removes_the_collection_and_is_idempotent(self) -> None:
        """As the contract, except that it comes back at the index's width."""
        adapter, ws = self._lifecycle(), self._workspace()
        await adapter.create(ws, "kb1", 2, "cosine")
        await adapter.upsert(ws, "kb1", [self._chunk("c1", [1.0, 0.0])])
        await adapter.drop(ws, "kb1")
        assert await adapter.describe(ws, "kb1") is None
        assert await adapter.count(ws, "kb1") == 0
        assert await adapter.dense_search(ws, "kb1", [1.0, 0.0], 5) == []
        await adapter.drop(ws, "kb1")
        await adapter.create(ws, "kb1", 2, "cosine")
        with pytest.raises(CollectionWidthError):
            await adapter.create(ws, "kb1", 3, "cosine")

    async def test_generations_are_separate_collections(self) -> None:
        """As the contract, at the index's one width."""
        adapter, ws = self._lifecycle(), self._workspace()
        await adapter.create(ws, "kb1", 2, "cosine")
        await adapter.create(ws, "kb1-g1", 2, "cosine")
        await adapter.upsert(ws, "kb1", [self._chunk("old", [1.0, 0.0])])
        await adapter.upsert(ws, "kb1-g1", [self._chunk("new", [1.0, 0.0])])
        assert [h.chunk.id for h in await adapter.dense_search(ws, "kb1", [1.0, 0.0], 5)] == ["old"]
        assert [h.chunk.id for h in await adapter.dense_search(ws, "kb1-g1", [1.0, 0.0], 5)] == [
            "new"
        ]
        await adapter.drop(ws, "kb1")
        assert [h.chunk.id for h in await adapter.dense_search(ws, "kb1-g1", [1.0, 0.0], 5)] == [
            "new"
        ]


class TestPineconeAttachedNamespaces(_Faked, AttachableCollectionsContract):
    """A namespace written by another tool, with its own flat metadata."""

    async def make_foreign_collection(
        self, name: str, dim: int, points: list[tuple[str, list[float], dict[str, Any]]]
    ) -> None:
        await self.index.upsert(
            name, [{"id": pid, "values": vec, "metadata": payload} for pid, vec, payload in points]
        )


async def test_the_index_is_resolved_through_the_vendor_client_lazily() -> None:
    """Binding never calls Pinecone: the index is found on first use."""
    adapter = PineconeAdapter().for_connection(params={"index": "kb"}, credential={"api_key": "k"})
    assert adapter._index_obj is None


async def test_the_probe_needs_an_index_and_a_key() -> None:
    found = await PineconeAdapter().probe({"index": ""}, credential=None)
    assert found["ok"] is False and "required" in found["detail"]


async def test_metadata_that_is_not_flat_still_round_trips() -> None:
    adapter = PineconeAdapter("i", api_key="k", index=FakeIndex(2))
    await adapter.ensure_collection("ws", "kb", 2)
    nested = {"page": 3, "headings_path": ["A", "B"], "extra": {"deep": True}}
    await adapter.upsert(
        "ws",
        "kb",
        [Chunk(id="c", document_id="d", ord=0, text="t", embedding=[1.0, 0.0], metadata=nested)],
    )
    (hit,) = await adapter.dense_search("ws", "kb", [1.0, 0.0], 1)
    assert hit.chunk.metadata == nested
    assert [
        h.chunk.id for h in await adapter.dense_search("ws", "kb", [1.0, 0.0], 1, {"page": 3})
    ] == ["c"]
