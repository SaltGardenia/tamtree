"""Crew segment resilience: the progress-gated heartbeat ticker.

Real (tiny) intervals rather than a fake event loop — the ticker is a plain
asyncio task, and what matters is how it interleaves with the body."""

import asyncio
from typing import Any

import pytest
from langchain_core.messages import ToolMessage
from tamtree_ai.crew.events import CrewEventEmitter, Delegation, reset_delegation, set_delegation
from tamtree_ai.crew.progress import ProgressMiddleware, SegmentProgress, heartbeating
from tamtree_kernel.errors import TamtreeRunError

_TICK = 0.01
_STALL = 0.08


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_a_busy_segment_keeps_beating_past_the_stall_budget() -> None:
    """A parallel delegation is one superstep: the body runs far longer than
    the stall budget, but keeps making progress, so it beats and completes."""
    beats: list[None] = []
    progress = SegmentProgress()
    async with heartbeating(lambda: beats.append(None), progress, interval_s=_TICK, stall_s=_STALL):
        for _ in range(30):  # ~3x the stall budget
            await asyncio.sleep(_TICK)
            progress.touch()
    assert len(beats) >= 10


async def test_a_silent_segment_is_cancelled_and_fails_retryably() -> None:
    """No progress for the stall budget: the ticker stops beating, cancels
    the body itself (so it cannot run on beside its retry) and raises a
    retryable error in its place."""
    reached_end = False
    progress = SegmentProgress()
    with pytest.raises(TamtreeRunError) as raised:
        async with heartbeating(lambda: None, progress, interval_s=_TICK, stall_s=_STALL):
            await asyncio.sleep(10)  # a hung model call
            reached_end = True
    assert not reached_end
    assert raised.value.error.code == "transient.segment_stalled"
    assert raised.value.error.retryable
    current = asyncio.current_task()
    assert current is not None and current.cancelling() == 0  # our cancel was absorbed


async def test_a_cancel_that_is_not_ours_passes_through() -> None:
    """Temporal's cancel (delivered on a heartbeat) must stay a cancel — the
    workflow reads it as a Stop, not a failed segment."""
    progress = SegmentProgress()

    async def body() -> None:
        async with heartbeating(lambda: None, progress, interval_s=_TICK, stall_s=10):
            await asyncio.sleep(10)

    task = asyncio.ensure_future(body())
    await asyncio.sleep(_TICK * 3)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_member_events_past_the_cap_still_count_as_progress(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The evidence run's two busiest members both hit `MEMBER_EVENT_CAP`;
    an event-only gate would have gone quiet on exactly them."""
    from tamtree_ai.crew import events as crew_events

    monkeypatch.setattr(crew_events, "MEMBER_EVENT_CAP", 2)
    clock = _Clock()
    emitter = CrewEventEmitter(run_id="run-1", workspace_id="ws-1", sink=None)
    emitter.progress = SegmentProgress(clock)
    scope = set_delegation(Delegation(delegation_id="call-task", member="looper"))
    try:
        for n in range(5):
            clock.now += 100
            await emitter.on_member_act("looper", "lookup", f"call-{n}")
            assert emitter.progress.idle_s() == 0  # held back, but counted
    finally:
        reset_delegation(scope)


async def test_the_middleware_stamps_a_call_as_it_starts_and_ends() -> None:
    clock = _Clock()
    progress = SegmentProgress(clock)
    middleware = ProgressMiddleware(progress)
    seen: list[float] = []

    async def handler(request: Any) -> ToolMessage:
        seen.append(progress.idle_s())  # stamped on the way in
        clock.now += 250  # a long fetch
        return ToolMessage(content="ok", tool_call_id="t-1")

    clock.now = 100
    await middleware.awrap_tool_call(Any, handler)  # type: ignore[arg-type]
    assert seen == [0]
    assert progress.idle_s() == 0  # and on the way out


async def test_a_call_that_raises_still_stamps_on_the_way_out() -> None:
    clock = _Clock()
    progress = SegmentProgress(clock)
    middleware = ProgressMiddleware(progress)

    async def handler(request: Any) -> Any:
        clock.now += 50
        raise RuntimeError("provider down")

    with pytest.raises(RuntimeError):
        await middleware.awrap_model_call(Any, handler)  # type: ignore[arg-type]
    assert progress.idle_s() == 0


async def test_a_member_call_streaming_only_reasoning_is_not_a_stall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Answer delivery: the evidence run's stall was a member's reasoning
    call, silent until it ended. Its frames now stamp progress, so one that
    reasons for longer than the stall budget finishes, and its reply is not
    streamed as the lead's."""
    from types import SimpleNamespace

    from langchain_core.messages import HumanMessage
    from tamtree_ai.crew.events import (
        reset_activity_hook,
        reset_token_sink,
        set_activity_hook,
        set_token_sink,
    )
    from tamtree_ai.providers.chat_model import get_chat_model
    from tamtree_ai.providers.models import FAKE_PROVIDER, ModelProfile

    def frame(**delta: Any) -> Any:
        delta = {"content": None, "reasoning_content": None, "tool_calls": None, **delta}
        choice = SimpleNamespace(delta=SimpleNamespace(**delta), finish_reason=None)
        return SimpleNamespace(choices=[choice], usage=None, model="m")

    async def frames() -> Any:
        for _ in range(30):  # ~3x the stall budget of reasoning alone
            await asyncio.sleep(_TICK)
            yield frame(reasoning_content="…")
        yield frame(content="The margin is 35.6%.")

    async def fake_acompletion(**kwargs: Any) -> Any:
        return frames()

    profile = ModelProfile(
        id="11111111-1111-1111-1111-111111111111", name="dev", provider=FAKE_PROVIDER, model="m"
    )
    model = get_chat_model(profile)
    monkeypatch.setattr(model.router, "acompletion", fake_acompletion)  # type: ignore[attr-defined]
    tokens: list[str] = []

    async def sink(delta: str) -> None:
        tokens.append(delta)

    progress = SegmentProgress()
    hook = set_activity_hook(progress.touch)
    sink_token = set_token_sink(sink)
    scope = set_delegation(Delegation(delegation_id="call-task", member="Financial Modeler"))
    try:
        async with heartbeating(lambda: None, progress, interval_s=_TICK, stall_s=_STALL):
            reply = await model.ainvoke([HumanMessage("model it")])
    finally:
        reset_delegation(scope)
        reset_token_sink(sink_token)
        reset_activity_hook(hook)
    assert reply.content == "The margin is 35.6%."
    assert tokens == []
