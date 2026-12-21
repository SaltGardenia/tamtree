"""Acceptance (events): `Last-Event-ID` replay returns exactly the
missed events then live; `seq` is monotonic per run; token deltas ride
pub/sub only (never the replayable stream); terminal events start the TTL."""

import asyncio
from datetime import UTC, datetime

import pytest
from redis.asyncio import Redis
from tamtree_kernel.events import RunCompleteEvent, RunEvent, StepStartEvent, TokenEvent
from tamtree_server.runs.events import RedisRunEventStream


@pytest.fixture
def stream(redis_client: Redis) -> RedisRunEventStream:
    return RedisRunEventStream(redis_client)


def _step_start(run_id: str, step_id: str) -> StepStartEvent:
    return StepStartEvent(
        run_id=run_id,
        seq=0,  # the publisher stamps it
        ts=datetime.now(UTC),
        step_id=step_id,
        node_id=step_id,
        node_type="test.node",
        iteration=None,
    )


def _run_complete(run_id: str) -> RunCompleteEvent:
    return RunCompleteEvent(
        run_id=run_id,
        seq=0,
        ts=datetime.now(UTC),
        status="succeeded",
        output_ref=None,
        duration_ms=5,
        total_cost_usd=0.0,
    )


async def _collect(
    stream: RedisRunEventStream, run_id: str, last_event_id: str | None = None
) -> list[tuple[str, RunEvent]]:
    return [pair async for pair in stream.subscribe(run_id, last_event_id)]


async def test_replay_from_start_is_complete_and_seq_monotonic(
    stream: RedisRunEventStream,
) -> None:
    run_id = "run-full"
    for step in ("a", "b", "c"):
        await stream.publish(_step_start(run_id, step), workspace_id="ws")
    await stream.publish(_run_complete(run_id), workspace_id="ws")

    received = await _collect(stream, run_id)
    assert [event.event for _, event in received] == [
        "step_start",
        "step_start",
        "step_start",
        "run_complete",
    ]
    assert [event.seq for _, event in received] == [1, 2, 3, 4]
    entry_ids = [entry_id for entry_id, _ in received]
    assert entry_ids == sorted(entry_ids)  # stream order is the SSE id order


async def test_last_event_id_replays_exactly_the_missed_events_then_live(
    stream: RedisRunEventStream,
) -> None:
    run_id = "run-reconnect"
    ids = [
        await stream.publish(_step_start(run_id, step), workspace_id="ws")
        for step in ("a", "b", "c")
    ]

    consumer = asyncio.create_task(_collect(stream, run_id, last_event_id=ids[1]))
    await asyncio.sleep(0.2)  # consumer is live-tailing past the replayed backlog
    assert not consumer.done()
    await stream.publish(_run_complete(run_id), workspace_id="ws")

    received = await asyncio.wait_for(consumer, timeout=5)
    assert [event.seq for _, event in received] == [3, 4]  # no gap, no duplicates
    assert [event.event for _, event in received] == ["step_start", "run_complete"]


async def test_token_deltas_ride_pubsub_not_the_stream(
    stream: RedisRunEventStream, redis_client: Redis
) -> None:
    run_id = "run-tokens"
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(f"run:{run_id}:tokens")
    try:
        token = TokenEvent(run_id=run_id, seq=0, ts=datetime.now(UTC), step_id="s1", delta="Hel")
        await stream.publish_token(token)
        message = None
        for _ in range(50):
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.1)
            if message is not None:
                break
        assert message is not None
        assert b'"delta":"Hel"' in message["data"]
        assert await redis_client.exists(f"run:{run_id}:events") == 0  # not replayable
    finally:
        await pubsub.aclose()  # type: ignore[no-untyped-call]


async def test_close_run_starts_post_terminal_ttl(
    stream: RedisRunEventStream, redis_client: Redis
) -> None:
    run_id = "run-ttl"
    await stream.publish(_step_start(run_id, "a"), workspace_id="ws")
    assert await redis_client.ttl(f"run:{run_id}:events") == -1  # no TTL while live
    await stream.close_run(run_id)
    assert 0 < await redis_client.ttl(f"run:{run_id}:events") <= 86_400
    assert 0 < await redis_client.ttl(f"run:{run_id}:seq") <= 86_400


async def test_subscribe_with_tokens_interleaves_live_deltas(
    stream: RedisRunEventStream,
) -> None:
    run_id = "run-sse-tokens"

    async def _collect_tokens() -> list[tuple[str, RunEvent]]:
        return [pair async for pair in stream.subscribe_with_tokens(run_id)]

    consumer = asyncio.create_task(_collect_tokens())
    await asyncio.sleep(0.1)
    await stream.publish(_step_start(run_id, "a"), workspace_id="ws")
    await stream.publish_token(
        TokenEvent(run_id=run_id, seq=0, ts=datetime.now(UTC), step_id="crew", delta="Hi")
    )
    await stream.publish(_run_complete(run_id), workspace_id="ws")
    received = await asyncio.wait_for(consumer, timeout=5)
    kinds = [event.event for _, event in received]
    assert "step_start" in kinds
    assert "token" in kinds
    assert kinds[-1] == "run_complete"
    assert await stream._redis.exists(f"run:{run_id}:events")  # tokens not in stream
