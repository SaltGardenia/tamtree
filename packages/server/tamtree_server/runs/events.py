"""Event fan-out over Redis.

Lifecycle/step events ride the Redis Stream `run:{run_id}:events`
(`XADD MAXLEN ~ 4096`; the key expires 24 h after the terminal event). The
stream entry ID is the SSE `id:` field, so `Last-Event-ID` reconnects replay
from exactly that position natively. Token deltas ride the best-effort
pub/sub channel `run:{run_id}:tokens` and are explicitly excluded from
replay guarantees.

Implements the engine's `EventPublisher` protocol (worker side) plus the
`subscribe` reader the SSE endpoint uses (API side).
"""

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator
from typing import Any, Protocol, runtime_checkable

from redis.asyncio import Redis
from tamtree_kernel.events import RunEvent, TokenEvent, run_event_adapter

__all__ = [
    "FINISHED_STREAM_GRACE_S",
    "RedisRunEventStream",
    "RunEventStream",
    "run_sse_frames",
    "sse_frame",
]

TERMINAL_EVENTS = frozenset({"run_complete", "run_failed"})
POST_TERMINAL_TTL_SECONDS = 86_400  # 24 h
STREAM_MAXLEN = 4096
# A run whose stream has already expired (or finishes with nothing left to
# replay) ends after this grace instead of hanging — the caller falls back to
# `GET …/steps`.
FINISHED_STREAM_GRACE_S = 5.0
# A run parked on a Wait or an approval sends nothing for as long as it waits,
# and proxies and load balancers cut a connection idle for 60 to 100 s; the
# client then reconnects and replays, over and over. An SSE comment line
# every this many seconds of quiet keeps the connection open, and every
# `EventSource` ignores it.
KEEPALIVE_S = 15.0
KEEPALIVE_FRAME = ": keepalive\n\n"


@runtime_checkable
class RunEventStream(Protocol):
    """What the API holds as `deps.events`: the engine's `EventPublisher` plus
    the two reader methods the SSE route needs. `RedisRunEventStream` is the
    transport; `PersistentRunEventSink` wraps it and is substitutable
    here, which is why the API depends on this shape rather than the class."""

    async def publish(self, event: RunEvent, *, workspace_id: str) -> str: ...

    async def publish_token(self, event: TokenEvent) -> None: ...

    async def close_run(self, run_id: str) -> None: ...

    async def claim(self, run_id: str, workspace_id: str) -> None: ...

    async def owner(self, run_id: str) -> str | None: ...

    def subscribe(
        self, run_id: str, last_event_id: str | None = None, *, block_ms: int = 1_000
    ) -> AsyncIterator[tuple[str, RunEvent]]: ...

    def subscribe_with_tokens(
        self, run_id: str, last_event_id: str | None = None, *, block_ms: int = 1_000
    ) -> AsyncIterator[tuple[str, RunEvent]]: ...


def sse_frame(entry_id: str, event_name: str, data: str) -> str:
    return f"id: {entry_id}\nevent: {event_name}\ndata: {data}\n\n"


def _events_key(run_id: str) -> str:
    return f"run:{run_id}:events"


def _seq_key(run_id: str) -> str:
    return f"run:{run_id}:seq"


def _tokens_channel(run_id: str) -> str:
    return f"run:{run_id}:tokens"


def _owner_key(run_id: str) -> str:
    return f"run:{run_id}:ws"


def _text(value: Any) -> str:
    return value.decode() if isinstance(value, bytes) else str(value)


class RedisRunEventStream:
    """Publisher (worker) + reader (API) over one Redis client."""

    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def publish(self, event: RunEvent, *, workspace_id: str) -> str:
        """Stamp the per-run monotonic `seq`, append to the stream, return
        the entry ID (the SSE `id:`). `workspace_id` is part of the
        `EventPublisher` contract for the persisting sink; the live
        transport is already keyed by run and ignores it."""
        entry_id, _stamped = await self.publish_stamped(event, workspace_id=workspace_id)
        return entry_id

    async def publish_stamped(self, event: RunEvent, *, workspace_id: str) -> tuple[str, RunEvent]:
        """`publish`, also returning the seq-stamped event. `seq` is assigned
        here (Redis `INCR`) and is not recoverable from the stream entry ID, so
        `PersistentRunEventSink` — which must store it — needs the stamped copy
        rather than re-deriving one."""
        seq = int(await self._redis.incr(_seq_key(event.run_id)))
        stamped = event.model_copy(update={"seq": seq})
        entry_id = await self._redis.xadd(
            _events_key(event.run_id),
            {"data": stamped.model_dump_json()},
            maxlen=STREAM_MAXLEN,
            approximate=True,
        )
        return _text(entry_id), stamped

    async def publish_token(self, event: TokenEvent) -> None:
        """Best-effort token delta — no replay, no delivery guarantee."""
        await self._redis.publish(_tokens_channel(event.run_id), event.model_dump_json())

    async def close_run(self, run_id: str) -> None:
        """Start the 24 h post-terminal TTL; idempotent."""
        await self._redis.expire(_events_key(run_id), POST_TERMINAL_TTL_SECONDS)
        await self._redis.expire(_seq_key(run_id), POST_TERMINAL_TTL_SECONDS)
        await self._redis.expire(_owner_key(run_id), POST_TERMINAL_TTL_SECONDS)

    async def claim(self, run_id: str, workspace_id: str) -> None:
        """Record which workspace owns this stream.

        A composer turn writes no `runs` row — it is an editing session, not a
        run — so the SSE route has nothing to join against when it needs to
        decide whether the caller may tail `turn_id`. This is that record:
        written by the route that mints the id, *before* the workflow starts,
        so the stream can never be readable before it is owned. Expires with
        the stream it guards."""
        await self._redis.set(_owner_key(run_id), workspace_id, ex=POST_TERMINAL_TTL_SECONDS)

    async def owner(self, run_id: str) -> str | None:
        """The claiming workspace, or None for an unknown/expired id. Callers
        treat both the same way — 404, never "exists but forbidden", so an id
        cannot be probed for existence across tenants."""
        value = await self._redis.get(_owner_key(run_id))
        return _text(value) if value is not None else None

    async def subscribe(
        self,
        run_id: str,
        last_event_id: str | None = None,
        *,
        block_ms: int = 1_000,
    ) -> AsyncIterator[tuple[str, RunEvent]]:
        """Replay every event after `last_event_id` (exclusive; None = from
        the start), then live-tail. Yields (stream entry ID, event) and ends
        after a terminal event."""
        position = last_event_id or "0-0"
        while True:
            batches: Any = await self._redis.xread(
                {_events_key(run_id): position}, count=256, block=block_ms
            )
            for _key, entries in batches or []:
                for raw_id, fields in entries:
                    entry_id = _text(raw_id)
                    data = fields.get(b"data", fields.get("data"))
                    event = run_event_adapter.validate_json(_text(data))
                    yield entry_id, event
                    position = entry_id
                    if event.event in TERMINAL_EVENTS:
                        return

    async def subscribe_with_tokens(
        self,
        run_id: str,
        last_event_id: str | None = None,
        *,
        block_ms: int = 1_000,
    ) -> AsyncIterator[tuple[str, RunEvent]]:
        """Lifecycle replay/tail merged with live token deltas (best-effort).

        Token events use synthetic SSE ids (`token-…`) and are never part of
        the replayable stream.
        """
        queue: asyncio.Queue[tuple[str, RunEvent] | None] = asyncio.Queue()
        done = asyncio.Event()

        async def lifecycle() -> None:
            try:
                async for entry_id, event in self.subscribe(
                    run_id, last_event_id, block_ms=block_ms
                ):
                    await queue.put((entry_id, event))
                    if event.event in TERMINAL_EVENTS:
                        done.set()
                        return
            finally:
                done.set()
                await queue.put(None)

        async def tokens() -> None:
            pubsub = self._redis.pubsub()
            await pubsub.subscribe(_tokens_channel(run_id))
            try:
                while not done.is_set():
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.2)
                    if not message or message.get("type") != "message":
                        continue
                    data = message.get("data")
                    if data is None:
                        continue
                    event = run_event_adapter.validate_json(_text(data))
                    if event.event != "token":
                        continue
                    token_id = f"token-{event.ts.timestamp():.6f}"
                    await queue.put((token_id, event))
            finally:
                await pubsub.aclose()  # type: ignore[no-untyped-call]

        lifecycle_task = asyncio.create_task(lifecycle())
        tokens_task = asyncio.create_task(tokens())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield item
                if item[1].event in TERMINAL_EVENTS:
                    break
        finally:
            done.set()
            lifecycle_task.cancel()
            tokens_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await lifecycle_task
                await tokens_task


async def run_sse_frames(
    events: RunEventStream,
    run_id: str,
    *,
    last_event_id: str | None,
    terminal_at_connect: bool,
    include_tokens: bool = True,
    grace_s: float = FINISHED_STREAM_GRACE_S,
) -> AsyncIterator[str]:
    """The run lifecycle stream as SSE `id:/event:/data:` frames — shared
    by the studio (`/api/runs/{id}/stream`) and public (`/v1/runs/{id}/stream`)
    routes. `last_event_id` replays from exactly that position; `include_tokens`
    merges the best-effort live token deltas (`False` skips the pub/sub channel
    entirely). Replayed lifecycle events never carry tokens (token ids
    are synthetic and non-replayable). A run already terminal at connect ends
    after `grace_s` rather than hanging when its stream has expired."""
    subscribe = events.subscribe_with_tokens if include_tokens else events.subscribe

    async def frames() -> AsyncIterator[str]:
        async for entry_id, event in subscribe(run_id, last_event_id):
            yield sse_frame(entry_id, event.event, event.model_dump_json())

    if terminal_at_connect:
        try:
            async with asyncio.timeout(grace_s):
                async for frame in frames():
                    yield frame
        except TimeoutError:
            return
    else:
        async for frame in with_keepalive(frames(), KEEPALIVE_S):
            yield frame


async def with_keepalive(frames: AsyncIterator[str], interval_s: float) -> AsyncGenerator[str]:
    """`frames`, with `KEEPALIVE_FRAME` whenever `interval_s` passes without
    one. The pending read is never cancelled to send a keepalive (cancelling
    an async generator mid-`await` would close it); it is only waited on
    again."""
    pending: asyncio.Future[str] | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(anext(frames))
            done, _ = await asyncio.wait({pending}, timeout=interval_s)
            if not done:
                yield KEEPALIVE_FRAME
                continue
            finished, pending = pending, None
            try:
                frame = finished.result()
            except StopAsyncIteration:
                return
            yield frame
    finally:
        if pending is not None:
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError, StopAsyncIteration):
                await pending
        aclose = getattr(frames, "aclose", None)
        if aclose is not None:
            await aclose()
