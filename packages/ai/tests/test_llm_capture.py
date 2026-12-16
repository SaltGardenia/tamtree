"""Opt-in prompt/response capture at the model seam.

The load-bearing assertion is the *negative* one: with capture off — the
default for every workspace — a model call does exactly what it did before
this feature existed. No payload assembled, no event emitted, no work done.
Capture is a privacy decision, so "off" has to mean off, not "stored
somewhere harmless".
"""

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from tamtree_ai.crew.events import (
    ARGUMENTS_MAX,
    CAPTURE_MAX_BYTES,
    CapturedLlmCall,
    CrewEventEmitter,
    Delegation,
    capture_enabled,
    capture_llm_call,
    capture_payload,
    reset_capture_sink,
    reset_delegation,
    reset_result_writer,
    result_payload,
    set_capture_sink,
    set_delegation,
    set_result_writer,
)
from tamtree_ai.providers.chat_model import ScriptedToolModel
from tamtree_kernel.events import LlmCallEvent, RunEvent, run_event_adapter


class RecordingSink:
    def __init__(self) -> None:
        self.events: list[RunEvent] = []

    async def publish(self, event: RunEvent, *, workspace_id: str = "ws") -> str:
        self.events.append(event)
        return f"{len(self.events)}-0"

    async def publish_token(self, event: RunEvent) -> None:  # pragma: no cover - unused
        return None


def _call(messages: int = 2, content: str = "hello") -> CapturedLlmCall:
    return CapturedLlmCall(
        messages=[{"role": "user", "content": content} for _ in range(messages)],
        completion={"role": "assistant", "content": "an answer"},
        model="gpt-test",
        provider="fake",
        tokens_in=10,
        tokens_out=5,
        duration_ms=42,
    )


# -- capture off ---------------------------------------------------------------


async def test_capture_is_inert_when_no_sink_is_set() -> None:
    """The default configuration: the seam reads one ContextVar and stops."""
    assert capture_enabled() is False
    await capture_llm_call(_call())  # must not raise, must not do anything


async def test_scripted_model_assembles_no_payload_with_capture_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A whole model call through the real provider path with capture off must
    not even reach the capture helper — that is what makes "off" free."""
    reached: list[CapturedLlmCall] = []

    async def spy(call: CapturedLlmCall) -> None:  # pragma: no cover - must not run
        reached.append(call)

    monkeypatch.setattr("tamtree_ai.crew.events.capture_llm_call", spy)

    model = ScriptedToolModel(tool_name="noop", final_text="done")
    result = await model._agenerate([HumanMessage(content="go")])

    assert result.generations  # the call itself worked
    assert reached == []


# -- capture on ----------------------------------------------------------------


async def test_scripted_model_hands_the_call_to_the_sink_when_capture_is_on() -> None:
    captured: list[CapturedLlmCall] = []

    async def sink(call: CapturedLlmCall) -> None:
        captured.append(call)

    token = set_capture_sink(sink)
    try:
        model = ScriptedToolModel(tool_name="noop", final_text="done")
        await model._agenerate([HumanMessage(content="what is the weather")])
    finally:
        reset_capture_sink(token)

    assert len(captured) == 1
    assert captured[0].messages[0]["content"] == "what is the weather"
    assert captured[0].provider == "fake"


async def test_the_sink_is_scoped_to_the_segment_that_set_it() -> None:
    """Reset must genuinely unset it — a leaked sink would keep capturing for
    every later run on the same worker, including workspaces that opted out."""

    async def sink(call: CapturedLlmCall) -> None:  # pragma: no cover - not reached
        raise AssertionError("captured after reset")

    token = set_capture_sink(sink)
    reset_capture_sink(token)

    assert capture_enabled() is False
    await capture_llm_call(_call())


# -- the stored body -----------------------------------------------------------


def test_payload_carries_the_messages_and_completion() -> None:
    body, truncated = capture_payload(_call())
    document = json.loads(body)

    assert truncated is False
    assert document["completion"]["content"] == "an answer"
    assert document["model"] == "gpt-test"
    assert document["usage"] == {"tokens_in": 10, "tokens_out": 5}


def test_an_oversized_payload_is_truncated_and_still_parses() -> None:
    """Over the cap the body is marked and shortened — never cut mid-JSON,
    because a viewer that cannot parse the document shows nothing at all."""
    huge = "x" * (CAPTURE_MAX_BYTES * 2)
    body, truncated = capture_payload(_call(messages=1, content=huge))
    document = json.loads(body)  # must not raise

    assert truncated is True
    assert document["truncated"] is True
    assert len(body.encode()) < CAPTURE_MAX_BYTES * 2
    assert document["messages"][0]["content"].endswith("…")


# -- the event -----------------------------------------------------------------


async def test_emitter_publishes_a_priced_llm_call_event() -> None:
    sink = RecordingSink()
    emitter = CrewEventEmitter(
        run_id="run-1",
        workspace_id="ws-1",
        sink=sink,
        rates={"input_per_1k": Decimal("1"), "output_per_1k": Decimal("2")},
    )
    await emitter.on_ai_message(AIMessage(content="thinking"))

    await emitter.on_llm_call(_call(), payload_ref="ws/w/runs/r/llm/0-0.json")

    event = sink.events[-1]
    assert event.event == "llm_call"
    assert event.model == "gpt-test"
    assert event.payload_ref == "ws/w/runs/r/llm/0-0.json"
    # 10 in @ 1/1k + 5 out @ 2/1k
    assert event.cost_usd == 0.02


async def _captured(model: ScriptedToolModel, messages: list[Any]) -> CapturedLlmCall:
    captured: list[CapturedLlmCall] = []

    async def sink(call: CapturedLlmCall) -> None:
        captured.append(call)

    token = set_capture_sink(sink)
    try:
        await model._agenerate(messages)
    finally:
        reset_capture_sink(token)
    assert len(captured) == 1
    return captured[0]


async def test_a_reply_that_calls_a_tool_keeps_its_tool_calls() -> None:
    """A turn that only called tools stored as blank — the calls are what
    the model said."""
    model = ScriptedToolModel(tool_name="lookup", tool_args={"city": "Colombo"})
    call = await _captured(model, [HumanMessage(content="weather?")])

    (tool_call,) = call.completion["tool_calls"]
    assert tool_call["type"] == "function"
    assert tool_call["function"]["name"] == "lookup"
    assert json.loads(tool_call["function"]["arguments"]) == {"city": "Colombo"}
    assert tool_call["id"]


async def test_a_text_reply_stores_no_tool_calls_key() -> None:
    model = ScriptedToolModel(tool_name="lookup", tool_args={}, final_text="Sunny.")
    first = AIMessage(content="", tool_calls=[{"name": "lookup", "args": {}, "id": "c1"}])
    call = await _captured(
        model,
        [HumanMessage(content="weather?"), first, ToolMessage(content="ok", tool_call_id="c1")],
    )

    assert "tool_calls" not in call.completion
    assert call.completion["content"] == "Sunny."


async def test_a_call_inside_a_delegation_is_the_members() -> None:
    """Decision 6: every `llm_call` read `member: null`, so the trace showed
    the lead's model for a member's call. The delegation is set around a
    lead's `task` call and for a member's step in step mode alike."""
    sink = RecordingSink()
    emitter = CrewEventEmitter(run_id="run-1", workspace_id="ws-1", sink=sink)

    await emitter.on_llm_call(_call(), payload_ref=None)
    token = set_delegation(Delegation(delegation_id="call-1", member="Fact Checker"))
    try:
        await emitter.on_llm_call(_call(), payload_ref=None)
    finally:
        reset_delegation(token)

    lead, member = sink.events
    assert isinstance(lead, LlmCallEvent) and isinstance(member, LlmCallEvent)
    assert lead.member is None
    assert member.member == "Fact Checker"
    # Grouped under its delegation in the trace, as its tool calls are.
    assert lead.delegation_id is None
    assert member.delegation_id == "call-1"


def test_a_members_step_never_writes_to_the_leads_keys() -> None:
    """A member's step shares its `segment_seq` with the lead's
    segment and counts its calls from 0, so both wrote `llm/0-0.json` and the
    lead's transcript was overwritten by the member's. Keys stay deterministic
    (an activity retry overwrites) and the lead's keep their old shape."""
    from tamtree_ai.crew.harness import _capture_key, _SegmentInput

    run = {
        "run_id": "r",
        "flow_id": "f",
        "flow_version": 1,
        "workspace_id": "w",
        "conversation_id": "c",
    }
    lead = _SegmentInput.model_validate({"run": run, "thread_id": "t", "turn_budget": 5})
    member = _SegmentInput.model_validate(
        {
            "run": run,
            "thread_id": "t",
            "turn_budget": 5,
            "member": {"name": "Fact Checker", "call_id": "call:1", "brief": "b", "lead_turn": 1},
        }
    )

    assert _capture_key(lead, "llm", "0") == "ws/w/runs/r/llm/0-0.json"
    member_key = _capture_key(member, "llm", "0")
    assert member_key != _capture_key(lead, "llm", "0")
    assert member_key == _capture_key(member, "llm", "0")
    assert member_key == "ws/w/runs/r/llm/m_1_call_1_0-0.json"
    assert _capture_key(member, "tools", "c1") != _capture_key(lead, "tools", "c1")


def test_llm_call_is_additive_to_the_frozen_event_union() -> None:
    """New types go at the end of the union, and every payload an older
    consumer already knew still parses unchanged."""
    old = {
        "event": "think",
        "run_id": "r",
        "seq": 1,
        "ts": datetime.now(UTC).isoformat(),
        "iteration": 1,
        "summary": "still parses",
    }
    assert run_event_adapter.validate_python(old).event == "think"

    new = {
        "event": "llm_call",
        "run_id": "r",
        "seq": 2,
        "ts": datetime.now(UTC).isoformat(),
        "step_id": "crew",
        "iteration": 1,
        "model": "m",
        "provider": "p",
        "tokens_in": 1,
        "tokens_out": 2,
        "cost_usd": 0.0,
        "duration_ms": 3,
    }
    parsed = run_event_adapter.validate_python(new)
    assert parsed.event == "llm_call"
    assert parsed.payload_ref is None


# -- Arguments and whole results ------------------


class _Capture:
    """Capture on for the block, with a result writer that records what it was
    handed and returns a key — the harness's setup in miniature."""

    def __init__(self, *, writer_fails: bool = False) -> None:
        self.written: dict[str, str] = {}
        self._fails = writer_fails

    async def _sink(self, call: CapturedLlmCall) -> None:  # pragma: no cover - unused
        return None

    async def _write(self, call_id: str | None, text: str) -> str | None:
        if self._fails:
            return None
        key = f"ws/w/runs/r/tools/0-{call_id}.json"
        self.written[key] = text
        return key

    def __enter__(self) -> "_Capture":
        self._tokens = (set_capture_sink(self._sink), set_result_writer(self._write))
        return self

    def __exit__(self, *_: object) -> None:
        reset_result_writer(self._tokens[1])
        reset_capture_sink(self._tokens[0])


def _emitter() -> tuple[CrewEventEmitter, RecordingSink]:
    sink = RecordingSink()
    return CrewEventEmitter(run_id="run-1", workspace_id="ws-1", sink=sink), sink


def _tool_reply(args: dict[str, object]) -> AIMessage:
    return AIMessage(content="", tool_calls=[{"name": "lookup", "args": args, "id": "c1"}])


async def test_a_lead_tool_call_carries_its_arguments_only_with_capture_on() -> None:
    emitter, sink = _emitter()
    await emitter.on_ai_message(_tool_reply({"city": "Colombo"}))
    with _Capture():
        await emitter.on_ai_message(_tool_reply({"city": "Galle"}))

    off, on = [event for event in sink.events if event.event == "act"]
    assert off.arguments is None
    assert json.loads(on.arguments or "") == {"city": "Galle"}


async def test_a_members_tool_call_carries_its_arguments() -> None:
    emitter, sink = _emitter()
    with _Capture():
        await emitter.on_member_act("Fact Checker", "lookup", "c1", {"q": "née"})
        await emitter.on_member_act("Fact Checker", "lookup", "c2", {})

    with_args, without = [event for event in sink.events if event.event == "act"]
    assert with_args.arguments == '{"q": "née"}'
    assert without.arguments is None


async def test_long_arguments_are_cut_to_the_limit() -> None:
    emitter, sink = _emitter()
    with _Capture():
        await emitter.on_ai_message(_tool_reply({"text": "x" * (ARGUMENTS_MAX * 2)}))

    (act,) = [event for event in sink.events if event.event == "act"]
    assert act.arguments is not None
    assert len(act.arguments) == ARGUMENTS_MAX
    assert act.arguments.endswith("…")


async def test_a_cut_result_is_kept_whole_only_with_capture_on() -> None:
    emitter, sink = _emitter()
    long = "y" * 2000
    await emitter.on_tool_message(ToolMessage(content=long, tool_call_id="c0", name="lookup"))
    with _Capture() as capture:
        await emitter.on_tool_message(ToolMessage(content="short", tool_call_id="c1", name="x"))
        await emitter.on_tool_message(ToolMessage(content=long, tool_call_id="c2", name="x"))
        await emitter.on_member_observe("Fact Checker", long, "c3")

    off, short, cut, member = [event for event in sink.events if event.event == "observe"]
    assert off.result_ref is None and off.summary.endswith("…")
    assert short.result_ref is None
    assert cut.result_ref == "ws/w/runs/r/tools/0-c2.json"
    assert member.result_ref == "ws/w/runs/r/tools/0-c3.json"
    assert capture.written[cut.result_ref] == long


async def test_a_failed_result_write_still_emits_the_observe() -> None:
    emitter, sink = _emitter()
    with _Capture(writer_fails=True):
        await emitter.on_tool_message(ToolMessage(content="z" * 2000, tool_call_id="c1", name="x"))

    (observe,) = [event for event in sink.events if event.event == "observe"]
    assert observe.result_ref is None
    assert observe.summary.endswith("…")


def test_a_whole_result_is_capped_and_still_parses() -> None:
    small = json.loads(result_payload("ok"))
    huge = json.loads(result_payload("é" * CAPTURE_MAX_BYTES))

    assert small == {"content": "ok", "truncated": False}
    assert huge["truncated"] is True
    assert len(huge["content"].encode()) <= CAPTURE_MAX_BYTES + 3


def test_a_shortened_body_keeps_the_tool_calls_and_their_pairing() -> None:
    """Truncation rebuilt each message as role + content, dropping the
    calls a turn made and the call a tool result answered."""
    call = {"id": "c1", "type": "function", "function": {"name": "lookup", "arguments": "{}"}}
    big = "x" * (CAPTURE_MAX_BYTES * 2)
    body, truncated = capture_payload(
        CapturedLlmCall(
            messages=[
                {"role": "user", "content": big},
                {"role": "assistant", "content": "", "tool_calls": [call]},
                {"role": "tool", "tool_call_id": "c1", "content": "ok"},
            ],
            completion={"role": "assistant", "content": "", "tool_calls": [call]},
            model="m",
            provider="p",
            tokens_in=0,
            tokens_out=0,
            duration_ms=0,
        )
    )
    document = json.loads(body)

    assert truncated is True
    assert document["messages"][1]["tool_calls"][0]["function"]["name"] == "lookup"
    assert document["messages"][2]["tool_call_id"] == "c1"
    assert document["completion"]["tool_calls"][0]["id"] == "c1"
