"""Crew segment liveness: heartbeat while the segment makes progress, and
fail it when it stops.

`run_crew_segment` is scheduled with `heartbeat_timeout=90s` so a dead worker
is noticed in 90 s rather than after the 30-minute `start_to_close`. The
harness used to heartbeat once per lead superstep only, and a parallel
delegation is **one** superstep that lasts as long as the slowest member — so
any member past 90 s timed the whole segment out, and the retry re-prompted
over the work (crew-segment-resilience, root causes 1 and 3).

A plain background ticker (the pipeline's `_heartbeating`) would fix the
timeout but also keep a wedged segment alive for the full 30 minutes. So the
ticker here beats only while the segment is making progress, and when it is
not, cancels the segment itself and raises a retryable error. Merely stopping
the beat is not enough: Temporal delivers a cancel only on a heartbeat, so a
segment that stops beating never hears it was given up on and runs on beside
its own retry, on the same thread.

Progress is any model or tool call starting or ending, for the lead or any
member (`ProgressMiddleware`), any event or token the emitter sees —
stamped before `MEMBER_EVENT_CAP` hides it, since a member that loops on a
tool is exactly the one past the cap — and, since answer delivery, any
frame a model call streams, reasoning included (`note_stream_activity`).
"""

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from tamtree_kernel.errors import TamtreeRunError

__all__ = [
    "HEARTBEAT_INTERVAL_S",
    "STALL_S",
    "ProgressMiddleware",
    "SegmentProgress",
    "heartbeating",
]

#: Well inside the activity's 90 s `heartbeat_timeout`.
HEARTBEAT_INTERVAL_S = 15.0
#: How long a segment may go with no progress at all. Not "the longest call
#: timeout + margin": model calls have none of their own (LiteLLM's default
#: `request_timeout` is 6000 s), so a fixed budget is the only bound. Every
#: crew call streams its frames into progress, so this is now how long a
#: call may send nothing at all — a provider that holds back reasoning still
#: looks hung.
STALL_S = 300.0

ToolHandler = Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]


class SegmentProgress:
    """When the segment last did anything. One per segment, shared by the
    lead, every member and the emitter; asyncio-only, so no lock."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._last = clock()

    def touch(self) -> None:
        self._last = self._clock()

    def idle_s(self) -> float:
        return self._clock() - self._last


class ProgressMiddleware(AgentMiddleware[Any, Any, Any]):
    """Stamps progress as each model and tool call starts and ends. First in
    the lead's stack and in each member's, so a call a later middleware
    retries or regenerates still counts."""

    def __init__(self, progress: SegmentProgress) -> None:
        super().__init__()
        self._progress = progress

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        self._progress.touch()
        try:
            return await handler(request)
        finally:
            self._progress.touch()

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        self._progress.touch()
        try:
            return await handler(request)
        finally:
            self._progress.touch()


@contextlib.asynccontextmanager
async def heartbeating(
    heartbeat: Callable[[], None],
    progress: SegmentProgress,
    *,
    interval_s: float = HEARTBEAT_INTERVAL_S,
    stall_s: float = STALL_S,
) -> AsyncIterator[None]:
    """Heartbeat every `interval_s` while `progress` moved in the last
    `stall_s`; past that, cancel the enclosing task and raise
    `transient.segment_stalled` (retryable) in its place.

    A cancel that is not ours — Temporal's, delivered on a heartbeat — passes
    through untouched."""
    body = asyncio.current_task()
    stalled = False

    async def beat() -> None:
        nonlocal stalled
        while True:
            await asyncio.sleep(interval_s)
            if progress.idle_s() > stall_s:
                stalled = True
                if body is not None:
                    body.cancel()
                return
            heartbeat()

    ticker = asyncio.ensure_future(beat())
    try:
        yield
    except asyncio.CancelledError:
        if not stalled or body is None:
            raise
        body.uncancel()
        raise TamtreeRunError.of(
            "transient.segment_stalled",
            f"the crew segment made no progress for {stall_s:.0f} s",
        ) from None
    finally:
        ticker.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await ticker
