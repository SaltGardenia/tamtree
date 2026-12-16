"""FakeModel (normative): a scripted chat-model double implementing the
same chat-model surface as the `providers.py` adapter — drop-in wherever a
`BaseChatModel` is expected (direct calls and, later, the deepagents
harness) — so every agent/crew/guardrail/eval test runs deterministically
with **no API keys in CI**.

Determinism contract:
- responses play back in scripted order (exhausting the script raises);
- streaming yields fixed-size chunks of the same scripted text, with the
  usage attached to the final chunk;
- token counts are a pure function of the text (1 token per 4 characters,
  minimum 1), so cost assertions are stable;
- every call is recorded in `.calls` for call-count assertions (the
  exactly-once LLM-spend tests are built on this).
"""

from collections.abc import AsyncIterator, Callable, Iterator, Sequence
from typing import Any

from langchain_core.callbacks import AsyncCallbackManagerForLLMRun, CallbackManagerForLLMRun
from langchain_core.language_models import BaseChatModel, LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, BaseMessage
from langchain_core.messages.ai import UsageMetadata
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import Field, PrivateAttr, field_validator

__all__ = ["FakeModel", "fake_token_count"]

_CHARS_PER_TOKEN = 4


def fake_token_count(text: str) -> int:
    """The FakeModel tokenizer: 1 token per 4 characters, minimum 1."""
    return max(1, len(text) // _CHARS_PER_TOKEN)


def _prompt_tokens(messages: list[BaseMessage]) -> int:
    return sum(fake_token_count(str(message.content)) for message in messages)


class FakeModel(BaseChatModel):
    """Scripted stand-in for `TamtreeChatModel`.

    `responses` may be given as strings (plain answers) or full `AIMessage`
    objects (e.g. carrying `tool_calls` for fixed tool-call sequences).
    """

    responses: list[AIMessage]
    chunk_chars: int = 7
    calls: list[list[BaseMessage]] = Field(default_factory=list)
    _cursor: int = PrivateAttr(default=0)

    @field_validator("responses", mode="before")
    @classmethod
    def _coerce(cls, value: Sequence[Any]) -> list[AIMessage]:
        return [
            item if isinstance(item, AIMessage) else AIMessage(content=str(item)) for item in value
        ]

    @property
    def _llm_type(self) -> str:
        return "tamtree-fake"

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

    def _next(self, messages: list[BaseMessage]) -> AIMessage:
        if self._cursor >= len(self.responses):
            raise IndexError(f"FakeModel script exhausted after {len(self.responses)} responses")
        scripted = self.responses[self._cursor]
        self._cursor += 1
        self.calls.append(list(messages))
        text = str(scripted.content)
        usage = UsageMetadata(
            input_tokens=_prompt_tokens(messages),
            output_tokens=fake_token_count(text),
            total_tokens=_prompt_tokens(messages) + fake_token_count(text),
        )
        return AIMessage(content=text, tool_calls=scripted.tool_calls, usage_metadata=usage)

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._next(messages))])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        return self._generate(messages, stop, None, **kwargs)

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
        yield from self._chunks(self._next(messages))

    async def _astream(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: AsyncCallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[ChatGenerationChunk]:
        from tamtree_ai.crew.events import emit_token_delta

        for chunk in self._chunks(self._next(messages)):
            content = chunk.message.content
            if isinstance(content, str) and content:
                await emit_token_delta(content)
            yield chunk
