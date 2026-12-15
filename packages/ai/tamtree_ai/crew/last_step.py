"""Crew economy: a member's last allowed step answers.

A delegation has its own step limit (12 by default). A member that reached it
without answering returned "stopped at the limit … No result came back", and
its work was lost. On the last step the member's model call carries a short
instruction to answer now from what it has, added to the request only (never
written into the thread), inside the guardrail as the reflection nudge is.

Tools stay bound. Bedrock refuses a request whose history holds tool calls
when no tools are sent (LiteLLM raises unless `modify_params`), and it has no
`tool_choice="none"` either, so the call there forbids tools by instruction
alone; elsewhere `tool_choice="none"` is sent too. A tool call that comes back
anyway ends the delegation at the limit, as before."""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import HumanMessage

__all__ = ["LAST_STEP_INSTRUCTION", "LastStepMiddleware", "forbids_tools_by_choice"]

LAST_STEP_INSTRUCTION = (
    "This is your last step on this task: you cannot call any more tools. Answer"
    " now, from what you have found so far, in the form your brief asked for. Say"
    " plainly what you could not finish or check."
)

#: Providers whose API (through LiteLLM) has no `tool_choice="none"`.
_NO_TOOL_CHOICE_NONE = frozenset({"bedrock", "bedrock_converse"})


def forbids_tools_by_choice(provider: str) -> bool:
    """Whether a call on this provider can be sent `tool_choice="none"`."""
    return provider.strip().lower() not in _NO_TOOL_CHOICE_NONE


class LastStepMiddleware(AgentMiddleware[Any, Any, Any]):
    """On a member's last step: the answer-now instruction, and no tool use
    where the provider can be told so."""

    def __init__(self, *, tool_choice_none: bool) -> None:
        super().__init__()
        self._tool_choice_none = tool_choice_none

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        changes: dict[str, Any] = {
            "messages": [*request.messages, HumanMessage(content=LAST_STEP_INSTRUCTION)]
        }
        if self._tool_choice_none and request.tools:
            changes["tool_choice"] = "none"
        return await handler(request.override(**changes))
