"""Loop guards: an agent repeating a call that cannot change is refused once,
then the step ends (`tamtree_ai.tools.loop_guard`)."""

import json
from typing import Any

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import StructuredTool
from langgraph.prebuilt.tool_node import ToolCallRequest
from tamtree_ai.tools.failures import ToolFailureMiddleware
from tamtree_ai.tools.loop_guard import (
    GUARD_CODE,
    CallRecord,
    LoopGuardMiddleware,
    args_key,
    clamp_threshold,
    outcome_of,
    records_from_dicts,
    records_from_messages,
    verdict,
)
from tamtree_kernel.errors import TamtreeRunError

_NONE: frozenset[str] = frozenset()


def _fail(name: str = "web_fetch", args: Any = None, error: str = "boom") -> CallRecord:
    failed, outcome, refused = outcome_of(json.dumps({"error": error}))
    return CallRecord(name, args_key(args or {"url": "x"}), failed, outcome, refused)


def _ok(name: str = "web_fetch", args: Any = None, result: str = "same") -> CallRecord:
    failed, outcome, refused = outcome_of(result)
    return CallRecord(name, args_key(args or {"url": "x"}), failed, outcome, refused)


def _decide(
    history: list[CallRecord], name: str = "web_fetch", args: Any = None, **kw: Any
) -> tuple[str, str | None]:
    return verdict(
        history, name, args_key(args or {"url": "x"}), side_effecting=kw.pop("se", _NONE), **kw
    )


# -- the decision ------------------------------------------------------------


def test_two_identical_failures_refuse_the_third() -> None:
    assert _decide([_fail()]) == ("run", None)
    assert _decide([_fail(), _fail()]) == ("refuse", "fail")


def test_a_different_error_or_input_is_not_a_loop() -> None:
    assert _decide([_fail(error="a"), _fail(error="b")]) == ("run", None)
    assert _decide([_fail(args={"url": "y"}), _fail()]) == ("run", None)


def test_interleaved_calls_do_not_hide_a_fail_loop() -> None:
    other = _ok(name="web_search", args={"q": 1}, result="r")
    assert _decide([_fail(), other, _fail()]) == ("refuse", "fail")


def test_a_success_breaks_the_fail_streak() -> None:
    assert _decide([_fail(), _ok(result="fine"), _fail()]) == ("run", None)


def test_a_fresh_error_ref_does_not_make_a_failure_new() -> None:
    """`ToolFailureMiddleware` mints a new ref per failure."""
    first = outcome_of(json.dumps({"error": "down. Ref: ERR-1", "code": "x", "ref": "ERR-1"}))
    second = outcome_of(json.dumps({"error": "down. Ref: ERR-2", "code": "x", "ref": "ERR-2"}))
    assert first == second


def test_a_repeat_after_a_refusal_stops() -> None:
    refused = outcome_of(json.dumps({"error": "no", "code": GUARD_CODE, "loop": "fail"}))
    record = CallRecord("web_fetch", args_key({"url": "x"}), *refused)
    assert _decide([_fail(), _fail(), record]) == ("stop", "fail")


def test_identical_reads_refuse_after_the_threshold() -> None:
    assert _decide([_ok()]) == ("run", None)
    assert _decide([_ok(), _ok()]) == ("refuse", "poll")


def test_a_changed_result_resets_the_poll_count() -> None:
    assert _decide([_ok(result="a"), _ok(result="b")]) == ("run", None)


def test_a_side_effecting_call_resets_the_poll_count() -> None:
    write = _ok(name="http_post", args={"b": 1}, result="done")
    se = frozenset({"http_post"})
    assert _decide([_ok(), write, _ok()], se=se) == ("run", None)
    assert _decide([_ok(), _ok()], se=se) == ("refuse", "poll")


def test_a_side_effecting_tool_is_never_poll_guarded() -> None:
    se = frozenset({"web_fetch"})
    assert _decide([_ok(), _ok(), _ok()], se=se) == ("run", None)


def test_a_write_after_a_poll_refusal_lets_the_read_run() -> None:
    refused = outcome_of(json.dumps({"error": "no", "code": GUARD_CODE, "loop": "poll"}))
    record = CallRecord("web_fetch", args_key({"url": "x"}), *refused)
    write = _ok(name="write_file", args={"p": 1}, result="ok")
    assert _decide([_ok(), _ok(), record]) == ("stop", "poll")
    assert _decide([_ok(), _ok(), record, write]) == ("run", None)


def test_harness_bookkeeping_is_never_guarded() -> None:
    think = [_ok(name="think_tool", args={"r": 1}) for _ in range(5)]
    assert _decide(think, name="think_tool", args={"r": 1}) == ("run", None)


def test_the_threshold_is_clamped() -> None:
    assert clamp_threshold(0) == 2
    assert clamp_threshold(1000) == 100
    assert _decide([_fail(), _fail()], threshold=4) == ("run", None)


def test_records_pair_calls_with_results_by_id() -> None:
    messages: list[BaseMessage] = [
        AIMessage(
            content="",
            tool_calls=[
                {"name": "web_fetch", "args": {"url": "x"}, "id": "c1", "type": "tool_call"},
                {"name": "web_fetch", "args": {"url": "x"}, "id": "c2", "type": "tool_call"},
            ],
        ),
        ToolMessage(content='{"error": "boom"}', tool_call_id="c1"),
    ]
    records = records_from_messages(messages)
    assert len(records) == 1  # c2 has no result yet
    assert records[0].failed


def test_dict_records_ignore_argument_key_order() -> None:
    messages = [
        {
            "role": "assistant",
            "tool_calls": [
                {"id": "c1", "function": {"name": "t", "arguments": '{"a": 1, "b": 2}'}},
            ],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "r"},
    ]
    (record,) = records_from_dicts(messages)
    assert record.args == args_key({"b": 2, "a": 1})


# -- the middleware ------------------------------------------------------------


class _Handler:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, request: ToolCallRequest) -> ToolMessage:
        self.calls += 1
        return ToolMessage(content="ran", tool_call_id="now")


def _call(call_id: str) -> dict[str, Any]:
    return {"name": "web_fetch", "args": {"url": "x"}, "id": call_id, "type": "tool_call"}


def _thread(failures: int) -> list[BaseMessage]:
    messages: list[BaseMessage] = []
    for index in range(failures):
        messages.append(AIMessage(content="", tool_calls=[_call(f"c{index}")]))
        messages.append(ToolMessage(content='{"error": "boom"}', tool_call_id=f"c{index}"))
    return messages


def _request(messages: list[BaseMessage]) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call=_call("now"),  # type: ignore[arg-type]
        tool=None,
        state={"messages": messages},
        runtime=None,  # type: ignore[arg-type]
    )


async def test_the_middleware_refuses_without_running_the_tool() -> None:
    handler = _Handler()
    reply = await LoopGuardMiddleware([]).awrap_tool_call(_request(_thread(2)), handler)
    assert handler.calls == 0
    assert isinstance(reply, ToolMessage)
    assert reply.status == "error"
    assert json.loads(str(reply.content))["code"] == GUARD_CODE


async def test_the_middleware_runs_an_ordinary_call() -> None:
    handler = _Handler()
    await LoopGuardMiddleware([]).awrap_tool_call(_request(_thread(1)), handler)
    assert handler.calls == 1


# -- a real agent that loops ---------------------------------------------------


class _LoopingModel(GenericFakeChatModel):
    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self


async def test_an_agent_that_keeps_retrying_a_failing_call_ends_the_step() -> None:
    runs = 0

    def broken(url: str) -> str:
        nonlocal runs
        runs += 1
        raise RuntimeError("upstream is down")

    tool = StructuredTool.from_function(func=broken, name="web_fetch", description="fetch")
    model = _LoopingModel(
        messages=iter(AIMessage(content="", tool_calls=[_call(f"c{n}")]) for n in range(10))
    )
    agent = create_agent(
        model=model,
        tools=[tool],
        middleware=[ToolFailureMiddleware(), LoopGuardMiddleware([])],
    )

    with pytest.raises(TamtreeRunError) as raised:
        await agent.ainvoke({"messages": [HumanMessage(content="fetch x")]})

    assert raised.value.error.code == "workflow.tool_loop"
    assert raised.value.error.category == "workflow"
    assert "web_fetch" in raised.value.error.message
    assert runs == 2  # the third was refused, the fourth ended the step
