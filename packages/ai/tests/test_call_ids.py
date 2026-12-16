"""Crew economy: a tool call id is unique within its thread."""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field
from tamtree_ai.crew.call_ids import unique_call_ids
from tamtree_ai.crew.fsbackend import crew_fs_key
from tests.test_harness import _drive, _runner, _segment, crew_flow


def _call(id_: str, name: str = "lookup") -> dict[str, Any]:
    return {"name": name, "args": {}, "id": id_}


def test_a_unique_id_is_left_alone() -> None:
    reply = AIMessage(content="", tool_calls=[_call("call-2")])
    thread = [AIMessage(content="", tool_calls=[_call("call-1")])]
    assert unique_call_ids(reply, thread) is reply


def test_an_id_already_in_the_thread_gets_the_first_free_suffix() -> None:
    thread: list[BaseMessage] = [
        AIMessage(content="", tool_calls=[_call("call-1")]),
        ToolMessage(content="a", tool_call_id="call-1"),
        AIMessage(content="", tool_calls=[_call("call-1-2")]),
    ]
    reply = AIMessage(content="", tool_calls=[_call("call-1"), _call("call-9")])
    renamed = unique_call_ids(reply, thread)
    assert [c["id"] for c in renamed.tool_calls] == ["call-1-3", "call-9"]


def test_a_repeat_inside_one_reply_is_renamed_and_the_first_kept() -> None:
    reply = AIMessage(content="", tool_calls=[_call("call-1"), _call("call-1")])
    assert [c["id"] for c in unique_call_ids(reply, []).tool_calls] == ["call-1", "call-1-2"]


def test_the_rename_is_the_same_every_time() -> None:
    """A retried step makes the same reply against the same thread."""
    thread = [AIMessage(content="", tool_calls=[_call("call-1")])]
    reply = AIMessage(content="", tool_calls=[_call("call-1")])
    assert unique_call_ids(reply, thread).tool_calls == unique_call_ids(reply, thread).tool_calls


def test_an_invalid_call_s_id_counts_too() -> None:
    reply = AIMessage(
        content="",
        tool_calls=[_call("call-1")],
        invalid_tool_calls=[{"name": "x", "args": "{", "id": "call-1", "error": "bad json"}],
    )
    renamed = unique_call_ids(reply, [])
    assert renamed.invalid_tool_calls[0]["id"] == "call-1-2"


class PerReplyIds(BaseChatModel):
    """A provider that numbers tool calls per reply: every reply's call is
    `call-1`. Looks up twice, then answers."""

    calls: list[list[BaseMessage]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "tamtree-per-reply-ids"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self.bind(**kwargs)

    def _generate(self, messages: list[Any], *a: Any, **k: Any) -> Any:  # pragma: no cover
        raise NotImplementedError("async only")

    async def _agenerate(self, messages: list[Any], *a: Any, **k: Any) -> Any:
        self.calls.append(list(messages))
        made = len(self.calls)
        if made <= 2:
            reply = AIMessage(
                content="",
                tool_calls=[{"name": "lookup", "args": {"input": {"n": made}}, "id": "call-1"}],
            )
        else:
            reply = AIMessage(content="Done.")
        return ChatResult(generations=[ChatGeneration(message=reply)])


class BigLookups:
    async def execute(self, tool: Any, input: dict[str, Any], **_: Any) -> Any:
        from tamtree_plugin_sdk.tools import ToolResult

        n = int(input["n"])
        return ToolResult(
            ok=True, output={"text": f"BODY-{n} " + "y" * 100_000}, error=None, duration_ms=1
        )


async def test_two_large_results_under_a_repeated_id_are_both_offloaded() -> None:
    """Before the fix, the second write to `/large_tool_results/call-1` was refused
    and its 100 KB result stayed inline in the thread."""
    model = PerReplyIds()
    flow = crew_flow(tools=[{"id": "lookup", "kind": "native", "side_effecting": False}])
    runner, store = _runner(model, flow, tool_runtime=BigLookups())
    result = await _drive(runner, _segment(resume_value="go", input_message_id="msg-1"))

    assert result["kind"] == "final_answer"
    last = model.calls[-1]
    results = [m for m in last if isinstance(m, ToolMessage)]
    assert [m.tool_call_id for m in results] == ["call-1", "call-1-2"]
    assert all(len(str(m.content)) < 10_000 for m in results), "a result stayed inline"
    doc = await store.get_json(crew_fs_key("ws-1", "run-1")) or {}
    assert {"/large_tool_results/call-1", "/large_tool_results/call-1-2"} <= set(doc)
    assert [m.id for m in last if isinstance(m, HumanMessage)] == ["msg-1"]
