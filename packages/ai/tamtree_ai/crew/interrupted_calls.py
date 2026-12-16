"""Dangling tool-call repair with a true reason.

deepagents' `PatchToolCallsMiddleware` answers a tool call that never got a
result with "was cancelled - another message came in before it could be
completed." In a crew that is never the reason. A segment retry resumes from
the checkpoint with no input (crew segment resilience), so the patch does
not run on a retry at all. It runs when a new message arrives after a turn
that stopped mid-superstep — failed for good, or stopped at its cost cap —
and the calls that turn had in flight are the ones left dangling.

The evidence run's lead read the old wording as the user's doing and told
them the call was cancelled "when you re-sent the scope"; they had sent
nothing. So a dangling call is answered with what actually happened. A
malformed call keeps deepagents' wording, which is accurate.
"""

from typing import Any

from deepagents.middleware.patch_tool_calls import PatchToolCallsMiddleware
from langchain.agents.middleware import AgentState
from langchain_core.messages import AIMessage, AnyMessage, RemoveMessage, ToolMessage
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.runtime import Runtime

__all__ = ["INTERRUPTED_CALL", "InterruptedCallsMiddleware"]

INTERRUPTED_CALL = (
    "This call was interrupted: the turn it was part of stopped before it returned,"
    " so no result came back. Call it again if you still need it."
)


class InterruptedCallsMiddleware(PatchToolCallsMiddleware):
    """`PatchToolCallsMiddleware`, saying why a call has no result."""

    @property
    def name(self) -> str:
        # The graph node keeps deepagents' name, so a thread checkpointed
        # before this landed still resumes into the same node.
        return "PatchToolCallsMiddleware"

    def before_agent(self, state: AgentState[Any], runtime: Runtime[Any]) -> dict[str, Any] | None:
        messages = state["messages"]
        answered = {message.tool_call_id for message in messages if message.type == "tool"}
        dangling = {
            call["id"]
            for message in messages
            if isinstance(message, AIMessage)
            for call in message.tool_calls
            if call["id"] is not None and call["id"] not in answered
        }
        if not dangling:
            return super().before_agent(state, runtime)
        patched: list[AnyMessage] = []
        for message in messages:
            patched.append(message)
            if not isinstance(message, AIMessage):
                continue
            for call in message.tool_calls:
                if call["id"] in dangling:
                    patched.append(
                        ToolMessage(
                            content=INTERRUPTED_CALL,
                            name=call["name"] or "unknown",
                            tool_call_id=call["id"],
                        )
                    )
        # Malformed calls are left for deepagents, which words them right.
        rest = super().before_agent({**state, "messages": patched}, runtime)
        if rest is not None:
            return rest
        return {"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *patched]}
