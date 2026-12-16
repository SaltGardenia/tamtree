"""`TenantCheckpointer` against real Postgres (testcontainers): the
`threads`-schema carve-out, tenant-derived thread keys (workspace A can
never rehydrate workspace B's thread from a shared conversation_id), the
GDPR erase path, and pruning."""

from collections.abc import AsyncIterator, Iterator

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from tamtree_ai.crew.checkpointer import TenantCheckpointer
from tamtree_ai.crew.harness import CrewSegmentRunner
from tamtree_ai.testing.fakes import FakeModel
from testcontainers.postgres import PostgresContainer
from tests.test_harness import (
    FixedProfiles,
    MemoryObjectStore,
    StaticFlows,
    _registry,
    _segment,
    crew_flow,
)


@pytest.fixture(scope="module")
def pg_url() -> Iterator[str]:
    with PostgresContainer("postgres:16-alpine") as container:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(5432)
        yield (
            f"postgresql://{container.username}:{container.password}"
            f"@{host}:{port}/{container.dbname}"
        )


@pytest.fixture
async def checkpointer(pg_url: str) -> AsyncIterator[TenantCheckpointer]:
    # Part 1 of the carve-out: the checkpointer tables live in the
    # dedicated `threads` schema — here via the connection's search_path.
    setup = await AsyncConnection.connect(pg_url, autocommit=True)
    await setup.execute("CREATE SCHEMA IF NOT EXISTS threads")
    await setup.close()
    conn = await AsyncConnection.connect(
        pg_url, autocommit=True, options="-c search_path=threads", row_factory=dict_row
    )
    saver = AsyncPostgresSaver(conn)
    tenant = TenantCheckpointer(saver)
    await tenant.setup()
    try:
        yield tenant
    finally:
        await conn.close()


def _runner(model: FakeModel, threads: TenantCheckpointer) -> CrewSegmentRunner:
    return CrewSegmentRunner(
        registry=_registry(),
        flows=StaticFlows(crew_flow()),
        models=FixedProfiles(),
        object_store=MemoryObjectStore(),
        threads=threads,
        model_factory=lambda profile: model,
    )


def _noop(*details: object) -> None:
    return None


async def test_tables_live_in_the_threads_schema(
    checkpointer: TenantCheckpointer, pg_url: str
) -> None:
    conn = await AsyncConnection.connect(pg_url)
    result = await conn.execute(
        "SELECT table_schema FROM information_schema.tables WHERE table_name = 'checkpoints'"
    )
    rows = await result.fetchall()
    await conn.close()
    assert rows == [("threads",)]


async def test_thread_keys_are_tenant_derived(checkpointer: TenantCheckpointer) -> None:
    """Two workspaces sharing a conversation_id can never address each
    other's thread (the key-derivation validation)."""
    model_a = FakeModel(responses=[AIMessage(content="workspace A answer")])
    runner_a = _runner(model_a, checkpointer)
    result_a = await runner_a.run_segment(_segment(run_id="run-a"), heartbeat=_noop)
    assert result_a["kind"] == "final_answer"

    # Same conversation_id, different workspace: a brand-new thread — the
    # model sees the fresh initial message, not workspace A's history.
    model_b = FakeModel(responses=[AIMessage(content="workspace B answer")])
    runner_b = _runner(model_b, checkpointer)
    seg_b = _segment(run_id="run-b")
    seg_b["run"]["workspace_id"] = "ws-2"
    result_b = await runner_b.run_segment(seg_b, heartbeat=_noop)
    assert result_b["kind"] == "final_answer"
    history_b = [str(message.content) for message in model_b.calls[0]]
    assert not any("workspace A answer" in text for text in history_b)


async def test_erase_conversation_forgets_the_thread(checkpointer: TenantCheckpointer) -> None:
    model = FakeModel(
        responses=[AIMessage(content="first answer"), AIMessage(content="second answer")]
    )
    runner = _runner(model, checkpointer)
    await runner.run_segment(_segment(run_id="run-erase"), heartbeat=_noop)

    await checkpointer.erase_conversation("ws-1", "conv-1")

    # Erase -> a later segment on that conversation starts empty.
    await runner.run_segment(_segment(run_id="run-erase-2"), heartbeat=_noop)
    history = [str(message.content) for message in model.calls[-1]]
    assert not any("first answer" in text for text in history)


async def test_erase_conversation_forgets_its_member_threads(
    checkpointer: TenantCheckpointer, pg_url: str
) -> None:
    """A member's thread lives under its conversation's, so erasing the
    conversation erases it. A conversation whose id merely starts the same
    way is left alone."""
    model = FakeModel(responses=[AIMessage(content="a"), AIMessage(content="b")])
    runner = _runner(model, checkpointer)
    for thread in ("conv-1/m/run-1/1/call-task", "conv-10"):
        segment = _segment(run_id="run-member")
        segment["thread_id"] = thread
        await runner.run_segment(segment, heartbeat=_noop)

    await checkpointer.erase_conversation("ws-1", "conv-1")

    assert await _checkpoint_count(pg_url, "ws-1", "conv-1/m/run-1/1/call-task") == 0
    assert await _checkpoint_count(pg_url, "ws-1", "conv-10") > 0


async def _checkpoint_count(pg_url: str, workspace_id: str, conversation_id: str) -> int:
    thread_key = TenantCheckpointer.thread_key(workspace_id, conversation_id)
    conn = await AsyncConnection.connect(pg_url, options="-c search_path=threads")
    result = await conn.execute(
        "SELECT count(*) FROM checkpoints WHERE thread_id = %s", (thread_key,)
    )
    row = await result.fetchone()
    await conn.close()
    assert row is not None
    return int(row[0])


async def test_erase_threads_erases_only_the_named_conversations(
    checkpointer: TenantCheckpointer, pg_url: str
) -> None:
    """`CrewSegmentRunner.erase_threads` (the `SegmentRunner` seam the
    `PrivacyEraseWorkflow` activity calls) drops exactly the given
    conversations' checkpoints — a bystander's thread survives, and erasing an
    already-empty thread is a no-op."""
    model = FakeModel(
        responses=[AIMessage(content="subject answer"), AIMessage(content="bystander answer")]
    )
    runner = _runner(model, checkpointer)
    seg_subject = _segment(run_id="run-p68-subject")
    seg_subject["run"]["conversation_id"] = "conv-p68-subject"
    seg_subject["thread_id"] = "conv-p68-subject"
    await runner.run_segment(seg_subject, heartbeat=_noop)
    seg_bystander = _segment(run_id="run-p68-bystander")
    seg_bystander["run"]["conversation_id"] = "conv-p68-bystander"
    seg_bystander["thread_id"] = "conv-p68-bystander"
    await runner.run_segment(seg_bystander, heartbeat=_noop)
    assert await _checkpoint_count(pg_url, "ws-1", "conv-p68-subject") > 0
    assert await _checkpoint_count(pg_url, "ws-1", "conv-p68-bystander") > 0

    await runner.erase_threads("ws-1", ["conv-p68-subject"])

    assert await _checkpoint_count(pg_url, "ws-1", "conv-p68-subject") == 0
    assert await _checkpoint_count(pg_url, "ws-1", "conv-p68-bystander") > 0

    # Idempotent: a second erase of the now-empty thread does not raise.
    await runner.erase_threads("ws-1", ["conv-p68-subject"])
    assert await _checkpoint_count(pg_url, "ws-1", "conv-p68-bystander") > 0


async def test_prune_keeps_the_thread_resumable(
    checkpointer: TenantCheckpointer, pg_url: str
) -> None:
    model = FakeModel(
        responses=[
            AIMessage(
                content="scratch check",
                tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "call-ls"}],
            ),
            AIMessage(content="midway"),
            AIMessage(content="final after prune"),
        ]
    )
    runner = _runner(model, checkpointer)
    seg = _segment(run_id="run-prune", turn_budget=2)
    seg["run"]["conversation_id"] = "conv-prune"
    seg["thread_id"] = "conv-prune"
    await runner.run_segment(seg, heartbeat=_noop)

    thread_key = TenantCheckpointer.thread_key("ws-1", "conv-prune")
    await checkpointer.prune(thread_key, keep_last=1)

    conn = await AsyncConnection.connect(pg_url, options="-c search_path=threads")
    result = await conn.execute(
        "SELECT count(*) FROM checkpoints WHERE thread_id = %s", (thread_key,)
    )
    row = await result.fetchone()
    await conn.close()
    assert row is not None and row[0] == 1

    # The conversation still resumes correctly from the surviving checkpoint.
    resumed = await runner.run_segment(dict(seg, turn_budget=10), heartbeat=_noop)
    assert resumed["kind"] == "final_answer"


async def test_prune_drops_the_blobs_no_kept_checkpoint_points_at(
    checkpointer: TenantCheckpointer, pg_url: str
) -> None:
    """H-5b: the bytes are in `checkpoint_blobs`, one row per
    channel version. After a prune, every blob left is one a kept checkpoint
    points at, and the thread still resumes."""
    model = FakeModel(
        responses=[
            AIMessage(
                content="scratch check",
                tool_calls=[{"name": "ls", "args": {"path": "/"}, "id": "call-ls"}],
            ),
            AIMessage(content="midway"),
            AIMessage(content="final after prune"),
        ]
    )
    runner = _runner(model, checkpointer)
    seg = _segment(run_id="run-prune-blobs", turn_budget=2)
    seg["run"]["conversation_id"] = "conv-prune-blobs"
    seg["thread_id"] = "conv-prune-blobs"
    await runner.run_segment(seg, heartbeat=_noop)
    thread_key = TenantCheckpointer.thread_key("ws-1", "conv-prune-blobs")

    orphans_sql = """
        SELECT count(*) FROM checkpoint_blobs b
        WHERE b.thread_id = %s AND NOT EXISTS (
          SELECT 1 FROM checkpoints c
          WHERE c.thread_id = b.thread_id AND c.checkpoint_ns = b.checkpoint_ns
            AND (c.checkpoint -> 'channel_versions') ->> b.channel = b.version)
    """

    async def counts() -> tuple[int, int]:
        conn = await AsyncConnection.connect(pg_url, options="-c search_path=threads")
        try:
            blobs = await (
                await conn.execute(
                    "SELECT count(*) FROM checkpoint_blobs WHERE thread_id = %s", (thread_key,)
                )
            ).fetchone()
            orphans = await (await conn.execute(orphans_sql, (thread_key,))).fetchone()
        finally:
            await conn.close()
        assert blobs is not None and orphans is not None
        return int(blobs[0]), int(orphans[0])

    blobs_before, _ = await counts()
    await checkpointer.prune(thread_key, keep_last=1)
    blobs_after, orphans_after = await counts()
    assert orphans_after == 0
    assert blobs_after < blobs_before

    resumed = await runner.run_segment(dict(seg, turn_budget=10), heartbeat=_noop)
    assert resumed["kind"] == "final_answer"


async def test_prune_counts_each_namespace_on_its_own(
    checkpointer: TenantCheckpointer, pg_url: str
) -> None:
    """A subgraph's checkpoints (a non-empty `checkpoint_ns`) are never pruned
    to make room for the root's: each namespace keeps its own latest."""
    thread_key = TenantCheckpointer.thread_key("ws-1", "conv-prune-ns")
    conn = await AsyncConnection.connect(pg_url, options="-c search_path=threads", autocommit=True)
    try:
        for ns, ids in (("", ["a1", "a2", "a3"]), ("sub:1", ["b1"])):
            for checkpoint_id in ids:
                await conn.execute(
                    "INSERT INTO checkpoints (thread_id, checkpoint_ns, checkpoint_id, checkpoint,"
                    " metadata) VALUES (%s, %s, %s, '{\"channel_versions\": {}}', '{}')",
                    (thread_key, ns, checkpoint_id),
                )
        await checkpointer.prune(thread_key, keep_last=1)
        rows = await (
            await conn.execute(
                "SELECT checkpoint_ns, checkpoint_id FROM checkpoints WHERE thread_id = %s"
                " ORDER BY checkpoint_ns",
                (thread_key,),
            )
        ).fetchall()
    finally:
        await conn.close()
    assert [tuple(row) for row in rows] == [("", "a3"), ("sub:1", "b1")]
