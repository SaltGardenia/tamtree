# mypy: disable-error-code="import-untyped"
# (pymilvus ships no type information.)
"""The Milvus adapter against a real Milvus 2.5, held to the SDK's suites: the
store contract, collection lifecycle, and attached collections.

Requires Docker. The container is session-scoped and started lazily.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from tamtree_plugin_sdk import Chunk
from tamtree_plugin_sdk.testing import (
    AttachableCollectionsContract,
    CollectionLifecycleContract,
    VectorStoreAdapterContract,
)
from tamtree_plugin_sdk.vectorstore import VectorStoreAdapter
from tamtree_vectorstore_milvus import MilvusAdapter


@pytest.fixture(scope="session")
def milvus_uri() -> Iterator[str]:
    from testcontainers.milvus import MilvusContainer

    with MilvusContainer("milvusdb/milvus:v2.5.10") as container:
        yield container.get_connection_url()


def _adapter(uri: str) -> MilvusAdapter:
    """Built as the platform builds it: the template, then `for_connection`."""
    return MilvusAdapter().for_connection(params={"uri": uri}, credential={})


class _Bound:
    uri: str = ""

    @pytest.fixture(autouse=True)
    def _bind(self, milvus_uri: str) -> None:
        self.uri = milvus_uri

    def make_adapter(self) -> VectorStoreAdapter:
        return _adapter(self.uri)


class TestMilvusAdapter(_Bound, VectorStoreAdapterContract):
    async def established_dim(self, workspace_id: str, kb_id: str) -> int | None:
        info = await _adapter(self.uri).describe(workspace_id, kb_id)
        return info.dim if info is not None else None


class TestMilvusCollectionLifecycle(_Bound, CollectionLifecycleContract):
    pass


class TestMilvusAttachedCollections(_Bound, AttachableCollectionsContract):
    """A collection made with the plain client, as another tool would."""

    foreign: str = ""

    async def make_foreign_collection(
        self, name: str, dim: int, points: list[tuple[str, list[float], dict[str, Any]]]
    ) -> None:
        from pymilvus import DataType, MilvusClient

        self.foreign = name.replace("-", "_")
        client = MilvusClient(uri=self.uri)
        schema = MilvusClient.create_schema(auto_id=False)
        schema.add_field("point_id", DataType.VARCHAR, is_primary=True, max_length=64)
        schema.add_field("vec", DataType.FLOAT_VECTOR, dim=dim)
        schema.add_field("body", DataType.VARCHAR, max_length=1000, nullable=True)
        schema.add_field("page_title", DataType.VARCHAR, max_length=200)
        schema.add_field("lang", DataType.VARCHAR, max_length=8)
        index = MilvusClient.prepare_index_params()
        index.add_index(field_name="vec", index_type="AUTOINDEX", metric_type="COSINE")
        client.create_collection(
            self.foreign, schema=schema, index_params=index, consistency_level="Strong"
        )
        client.insert(
            self.foreign,
            [{"point_id": pid, "vec": vec, **payload} for pid, vec, payload in points],
        )
        client.load_collection(self.foreign)
        client.close()

    async def _attached(self) -> tuple[Any, str]:
        adapter, _name = await super()._attached()
        return adapter, self.foreign


async def test_the_probe_does_the_whole_job(milvus_uri: str) -> None:
    found = await MilvusAdapter().probe({"uri": milvus_uri}, credential=None)
    assert found["ok"] is True and found["round_trip"] is True
    assert found["keyword"] == "scored" and set(found["metrics"]) == {"cosine", "dot", "l2"}


async def test_an_unreachable_server_is_said_plainly() -> None:
    found = await MilvusAdapter().probe({"uri": "http://127.0.0.1:1"}, credential=None)
    assert found["ok"] is False and found["reachable"] is False


async def test_a_euclidean_collection_scores_nearer_higher(milvus_uri: str) -> None:
    adapter = _adapter(milvus_uri)
    ws, key = f"ws{uuid.uuid4().hex[:8]}", "kb"
    await adapter.create(ws, key, 2, "l2")
    await adapter.upsert(
        ws,
        key,
        [
            Chunk(id="near", document_id="d", ord=0, text="near", embedding=[1.0, 0.0]),
            Chunk(id="far", document_id="d", ord=1, text="far", embedding=[5.0, 5.0]),
        ],
    )
    hits = await adapter.dense_search(ws, key, [1.0, 0.0], 2)
    assert [hit.chunk.id for hit in hits] == ["near", "far"]
    assert hits[0].score > hits[1].score
