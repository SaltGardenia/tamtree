"""`think_tool` — an agent checks its own progress (crew segment resilience).

In the evidence run, members made dozens of failing calls without stopping to
ask whether they already had enough, or whether their path could work at all.
`think_tool` gives every crew lead and member a fixed point to decide that:

- **, the tool.** Harness-owned, like `write_todos` — not a `BuiltinToolId`,
  so nothing is stored and `/v1` is unchanged. It records nothing beyond
  the reflection itself; the event stream shows it as a think step.
- **, the cadence.** `ReflectionCadenceMiddleware` counts the data-tool
  calls an agent has made since its last reflection and, once there are
  `CADENCE` or more, ends that model call's input with a one-line nudge.
  The nudge is never stored and sits after the cached prompt prefix.

The count is taken from the messages each call is given, not kept on the
middleware, so a retried or resumed segment counts exactly what its thread
holds.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.tools import BaseTool, StructuredTool

__all__ = [
    "CADENCE",
    "THINK_TOOL",
    "ReflectionCadenceMiddleware",
    "data_calls_since_reflection",
    "think_tool",
]

THINK_TOOL = "think_tool"
CADENCE = 5

# Calls that don't gather anything: the harness's own bookkeeping, the
# scratch filesystem, the clock, asking a human and the structured answer.
# Everything else — searches, fetches, HTTP, knowledge, MCP and catalog
# tools, `code_run`, `run_pipeline`, and the lead's `task` delegations —
# counts.
_UTILITY_TOOLS = frozenset(
    {
        THINK_TOOL,
        "write_todos",
        "current_datetime",
        "ls",
        "read_file",
        "write_file",
        "edit_file",
        "glob",
        "grep",
        "request_human_input",
        "final_answer",
    }
)

_DESCRIPTION = (
    "Pause to reflect on progress and decide whether to continue. Call this after"
    " every 5 data-tool calls (searches, fetches, HTTP requests, knowledge lookups,"
    " delegations, MCP or catalog tools; current_datetime, write_todos and this tool"
    " don't count), and once more before you write your final output. Call it alone,"
    " not alongside other tools. Cover, in order: (1) relevance: is my current path"
    " answering the brief; (2) evidence: what have I confirmed, and which calls"
    " returned nothing or failed; (3) gaps: what is still missing; (4) sufficiency:"
    " do I have enough to answer now, or does a named gap need another call."
)


def _reflect(reflection: str) -> str:
    return f"Reflection recorded: {reflection}"


def think_tool() -> BaseTool:
    """A fresh `think_tool` for one agent."""
    return StructuredTool.from_function(func=_reflect, name=THINK_TOOL, description=_DESCRIPTION)


def data_calls_since_reflection(messages: list[BaseMessage]) -> int:
    """Data-tool calls since the last `think_tool` call, one per call (six
    parallel fetches in one message count six)."""
    count = 0
    for message in reversed(messages):
        if not isinstance(message, AIMessage):
            continue
        names = [str(call.get("name", "")) for call in message.tool_calls or []]
        if THINK_TOOL in names:
            break
        count += sum(1 for name in names if name not in _UTILITY_TOOLS)
    return count


def _nudge(count: int) -> str:
    return (
        f"[Harness note] {count} data-tool calls since your last reflection. Call"
        f" {THINK_TOOL}, alone, before any more data tools."
    )


class ReflectionCadenceMiddleware(AgentMiddleware[Any, Any, Any]):
    """The nudge. One instance per agent per segment."""

    def __init__(self, cadence: int = CADENCE) -> None:
        super().__init__()
        self._cadence = cadence

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        count = data_calls_since_reflection(list(request.messages))
        if count >= self._cadence:
            # A user-role note, not a system message: several providers refuse
            # a system message anywhere but first.
            request = request.override(
                messages=[*request.messages, HumanMessage(content=_nudge(count))]
            )
        return await handler(request)
