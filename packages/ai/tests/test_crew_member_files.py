"""Crew economy: a member offloads large tool results to its own scratch
doc and reads them back, as the lead does.

Each test drives member delegations through the step path, as
`CrewMemberWorkflow` runs them (`_run_delegation`), with a scripted model
that routes by the member's system prompt. A member fetches one page far over
the offload limit, reads part of it back with `read_file`, and replies with
what it read."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field
from tamtree_ai.crew.fsbackend import crew_fs_key, crew_member_fs_key
from tamtree_ai.crew.runtime_tools import TOOL_RESULT_EVICT_TOKENS
from tamtree_engine.stores import crew_member_fs_key as engine_member_fs_key
from tests.test_harness import (
    _noop_heartbeat,
    _run_delegation,
    _run_parked_tool,
    _runner,
    _segment,
    crew_flow,
)

#: Lines of the page; each names its member and line, so a preview, a read
#: and a wrong member's file are told apart.
PAGE_LINES = 1_200
LINE_BYTES = 100
#: A line from the middle: never in the offload's head-and-tail preview.
PROBE_LINE = 600


def page_text(member: str) -> str:
    lines = []
    for n in range(1, PAGE_LINES + 1):
        stem = f"LINE-{member}-{n} "
        lines.append(stem + "x" * (LINE_BYTES - len(stem)))
    return "\n".join(lines)


def test_the_page_is_over_the_offload_limit() -> None:
    # deepagents offloads above 4 characters a token.
    assert len(page_text("alpha")) > 4 * TOOL_RESULT_EVICT_TOKENS


class MemberFilesModel(BaseChatModel):
    """Members only: fetch, then read the offloaded file at the probe line,
    then reply with what came back. Every call's messages are kept per
    member."""

    seen: dict[str, list[list[BaseMessage]]] = Field(default_factory=dict)
    #: `web_fetch` (built in, an untrusted source) or the crew's own `fetch`.
    fetch_tool: str = "fetch"

    @property
    def _llm_type(self) -> str:
        return "tamtree-member-files"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self.bind(**kwargs)

    def _generate(self, messages: list[Any], *a: Any, **k: Any) -> Any:  # pragma: no cover
        raise NotImplementedError("async only")

    async def _agenerate(self, messages: list[Any], *a: Any, **k: Any) -> Any:
        system = next((m for m in messages if isinstance(m, SystemMessage)), None)
        found = re.search(r"MEMBER-([A-Z]+)", str(system.content if system else ""))
        assert found, "only members call this model"
        member = found.group(1).lower()
        calls = self.seen.setdefault(member, [])
        calls.append(list(messages))
        if len(calls) == 1:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": self.fetch_tool,
                        "args": {"input": {"url": f"https://example.com/{member}"}},
                        "id": f"f-{member}",
                    }
                ],
            )
        elif len(calls) == 2:
            shown = str(_last_tool(messages).content)
            path = re.search(r"/large_tool_results/[\w.-]+", shown)
            assert path, f"{member} was not shown where its result went: {shown[:300]}"
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "read_file",
                        # The result is one JSON line; `read_file` returns it in
                        # chunks up to the read limit, past the probe.
                        "args": {"file_path": path.group(0)},
                        "id": f"r-{member}",
                    }
                ],
            )
        else:
            read = str(_last_tool(messages).content)
            probe = re.search(rf"LINE-{member}-{PROBE_LINE}\b", read)
            message = AIMessage(content=f"Read {probe.group(0) if probe else 'nothing'}.")
        return ChatResult(generations=[ChatGeneration(message=message)])


def _last_tool(messages: list[BaseMessage]) -> ToolMessage:
    found = next((m for m in reversed(messages) if isinstance(m, ToolMessage)), None)
    assert found is not None
    return found


class PageTools:
    async def execute(self, tool: Any, input: dict[str, Any], **_: Any) -> Any:
        from tamtree_plugin_sdk.tools import ToolResult

        member = str(input["url"]).rsplit("/", 1)[-1]
        return ToolResult(ok=True, output={"page": page_text(member)}, error=None, duration_ms=1)


def _flow(members: tuple[str, ...], *, untrusted: bool = False) -> Any:
    """`untrusted`: members fetch with the built-in `web_fetch`, an untrusted
    source, instead of the crew's own `fetch`."""
    tools = {"builtin_tools": [{"id": "web_fetch"}]} if untrusted else {"tools": [fetch_spec()]}
    return crew_flow(
        instructions="You lead.",
        members=[
            {
                "name": member,
                "description": f"Reads {member}.",
                "instructions": f"You are MEMBER-{member.upper()}.",
                **tools,
            }
            for member in members
        ],
    )


def fetch_spec() -> dict[str, Any]:
    return {"id": "fetch", "kind": "native", "side_effecting": False}


def _delegate(member: str) -> dict[str, Any]:
    return {"member": member, "call_id": f"task-{member}", "brief": f"Read {member}."}


async def _delegations(
    members: tuple[str, ...], *, untrusted: bool = False
) -> tuple[list[dict[str, Any]], MemberFilesModel, Any]:
    model = MemberFilesModel(fetch_tool="web_fetch" if untrusted else "fetch")
    runner, store = _runner(model, _flow(members, untrusted=untrusted), tool_runtime=PageTools())
    replies = await asyncio.gather(
        *(
            _run_delegation(runner, _segment(), _delegate(member), 1, _noop_heartbeat)
            for member in members
        )
    )
    return list(replies), model, store


async def test_a_member_is_shown_a_reference_and_reads_the_body_back() -> None:
    [reply], model, store = await _delegations(("alpha",))

    assert reply["ok"], reply
    assert reply["reply"] == f"Read LINE-alpha-{PROBE_LINE}."
    _, second, _ = model.seen["alpha"]
    shown = str(_last_tool(second).content)
    assert "/large_tool_results/f-alpha" in shown
    assert f"LINE-alpha-{PROBE_LINE} " not in shown  # a preview, not the body
    assert len(shown) < len(page_text("alpha")) // 10
    # The member was given read-only file tools and told about them.
    assert "read_file" in str(second[0].content)
    assert "write_file" not in str(second[0].content)
    # The body is in the member's own doc, not the lead's.
    doc = await store.get_json(crew_member_fs_key("ws-1", "run-1", 1, "task-alpha"))
    assert set(doc) == {"/large_tool_results/f-alpha"}
    assert await store.get_json(crew_fs_key("ws-1", "run-1")) is None


async def test_two_members_offloading_at_once_each_keep_their_own_files() -> None:
    replies, _, store = await _delegations(("alpha", "beta"))

    assert [r["reply"] for r in replies] == [
        f"Read LINE-alpha-{PROBE_LINE}.",
        f"Read LINE-beta-{PROBE_LINE}.",
    ]
    for member in ("alpha", "beta"):
        doc = await store.get_json(crew_member_fs_key("ws-1", "run-1", 1, f"task-{member}"))
        assert set(doc) == {f"/large_tool_results/f-{member}"}
        body = doc[f"/large_tool_results/f-{member}"]["content"]
        text = "\n".join(body) if isinstance(body, list) else str(body)
        assert f"LINE-{member}-1 " in text
        other = "beta" if member == "alpha" else "alpha"
        assert f"LINE-{other}-" not in text


async def test_an_offloaded_untrusted_read_still_taints_the_lead() -> None:
    """The replaced message keeps the tool's name, and the detector reads
    names, so the member still reports that it read outside content."""
    [reply], model, _ = await _delegations(("alpha",), untrusted=True)

    assert reply["ok"], reply
    assert "/large_tool_results/f-alpha" in str(_last_tool(model.seen["alpha"][1]).content)
    assert reply["read_untrusted"] is True


async def test_a_member_step_retried_after_its_doc_was_saved_keeps_one_copy() -> None:
    """The doc is written whole after each superstep. A step that fails after
    the save is run again with the same input, as the activity's retry does:
    the file is neither lost nor written twice, and the reply is the same."""
    model = MemberFilesModel()
    runner, store = _runner(model, _flow(("alpha",)), tool_runtime=PageTools())
    key = crew_member_fs_key("ws-1", "run-1", 1, "task-alpha")
    failed: list[bool] = []

    def dies_once_saved(*details: Any) -> None:
        if not failed and key in store.docs:
            failed.append(True)
            raise ConnectionError("worker went away after the save")

    first = await runner.run_segment(_member_step(), heartbeat=_noop_heartbeat)
    [call] = first["tool_calls"]
    answer = await _run_parked_tool(runner, _member_step(), call["tool"])
    step = _member_step(resume_value={call["id"]: answer}, segment_seq=1)
    with pytest.raises(ConnectionError):
        await runner.run_segment(step, heartbeat=dies_once_saved)
    assert failed and set(store.docs[key]) == {"/large_tool_results/f-alpha"}
    saved = store.docs[key]["/large_tool_results/f-alpha"]

    retried = await runner.run_segment(step, heartbeat=_noop_heartbeat)
    while retried["kind"] != "final_answer":
        assert retried["kind"] in ("tool_calls", "turn_budget"), retried
        resume = (
            {
                c["id"]: await _run_parked_tool(runner, step, c["tool"])
                for c in retried["tool_calls"]
            }
            if retried["kind"] == "tool_calls"
            else None
        )
        step = _member_step(resume_value=resume, segment_seq=step["segment_seq"] + 1)
        retried = await runner.run_segment(step, heartbeat=_noop_heartbeat)
    assert retried["answer"] == f"Read LINE-alpha-{PROBE_LINE}."
    assert set(store.docs[key]) == {"/large_tool_results/f-alpha"}
    assert store.docs[key]["/large_tool_results/f-alpha"]["content"] == saved["content"]
    assert len(model.seen["alpha"]) == 3  # no model call was made twice


def _member_step(*, resume_value: Any = None, segment_seq: int = 0) -> dict[str, Any]:
    """One step of alpha's delegation, as its `CrewMemberWorkflow` runs it."""
    segment = _segment(resume_value=resume_value, segment_seq=segment_seq)
    segment["run"]["input_message_id"] = None
    segment["thread_id"] = "conv-1/m/run-1/1/task-alpha"
    segment["member"] = {
        "name": "alpha",
        "call_id": "task-alpha",
        "brief": "Read alpha.",
        "lead_turn": 1,
    }
    return segment


def test_a_member_doc_is_under_the_run_and_the_engine_agrees() -> None:
    """Run deletion (retention and the privacy cascade) removes the run's
    prefix, `ws/{ws}/runs/{run}/`; a member's doc must be under it. The
    engine restates the key for `code_run`; the two must not drift."""
    key = crew_member_fs_key("ws-1", "run-1", 3, "call-x")
    assert key.startswith("ws/ws-1/runs/run-1/")
    assert key == engine_member_fs_key("ws-1", "run-1", 3, "call-x")
    assert key != crew_fs_key("ws-1", "run-1")


async def test_a_member_that_reads_then_thinks_still_reports_its_untrusted_read() -> None:
    """Found while testing, and on `main` before it: in step mode the
    answering step can start at the model node, after an in-process tool call
    (`think`, `read_file`), so the detector's `before_model` ran in the step
    before, and the step's own ledger was empty. The reply said the member had
    read nothing from outside."""
    from tamtree_ai.testing.fakes import FakeModel

    model = FakeModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "web_fetch",
                        "args": {"input": {"url": "https://example.com/alpha"}},
                        "id": "f-alpha",
                    }
                ],
            ),
            AIMessage(
                content="", tool_calls=[{"name": "think", "args": {"thought": "ok"}, "id": "t"}]
            ),
            AIMessage(content="Done."),
        ]
    )
    runner, _ = _runner(model, _flow(("alpha",), untrusted=True), tool_runtime=PageTools())
    reply = await _run_delegation(runner, _segment(), _delegate("alpha"), 1, _noop_heartbeat)
    assert len(model.calls) == 3
    assert reply["reply"] == "Done."
    assert reply["read_untrusted"] is True
