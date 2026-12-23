"""The thin `BaseChatModel` adapter over the LiteLLM Router: the
harness's **only** model entry point. Routing, fallback and cost tracking
stay in LiteLLM (`models.py`); this class only translates between langchain
messages and the OpenAI-format payloads LiteLLM normalizes to.

Nothing outside `packages/ai` may import this module (it pulls in
`langchain_core`; rule 3) — the server talks to `models.py` instead.

 coupling note: `CascadingChatModel._generate` (the sync cascade path)
calls each inner model's private `_generate` directly, bypassing the callback
manager — contained within this seam, but a langchain bump that renames or
reworks `_generate` breaks it. The async path (`run_cascade`/`_agenerate`) is
the primary one; the FakeModel cascade suite is the regression net.
"""

import asyncio
import contextlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from types import SimpleNamespace
from typing import Any, cast

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    ToolMessage,
    convert_to_openai_messages,
)
from langchain_core.messages.ai import UsageMetadata
from langchain_core.messages.tool import tool_call_chunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from litellm.router import Router
from pydantic import ConfigDict, Field, PrivateAttr, field_validator
from tamtree_kernel.errors import TamtreeRunError

from tamtree_ai.crew.cascade import (
    AttemptRecord,
    CascadeExhaustedError,
    CascadeOutcome,
    run_cascade,
)
from tamtree_ai.providers.aws_role_credentials import AwsRoleCredentialError
from tamtree_ai.providers.models import (
    FAKE_PROVIDER,
    MissingCredentialError,
    ModelProfile,
    build_router,
    is_role_backed,
    missing_credential,
    translating,
)
from tamtree_ai.providers.rate_limits import admit_call, note_refusal, rate_key
from tamtree_ai.tools.arguments import INVALID_ARGUMENTS, TRUNCATED

__all__ = [
    "CREW_CALL_DEADLINE_S",
    "CREW_CALL_IDLE_S",
    "CascadingChatModel",
    "MissingCredentialChatModel",
    "ScriptedToolModel",
    "TamtreeChatModel",
    "get_cascading_chat_model",
    "get_chat_model",
]

#: Answer delivery: how long a crew model call may send no frame at all
#: before it fails, alone, as a retryable provider error. Under the segment's
#: `STALL_S`: with every call streaming into progress, one hung call
#: among working members would otherwise never be noticed.
CREW_CALL_IDLE_S = 120.0
#: …and how long it may run in all, however steadily it streams. A backstop
#: well past the evidence run's longest good call (306 s); tighten it once
#: member calls get shorter.
CREW_CALL_DEADLINE_S = 600.0


async def _capture(
    messages: list[BaseMessage],
    reply: AIMessage,
    model: str,
    provider: str,
    started: float,
) -> None:
    """Hand one completed model call to the segment's capture sink.

    A no-op — and free — unless the workspace opted in, because the sink is
    only set for the segment when capture is on. The serialization below is
    therefore never paid for in the default configuration.
    """
    from tamtree_ai.crew.events import (
        CapturedLlmCall,
        capture_enabled,
        capture_llm_call,
        usage_from_message,
    )

    if not capture_enabled():
        return
    # `usage_from_message`, not `getattr(usage, "input_tokens", 0)`: this line
    # was the third copy of the 2026-09-05 TypedDict read — `usage_metadata` is
    # a plain dict at runtime, so every captured call and every `llm_call`
    # event reported 0/0 tokens no matter what the model billed.
    tokens_in, tokens_out = usage_from_message(reply)
    completion: dict[str, Any] = {"role": "assistant", "content": reply.content}
    if reply.tool_calls:
        # Conversation debugging: the calls the model asked for, in the
        # same OpenAI shape the history's earlier turns already carry —
        # without them a turn that only called tools stored as blank.
        converted = convert_to_openai_messages([reply])[0]
        completion["tool_calls"] = converted.get("tool_calls", [])
    await capture_llm_call(
        CapturedLlmCall(
            messages=convert_to_openai_messages(messages),
            completion=completion,
            model=model,
            provider=provider,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
    )


def _reply_message(result: ChatResult) -> AIMessage | None:
    for generation in result.generations:
        message = generation.message
        if isinstance(message, AIMessage):
            return message
    return None


def _usage_metadata(usage: Any) -> UsageMetadata | None:
    if usage is None:
        return None
    return UsageMetadata(
        input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        total_tokens=int(getattr(usage, "total_tokens", 0) or 0),
    )


def _tool_calls(message: Any, *, truncated: bool = False) -> list[dict[str, Any]]:
    calls = getattr(message, "tool_calls", None) or []
    parsed: list[dict[str, Any]] = []
    for call in calls:
        raw = call.function.arguments or "{}"
        try:
            args = json.loads(raw)
        except json.JSONDecodeError:
            args = None
        if not isinstance(args, dict):
            # Half-written JSON from a `max_tokens` cut, or a model that
            # wrote it badly (`{"input": https://…}`). Raising here failed the
            # whole run as `platform.unexpected` (run 01a1a43a); marked
            # instead, `ToolArgumentsMiddleware` answers it with a tool error
            # the model can retry from, and the call never runs.
            args = {INVALID_ARGUMENTS: raw, TRUNCATED: truncated}
        parsed.append(
            {"name": call.function.name, "args": args, "id": call.id, "type": "tool_call"}
        )
    return parsed


def _to_result(response: Any) -> ChatResult:
    choice = response.choices[0]
    message = AIMessage(
        content=choice.message.content or "",
        tool_calls=_tool_calls(
            choice.message, truncated=getattr(choice, "finish_reason", None) == "length"
        ),
        usage_metadata=_usage_metadata(getattr(response, "usage", None)),
        response_metadata={"model": getattr(response, "model", None) or ""},
    )
    return ChatResult(generations=[ChatGeneration(message=message)])


def _to_chunk(chunk: Any) -> ChatGenerationChunk | None:
    """Content/tool delta for one streamed frame. Usage is deliberately NOT
    attached here — the streaming loop tracks the last-seen usage and emits
    it once (a provider may put usage on content chunks *and* the final
    empty-`choices` frame; LangChain sums chunk usage, so attaching it per-chunk
    would double-count). Empty-`choices` frames carry only usage → None here."""
    if not chunk.choices:
        return None
    delta = chunk.choices[0].delta
    chunks = [
        tool_call_chunk(
            name=getattr(call.function, "name", None),
            args=getattr(call.function, "arguments", None),
            id=call.id,
            index=call.index,
        )
        for call in (getattr(delta, "tool_calls", None) or [])
    ]
    message = AIMessageChunk(content=delta.content or "", tool_call_chunks=chunks)
    return ChatGenerationChunk(message=message)


def _usage_chunk(usage: UsageMetadata) -> ChatGenerationChunk:
    """The single content-less frame that carries a streamed call's token usage
    — emitted once, after the stream, with the last-seen usage."""
    return ChatGenerationChunk(message=AIMessageChunk(content="", usage_metadata=usage))


class _StreamAssembly:
    """A streamed completion put back together in the non-streamed shape
    `_to_result` reads: content and each tool call's
    argument text concatenated, the last finish reason, and the last usage
    frame (last-wins, never summed)."""

    def __init__(self) -> None:
        self._content: list[str] = []
        self._calls: dict[int, dict[str, Any]] = {}
        self._finish: str | None = None
        self._usage: Any = None
        self._model = ""

    def add(self, raw: Any) -> None:
        usage = getattr(raw, "usage", None)
        if usage is not None:
            self._usage = usage
        self._model = getattr(raw, "model", None) or self._model
        if not raw.choices:
            return
        choice = raw.choices[0]
        self._finish = getattr(choice, "finish_reason", None) or self._finish
        delta = choice.delta
        if getattr(delta, "content", None):
            self._content.append(delta.content)
        for position, call in enumerate(getattr(delta, "tool_calls", None) or []):
            index = call.index if call.index is not None else position
            slot = self._calls.setdefault(index, {"id": None, "name": "", "arguments": ""})
            slot["id"] = slot["id"] or call.id
            function = call.function
            if function is not None:
                slot["name"] = slot["name"] or (function.name or "")
                slot["arguments"] += function.arguments or ""

    def response(self) -> Any:
        message = SimpleNamespace(
            content="".join(self._content) or None,
            tool_calls=[
                SimpleNamespace(
                    id=slot["id"],
                    function=SimpleNamespace(name=slot["name"], arguments=slot["arguments"]),
                )
                for _, slot in sorted(self._calls.items())
            ],
        )
        return SimpleNamespace(
            choices=[SimpleNamespace(message=message, finish_reason=self._finish)],
            usage=self._usage,
            model=self._model,
        )


class TamtreeChatModel(BaseChatModel):
    """Chat-model surface over one Router profile (routed by profile name).

    Per-profile sampling params live in the Router's `litellm_params`
    (merged there when the router was built) — this adapter only forwards
    per-call kwargs such as bound `tools`/`tool_choice`.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    router: Router
    model: str
    #: The profile's stored provider, for the sentence a refusal is reported
    #: in ("Amazon Bedrock refused model profile …"). Blank reads as "The
    #: model provider".
    provider: str = ""
    #: H-5b: the provider-key bucket this profile's calls count against
    #: (`rate_limits.rate_key`). Blank: never limited.
    rate_key: str = ""

    @property
    def _llm_type(self) -> str:
        return "tamtree-litellm"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model": self.model}

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        formatted = [convert_to_openai_tool(tool) for tool in tools]
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        return self.bind(tools=formatted, **kwargs)

    def _request(
        self, messages: list[BaseMessage], stop: list[str] | None, **kwargs: Any
    ) -> dict[str, Any]:
        request: dict[str, Any] = {
            "model": self.model,
            "messages": convert_to_openai_messages(messages),
            **kwargs,
        }
        if stop:
            request["stop"] = stop
        from tamtree_ai.crew.events import provider_retries

        retries = provider_retries()
        if retries is not None:
            # Crew step mode: Temporal owns retries; the router makes one try.
            request.setdefault("num_retries", retries)
        return request

    def _refuse_sync_if_role_backed(self) -> None:
        """LiteLLM's sync path runs no deployment hook, so a role-backed
        Bedrock profile never gets its keys there. Its empty keys would fail at
        AWS anyway; this says why instead."""
        for deployment in self.router.model_list:
            if deployment.get("model_name") == self.model and is_role_backed(
                deployment.get("litellm_params") or {}
            ):
                raise AwsRoleCredentialError(
                    f"{self.model} signs in to AWS through a role, and role-backed Bedrock"
                    " models are async-only"
                )

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        self._refuse_sync_if_role_backed()
        with translating(self.model, self.provider):
            response = self.router.completion(**self._request(messages, stop, **kwargs))
        return _to_result(response)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        from tamtree_ai.crew.events import streams_activity

        started = time.monotonic()
        await admit_call(self.rate_key, self.model)
        try:
            if streams_activity():
                response = await self._streamed_completion(messages, stop, **kwargs)
            else:
                with translating(self.model, self.provider):
                    response = await self.router.acompletion(
                        **self._request(messages, stop, **kwargs)
                    )
        except Exception as error:
            await note_refusal(self.rate_key, error)
            raise
        result = _to_result(response)
        reply = _reply_message(result)
        if reply is not None:
            await _capture(messages, reply, self.model, self._llm_type, started)
        return result

    async def _streamed_completion(
        self, messages: list[BaseMessage], stop: list[str] | None, **kwargs: Any
    ) -> Any:
        """Answer delivery: a crew call, whole, but read as a stream.

        A member's call never streamed (`stream_mode="updates"` attaches no
        streaming handler), so a long reasoning call was silent until it
        ended and the segment took it for a hang. Streaming from LiteLLM
        lets every frame stamp progress (`note_stream_activity`), and the
        frames are reassembled into the response `_to_result` already reads,
        so the reply, the argument repair and the usage are as before."""
        from tamtree_ai.crew.events import note_stream_activity

        kwargs.setdefault("stream_options", {"include_usage": True})
        assembly = _StreamAssembly()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + CREW_CALL_DEADLINE_S

        async def within(step: Awaitable[Any]) -> Any:
            # No frame for `CREW_CALL_IDLE_S`, or past the deadline, fails
            # this call alone. Frames are what count: a provider's keep-alive
            # comments reset an httpx read timeout, so LiteLLM's would not fire.
            left = deadline - loop.time()
            try:
                return await asyncio.wait_for(step, timeout=max(min(CREW_CALL_IDLE_S, left), 0))
            except TimeoutError:
                idle = left > CREW_CALL_IDLE_S
                raise TamtreeRunError.of(
                    "transient.llm_provider",
                    f"model profile {self.model!r} sent nothing for {CREW_CALL_IDLE_S:.0f} s"
                    if idle
                    else f"model profile {self.model!r} did not finish within"
                    f" {CREW_CALL_DEADLINE_S:.0f} s",
                ) from None

        # A stream raises on iteration as well as on the call.
        with translating(self.model, self.provider):
            stream = await within(
                self.router.acompletion(**self._request(messages, stop, stream=True, **kwargs))
            )
            frames = aiter(stream)
            try:
                while True:
                    try:
                        raw = await within(anext(frames))
                    except StopAsyncIteration:
                        break
                    note_stream_activity()
                    assembly.add(raw)
            finally:
                close = getattr(stream, "aclose", None)
                if close is not None:
                    with contextlib.suppress(Exception):
                        await close()
        return assembly.response()

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        self._refuse_sync_if_role_backed()
        # Ask OpenAI-style providers for a final usage frame; LiteLLM
        # normalizes/strips it per provider.
        kwargs.setdefault("stream_options", {"include_usage": True})
        last_usage: UsageMetadata | None = None
        # A stream raises on iteration as well as on the call, so both sit
        # inside the translation.
        with translating(self.model, self.provider):
            response = self.router.completion(
                **self._request(messages, stop, stream=True, **kwargs)
            )
            for raw in response:
                usage = _usage_metadata(getattr(raw, "usage", None))
                if usage is not None:
                    last_usage = usage  # last-wins: at most one usage frame counted
                chunk = _to_chunk(raw)
                if chunk is not None:
                    yield chunk
        if last_usage is not None:
            yield _usage_chunk(last_usage)

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        from tamtree_ai.crew.events import note_stream_activity

        kwargs.setdefault("stream_options", {"include_usage": True})
        started = time.monotonic()
        last_usage: UsageMetadata | None = None
        streamed: list[str] = []
        await admit_call(self.rate_key, self.model)
        try:
            with translating(self.model, self.provider):
                response = await self.router.acompletion(
                    **self._request(messages, stop, stream=True, **kwargs)
                )
        except Exception as error:
            await note_refusal(self.rate_key, error)
            raise
        with translating(self.model, self.provider):
            async for raw in response:
                note_stream_activity()
                usage = _usage_metadata(getattr(raw, "usage", None))
                if usage is not None:
                    last_usage = usage
                chunk = _to_chunk(raw)
                if chunk is not None:
                    content = chunk.message.content
                    if isinstance(content, str) and content:
                        from tamtree_ai.crew.events import emit_token_delta

                        streamed.append(content)
                        await emit_token_delta(content)
                    yield chunk
        if last_usage is not None:
            yield _usage_chunk(last_usage)
        # The streamed reply reassembled — a capture consumer needs the
        # completion whole, not as deltas.
        await _capture(
            messages,
            AIMessage(content="".join(streamed), usage_metadata=last_usage),
            self.model,
            self._llm_type,
            started,
        )


def get_chat_model(profile: ModelProfile, router: Router | None = None) -> BaseChatModel:
    """The entry point: a chat model for one profile. Pass the shared
    Router where one exists (workers build it once from the DB); omitting it
    builds a single-profile Router — fine for one-off calls and tests.

    A `fake`-provider profile whose params carry a `scripted_tool` block gets a
    `ScriptedToolModel`: the LiteLLM `mock_response` behind the
    fake provider can only return a fixed string, so a scripted tool-call — the
    thing that makes a crew run park on a approval gate — has no other way
    to reach a real dev-stack run. Only `tamtree seed --dev` writes such a
    profile (the CLI refuses under `TAMTREE_ENV=prod`), so this never fires in
    production.

    A profile that may not be called (`missing_credential` — a Bedrock profile
    with no AWS key of its own) gets a `MissingCredentialChatModel` rather than
    an exception here: the harness builds every candidate of a route before the
    first call, so raising would take the whole route down instead of letting
    the cascade fail over past this one profile."""
    if profile.provider == FAKE_PROVIDER:
        script = profile.params.get("scripted_tool")
        if isinstance(script, dict):
            return ScriptedToolModel.from_script(script)
    if (reason := missing_credential(profile)) is not None:
        return MissingCredentialChatModel(model=profile.name, reason=reason)
    return TamtreeChatModel(
        router=router or build_router([profile]),
        model=profile.name,
        provider=profile.provider,
        rate_key=rate_key(profile),
    )


class MissingCredentialChatModel(BaseChatModel):
    """Stands in for a profile that may not be called. Every call raises
    `MissingCredentialError` before any network — the cascade records it as
    this profile's failed attempt and moves to the next one."""

    model: str
    reason: str

    @property
    def _llm_type(self) -> str:
        return "tamtree-missing-credential"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        return self.bind(**kwargs)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise MissingCredentialError(self.reason)

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        raise MissingCredentialError(self.reason)


def _never_escalate(_text: str) -> bool:
    """Default judge: every answer is adequate (v1 ships no judge)."""
    return False


def _text_of(result: ChatResult) -> str:
    """The first generation's message content as str (empty string if none)."""
    if not result.generations:
        return ""
    content = result.generations[0].message.content
    return content if isinstance(content, str) else ""


class CascadingChatModel(BaseChatModel):
    """Cascade over an ordered list of chat models (one per routed profile).
    Non-streaming calls get full cascade: try each model in order,
    escalate to the next on a provider error OR when `should_escalate(text)`
    says the answer is inadequate (the judge seam), accept the first adequate
    answer (or the last if all escalate). Streaming can only fail OVER, never
    escalate on content: once a token has been yielded it cannot be unsent, so
    `_astream`/`_stream` try the next model ONLY when the current one raises
    BEFORE yielding its first chunk — `should_escalate` is never consulted in
    streaming. Records which profile answered + the attempt trail on
    `last_outcome` for the caller's cost/telemetry rollup (streaming outcomes
    carry `result=None`; the chunks already went to the caller).

    `models` is typed `list[BaseChatModel]` so tests (and future adapters) can
    cascade over any chat model; `get_cascading_chat_model` builds
    `TamtreeChatModel`s, one per profile, over a single shared Router.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True)

    models: list[BaseChatModel]
    should_escalate: Callable[[str], bool] = _never_escalate

    # Kwargs bound by `bind_tools` (tools/tool_choice), merged into every call.
    _bound: dict[str, Any] = PrivateAttr(default_factory=dict)
    _last_outcome: CascadeOutcome[BaseChatModel, Any] | None = PrivateAttr(default=None)

    @field_validator("models")
    @classmethod
    def _non_empty(cls, value: list[BaseChatModel]) -> list[BaseChatModel]:
        if not value:
            raise ValueError("CascadingChatModel needs at least one model")
        return value

    @property
    def last_outcome(self) -> CascadeOutcome[BaseChatModel, Any] | None:
        """The attempt trail of the most recent call (None before any call)."""
        return self._last_outcome

    @property
    def _llm_type(self) -> str:
        return "tamtree-cascade"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"models": [model._llm_type for model in self.models]}

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        """Bind tools by storing the formatted kwargs on a copy — they are
        merged into every inner model's request, so each cascade attempt sees
        the same tools (rather than wrapping each inner model in a Runnable
        binding, which would erase its chat-model surface)."""
        formatted = [convert_to_openai_tool(tool) for tool in tools]
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        bound = self.model_copy()
        bound._bound = {**self._bound, "tools": formatted, **kwargs}
        bound._last_outcome = None
        return cast("Runnable[LanguageModelInput, AIMessage]", bound)

    def _merged(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        return {**self._bound, **kwargs}

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        merged = self._merged(kwargs)
        # Synchronous mirror of `run_cascade` (which is async-only).
        attempts: list[AttemptRecord[BaseChatModel]] = []
        last_error: Exception | None = None
        last_index = len(self.models) - 1
        for index, model in enumerate(self.models):
            try:
                result = model._generate(messages, stop, run_manager, **merged)
            except Exception as error:
                attempts.append(AttemptRecord(model, "error", str(error)))
                last_error = error
                continue
            if index < last_index and self.should_escalate(_text_of(result)):
                attempts.append(AttemptRecord(model, "escalated"))
                continue
            attempts.append(AttemptRecord(model, "accepted"))
            self._last_outcome = CascadeOutcome(result, model, attempts)
            return result
        assert last_error is not None
        raise last_error

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        merged = self._merged(kwargs)

        async def attempt(model: BaseChatModel) -> ChatResult:
            return await model._agenerate(messages, stop, run_manager, **merged)

        try:
            outcome = await run_cascade(
                self.models,
                attempt,
                should_escalate=lambda result: self.should_escalate(_text_of(result)),
            )
        except CascadeExhaustedError as error:
            # Surface the underlying provider error to the caller.
            raise error.last_error from error
        self._last_outcome = outcome
        return outcome.result

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        merged = self._merged(kwargs)
        attempts: list[AttemptRecord[BaseChatModel]] = []
        last_error: Exception | None = None
        for model in self.models:
            stream = iter(model._stream(messages, stop, run_manager, **merged))
            try:
                first = next(stream)
            except StopIteration:
                # An empty stream is a successful (empty) answer, not a failure.
                attempts.append(AttemptRecord(model, "accepted"))
                self._last_outcome = CascadeOutcome(None, model, attempts)
                return
            except Exception as error:
                attempts.append(AttemptRecord(model, "error", str(error)))
                last_error = error
                continue
            attempts.append(AttemptRecord(model, "accepted"))
            self._last_outcome = CascadeOutcome(None, model, attempts)
            yield first
            yield from stream  # past the first chunk, errors propagate
            return
        assert last_error is not None
        raise last_error

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        merged = self._merged(kwargs)
        attempts: list[AttemptRecord[BaseChatModel]] = []
        last_error: Exception | None = None
        for model in self.models:
            stream = model._astream(messages, stop, run_manager, **merged)
            try:
                first = await anext(stream)
            except StopAsyncIteration:
                # An empty stream is a successful (empty) answer, not a failure.
                attempts.append(AttemptRecord(model, "accepted"))
                self._last_outcome = CascadeOutcome(None, model, attempts)
                return
            except Exception as error:
                attempts.append(AttemptRecord(model, "error", str(error)))
                last_error = error
                continue
            attempts.append(AttemptRecord(model, "accepted"))
            self._last_outcome = CascadeOutcome(None, model, attempts)
            yield first
            async for chunk in stream:  # past the first chunk, errors propagate
                yield chunk
            return
        assert last_error is not None
        raise last_error


def get_cascading_chat_model(
    profiles: list[ModelProfile],
    router: Router | None = None,
    *,
    should_escalate: Callable[[str], bool] = _never_escalate,
) -> CascadingChatModel:
    """Build a cascading chat model from an ordered profile list. A single
    shared Router is built across ALL profiles (routed by name) so failover
    reuses connection pools; pass one in where the worker already built it."""
    reasons = {profile.name: missing_credential(profile) for profile in profiles}
    callable_profiles = [profile for profile in profiles if reasons[profile.name] is None]
    shared = router or (build_router(callable_profiles) if callable_profiles else None)
    models: list[BaseChatModel] = []
    for profile in profiles:
        reason = reasons[profile.name]
        if reason is not None or shared is None:
            models.append(MissingCredentialChatModel(model=profile.name, reason=reason or ""))
        else:
            models.append(
                TamtreeChatModel(router=shared, model=profile.name, provider=profile.provider)
            )
    return CascadingChatModel(models=models, should_escalate=should_escalate)


# -- dev-only scripted tool model --------------------------------

_SCRIPTED_CHARS_PER_TOKEN = 4


def _scripted_token_count(text: str) -> int:
    return max(1, len(text) // _SCRIPTED_CHARS_PER_TOKEN)


def _echoed_message(tool_content: str) -> str | None:
    """The effective `message` a completed dev-action tool call carried, read
    back from its `ToolMessage` (`runtime_tool` wraps a successful result as
    `{"output": {...}, "deduplicated": ...}`). None when the last tool step did
    not complete successfully — i.e. the gate rejected it, so the middleware
    injected the reject text instead of a tool result."""
    try:
        data = json.loads(tool_content)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or "output" not in data:
        return None
    output = data.get("output")
    detail = output.get("detail") if isinstance(output, dict) else None
    message = detail.get("message") if isinstance(detail, dict) else None
    return str(message) if message is not None else ""


class ScriptedToolModel(BaseChatModel):
    """Dev-only scripted stand-in that emits ONE tool call and then a final
    answer — the piece the `fake` provider (LiteLLM `mock_response`, fixed
    string) cannot do, so a real dev-stack crew run can organically park on an
    `awaiting_human: approval` gate. Reached only through a
    `fake`-provider profile carrying `params.scripted_tool` (seeded by `tamtree
    seed --dev`, which refuses under `TAMTREE_ENV=prod`).

    Replay-safe by construction: the step is a pure function of how many
    `ToolMessage`s are already in the transcript (0 → the scripted tool call;
    ≥1 → the final answer), so a segment retried from its checkpoint recomputes
    the same reply. On the final turn it inspects the last tool result: a
    completed call yields `final_text` (with the effective message echoed, so an
    edit-args approval is visible); a gate rejection yields `reject_text`.

    `tool_args` sends its dict as the call's arguments as-is, for a
    built-in tool that does not take the runtime's `{"input": …}` envelope —
    the crew's `task` delegation, which is how the member-events fixture
    delegates. Its result is a member's answer, not a dev-action echo, so the
    final turn is `final_text` unconditionally.
    """

    tool_name: str
    tool_input: dict[str, Any] = Field(default_factory=dict)
    tool_args: dict[str, Any] | None = None
    prelude: str = ""
    final_text: str = "Done."
    reject_text: str = "I won't do that without your approval."
    chunk_chars: int = 12
    #: How many tool results the transcript must hold before the final turn:
    #: above 1, the same call repeats (the dev loop guard demo).
    repeat: int = 1
    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @classmethod
    def from_script(cls, script: dict[str, Any]) -> "ScriptedToolModel":
        return cls(
            tool_name=str(script["tool_name"]),
            tool_input=dict(script.get("tool_input") or {}),
            tool_args=dict(script["tool_args"]) if script.get("tool_args") else None,
            prelude=str(script.get("prelude") or ""),
            final_text=str(script.get("final_text") or "Done."),
            reject_text=str(script.get("reject_text") or "I won't do that without your approval."),
            repeat=max(1, int(script.get("repeat") or 1)),
        )

    @property
    def _llm_type(self) -> str:
        return "tamtree-scripted-tool"

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> Runnable[LanguageModelInput, AIMessage]:
        formatted = [convert_to_openai_tool(tool) for tool in tools]
        if tool_choice is not None:
            kwargs["tool_choice"] = tool_choice
        return self.bind(tools=formatted, **kwargs)

    def _final_text(self, messages: list[BaseMessage]) -> str:
        if self.tool_args is not None:
            return self.final_text
        last_tool = next(
            (m for m in reversed(messages) if isinstance(m, ToolMessage)),
            None,
        )
        echoed = _echoed_message(str(last_tool.content)) if last_tool is not None else None
        if echoed is None:
            return self.reject_text
        return f"{self.final_text} ({echoed})" if echoed else self.final_text

    def _reply(self, messages: list[BaseMessage]) -> AIMessage:
        self.calls.append(list(messages))
        done = sum(1 for m in messages if isinstance(m, ToolMessage))
        if done < self.repeat:
            text, tool_calls = (
                self.prelude if done == 0 else "",
                [
                    {
                        "name": self.tool_name,
                        "args": (
                            dict(self.tool_args)
                            if self.tool_args is not None
                            else {"input": dict(self.tool_input)}
                        ),
                        "id": f"call-{self.tool_name}" + (f"-{done}" if done else ""),
                        "type": "tool_call",
                    }
                ],
            )
        else:
            text, tool_calls = self._final_text(messages), []
        prompt_tokens = sum(_scripted_token_count(str(m.content)) for m in messages)
        usage = UsageMetadata(
            input_tokens=prompt_tokens,
            output_tokens=_scripted_token_count(text),
            total_tokens=prompt_tokens + _scripted_token_count(text),
        )
        return AIMessage(content=text, tool_calls=tool_calls, usage_metadata=usage)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._reply(messages))])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        started = time.monotonic()
        result = self._generate(messages, stop, None, **kwargs)
        reply = _reply_message(result)
        if reply is not None:
            # The scripted model captures like any other, so a dev-stack
            # or e2e FakeModel run exercises the real capture path.
            await _capture(messages, reply, self.tool_name or "scripted", FAKE_PROVIDER, started)
        return result

    def _chunks(self, message: AIMessage) -> Iterator[ChatGenerationChunk]:
        text = str(message.content)
        pieces = [
            text[start : start + self.chunk_chars]
            for start in range(0, len(text), self.chunk_chars)
        ] or [""]
        for piece in pieces[:-1]:
            yield ChatGenerationChunk(message=AIMessageChunk(content=piece))
        yield ChatGenerationChunk(
            message=AIMessageChunk(content=pieces[-1], usage_metadata=message.usage_metadata)
        )

    def _stream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> Iterator[ChatGenerationChunk]:
        yield from self._chunks(self._reply(messages))

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        from tamtree_ai.crew.events import emit_token_delta, note_stream_activity

        started = time.monotonic()
        reply = self._reply(messages)
        for chunk in self._chunks(reply):
            note_stream_activity()
            content = chunk.message.content
            if isinstance(content, str) and content:
                await emit_token_delta(content)
            yield chunk
        await _capture(messages, reply, self.tool_name or "scripted", FAKE_PROVIDER, started)
