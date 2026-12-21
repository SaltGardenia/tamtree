"""Pgvector `MemoryStore`: write/recall by cosine, scope isolation, erase,
and — the load-bearing property — tenant leakage is impossible: even
given workspace A's `scope_key`, workspace B recalls nothing, because FORCE RLS
on `agent_memories` denies the rows."""

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_plugin_sdk.extensions import MemoryRecord
from tamtree_server.agents.pgvector_memory import PgVectorMemoryStore


async def _seed_workspace(admin: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


def _record(scope_key: str, txt: str, embedding: list[float]) -> MemoryRecord:
    return MemoryRecord(
        id=str(uuid.uuid4()),
        scope="user",
        scope_key=scope_key,
        text=txt,
        embedding=embedding,
        metadata={"embed_profile": "fake"},
    )


@pytest.fixture
async def store(engine_role_engine: AsyncEngine) -> AsyncIterator[PgVectorMemoryStore]:
    yield PgVectorMemoryStore(engine_role_engine)


async def test_write_and_recall_by_similarity(
    store: PgVectorMemoryStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    eu = str(uuid.uuid4())
    await store.write(ws, _record(eu, "prefers email over phone", [1.0, 0.0, 0.0, 0.0]))
    await store.write(ws, _record(eu, "lives in Berlin", [0.0, 1.0, 0.0, 0.0]))
    await store.write(ws, _record(eu, "allergic to peanuts", [0.0, 0.0, 1.0, 0.0]))

    hits = await store.recall(ws, "user", eu, [1.0, 0.0, 0.0, 0.0], k=2)
    assert hits[0].text == "prefers email over phone"
    assert len(hits) == 2
    assert all(h.scope == "user" and h.scope_key == eu for h in hits)


async def test_recall_isolates_by_scope_key(
    store: PgVectorMemoryStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    ada, bob = str(uuid.uuid4()), str(uuid.uuid4())
    await store.write(ws, _record(ada, "ada fact", [1.0, 0.0, 0.0, 0.0]))
    await store.write(ws, _record(bob, "bob fact", [1.0, 0.0, 0.0, 0.0]))

    hits = await store.recall(ws, "user", ada, [1.0, 0.0, 0.0, 0.0], k=5)
    assert [h.text for h in hits] == ["ada fact"]


async def test_recall_skips_mismatched_width(
    store: PgVectorMemoryStore, admin_engine: AsyncEngine
) -> None:
    ws = await _seed_workspace(admin_engine)
    eu = str(uuid.uuid4())
    await store.write(ws, _record(eu, "four dims", [1.0, 0.0, 0.0, 0.0]))
    # A query embedded at a different width cannot share a cosine ranking.
    assert await store.recall(ws, "user", eu, [1.0, 0.0], k=5) == []


async def test_erase_by_scope_key(store: PgVectorMemoryStore, admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    ada, bob = str(uuid.uuid4()), str(uuid.uuid4())
    await store.write(ws, _record(ada, "ada fact", [1.0, 0.0, 0.0, 0.0]))
    await store.write(ws, _record(bob, "bob fact", [1.0, 0.0, 0.0, 0.0]))

    await store.erase(ws, scope_key=ada)
    assert await store.recall(ws, "user", ada, [1.0, 0.0, 0.0, 0.0], k=5) == []
    # Other subjects untouched (GDPR erase is subject-scoped).
    assert [h.text for h in await store.recall(ws, "user", bob, [1.0, 0.0, 0.0, 0.0], k=5)] == [
        "bob fact"
    ]


async def test_tenant_leakage_impossible(
    store: PgVectorMemoryStore, admin_engine: AsyncEngine
) -> None:
    ws_a = await _seed_workspace(admin_engine)
    ws_b = await _seed_workspace(admin_engine)
    eu = str(uuid.uuid4())
    await store.write(ws_a, _record(eu, "secret A memory", [1.0, 0.0, 0.0, 0.0]))

    # B recalls with A's exact scope_key + query → FORCE RLS denies the rows.
    leaked = await store.recall(ws_b, "user", eu, [1.0, 0.0, 0.0, 0.0], k=5)
    assert leaked == []
    # A still sees its own.
    assert [h.text for h in await store.recall(ws_a, "user", eu, [1.0, 0.0, 0.0, 0.0], k=5)] == [
        "secret A memory"
    ]
