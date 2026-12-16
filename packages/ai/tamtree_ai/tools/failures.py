"""A member or tool that fails for good is a result for the lead, not a crash
(crew, Phase H).

Before this, an exception from a `task` delegation or a runtime tool left the
tool node, and LangGraph cancelled every sibling still running in that
superstep (`langgraph/pregel/_runner.py:621`). The segment failed, and its
retry ran the cancelled siblings again from their start. One member that
could not finish sank the whole turn, however good the rest of the work was.

Now the call is answered with an error `ToolMessage` that names who failed and
why, in the sentence `classify` gives the tenant. The lead can delegate
again, carry on without it, or ask the person. Its siblings finish.

By the time an exception reaches here, the call's own retries are spent: a
model call's provider retries and cascade happen inside `TamtreeChatModel`,
and a tool's inside its `ToolRuntime`.

Only `transient` and `platform` failures are converted: an outage, a call
that went quiet, our own bug. A `workflow` or `resource` fault is the
tenant's configuration (a member's model access denied, say). It would fail
the same way on every call, so it still fails the turn, naming the member,
and the person fixes it. "Retry from where it failed" refuses those for
the same reason.

Never converted, because each must still end the step:
- LangGraph's own control flow (`GraphBubbleUp`: `interrupt()` for approvals,
  `request_human_input`, `code_run` and `run_pipeline`);
- cancellation, which includes a worker going away and the stall watchdog
  (`asyncio.CancelledError` is a `BaseException`, never caught here);
- `transient.segment_stalled`, should it ever surface as an exception.
The cost cap never raises: a member over it answers with a fixed reply
(`usage_middleware`), so there is nothing to except.
"""

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphBubbleUp
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from tamtree_kernel.errors import ErrorCategory, classify

__all__ = ["DELEGATE_TOOL", "ToolFailureMiddleware", "failure_text"]

logger = logging.getLogger("tamtree.crew.tool_failures")

DELEGATE_TOOL = "task"
# Converted: outages and our own bugs, which the lead can work around. A
# `workflow`/`resource` fault is the tenant's config and still fails the turn.
_CONVERTED = frozenset({ErrorCategory.TRANSIENT, ErrorCategory.PLATFORM})
# Ends the step even though it is transient.
_NEVER_CONVERTED = frozenset({"transient.segment_stalled"})

ToolHandler = Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]


def failure_text(who: str, sentence: str) -> str:
    """What the lead reads in place of the result."""
    return f"{who} failed: {sentence.rstrip('.')}. No result came back."


class ToolFailureMiddleware(AgentMiddleware[Any, Any, Any]):
    """Turns a delegation or tool call that raised into an error result."""

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        try:
            return await handler(request)
        except GraphBubbleUp:
            raise
        except Exception as exc:
            error = classify(exc)
            if error.category not in _CONVERTED or error.code in _NEVER_CONVERTED:
                raise
            call = request.tool_call
            name = str(call.get("name", ""))
            args = call.get("args") or {}
            who = (
                str(args.get("subagent_type") or "The member")
                if name == DELEGATE_TOOL
                else f"The tool {name}"
            )
            logger.warning(
                "%s raised (%s, ref %s); the lead gets an error result",
                who,
                error.code,
                error.ref,
                exc_info=exc,
            )
            return ToolMessage(
                content=json.dumps(
                    {
                        "error": failure_text(who, error.message),
                        "code": error.code,
                        "ref": error.ref,
                    }
                ),
                tool_call_id=str(call.get("id") or ""),
                name=name,
                status="error",
            )
