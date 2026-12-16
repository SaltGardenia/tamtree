"""Crew economy: an agent's thread is summarised at the crew's trigger.

A scripted agent calls a tool whose every result is about 600 tokens, so a
thread crosses a 1,000-token trigger within a few calls. The summariser is
the call with no system message (deepagents sends its prompt alone). Every
reply carries usage, so the summary call's spend can be followed."""

from __future__ import annotations

from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import ChatGeneration, ChatResult, LLMResult
from pydantic import Field
from tamtree_ai.providers.usage_middleware import SummaryMeter, SummaryRefused
from tests.test_harness import (
    _drive,
    _noop_heartbeat,
    _run_delegation,
    _run_parked_tool,
    _runner,
    _segment,
    crew_flow,
)

SUMMARY = "SUMMARY-OF-EARLIER-WORK"
BUDGETER = {"summarize_at_tokens": 1_000, "keep_recent_turns": 1}
LOOKUPS = 4


def _output(n: int) -> str:
    return f"OUT-{n} " + " ".join(f"word{n}x{i}" for i in range(400))


class Scripted(BaseChatModel):
    """The lead (or one member) looks up `LOOKUPS` times, then answers with
    `final`; `fail_at` raises once on that agent call. A call with no system
    message is the summariser's."""

    agent_calls: list[list[BaseMessage]] = Field(default_factory=list)
    summary_calls: list[list[BaseMessage]] = Field(default_factory=list)
    final: AIMessage = Field(default_factory=lambda: AIMessage(content="Done."))
    fail_at: int | None = None
    failed: bool = False

    @property
    def _llm_type(self) -> str:
        return "tamtree-summarisation-script"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self.bind(**kwargs)

    def _generate(self, messages: list[Any], *a: Any, **k: Any) -> Any:  # pragma: no cover
        raise NotImplementedError("async only")

    async def _agenerate(self, messages: list[Any], *a: Any, **k: Any) -> Any:
        if not any(isinstance(m, SystemMessage) for m in messages):
            self.summary_calls.append(list(messages))
            reply = AIMessage(content=SUMMARY)
        else:
            if (
                self.fail_at is not None
                and not self.failed
                and len(self.agent_calls) + 1 == self.fail_at
            ):
                object.__setattr__(self, "failed", True)
                raise RuntimeError("injected model failure")
            self.agent_calls.append(list(messages))
            made = len(self.agent_calls)
            if made <= LOOKUPS:
                reply = AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "lookup", "args": {"input": {"n": made}}, "id": f"l-{made}"}
                    ],
                )
            else:
                reply = self.final.model_copy()
        reply.usage_metadata = {
            "input_tokens": count_tokens_approximately(messages),
            "output_tokens": 5,
            "total_tokens": count_tokens_approximately(messages) + 5,
        }
        return ChatResult(generations=[ChatGeneration(message=reply)])


class Lookups:
    async def execute(self, tool: Any, input: dict[str, Any], **_: Any) -> Any:
        from tamtree_plugin_sdk.tools import ToolResult

        return ToolResult(
            ok=True, output={"text": _output(int(input["n"]))}, error=None, duration_ms=1
        )


_LOOKUP = {"id": "lookup", "kind": "native", "side_effecting": False}


def _texts(messages: list[BaseMessage]) -> str:
    return " ".join(str(m.content) for m in messages)


async def test_a_lead_past_the_trigger_is_shown_a_summary_and_its_recent_messages() -> None:
    model = Scripted()
    runner, _ = _runner(
        model, crew_flow(tools=[_LOOKUP], context_budgeter=BUDGETER), tool_runtime=Lookups()
    )
    result = await _drive(runner, _segment(resume_value="go", input_message_id="msg-1"))

    assert result["kind"] == "final_answer"
    assert model.summary_calls, "the lead was never summarised"
    last = model.agent_calls[-1]
    shown = _texts(last)
    assert SUMMARY in shown
    assert f"OUT-{LOOKUPS} " in shown  # the recent turn is kept whole
    assert "OUT-1 " not in shown  # the first result was summarised away
    # The summariser read everything it dropped, the first result included.
    assert any("OUT-1 " in _texts(call) for call in model.summary_calls)


async def test_a_crew_with_no_budgeter_summarises_at_the_default() -> None:
    """Every crew gets the default today (no author can set a budgeter):
    60,000 tokens, so this short thread is not summarised."""
    model = Scripted()
    runner, _ = _runner(model, crew_flow(tools=[_LOOKUP]), tool_runtime=Lookups())
    await _drive(runner, _segment(resume_value="go", input_message_id="msg-1"))
    assert model.summary_calls == []


async def test_a_structured_answer_after_a_summary_keeps_what_the_lead_said() -> None:
    schema = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
    model = Scripted(
        final=AIMessage(
            content="Four lookups done.",
            tool_calls=[{"name": "final_answer", "args": {"n": 4}, "id": "answer"}],
        )
    )
    runner, _ = _runner(
        model,
        crew_flow(tools=[_LOOKUP], context_budgeter=BUDGETER, output_schema=schema),
        tool_runtime=Lookups(),
    )
    result = await _drive(
        runner, _segment(resume_value="go", input_message_id="msg-1", output_schema=schema)
    )

    assert model.summary_calls
    assert result["structured"] == {"n": 4}
    assert result["answer"] == "Four lookups done."


async def test_a_step_retried_after_a_summary_adds_no_second_user_message() -> None:
    """Summarising does not remove messages from state (the library records
    an event and rewrites only the request), so the retry still finds the
    turn's message by id and does not add it again."""
    model = Scripted(fail_at=LOOKUPS + 1)
    runner, _ = _runner(
        model, crew_flow(tools=[_LOOKUP], context_budgeter=BUDGETER), tool_runtime=Lookups()
    )
    turn = _segment(resume_value="go", input_message_id="msg-1")
    with pytest.raises(RuntimeError, match="injected model failure"):
        await _drive(runner, turn)
    assert model.summary_calls, "the failing call came after a summary"

    result = await _drive(runner, turn)
    assert result["kind"] == "final_answer"
    thread = runner._threads.config_for("ws-1", "conv-1")
    state = await runner._threads.saver.aget_tuple(thread)
    assert state is not None
    messages = state.checkpoint["channel_values"]["messages"]
    assert [m.id for m in messages if isinstance(m, HumanMessage)] == ["msg-1"]


async def test_a_member_past_the_trigger_is_shown_a_summary() -> None:
    """Members follow the crew's trigger (they get the middleware too)."""
    model = Scripted()
    flow = crew_flow(
        context_budgeter=BUDGETER,
        members=[{"name": "alpha", "description": "Looks up.", "tools": [_LOOKUP]}],
    )
    runner, store = _runner(model, flow, tool_runtime=Lookups())
    delegate = {"member": "alpha", "call_id": "task-a", "brief": "Look it all up."}
    reply = await _run_delegation(runner, _segment(), delegate, 1, _noop_heartbeat)

    assert reply["reply"] == "Done."
    assert model.summary_calls
    shown = _texts(model.agent_calls[-1])
    assert SUMMARY in shown and "OUT-1 " not in shown
    # The dropped messages are kept in the member's own doc, every summary
    # appended (the backend can be read back for an append).
    from tamtree_ai.crew.fsbackend import crew_member_fs_key

    doc: dict[str, Any] = (
        await store.get_json(crew_member_fs_key("ws-1", "run-1", 1, "task-a")) or {}
    )
    [history] = [path for path in doc if path.startswith("/conversation_history/")]
    body = doc[history]["content"]
    text = "\n".join(body) if isinstance(body, list) else str(body)
    assert text.count("## Summarized at") == len(model.summary_calls)


async def test_summary_calls_are_metered_under_their_own_name() -> None:
    model = Scripted()
    runner, _ = _runner(
        model, crew_flow(tools=[_LOOKUP], context_budgeter=BUDGETER), tool_runtime=Lookups()
    )
    result = await _drive(runner, _segment(resume_value="go", input_message_id="msg-1"))

    rows = [s for s in result["steps"] if s["node_type"] == "crew.usage"]
    summary_rows = [r for r in rows if str(r["node_id"]).endswith(":lead-summary")]
    assert summary_rows, [r["node_id"] for r in rows]
    billed = sum(r.get("tokens_in") or 0 for r in summary_rows)
    assert billed == sum(count_tokens_approximately(m) for m in model.summary_calls)


async def test_a_summary_call_holds_its_estimate_on_the_step_s_reservation() -> None:
    """The summary call is made outside the reservation middleware, so
    without the meter it reserved nothing. Every step's holds are counted."""
    model = Scripted()
    runner, _ = _runner(
        model, crew_flow(tools=[_LOOKUP], context_budgeter=BUDGETER), tool_runtime=Lookups()
    )
    holds: list[float] = []

    async def reserve(total: float) -> bool:
        holds.append(total)
        return True

    seg = _segment(resume_value="go", input_message_id="msg-1")
    for _ in range(20):
        result = await runner.run_segment(seg, heartbeat=_noop_heartbeat, reserve=reserve)
        if result["kind"] == "final_answer":
            break
        resume = (
            {c["id"]: await _run_parked_tool(runner, seg, c["tool"]) for c in result["tool_calls"]}
            if result["kind"] == "tool_calls"
            else None
        )
        seg = {**seg, "resume_value": resume, "segment_seq": seg["segment_seq"] + 1}
    assert model.summary_calls
    assert len(holds) == len(model.agent_calls) + len(model.summary_calls)


class _Reservation:
    def __init__(self, ok: bool) -> None:
        self.ok = ok
        self.held: list[float] = []

    async def hold(self, usd: float) -> bool:
        self.held.append(usd)
        return self.ok


def _meter(*, ok: bool = True, over: bool = False) -> tuple[SummaryMeter, list[Any], Any]:
    reported: list[Any] = []

    async def report(name: str, tokens_in: int, tokens_out: int) -> None:
        reported.append((name, tokens_in, tokens_out))

    reservation = _Reservation(ok)
    meter = SummaryMeter(
        name="alpha-summary",
        report=report,
        rates=lambda: {"input_per_1k": 1, "output_per_1k": 2},
        over_budget=lambda: over,
        reservation=reservation,  # type: ignore[arg-type]
    )
    return meter, reported, reservation


async def test_the_meter_refuses_a_summary_the_cap_cannot_hold() -> None:
    meter, _, reservation = _meter(ok=False)
    with pytest.raises(SummaryRefused):
        await meter.on_chat_model_start({}, [[HumanMessage(content="summarise this")]])
    assert reservation.held and reservation.held[0] > 0


async def test_the_meter_refuses_once_the_run_is_over_its_cap() -> None:
    meter, _, reservation = _meter(over=True)
    with pytest.raises(SummaryRefused):
        await meter.on_chat_model_start({}, [[HumanMessage(content="summarise this")]])
    assert reservation.held == []


async def test_the_meter_reports_what_the_summary_spent() -> None:
    meter, reported, _ = _meter()
    reply = AIMessage(content=SUMMARY)
    reply.usage_metadata = {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150}
    await meter.on_llm_end(LLMResult(generations=[[ChatGeneration(message=reply)]]))
    assert reported == [("alpha-summary", 120, 30)]


async def test_a_summarization_profile_bills_the_summary_at_its_own_model() -> None:
    """Summaries on a cheap profile when the crew names one. The summary
    row carries that profile's provider and model, as a member's row does."""
    from tests.test_harness import PROFILE, FixedProfiles

    class _Cheap(FixedProfiles):
        async def resolve_route(
            self, workspace_id: str, *, tier: str | None = None, profile_name: str | None = None
        ) -> list[dict[str, Any]]:
            if profile_name == "cheap":
                return [{**PROFILE, "name": "cheap", "provider": "openrouter", "model": "small"}]
            return [dict(PROFILE)]

    model = Scripted()
    flow = crew_flow(
        tools=[_LOOKUP], context_budgeter={**BUDGETER, "summarization_profile": "cheap"}
    )
    runner, _ = _runner(model, flow, tool_runtime=Lookups())
    runner._models = _Cheap()
    result = await _drive(runner, _segment(resume_value="go", input_message_id="msg-1"))

    assert model.summary_calls
    rows = [s for s in result["steps"] if str(s["node_id"]).endswith(":lead-summary")]
    assert rows and {(r["provider"], r["model"]) for r in rows} == {("openrouter", "small")}
