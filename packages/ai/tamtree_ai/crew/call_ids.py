"""Crew economy: a tool call id is unique within its thread.

Tamtree passes the provider's tool call ids through. Some providers
behind OpenRouter number them per reply, so one thread can hold the same id
twice. Several things key on the bare id and go wrong when it repeats:
`InterruptedCallsMiddleware` decides a call is answered by id membership, so
a repeat can hide a dangling call; deepagents files an offloaded result under
`/large_tool_results/<id>`, so a repeat is left inline; a guardrail withholds
a result by id.

`UniqueToolCallIdsMiddleware` renames an id only when it already occurred in
the thread, or twice in one reply, to `<id>-2`, `<id>-3`, … — the first free
suffix. Ids that are already unique (most providers) are never touched. The
rename depends only on the reply and the thread, so a retried step renames the
same way. It sits innermost, beside the model, so every other middleware, the
parked call's interrupt and the checkpoint see only the renamed ids."""

from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

__all__ = ["UniqueToolCallIdsMiddleware", "unique_call_ids"]


def _ids_in(messages: Iterable[BaseMessage]) -> set[str]:
    seen: set[str] = set()
    for message in messages:
        if isinstance(message, AIMessage):
            seen.update(str(call["id"]) for call in message.tool_calls if call.get("id"))
            seen.update(str(call["id"]) for call in message.invalid_tool_calls if call.get("id"))
        elif isinstance(message, ToolMessage) and message.tool_call_id:
            seen.add(str(message.tool_call_id))
    return seen


def unique_call_ids(message: AIMessage, thread: Iterable[BaseMessage]) -> AIMessage:
    """`message` with every tool call id that repeats one in `thread`, or an
    earlier one of its own, renamed. The same message when nothing repeats."""
    seen = _ids_in(thread)
    renamed: dict[int, str] = {}
    calls = [*message.tool_calls, *message.invalid_tool_calls]
    for position, call in enumerate(calls):
        original = call.get("id")
        if not original:
            continue
        candidate, suffix = str(original), 1
        while candidate in seen:
            suffix += 1
            candidate = f"{original}-{suffix}"
        seen.add(candidate)
        if candidate != original:
            renamed[position] = candidate
    if not renamed:
        return message
    count = len(message.tool_calls)
    return message.model_copy(
        update={
            "tool_calls": [
                {**call, "id": renamed.get(at, call["id"])}
                for at, call in enumerate(message.tool_calls)
            ],
            "invalid_tool_calls": [
                {**call, "id": renamed.get(count + at, call["id"])}
                for at, call in enumerate(message.invalid_tool_calls)
            ],
        }
    )


class UniqueToolCallIdsMiddleware(AgentMiddleware[Any, Any, Any]):
    """Renames a repeated tool call id in each model reply (see the module)."""

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        response = await handler(request)
        # The thread from state, not the request: summarisation shortens only
        # the request, and an id from before a summary still counts.
        thread: list[BaseMessage] = list(request.state.get("messages", []))
        for index, message in enumerate(response.result):
            if isinstance(message, AIMessage) and (
                message.tool_calls or message.invalid_tool_calls
            ):
                response.result[index] = unique_call_ids(message, thread)
                thread.append(response.result[index])
        return response
