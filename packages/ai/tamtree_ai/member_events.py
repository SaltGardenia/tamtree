"""CE1 crew member events: what a member does, streamed while it does it.

A member runs inside the lead's `task` tool call (`harness.py`), and the lead
is driven with `astream(stream_mode="updates")`, which never surfaces a
subagent's messages. Before CE1 a delegation was silent between its `act` and
the member's returned result. Switching the stream to `subgraphs=True` would
show them, but it rewrites the interrupt / turn-budget / exactly-once loop of
§6.4.1, so the events come from the same seam T4 uses for spend instead:
middleware inside the member's own agent (`usage_middleware.py`).

Two pieces:

- `DelegationScopeMiddleware` sits in the **lead's** stack and wraps each
  `task` call in a `Delegation` contextvar. The member's graph runs inside
  that call and inherits it, and parallel delegations (CW4) run as separate
  asyncio tasks, so each member sees only its own.
- `MemberEventMiddleware` sits **first** — outermost — in each member's
  stack, so it reports the response the guardrail let through, not the draft
  a `regenerate` threw away. It turns each model reply into `think` (the
  text beside a tool call) and one `act` per tool call, and each tool result
  into an `observe`.

A member's final reply is not reported here: it comes back as the lead's
`task` result, which `CrewEventEmitter.on_tool_message` already streams as an
`observe` stamped with the member (CW5).
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

from langchain.agents.middleware.types import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from tamtree_kernel.errors import TamtreeRunError

from tamtree_ai.events import Delegation, reset_delegation, retrieval_of, set_delegation
from tamtree_ai.model_types import PROVIDER_FAILURE_CODES
from tamtree_ai.reflection import THINK_TOOL

__all__ = ["DelegationScopeMiddleware", "MemberEventMiddleware", "MemberEventSink"]

_DELEGATE_TOOL = "task"
_WRITE_TODOS = "write_todos"

ToolHandler = Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]


class MemberEventSink(Protocol):
    """The three `CrewEventEmitter` hooks this middleware reports to."""

    async def on_member_think(self, member: str, summary: str) -> None: ...

    async def on_member_act(
        self, member: str, tool: str, call_id: str | None, args: Any = None
    ) -> None: ...

    async def on_member_reflect(self, member: str, reflection: str) -> None: ...

    async def on_member_observe(
        self,
        member: str,
        content: Any,
        call_id: str | None,
        retrieval: dict[str, Any] | None = None,
    ) -> None: ...


class DelegationScopeMiddleware(AgentMiddleware[Any, Any, Any]):
    """Lead-side: marks the duration of each `task` call as that delegation."""

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        call = request.tool_call
        call_id = call.get("id")
        if call.get("name") != _DELEGATE_TOOL or not call_id:
            return await handler(request)
        member = str(call.get("args", {}).get("subagent_type", ""))
        token = set_delegation(Delegation(delegation_id=call_id, member=member))
        try:
            return await handler(request)
        finally:
            reset_delegation(token)


class MemberEventMiddleware(AgentMiddleware[Any, Any, Any]):
    """One instance per member per segment: streams that member's steps."""

    def __init__(self, *, member: str, sink: MemberEventSink) -> None:
        super().__init__()
        self._member = member
        self._sink = sink

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        try:
            response = await handler(request)
        except TamtreeRunError as error:
            # B2: a provider refusing a member's profile surfaces on the run as
            # the lead's failure; without the member's name, a crew whose
            # members use different profiles leaves the reader guessing whose
            # call it was. The lead's own call reads as it always did.
            if error.error.code not in PROVIDER_FAILURE_CODES:
                raise
            named = f"“{self._member}” (crew member): {error.error.message}"
            raise TamtreeRunError(error.error.model_copy(update={"message": named})) from error
        for message in response.result:
            if not isinstance(message, AIMessage) or not message.tool_calls:
                continue  # a reply without tool calls is the member's answer
            text = _text(message.content)
            if text:
                await self._sink.on_member_think(self._member, text)
            for call in message.tool_calls:
                call_id = call.get("id")
                if call.get("name") == _WRITE_TODOS:
                    todos = call.get("args", {}).get("todos", [])
                    summary = json.dumps(todos, default=str) if todos else "updated todos"
                    await self._sink.on_member_think(self._member, summary)
                    continue
                if call.get("name") == THINK_TOOL:
                    reflection = call.get("args", {}).get("reflection")
                    await self._sink.on_member_reflect(self._member, str(reflection or ""))
                    continue
                await self._sink.on_member_act(
                    self._member, str(call.get("name", "")), call_id, call.get("args")
                )
        return response

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        result = await handler(request)
        if request.tool_call.get("name") in (_WRITE_TODOS, THINK_TOOL):
            return result  # reported as a think when it was called
        message = _tool_message(result)
        if message is not None:
            await self._sink.on_member_observe(
                self._member,
                message.content,
                request.tool_call.get("id"),
                retrieval_of(message),  # 5.6: a search's retrieval card
            )
        return result


def _text(content: Any) -> str:
    """The readable part of a reply: a string, or the text and reasoning
    blocks of a content list."""
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict):
            value = block.get("text") or block.get("reasoning") or block.get("thinking")
            if isinstance(value, str):
                parts.append(value)
    return "\n".join(part.strip() for part in parts if part.strip())


def _tool_message(result: ToolMessage | Command[Any]) -> ToolMessage | None:
    if isinstance(result, ToolMessage):
        return result
    update = result.update if isinstance(result.update, dict) else {}
    messages = update.get("messages") or []
    return next((m for m in reversed(messages) if isinstance(m, ToolMessage)), None)
