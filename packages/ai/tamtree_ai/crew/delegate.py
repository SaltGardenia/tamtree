"""Crew step mode: the lead's `task` tool parks instead of running a member.

In step mode a member is not a subagent run inside the lead's tool call. It is
a `CrewMemberWorkflow` child the workflow starts, one per delegation, stepping
on its own thread. The lead's `task` tool keeps its name, its schema and the
description `SubAgentMiddleware` wrote for it, so the lead sees the same tool,
but a call interrupts with a `delegate` request and the resume value is what
the member's child returned.

The resume value, as JSON (it rides workflow history):

- `{"ok": True, "reply": str}`, the member's final reply;
- `{"ok": True, "reply_ref": key}`, the same reply in the object store, when it
  is too big for history (`{"reply": str}` at that key);
- `{"ok": False, "error": str}`, a member that failed for good: the lead
  reads it as the call's result, as on the in-process path. With `"failed":
  True` (the child raised), it is an error result carrying `code` and `ref`,
  as `ToolFailureMiddleware` gave one in process;
- `"read_untrusted": True` beside either, when the member read outside content.
  The lead's `untrusted_read` is set, so its later side-effecting calls
  park on approval as they would have in process.
"""

import json
from typing import Annotated, Any, Protocol

from deepagents.middleware.subagents import TaskToolSchema
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, InjectedToolCallId, StructuredTool
from langgraph.types import Command, interrupt


class ObjectStore(Protocol):
    """The one object-store call a parked delegation needs."""

    async def get_json(self, key: str) -> Any | None: ...


__all__ = [
    "DELEGATE_CALL",
    "delegate_call_view",
    "delegate_interrupt",
    "delegate_reply",
    "parking_task_tool",
]

#: The interrupt kind of a parked delegation.
DELEGATE_CALL = "delegate"


def delegate_interrupt(*, member: str, brief: str, call_id: str) -> dict[str, Any]:
    """The `delegate` interrupt payload: the member, its brief, and the lead's
    `task` call id, which names the member's thread and child workflow."""
    return {"kind": DELEGATE_CALL, "member": member, "brief": brief, "call_id": call_id}


def delegate_call_view(pending: Any) -> dict[str, Any] | None:
    """The `delegate` payload when the pending interrupt is a parked
    delegation, else None."""
    value = getattr(pending, "value", None)
    if isinstance(value, dict) and value.get("kind") == DELEGATE_CALL:
        return {key: value[key] for key in value if key != "kind"}
    return None


async def delegate_reply(answer: Any, object_store: ObjectStore | None) -> tuple[str, bool]:
    """(what the lead reads, whether the member read outside content) for a
    delegation's resume value. A failure reads as its error text: a result,
    not a crash."""
    result: dict[str, Any] = (
        dict(answer) if isinstance(answer, dict) else {"ok": False, "error": str(answer)}
    )
    if result.get("reply_ref") and object_store is not None:
        stored = await object_store.get_json(str(result["reply_ref"]))
        if isinstance(stored, dict):
            result.update(stored)
    tainted = bool(result.get("read_untrusted"))
    if result.get("failed"):
        return (
            json.dumps(
                {"error": result.get("error"), "code": result.get("code"), "ref": result.get("ref")}
            ),
            tainted,
        )
    if not result.get("ok"):
        return str(result.get("error") or "The member failed. No result came back."), tainted
    return str(result.get("reply") or ""), tainted


def parking_task_tool(
    task_tool: BaseTool,
    members: frozenset[str],
    *,
    object_store: ObjectStore | None,
    tracks_untrusted: bool,
) -> BaseTool:
    """The step-mode stand-in for `SubAgentMiddleware`'s `task` tool, with the
    same name, schema and description. `tracks_untrusted` is whether the lead
    has the `untrusted_read` state key (`UntrustedContentMiddleware`); an
    update naming a key the graph lacks is refused."""

    async def atask(
        description: str,
        subagent_type: str,
        tool_call_id: Annotated[str, InjectedToolCallId],
    ) -> str | Command[Any]:
        if subagent_type not in members:
            allowed = ", ".join(f"`{name}`" for name in sorted(members))
            # The in-process tool's own words, so the lead reacts the same way.
            return (
                f"We cannot invoke subagent {subagent_type} because it does not exist,"
                f" the only allowed types are {allowed}"
            )
        answer = interrupt(
            delegate_interrupt(member=subagent_type, brief=description, call_id=tool_call_id)
        )
        reply, tainted = await delegate_reply(answer, object_store)
        failed = isinstance(answer, dict) and bool(answer.get("failed"))
        update: dict[str, Any] = {
            "messages": [
                ToolMessage(
                    reply,
                    name=task_tool.name,
                    tool_call_id=tool_call_id,
                    status="error" if failed else "success",
                )
            ]
        }
        if tainted and tracks_untrusted:
            update["untrusted_read"] = True
        return Command(update=update)

    return StructuredTool.from_function(
        coroutine=atask,
        name=task_tool.name,
        description=task_tool.description,
        args_schema=TaskToolSchema,
    )
