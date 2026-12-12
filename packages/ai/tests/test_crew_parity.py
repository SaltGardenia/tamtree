"""Crew step mode H-6 (S5): parity with the in-process path, by recording.

The harness's in-process crew path was removed in `d3893d87`. Before that,
at `1dc5792b`, each scenario below ran in process (one segment until the
answer) and what it produced was recorded in `data/crew_parity.json`. The
step path, driven as `CrewWorkflow` drives it (`_drive`), must produce the
same: the answer, the turns, the `run_steps` and usage rows, the event
stream, the tool calls and what every model call was shown.

The differences the ADR accepts (04-adr-crew-step-mode) are normalised away
in `_observe`, each where it happens, and nowhere else:

- L7: usage rows are one per step, not one per segment and member, so what
  each agent was billed is compared (`_usage_totals`), not the rows.
- S4b: a member's tool idempotency key carries `m:<turn>:<call id>:`
  (keys are not compared; the tools run and their inputs are).
- L12: `seq` is assigned once per run by the activity, not by the publisher.
- Members run concurrently on both paths, so their events and calls are
  compared per member, in order, not interleaved. For the same reason the
  results of one call's parallel tools are compared as a set: in process
  they reported as they finished (`_results_as_a_set`).
- A failure's `ERR-…` ref is new on every run.
- Crew economy B1: a member's system message gains the file tools section
  (`_MEMBER_FILESYSTEM_PROMPT`) after its own prompt. It is checked present
  and then removed (`_without_member_files`), and the scripted model bills
  the message without it (`_billed_text`); the member's own prompt, its
  tokens and its cost are still compared exactly.

Re-recording is not expected: the baseline path no longer exists. If it
must be, check out `1dc5792b` in a worktree, copy this file into its
`packages/ai/tests/`, and run `python -m tests.test_crew_parity record` from
`packages/ai` there; the in-process driver is `_drive_in_process`.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Awaitable, Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, BaseMessage
from pydantic import Field
from tamtree_ai.testing.fakes import FakeModel, fake_token_count
from tamtree_kernel.errors import TamtreeRunError
from tests.test_harness import (
    FanOutModel,
    RecordingEvents,
    RecordingToolRuntime,
    _noop_heartbeat,
    _PricedProfiles,
    _runner,
    _segment,
    crew_flow,
)

RECORDING = Path(__file__).parent / "data" / "crew_parity.json"

Drive = Callable[[Any, dict[str, Any]], Awaitable[dict[str, Any]]]

_TOOLS = [
    {"id": "lookup", "kind": "native", "side_effecting": False},
    {"id": "search", "kind": "native", "side_effecting": False},
]


class _Transcribed(FanOutModel):
    """`FanOutModel` that keeps what each call was shown, by role, and
    reports usage, so what members are billed is compared too."""

    shown: list[tuple[str, list[BaseMessage]]] = Field(default_factory=list)

    async def _agenerate(self, messages: list[Any], *a: Any, **k: Any) -> Any:
        self.shown.append((self._role(messages), list(messages)))
        result = await super()._agenerate(messages, *a, **k)
        reply = result.generations[0].message
        tokens_in = fake_token_count(" ".join(_billed_text(m) for m in messages))
        tokens_out = len(str(reply.content).split()) + 1
        reply.usage_metadata = {
            "input_tokens": tokens_in,
            "output_tokens": tokens_out,
            "total_tokens": tokens_in + tokens_out,
        }
        return result


def _billed_text(message: BaseMessage) -> str:
    """What the recording billed: a member's system message without B1's
    file tools section (see `_without_member_files`)."""
    content = message.content
    if message.type == "system" and isinstance(content, list):
        from tamtree_ai.harness import _MEMBER_FILESYSTEM_PROMPT

        texts = [str(block["text"]) for block in content if isinstance(block, dict)]
        if texts and texts[-1].strip() == _MEMBER_FILESYSTEM_PROMPT:
            return texts[0] if len(texts) == 2 else str(texts[:-1])
    return str(content)


class _BrokenTool(RecordingToolRuntime):
    """`broken` raises an outage (R2 turns it into a result); others answer."""

    async def execute(self, tool: Any, input: dict[str, Any], **kwargs: Any) -> Any:
        if tool.id == "broken":
            self.executions.append((tool.id, input))
            raise TamtreeRunError.of("transient.network", "upstream is down")
        return await super().execute(tool, input, **kwargs)


def _fan_out(**model: Any) -> _Transcribed:
    return _Transcribed(
        member_delay=0.0,
        lead_script=[
            AIMessage(
                content="Fanning out.",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {"description": "half A", "subagent_type": "alpha"},
                        "id": "call-a",
                    },
                    {
                        "name": "task",
                        "args": {"description": "half B", "subagent_type": "beta"},
                        "id": "call-b",
                    },
                ],
            ),
            AIMessage(content="Both halves are done."),
        ],
        **model,
    )


def _members(tools: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    extra = {"tools": tools} if tools else {}
    return [
        {"name": "alpha", "description": "A.", "instructions": "MEMBER-ALPHA", **extra},
        {"name": "beta", "description": "B.", "instructions": "MEMBER-BETA", **extra},
    ]


def _scenario(name: str) -> tuple[Any, Any, Any, bool]:
    """(model, flow, tool runtime, priced) for one scenario."""
    if name == "answer":
        model = FakeModel(responses=[AIMessage(content="All done.")])
        return model, crew_flow(instructions="Answer briefly."), None, False
    if name == "parallel_tools":
        model = FakeModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "lookup", "args": {"input": {"q": "a"}}, "id": "call-a"},
                        {"name": "search", "args": {"input": {"q": "b"}}, "id": "call-b"},
                    ],
                ),
                AIMessage(content="Both came back."),
            ]
        )
        return model, crew_flow(tools=_TOOLS), RecordingToolRuntime(), True
    if name == "tool_raises":
        model = FakeModel(
            responses=[
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "broken", "args": {"input": {}}, "id": "call-broken"},
                        {"name": "lookup", "args": {"input": {"q": "a"}}, "id": "call-ok"},
                    ],
                ),
                AIMessage(content="One of them failed."),
            ]
        )
        tools = [{"id": "broken", "kind": "native", "side_effecting": False}, _TOOLS[0]]
        return model, crew_flow(tools=tools), _BrokenTool(), False
    if name == "members_with_tools":
        flow = crew_flow(members=_members(_TOOLS[:1]))
        return _fan_out(member_tool="lookup"), flow, RecordingToolRuntime(), True
    if name == "member_fails":
        return _fan_out(fail_members={"beta"}), crew_flow(members=_members()), None, False
    raise KeyError(name)


SCENARIOS = ["answer", "parallel_tools", "tool_raises", "members_with_tools", "member_fails"]


def _message(message: BaseMessage) -> dict[str, Any]:
    view: dict[str, Any] = {"type": message.type, "content": message.content}
    for field in ("tool_calls", "tool_call_id", "status", "name"):
        value = getattr(message, field, None)
        if value:
            view[field] = (
                [{"name": c["name"], "args": c["args"], "id": c["id"]} for c in value]
                if field == "tool_calls"
                else value
            )
    return view


def _without_member_files(views: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """B1's one intended change to what a member is shown: its system message
    ends with the file tools section. Asserted there, then removed, so the
    rest of the message is compared as recorded."""
    from tamtree_ai.harness import _MEMBER_FILESYSTEM_PROMPT

    system = views[0]
    assert system["type"] == "system", system
    blocks = system["content"]
    assert isinstance(blocks, list), blocks
    texts = [block["text"] for block in blocks]
    assert texts[-1].strip() == _MEMBER_FILESYSTEM_PROMPT, texts
    rest = texts[:-1]
    content: Any = rest[0] if len(rest) == 1 else [{"type": "text", "text": t} for t in rest]
    return [{**system, "content": content}, *views[1:]]


def _jsonable(value: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(value, default=lambda v: str(v) if isinstance(v, Decimal) else repr(v))
    loaded: dict[str, Any] = json.loads(re.sub(r"ERR-[0-9a-f]+", "ERR-…", text))
    return loaded  # a new ref per failure


def _step(row: dict[str, Any]) -> dict[str, Any]:
    return {key: row.get(key) for key in ("node_id", "node_type", "step_index", "status", "model")}


def _billed_to(node_id: str) -> str:
    """Who a usage row bills. In process: `crew-usage:<turn>` (the lead) and
    `crew-usage:<turn>:<member>`. Step path: `crew-usage:<step>` and
    `crew-usage:m:<turn>:<call>:<step>:<member>` (L7)."""
    parts = node_id.split(":")
    if parts[1] == "m" or len(parts) == 3:
        return parts[-1]
    return "lead"


def _usage_totals(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """L7: the step path writes a usage row per step, the in-process path one
    per segment and member. What each agent was billed must match."""
    totals: dict[str, dict[str, Any]] = {}
    for row in rows:
        who = totals.setdefault(
            _billed_to(str(row["node_id"])),
            {"tokens_in": 0, "tokens_out": 0, "cost_usd": Decimal(0), "sources": set()},
        )
        who["tokens_in"] += row.get("tokens_in") or 0
        who["tokens_out"] += row.get("tokens_out") or 0
        who["cost_usd"] += Decimal(str(row.get("cost_usd") or 0))
        who["sources"].add(row.get("cost_source"))
    return {
        name: {
            **who,
            "cost_usd": str(who["cost_usd"].normalize()),
            "sources": sorted(who["sources"]),
        }
        for name, who in totals.items()
    }


def _event(event: Any) -> dict[str, Any]:
    raw: dict[str, Any] = event.model_dump(mode="json")
    for volatile in ("seq", "ts", "at", "event_id", "id"):  # L12
        raw.pop(volatile, None)
    # Additive since the recording (conversation debugging T6b), and set only
    # with capture on, which no scenario turns on: unset, they are absent.
    # `said` (B1) likewise: unset on every event the recording has. And
    # `retrieval` (knowledge indexing 5.6), set only for a knowledge search.
    for later in ("arguments", "result_ref", "said", "retrieval"):
        if raw.get(later) is None:
            raw.pop(later, None)
    return raw


def _results_as_a_set(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """In process, the tools of one model call report as they finish, a race;
    the step path reports them together, in call order. Each run of
    consecutive `observe` events is compared sorted by call id."""
    ordered: list[dict[str, Any]] = []
    run: list[dict[str, Any]] = []
    for event in [*events, {"event": None}]:
        if event.get("event") == "observe":
            run.append(event)
            continue
        ordered.extend(sorted(run, key=lambda e: str(e.get("call_id"))))
        run = []
        if event.get("event") is not None:
            ordered.append(event)
    return ordered


async def _observe(name: str, drive: Drive) -> dict[str, Any]:
    model, flow, runtime, priced = _scenario(name)
    events = RecordingEvents()
    runner, _ = _runner(model, flow, tool_runtime=runtime, events=events)
    if priced:
        runner._models = _PricedProfiles()
    result = await drive(runner, _segment(resume_value="go", input_message_id="msg-1"))

    if isinstance(model, _Transcribed):
        shown = model.shown
    else:
        shown = [("lead", list(messages)) for messages in model.calls]
    calls: dict[str, list[list[dict[str, Any]]]] = {}
    for role, messages in shown:
        views = [_message(m) for m in messages]
        if role != "lead":
            views = _without_member_files(views)
        calls.setdefault(role, []).append(views)

    by_member: dict[str, list[dict[str, Any]]] = {}
    for event in events.lifecycle:
        if event.event == "usage":
            continue  # per segment by design (C1); the rows carry the spend
        if getattr(event, "said", None):
            # Conversation debugging B1, since the recording: the lead's own
            # text, stored for the trace. Both paths emit it from the shared
            # `on_ai_message`, so it can't tell them apart.
            continue
        member = getattr(event, "member", None) or "lead"
        by_member.setdefault(member, []).append(_event(event))
    by_member = {member: _results_as_a_set(events) for member, events in by_member.items()}

    rows = result.get("steps") or []
    usage = [row for row in rows if row["node_type"] == "crew.usage"]
    steps = sorted(
        (_step(row) for row in rows if row["node_type"] != "crew.usage"),
        key=lambda row: (row["node_type"], row["node_id"]),
    )
    executions = sorted(
        (tool, json.dumps(input_, sort_keys=True))
        for tool, input_ in (runtime.executions if runtime is not None else [])
    )
    return _jsonable(
        {
            "kind": result["kind"],
            "answer": result.get("answer"),
            "turns_used": result["turns_used"],
            "steps": steps,
            "usage": _usage_totals(usage),
            "events": by_member,
            "calls": calls,
            "executions": executions,
        }
    )


async def _drive_in_process(runner: Any, segment: dict[str, Any]) -> dict[str, Any]:
    """The baseline: segments until one does not stop for its budget, as
    `CrewWorkflow` drove the in-process path. Runs only at `1dc5792b`."""
    turns, seg = 0, dict(segment)
    steps: list[dict[str, Any]] = []
    while True:
        result = await runner.run_segment(seg, heartbeat=_noop_heartbeat)
        turns += result["turns_used"]
        steps.extend(result.get("steps") or [])
        if result["kind"] != "turn_budget":
            return {**result, "turns_used": turns, "steps": steps}
        seg = {**seg, "resume_value": None, "segment_seq": turns}


@pytest.mark.parametrize("name", SCENARIOS)
async def test_the_step_path_matches_the_in_process_recording(name: str) -> None:
    from tests.test_harness import _drive

    recorded = json.loads(RECORDING.read_text())[name]
    observed = await _observe(name, _drive)
    for part in recorded:
        assert observed[part] == recorded[part], f"{name}: {part} differs"


async def _record() -> None:
    RECORDING.write_text(
        json.dumps(
            {name: await _observe(name, _drive_in_process) for name in SCENARIOS},
            indent=1,
            sort_keys=True,
        )
        + "\n"
    )


if __name__ == "__main__" and sys.argv[1:] == ["record"]:
    asyncio.run(_record())
