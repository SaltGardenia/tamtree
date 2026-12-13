# mypy: disable-error-code="import-untyped"
# (asyncpg ships no type information.)
"""The pgvector adapter against a real PostgreSQL with pgvector, held to the
SDK's suites: the store contract, collection lifecycle, and attached tables.

Requires Docker. The container is session-scoped and started lazily.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from tamtree_plugin_sdk.testing import (
    AttachableCollectionsContract,
    CollectionLifecycleContract,
    VectorStoreAdapterContract,
)
from tamtree_plugin_sdk.vectorstore import VectorStoreAdapter
from tamtree_vectorstore_pgvector import PgvectorAdapter

_USER, _PASSWORD, _DB = "byo", "byo-secret", "knowledge"


@pytest.fixture(scope="session")
def postgres() -> Iterator[dict[str, Any]]:
    from testcontainers.postgres import PostgresContainer

    with PostgresContainer(
        "pgvector/pgvector:pg16", username=_USER, password=_PASSWORD, dbname=_DB
    ) as container:
        yield {
            "host": container.get_container_host_ip(),
            "port": int(container.get_exposed_port(5432)),
            "database": _DB,
            "schema": "tamtree",
            "sslmode": "disable",
        }


def _adapter(params: dict[str, Any], **overrides: Any) -> PgvectorAdapter:
    """Built as the platform builds it: the template, then `for_connection`."""
    return PgvectorAdapter().for_connection(
        params={**params, **overrides}, credential={"username": _USER, "password": _PASSWORD}
    )


class _Bound:
    params: dict[str, Any]

    @pytest.fixture(autouse=True)
    def _bind(self, postgres: dict[str, Any]) -> None:
        self.params = postgres

    def make_adapter(self) -> VectorStoreAdapter:
        return _adapter(self.params)


class TestPgvectorAdapter(_Bound, VectorStoreAdapterContract):
    """The shared suite, including every optional block this adapter opts into."""

    async def established_dim(self, workspace_id: str, kb_id: str) -> int | None:
        info = await _adapter(self.params).describe(workspace_id, kb_id)
        return info.dim if info is not None else None


class TestPgvectorCollectionLifecycle(_Bound, CollectionLifecycleContract):
    pass


class TestPgvectorAttachedTables(_Bound, AttachableCollectionsContract):
    """A table made with plain SQL, as another tool would."""

    async def make_foreign_collection(
        self, name: str, dim: int, points: list[tuple[str, list[float], dict[str, Any]]]
    ) -> None:
        import asyncpg

        table = name.replace("-", "_")
        self.foreign = table
        conn = await asyncpg.connect(
            host=self.params["host"],
            port=self.params["port"],
            database=_DB,
            user=_USER,
            password=_PASSWORD,
        )
        try:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await conn.execute("CREATE SCHEMA IF NOT EXISTS tamtree")
            await conn.execute(
                f'CREATE TABLE tamtree."{table}" (point_id text PRIMARY KEY, vec vector({dim}),'
                " body text, page_title text, lang text)"
            )
            for point_id, vector, payload in points:
                await conn.execute(
                    f'INSERT INTO tamtree."{table}" VALUES ($1, $2::vector, $3, $4, $5)',
                    point_id,
                    "[" + ",".join(str(v) for v in vector) + "]",
                    payload.get("body"),
                    payload.get("page_title"),
                    payload.get("lang"),
                )
        finally:
            await conn.close()

    async def _attached(self) -> tuple[Any, str]:
        adapter, _name = await super()._attached()
        return adapter, self.foreign


async def test_the_probe_does_the_whole_job(postgres: dict[str, Any]) -> None:
    found = await PgvectorAdapter().probe(
        postgres, credential={"username": _USER, "password": _PASSWORD}
    )
    assert found["ok"] is True and found["round_trip"] is True
    assert found["reachable"] and found["authenticated"]
    assert set(found["metrics"]) == {"cosine", "dot", "l2"} and found["keyword"] == "scored"


async def test_the_probe_says_the_password_was_refused(postgres: dict[str, Any]) -> None:
    found = await PgvectorAdapter().probe(
        postgres, credential={"username": _USER, "password": "wrong"}
    )
    assert found["ok"] is False and found["authenticated"] is False
    assert "wrong" not in str(found)


async def test_a_dot_product_table_scores_by_inner_product(postgres: dict[str, Any]) -> None:
    adapter = _adapter(postgres)
    ws, key = f"ws{uuid.uuid4().hex[:8]}", "kb"
    from tamtree_plugin_sdk import Chunk

    await adapter.create(ws, key, 2, "dot")
    await adapter.upsert(
        ws,
        key,
        [
            Chunk(id="a", document_id="d", ord=0, text="a", embedding=[2.0, 0.0]),
            Chunk(id="b", document_id="d", ord=1, text="b", embedding=[1.0, 0.0]),
        ],
    )
    hits = await adapter.dense_search(ws, key, [1.0, 0.0], 2)
    assert [hit.chunk.id for hit in hits] == ["a", "b"]
    assert hits[0].score == pytest.approx(2.0)
