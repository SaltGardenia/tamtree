"""The `TamtreeChatModel` adapter — langchain messages in,
LiteLLM's OpenAI-format payloads out. Round-trips run through the real
Router with `mock_response` (the fake-provider seam), so the whole call
path is exercised with no key and no network; the OpenAI-shape translation
helpers are tested against constructed payloads."""

import ast
import asyncio
import json
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import tamtree_ai
from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from litellm.router import Router
from pydantic import ValidationError
from tamtree_ai.providers.chat_model import (
    CascadingChatModel,
    MissingCredentialChatModel,
    ScriptedToolModel,
    TamtreeChatModel,
    _to_chunk,
    _to_result,
    get_cascading_chat_model,
    get_chat_model,
)
from tamtree_ai.providers.models import (
    FAKE_PROVIDER,
    FAKE_RESPONSE,
    MissingCredentialError,
    ModelProfile,
    build_router,
)
from tamtree_ai.testing import provider_errors
from tamtree_ai.tools.arguments import INVALID_ARGUMENTS, TRUNCATED
from tamtree_kernel.errors import TamtreeRunError, classify


def _fake_profile(name: str = "dev") -> ModelProfile:
    return ModelProfile(
        id="11111111-1111-1111-1111-111111111111",
        name=name,
        provider=FAKE_PROVIDER,
        model="fakemodel",
    )


def _litellm_model(profile: ModelProfile, router: Router | None = None) -> TamtreeChatModel:
    """`get_chat_model` for a plain (non-scripted) profile — narrowed back to
    `TamtreeChatModel` so tests can reach `.router`/`.model`."""
    model = get_chat_model(profile, router)
    assert isinstance(model, TamtreeChatModel)
    return model


# -- round-trips through the Router (mock_response, no network) ---------------


def test_sync_generate_roundtrip() -> None:
    model = get_chat_model(_fake_profile())
    result = model.invoke([HumanMessage("ping")])
    assert isinstance(result, AIMessage)
    assert result.content == FAKE_RESPONSE


async def test_async_generate_roundtrip() -> None:
    model = get_chat_model(_fake_profile())
    result = await model.ainvoke([HumanMessage("ping")])
    assert result.content == FAKE_RESPONSE


def test_sync_stream_reassembles_the_response() -> None:
    model = get_chat_model(_fake_profile())
    chunks = list(model.stream([HumanMessage("ping")]))
    assert chunks, "stream yielded nothing"
    assert all(isinstance(chunk, AIMessageChunk) for chunk in chunks)
    assert "".join(str(chunk.content) for chunk in chunks) == FAKE_RESPONSE


async def test_async_stream_reassembles_the_response() -> None:
    model = get_chat_model(_fake_profile())
    parts = [chunk async for chunk in model.astream([HumanMessage("ping")])]
    assert "".join(str(part.content) for part in parts) == FAKE_RESPONSE


# -- Streamed token-usage capture ---------------------------------------


def _delta(content: str, usage: Any = None) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=SimpleNamespace(content=content, tool_calls=None))],
        usage=usage,
    )


def _usage_frame(prompt: int, completion: int) -> Any:
    # An OpenAI-style final frame: empty choices, usage only.
    return SimpleNamespace(
        choices=[],
        usage=SimpleNamespace(
            prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion
        ),
    )


def test_stream_requests_include_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _litellm_model(_fake_profile())
    captured: dict[str, Any] = {}

    def fake_completion(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return iter([])

    monkeypatch.setattr(model.router, "completion", fake_completion)
    list(model._stream([HumanMessage("ping")]))
    assert captured["stream"] is True
    assert captured["stream_options"] == {"include_usage": True}


def test_stream_surfaces_final_empty_choices_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    # The bug this fixes: the trailing empty-`choices` usage frame was dropped,
    # so OpenAI-style streamed spend was invisible. Now it surfaces once, on a
    # content-less chunk, and content chunks carry no usage.
    model = _litellm_model(_fake_profile())
    frames = [_delta("hi"), _delta(" there"), _usage_frame(5, 3)]
    monkeypatch.setattr(model.router, "completion", lambda **kw: iter(frames))

    chunks = list(model._stream([HumanMessage("ping")]))
    with_usage = [
        getattr(c.message, "usage_metadata", None)
        for c in chunks
        if getattr(c.message, "usage_metadata", None)
    ]
    assert with_usage == [{"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}]
    assert "".join(str(c.message.content) for c in chunks) == "hi there"


def test_stream_usage_is_last_wins_no_double_count(monkeypatch: pytest.MonkeyPatch) -> None:
    # A provider that repeats usage on a content frame AND the final frame is
    # counted once (last-wins), never summed — the Anthropic no-double-count
    # guarantee.
    model = _litellm_model(_fake_profile())
    dup = SimpleNamespace(prompt_tokens=5, completion_tokens=3, total_tokens=8)
    frames = [_delta("hi", usage=dup), _usage_frame(5, 3)]
    monkeypatch.setattr(model.router, "completion", lambda **kw: iter(frames))

    chunks = list(model._stream([HumanMessage("ping")]))
    with_usage = [
        getattr(c.message, "usage_metadata", None)
        for c in chunks
        if getattr(c.message, "usage_metadata", None)
    ]
    assert with_usage == [{"input_tokens": 5, "output_tokens": 3, "total_tokens": 8}]
    # Aggregating the whole stream (as LangChain does) yields the usage once.
    agg = chunks[0].message
    for c in chunks[1:]:
        agg = agg + c.message
    assert getattr(agg, "usage_metadata", None) == {
        "input_tokens": 5,
        "output_tokens": 3,
        "total_tokens": 8,
    }


async def test_astream_surfaces_final_usage_frame(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _litellm_model(_fake_profile())

    async def agen() -> Any:
        for frame in [_delta("hi"), _usage_frame(7, 2)]:
            yield frame

    async def fake_acompletion(**kwargs: Any) -> Any:
        assert kwargs["stream_options"] == {"include_usage": True}
        return agen()

    monkeypatch.setattr(model.router, "acompletion", fake_acompletion)
    chunks = [c async for c in model._astream([HumanMessage("ping")])]
    with_usage = [
        getattr(c.message, "usage_metadata", None)
        for c in chunks
        if getattr(c.message, "usage_metadata", None)
    ]
    assert with_usage == [{"input_tokens": 7, "output_tokens": 2, "total_tokens": 9}]


# -- A crew call streams into progress ----------------------


def _frame(
    *,
    content: str | None = None,
    reasoning: str | None = None,
    call: tuple[int, str | None, str | None, str] | None = None,
    finish: str | None = None,
) -> Any:
    """One streamed frame. `call` is (index, id, name, argument text)."""
    tool_calls = None
    if call is not None:
        index, call_id, name, arguments = call
        tool_calls = [
            SimpleNamespace(
                index=index, id=call_id, function=SimpleNamespace(name=name, arguments=arguments)
            )
        ]
    delta = SimpleNamespace(content=content, reasoning_content=reasoning, tool_calls=tool_calls)
    return SimpleNamespace(
        choices=[SimpleNamespace(delta=delta, finish_reason=finish)], usage=None, model="m/x"
    )


async def _crew_call(
    model: TamtreeChatModel,
    frames: list[Any] | Callable[[], AsyncIterator[Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[AIMessage, int, list[str]]:
    """`ainvoke` inside a crew segment: the activity hook and the token
    sink both set. Returns the reply, the stamps and the tokens published."""
    from tamtree_ai.crew.events import (
        reset_activity_hook,
        reset_token_sink,
        set_activity_hook,
        set_token_sink,
    )

    async def frames_of() -> Any:
        for frame in frames if isinstance(frames, list) else ():
            yield frame

    async def fake_acompletion(**kwargs: Any) -> Any:
        assert kwargs["stream"] is True
        assert kwargs["stream_options"] == {"include_usage": True}
        return frames_of() if isinstance(frames, list) else frames()

    monkeypatch.setattr(model.router, "acompletion", fake_acompletion)
    stamps: list[None] = []
    tokens: list[str] = []

    async def sink(delta: str) -> None:
        tokens.append(delta)

    hook = set_activity_hook(lambda: stamps.append(None))
    sink_token = set_token_sink(sink)
    try:
        reply = await model.ainvoke([HumanMessage("ping")])
    finally:
        reset_token_sink(sink_token)
        reset_activity_hook(hook)
    return reply, len(stamps), tokens


async def test_a_crew_call_stamps_every_frame_and_answers_whole(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reasoning-only and tool-call frames count as activity, the reply is
    reassembled as the non-streamed call would return it, and nothing reaches
    the chat as tokens — the lead's text still goes out with its message."""
    frames = [
        _frame(reasoning="Let me think"),
        _frame(reasoning=" about margins."),
        _frame(content="Checking."),
        _frame(call=(0, "call_1", "lookup", '{"order')),
        _frame(call=(0, None, None, '_id": "42"}')),
        _frame(finish="tool_calls"),
        _usage_frame(11, 4),
    ]
    reply, stamps, tokens = await _crew_call(_litellm_model(_fake_profile()), frames, monkeypatch)

    assert stamps == len(frames)
    assert tokens == []
    assert reply.content == "Checking."
    assert reply.tool_calls == [
        {"name": "lookup", "args": {"order_id": "42"}, "id": "call_1", "type": "tool_call"}
    ]
    assert reply.usage_metadata == {"input_tokens": 11, "output_tokens": 4, "total_tokens": 15}


async def test_a_crew_call_cut_mid_arguments_is_marked_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Still applies to the reassembled reply: half-written arguments
    on a `length` finish are marked, not raised."""
    frames = [_frame(call=(0, "call_1", "write", '{"body": "half')), _frame(finish="length")]
    reply, _, _ = await _crew_call(_litellm_model(_fake_profile()), frames, monkeypatch)

    [call] = reply.tool_calls
    assert call["args"] == {INVALID_ARGUMENTS: '{"body": "half', TRUNCATED: True}


async def test_a_crew_call_streams_through_the_real_router() -> None:
    """LiteLLM's own stream objects reassemble too (mock_response, no network)."""
    from tamtree_ai.crew.events import reset_activity_hook, set_activity_hook

    stamps: list[None] = []
    hook = set_activity_hook(lambda: stamps.append(None))
    try:
        reply = await get_chat_model(_fake_profile()).ainvoke([HumanMessage("ping")])
    finally:
        reset_activity_hook(hook)
    assert reply.content == FAKE_RESPONSE
    assert stamps


def _paced(count: int, every_s: float) -> Callable[[], AsyncIterator[Any]]:
    async def frames() -> AsyncIterator[Any]:
        for _ in range(count):
            await asyncio.sleep(every_s)
            yield _frame(reasoning="…")
        yield _frame(content="Done.", finish="stop")

    return frames


async def test_a_crew_call_silent_past_the_idle_timeout_fails_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A call that stops sending fails as one retryable provider error,
    long before the segment's stall budget would notice."""
    from tamtree_ai.providers import chat_model as providers

    monkeypatch.setattr(providers, "CREW_CALL_IDLE_S", 0.05)

    async def goes_quiet() -> AsyncIterator[Any]:
        yield _frame(reasoning="Let me think")
        await asyncio.sleep(10)
        yield _frame(content="never")

    with pytest.raises(TamtreeRunError) as raised:
        await _crew_call(_litellm_model(_fake_profile()), goes_quiet, monkeypatch)
    assert raised.value.error.code == "transient.llm_provider"
    assert raised.value.error.retryable
    assert "sent nothing for" in raised.value.error.message


async def test_a_crew_call_streaming_steadily_runs_to_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The evidence run's 306 s call succeeded: steady frames are never cut
    by the idle timeout, however long the call — only the deadline ends it."""
    from tamtree_ai.providers import chat_model as providers

    monkeypatch.setattr(providers, "CREW_CALL_IDLE_S", 0.05)
    monkeypatch.setattr(providers, "CREW_CALL_DEADLINE_S", 2.0)
    reply, stamps, _ = await _crew_call(
        _litellm_model(_fake_profile()), _paced(30, 0.01), monkeypatch
    )  # ~6x the idle timeout
    assert reply.content == "Done."
    assert stamps == 31

    monkeypatch.setattr(providers, "CREW_CALL_DEADLINE_S", 0.1)
    with pytest.raises(TamtreeRunError) as raised:
        await _crew_call(_litellm_model(_fake_profile()), _paced(30, 0.01), monkeypatch)
    assert "did not finish within" in raised.value.error.message


async def test_outside_a_crew_a_call_does_not_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pipeline `ai` nodes keep today's request: no hook, no `stream`."""
    model = _litellm_model(_fake_profile())
    seen: dict[str, Any] = {}

    async def fake_acompletion(**kwargs: Any) -> Any:
        seen.update(kwargs)
        message = SimpleNamespace(content="ok", tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=None, model="")

    monkeypatch.setattr(model.router, "acompletion", fake_acompletion)
    assert (await model.ainvoke([HumanMessage("ping")])).content == "ok"
    assert "stream" not in seen


async def test_a_crew_reply_the_safety_filter_stopped_is_a_refusal_not_silence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LiteLLM maps Anthropic's `refusal` and Gemini's `SAFETY` to
    `content_filter`. It used to arrive as an empty, completed turn."""
    frames = [_frame(content="I", finish=None), _frame(content="", finish="content_filter")]
    with pytest.raises(TamtreeRunError) as raised:
        await _crew_call(_litellm_model(_fake_profile()), frames, monkeypatch)
    assert raised.value.error.code == "workflow.model_request_rejected"
    assert raised.value.error.model_profile == "dev"
    assert "safety filter" in raised.value.error.message


async def test_a_plain_call_the_safety_filter_stopped_is_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model = _litellm_model(_fake_profile())

    async def fake_acompletion(**kwargs: Any) -> Any:
        message = SimpleNamespace(content="", tool_calls=None)
        choice = SimpleNamespace(message=message, finish_reason="content_filter")
        return SimpleNamespace(choices=[choice], usage=None, model="")

    monkeypatch.setattr(model.router, "acompletion", fake_acompletion)
    with pytest.raises(TamtreeRunError) as raised:
        await model.ainvoke([HumanMessage("ping")])
    assert raised.value.error.code == "workflow.model_request_rejected"


def test_shared_router_is_reused() -> None:
    """Workers build one Router from the DB and hand it to every profile."""
    profile = _fake_profile()
    router = build_router([profile])
    model = _litellm_model(profile, router)
    assert model.router is router
    assert model.model == profile.name
    assert model._llm_type == "tamtree-litellm"


def test_bind_tools_formats_openai_tools() -> None:
    def lookup_order(order_id: str) -> str:
        """Look up one order by id."""
        return order_id

    model = get_chat_model(_fake_profile())
    bound = model.bind_tools([lookup_order], tool_choice="auto")
    kwargs: dict[str, Any] = bound.kwargs  # type: ignore[attr-defined]
    assert kwargs["tool_choice"] == "auto"
    [tool] = kwargs["tools"]
    assert tool["type"] == "function"
    assert tool["function"]["name"] == "lookup_order"


# -- OpenAI-shape translation ---------------------------------------------------


def _completion(message: Any, usage: Any = None) -> Any:
    return SimpleNamespace(
        choices=[SimpleNamespace(message=message)], usage=usage, model="anthropic/claude-sonnet-5"
    )


def test_to_result_parses_tool_calls_and_usage() -> None:
    message = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                id="call_1",
                function=SimpleNamespace(
                    name="lookup_order", arguments=json.dumps({"order_id": "42"})
                ),
            )
        ],
    )
    usage = SimpleNamespace(prompt_tokens=11, completion_tokens=7, total_tokens=18)
    result = _to_result(_completion(message, usage))
    [generation] = result.generations
    ai_message = generation.message
    assert isinstance(ai_message, AIMessage)
    assert ai_message.content == ""  # null content on tool-call turns
    assert ai_message.tool_calls == [
        {"name": "lookup_order", "args": {"order_id": "42"}, "id": "call_1", "type": "tool_call"}
    ]
    assert ai_message.usage_metadata == {"input_tokens": 11, "output_tokens": 7, "total_tokens": 18}
    assert ai_message.response_metadata["model"] == "anthropic/claude-sonnet-5"


def test_to_result_handles_empty_arguments() -> None:
    message = SimpleNamespace(
        content="",
        tool_calls=[
            SimpleNamespace(id="call_2", function=SimpleNamespace(name="ping", arguments=""))
        ],
    )
    [generation] = _to_result(_completion(message)).generations
    assert generation.message.tool_calls[0]["args"] == {}  # type: ignore[attr-defined]


def test_unparseable_tool_call_arguments_are_marked_not_raised() -> None:
    """revised after run 01a1a43a: raising here failed the whole run as
    `platform.unexpected`. The call is marked instead, with the raw text, so
    `ToolArgumentsMiddleware` can tell the model what went wrong."""
    message = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                id="call_3",
                function=SimpleNamespace(
                    name="web_fetch", arguments='{"input": https://example.com}'
                ),
            )
        ],
    )
    [call] = _to_result(_completion(message)).generations[0].message.tool_calls  # type: ignore[attr-defined]
    assert call["name"] == "web_fetch"
    assert call["id"] == "call_3"
    assert call["args"] == {INVALID_ARGUMENTS: '{"input": https://example.com}', TRUNCATED: False}


def test_truncated_tool_call_arguments_are_marked_as_truncated() -> None:
    message = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                id="call_4",
                function=SimpleNamespace(name="place_order", arguments='{"order_id": "42'),
            )
        ],
    )
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=message, finish_reason="length")], usage=None, model="m"
    )
    [call] = _to_result(response).generations[0].message.tool_calls  # type: ignore[attr-defined]
    assert call["args"][TRUNCATED] is True


def test_to_chunk_carries_tool_call_deltas() -> None:
    delta = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                id="call_1",
                index=0,
                function=SimpleNamespace(name="lookup_order", arguments='{"order'),
            )
        ],
    )
    chunk = _to_chunk(SimpleNamespace(choices=[SimpleNamespace(delta=delta)], usage=None))
    assert chunk is not None
    message = chunk.message
    assert isinstance(message, AIMessageChunk)
    [tool_chunk] = message.tool_call_chunks
    assert tool_chunk["name"] == "lookup_order"
    assert tool_chunk["args"] == '{"order'
    assert tool_chunk["index"] == 0


def test_to_chunk_skips_choiceless_frames() -> None:
    assert _to_chunk(SimpleNamespace(choices=[], usage=None)) is None


# -- CascadingChatModel ------------------------------------------------------


class FakeCascadeModel(BaseChatModel):
    """Scripted inner model: a fixed reply, optionally raising before any
    output (`fail`) or after the first streamed chunk (`fail_mid_stream`)."""

    label: str
    reply: str = "ok"
    fail: bool = False
    fail_mid_stream: bool = False
    calls: int = 0
    seen_kwargs: dict[str, Any] | None = None

    @property
    def _llm_type(self) -> str:
        return "fake-cascade"

    def _result(self) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content=self.reply))])

    def _maybe_fail(self, kwargs: dict[str, Any]) -> None:
        self.calls += 1
        self.seen_kwargs = kwargs
        if self.fail:
            raise RuntimeError(f"{self.label} exploded")

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self._maybe_fail(kwargs)
        return self._result()

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self._maybe_fail(kwargs)
        return self._result()

    def _chunks(self) -> list[ChatGenerationChunk]:
        half = len(self.reply) // 2 or 1
        return [
            ChatGenerationChunk(message=AIMessageChunk(content=part))
            for part in (self.reply[:half], self.reply[half:])
            if part
        ]

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        self._maybe_fail(kwargs)
        for index, chunk in enumerate(self._chunks()):
            yield chunk
            if self.fail_mid_stream and index == 0:
                raise RuntimeError(f"{self.label} died mid-stream")

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        self._maybe_fail(kwargs)
        for index, chunk in enumerate(self._chunks()):
            yield chunk
            if self.fail_mid_stream and index == 0:
                raise RuntimeError(f"{self.label} died mid-stream")


def _ping() -> list[HumanMessage]:
    return [HumanMessage("ping")]


def test_cascade_requires_at_least_one_model() -> None:
    with pytest.raises(ValidationError, match="at least one model"):
        CascadingChatModel(models=[])


def test_cascade_accepts_first_when_adequate() -> None:
    first = FakeCascadeModel(label="small", reply="fine")
    second = FakeCascadeModel(label="big", reply="unused")
    cascading = CascadingChatModel(models=[first, second])
    result = cascading.invoke(_ping())
    assert result.content == "fine"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert outcome.candidate is first
    assert outcome.escalated is False
    assert [record.outcome for record in outcome.attempts] == ["accepted"]
    assert second.calls == 0


async def test_cascade_async_escalates_to_second_on_inadequate_text() -> None:
    first = FakeCascadeModel(label="small", reply="weak")
    second = FakeCascadeModel(label="big", reply="strong")
    cascading = CascadingChatModel(
        models=[first, second], should_escalate=lambda text: text == "weak"
    )
    result = await cascading.ainvoke(_ping())
    assert result.content == "strong"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert outcome.candidate is second
    assert outcome.escalated is True
    assert [record.outcome for record in outcome.attempts] == ["escalated", "accepted"]


def test_cascade_sync_escalates_to_second_on_inadequate_text() -> None:
    first = FakeCascadeModel(label="small", reply="weak")
    second = FakeCascadeModel(label="big", reply="strong")
    cascading = CascadingChatModel(
        models=[first, second], should_escalate=lambda text: text == "weak"
    )
    assert cascading.invoke(_ping()).content == "strong"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert [record.outcome for record in outcome.attempts] == ["escalated", "accepted"]


async def test_cascade_all_escalate_accepts_last() -> None:
    first = FakeCascadeModel(label="small", reply="weak")
    second = FakeCascadeModel(label="big", reply="also weak")
    cascading = CascadingChatModel(models=[first, second], should_escalate=lambda _t: True)
    result = await cascading.ainvoke(_ping())
    assert result.content == "also weak"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert outcome.candidate is second
    assert outcome.attempts[-1].outcome == "accepted"


async def test_cascade_fails_over_on_provider_error() -> None:
    first = FakeCascadeModel(label="small", fail=True)
    second = FakeCascadeModel(label="big", reply="rescued")
    cascading = CascadingChatModel(models=[first, second])
    result = await cascading.ainvoke(_ping())
    assert result.content == "rescued"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert [record.outcome for record in outcome.attempts] == ["error", "accepted"]
    assert outcome.attempts[0].error == "small exploded"
    assert outcome.escalated is True


async def test_cascade_all_errors_reraise_the_underlying_error() -> None:
    first = FakeCascadeModel(label="small", fail=True)
    second = FakeCascadeModel(label="big", fail=True)
    cascading = CascadingChatModel(models=[first, second])
    with pytest.raises(RuntimeError, match="big exploded"):
        await cascading.ainvoke(_ping())
    with pytest.raises(RuntimeError, match="big exploded"):
        cascading.invoke(_ping())


async def test_cascade_astream_yields_from_first_model() -> None:
    first = FakeCascadeModel(label="small", reply="streamed")
    second = FakeCascadeModel(label="big", reply="unused")
    cascading = CascadingChatModel(models=[first, second])
    parts = [chunk async for chunk in cascading.astream(_ping())]
    assert "".join(str(part.content) for part in parts) == "streamed"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert outcome.candidate is first
    assert second.calls == 0


async def test_cascade_astream_fails_over_before_first_chunk() -> None:
    first = FakeCascadeModel(label="small", fail=True)
    second = FakeCascadeModel(label="big", reply="rescued")
    cascading = CascadingChatModel(models=[first, second])
    parts = [chunk async for chunk in cascading.astream(_ping())]
    assert "".join(str(part.content) for part in parts) == "rescued"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert outcome.candidate is second
    assert [record.outcome for record in outcome.attempts] == ["error", "accepted"]


def test_cascade_sync_stream_fails_over_before_first_chunk() -> None:
    first = FakeCascadeModel(label="small", fail=True)
    second = FakeCascadeModel(label="big", reply="rescued")
    cascading = CascadingChatModel(models=[first, second])
    parts = list(cascading.stream(_ping()))
    assert "".join(str(part.content) for part in parts) == "rescued"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert [record.outcome for record in outcome.attempts] == ["error", "accepted"]


async def test_cascade_streaming_ignores_should_escalate() -> None:
    """Streaming never escalates on content — tokens already went out."""
    first = FakeCascadeModel(label="small", reply="weak")
    second = FakeCascadeModel(label="big", reply="strong")
    cascading = CascadingChatModel(models=[first, second], should_escalate=lambda _t: True)
    parts = [chunk async for chunk in cascading.astream(_ping())]
    assert "".join(str(part.content) for part in parts) == "weak"
    outcome = cascading.last_outcome
    assert outcome is not None
    assert outcome.candidate is first
    assert outcome.escalated is False
    assert second.calls == 0


async def test_cascade_mid_stream_error_propagates() -> None:
    """Past the first chunk there is no failover: the error surfaces."""
    first = FakeCascadeModel(label="small", reply="ab", fail_mid_stream=True)
    second = FakeCascadeModel(label="big", reply="unused")
    received: list[str] = []
    cascading = CascadingChatModel(models=[first, second])
    with pytest.raises(RuntimeError, match="died mid-stream"):
        async for chunk in cascading.astream(_ping()):
            received.append(str(chunk.content))
    assert received == ["a"]
    assert second.calls == 0


def test_cascade_bind_tools_forwards_tools_to_inner_models() -> None:
    def lookup_order(order_id: str) -> str:
        """Look up one order by id."""
        return order_id

    first = FakeCascadeModel(label="small", reply="weak")
    second = FakeCascadeModel(label="big", reply="strong")
    cascading = CascadingChatModel(
        models=[first, second], should_escalate=lambda text: text == "weak"
    )
    bound = cascading.bind_tools([lookup_order], tool_choice="auto")
    result = bound.invoke(_ping())
    assert isinstance(result, AIMessage)
    assert result.content == "strong"
    for model in (first, second):
        assert model.seen_kwargs is not None
        assert model.seen_kwargs["tool_choice"] == "auto"
        [tool] = model.seen_kwargs["tools"]
        assert tool["function"]["name"] == "lookup_order"
    assert cascading.last_outcome is None  # binding copies; the original is untouched


def test_get_cascading_chat_model_builds_one_shared_router() -> None:
    primary = ModelProfile(
        id="11111111-1111-1111-1111-111111111111",
        name="primary",
        provider=FAKE_PROVIDER,
        model="fakemodel",
        params={"mock_response": "primary answer"},
    )
    fallback = ModelProfile(
        id="22222222-2222-2222-2222-222222222222",
        name="fallback",
        provider=FAKE_PROVIDER,
        model="fakemodel",
        params={"mock_response": "fallback answer"},
    )
    cascading = get_cascading_chat_model([primary, fallback])
    inner = [model for model in cascading.models if isinstance(model, TamtreeChatModel)]
    assert len(inner) == 2
    assert inner[0].router is inner[1].router
    assert [model.model for model in inner] == ["primary", "fallback"]
    assert cascading.invoke(_ping()).content == "primary answer"


def test_get_cascading_chat_model_reuses_a_passed_router() -> None:
    profile = _fake_profile("solo")
    router = build_router([profile])
    cascading = get_cascading_chat_model([profile], router)
    [inner] = cascading.models
    assert isinstance(inner, TamtreeChatModel)
    assert inner.router is router
    assert cascading._llm_type == "tamtree-cascade"


# -- ScriptedToolModel (dev-only tool-call driver) ------------------


def _scripted_profile() -> ModelProfile:
    return ModelProfile(
        id="22222222-2222-2222-2222-222222222222",
        name="Scripted HiL (dev)",
        provider=FAKE_PROVIDER,
        model="fakemodel",
        params={
            "scripted_tool": {
                "tool_name": "send_refund",
                "tool_input": {"message": "Refund #4021"},
                "prelude": "I'll send that refund now.",
                "final_text": "Done — sent.",
                "reject_text": "I won't send it.",
            }
        },
    )


def _tool_result_message(message: str) -> ToolMessage:
    # The shape `runtime_tool` wraps a successful `dev.action` result in.
    content = json.dumps({"output": {"performed": True, "detail": {"message": message}}})
    return ToolMessage(content=content, tool_call_id="call-send_refund")


def test_get_chat_model_returns_scripted_tool_model_for_scripted_fake_profile() -> None:
    model = get_chat_model(_scripted_profile())
    assert isinstance(model, ScriptedToolModel)
    assert model.tool_name == "send_refund"
    assert model._llm_type == "tamtree-scripted-tool"
    # A plain fake profile (no scripted_tool) still routes through LiteLLM.
    assert isinstance(get_chat_model(_fake_profile()), TamtreeChatModel)


def test_scripted_model_first_turn_emits_the_tool_call() -> None:
    model = get_chat_model(_scripted_profile())
    reply = model.invoke([HumanMessage(content="please refund my order")])
    assert reply.content == "I'll send that refund now."
    assert [call["name"] for call in reply.tool_calls] == ["send_refund"]
    assert reply.tool_calls[0]["args"] == {"input": {"message": "Refund #4021"}}
    assert reply.usage_metadata is not None and reply.usage_metadata["output_tokens"] >= 1


def test_scripted_model_after_completed_tool_gives_final_and_echoes_effective_args() -> None:
    model = get_chat_model(_scripted_profile())
    messages: list[BaseMessage] = [
        HumanMessage(content="refund it"),
        AIMessage(content="", tool_calls=[]),
        _tool_result_message("Refund #9999 (edited)"),
    ]
    reply = model.invoke(messages)
    assert reply.tool_calls == []
    # The effective (possibly edited) message is echoed, so an edit-args
    # approval is observable in the final answer.
    assert reply.content == "Done — sent. (Refund #9999 (edited))"


def test_a_repeating_script_makes_the_same_call_until_enough_results() -> None:
    """The dev loop guard demo: `repeat` keeps the same call coming, each
    with its own id, until the thread holds that many results."""
    from tamtree_ai.providers.chat_model import ScriptedToolModel

    model = ScriptedToolModel.from_script(
        {"tool_name": "check", "tool_input": {"service": "billing"}, "repeat": 3}
    )
    thread: list[BaseMessage] = [HumanMessage(content="is billing up?")]
    ids = []
    for _ in range(3):
        reply = model.invoke(thread)
        assert [call["name"] for call in reply.tool_calls] == ["check"]
        ids.append(reply.tool_calls[0]["id"])
        thread += [reply, ToolMessage(content='{"error": "down"}', tool_call_id=ids[-1])]
    assert len(set(ids)) == 3
    assert model.invoke(thread).tool_calls == []


def test_scripted_model_after_rejected_tool_gives_refusal() -> None:
    model = get_chat_model(_scripted_profile())
    # A rejection injects the reject text (not a JSON tool result).
    messages: list[BaseMessage] = [
        HumanMessage(content="refund it"),
        ToolMessage(content="Tool execution rejected: not today", tool_call_id="call-send_refund"),
    ]
    reply = model.invoke(messages)
    assert reply.tool_calls == []
    assert reply.content == "I won't send it."


async def test_scripted_model_streams_content_with_usage_on_the_final_chunk() -> None:
    model = ScriptedToolModel(tool_name="t", tool_input={}, prelude="", final_text="all done")
    chunks = [chunk async for chunk in model.astream([_tool_result_message("")])]
    assert "".join(str(chunk.content) for chunk in chunks) == "all done"
    assert any(chunk.usage_metadata is not None for chunk in chunks)


# -- a profile that may not be called ------------------------------------------


def _keyless_bedrock() -> ModelProfile:
    return ModelProfile(
        id="22222222-2222-2222-2222-222222222222",
        name="bedrock",
        provider="bedrock",
        model="us.anthropic.claude-haiku-4-5",
    )


async def test_keyless_bedrock_model_raises_on_call_not_on_build() -> None:
    """Built without error (the harness builds every route candidate up front),
    refused on the call — before any network, with the fix in the message."""
    model = get_chat_model(_keyless_bedrock())
    assert isinstance(model, MissingCredentialChatModel)
    with pytest.raises(MissingCredentialError, match="no AWS access key"):
        await model.bind_tools([]).ainvoke(_ping())


async def test_cascade_fails_over_past_a_keyless_bedrock_profile() -> None:
    for cascading in (
        CascadingChatModel(
            models=[get_chat_model(_keyless_bedrock()), get_chat_model(_fake_profile())]
        ),
        get_cascading_chat_model([_keyless_bedrock(), _fake_profile()]),
    ):
        result = await cascading.ainvoke(_ping())
        assert result.content == FAKE_RESPONSE
        outcome = cascading.last_outcome
        assert outcome is not None
        assert [record.outcome for record in outcome.attempts] == ["error", "accepted"]


# -- provider errors are translated at the call (provider_failure) -------------


def _profile_on(name: str, model: str, provider: str = FAKE_PROVIDER) -> ModelProfile:
    return ModelProfile(id=f"id-{name}", name=name, provider=provider, model=model)


def _raising_per_model(errors: dict[str, Callable[[], Exception]]) -> Callable[..., Any]:
    """A stand-in for `litellm.acompletion` (what the Router calls) that raises
    the scripted error for the deployment's model."""

    async def call(**kwargs: Any) -> Any:
        raise errors[kwargs["model"].split("/", 1)[-1]]()

    return call


async def test_chat_model_raises_the_provider_failure_on_ainvoke_and_astream() -> None:
    model = get_chat_model(_profile_on("Bedrock_Haiku", "haiku", provider=FAKE_PROVIDER))
    assert isinstance(model, TamtreeChatModel)
    model.provider = "bedrock"
    denied = _raising_per_model({"haiku": provider_errors.bedrock_marketplace_denial})
    with patch("litellm.acompletion", denied):
        with pytest.raises(TamtreeRunError) as raised:
            await model.ainvoke(_ping())
        assert raised.value.error.code == "resource.model_access_denied"
        assert "Amazon Bedrock refused model profile “Bedrock_Haiku”" in str(raised.value)
        with pytest.raises(TamtreeRunError, match="Model access is denied"):
            async for _ in model.astream(_ping()):
                pass


async def test_cascade_surfaces_the_denial_of_the_profile_it_ended_on() -> None:
    """Failover still works on a translated error (it is an `Exception`), and
    the error that surfaces names the profile that refused last — not the
    first one, and not "the model provider"."""
    cascading = get_cascading_chat_model(
        [_profile_on("Small", "small"), _profile_on("Bedrock_Haiku", "haiku")]
    )
    for inner in cascading.models:
        assert isinstance(inner, TamtreeChatModel)
        inner.provider = "bedrock"
    errors = {
        "small": provider_errors.model_not_found,
        "haiku": provider_errors.bedrock_marketplace_denial,
    }
    with (
        patch("litellm.acompletion", _raising_per_model(errors)),
        pytest.raises(TamtreeRunError) as raised,
    ):
        await cascading.ainvoke(_ping())
    assert raised.value.error.code == "resource.model_access_denied"
    assert "“Bedrock_Haiku”" in raised.value.error.message
    assert classify(raised.value).code == "resource.model_access_denied"


# -- every model call that can fail a run goes through `translating` -----------

_MODEL_CALLS = frozenset({"acompletion", "completion", "aembedding", "embedding"})

#: Call sites that deliberately sit outside `translating`, and why.
_UNTRANSLATED = {
    # "Test connection" returns the provider's sentence as a result; it never raises.
    ("models.py", "test_connection"),
    # Its only caller, `_stream_turn`, wraps both the call and the stream it returns.
    ("nodes.py", "_agent_completion"),
    # A failed rerank keeps the original order; a failed extraction contributes nothing.
    ("rerankers.py", "rerank"),
    ("graph_extract.py", "extract_graph"),
}


def _untranslated_calls(path: Path) -> list[tuple[str, str, int]]:
    tree = ast.parse(path.read_text())
    covered: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.With | ast.AsyncWith) and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Name)
            and item.context_expr.func.id == "translating"
            for item in node.items
        ):
            covered.update(id(inner) for inner in ast.walk(node))
    found: list[tuple[str, str, int]] = []
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in _MODEL_CALLS
                and id(node) not in covered
            ):
                found.append((path.name, function.name, node.lineno))
    return found


def test_every_model_call_translates_provider_errors() -> None:
    """A model call outside `translating` fails a run as `platform.unexpected`
    with the provider's sentence hidden — the incident this exists for. Wrap
    the new call site, or add it above with the reason it may not raise."""
    package = Path(tamtree_ai.__file__).parent
    offenders = [
        (name, function, line)
        for path in sorted(package.rglob("*.py"))
        if "testing" not in path.parts
        for name, function, line in _untranslated_calls(path)
        if (name, function) not in _UNTRANSLATED
    ]
    assert offenders == []


def test_a_step_mode_call_makes_one_try_at_the_router() -> None:
    """Crew step mode: Temporal owns retries, so a call made while the
    segment says so asks the router for no retries of its own. Outside it the
    router keeps its default."""
    from langchain_core.messages import HumanMessage as _Human
    from tamtree_ai.crew.events import reset_provider_retries, set_provider_retries
    from tamtree_ai.providers.chat_model import TamtreeChatModel
    from tamtree_ai.providers.models import _Router

    router = _Router(
        model_list=[{"model_name": "m", "litellm_params": {"model": "openai/x", "api_key": "k"}}]
    )
    chat = TamtreeChatModel(router=router, model="m")
    assert "num_retries" not in chat._request([_Human("hi")], None)
    token = set_provider_retries(0)
    try:
        assert chat._request([_Human("hi")], None)["num_retries"] == 0
    finally:
        reset_provider_retries(token)
