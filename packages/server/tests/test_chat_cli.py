"""`tamtree chat`: terminal conversational harness for a crew flow,
with approval gates answered inline. Hermetic: `input` is injected as a
scripted callable and the whole exchange runs over `httpx.MockTransport` — a
FakeModel conversation including one approve round-trip.
"""

import json
from collections import deque

import httpx
import pytest
from tamtree_server.cli.runs import _chat_hil_reply, _chat_loop, _chat_stream_turn

_CONV_ID = "0192a000-0000-7000-8000-0000000000c0"
_FLOW_ID = "0192a000-0000-7000-8000-0000000000f0"
_RUN_ID = "0192a000-0000-7000-8000-000000000001"


def _scripted(answers: list[str]) -> "deque[str]":
    return deque(answers)


def _ask_from(answers: "deque[str]"):  # type: ignore[no-untyped-def]
    def ask(_prompt: str) -> str:
        return answers.popleft() if answers else ""

    return ask


def _sse(events: list[tuple[str, dict[str, object]]]) -> bytes:
    return b"".join(
        f"event: {name}\ndata: {json.dumps(data)}\n\n".encode() for name, data in events
    )


# -- HiL reply mapping ----------------------------------------------------------


def test_hil_reply_approval_decisions() -> None:
    approve = _chat_hil_reply({"kind": "approval", "prompt": "?"}, lambda _p: "approve")
    assert approve == {"decision": "approve", "content": ""}
    reject = _chat_hil_reply({"kind": "approval", "prompt": "?"}, lambda _p: "reject too risky")
    assert reject == {"decision": "reject", "content": "too risky"}
    respond = _chat_hil_reply({"kind": "approval", "prompt": "?"}, lambda _p: "respond hold on")
    assert respond == {"decision": "respond", "content": "hold on"}
    other = _chat_hil_reply({"kind": "approval", "prompt": "?"}, lambda _p: "maybe later")
    assert other == {"decision": "respond", "content": "maybe later"}


def test_hil_reply_input_kind_is_plain_content() -> None:
    assert _chat_hil_reply({"kind": "input", "prompt": "name?"}, lambda _p: "Ada") == {
        "content": "Ada"
    }


# -- one streamed turn with an inline approval ----------------------------------


def test_stream_turn_approval_round_trip(capsys: pytest.CaptureFixture[str]) -> None:
    body = _sse(
        [
            ("token", {"delta": "Refunding "}),
            ("token", {"delta": "order"}),
            ("awaiting_human", {"kind": "approval", "prompt": "issue refund?"}),
            ("token", {"delta": "done"}),
            ("run_complete", {"status": "succeeded"}),
        ]
    )
    posted: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posted.append(json.loads(request.content))
            return httpx.Response(202, json={"run_id": _RUN_ID})
        return httpx.Response(200, content=body)

    client = httpx.Client(base_url="http://t.test", transport=httpx.MockTransport(handler))
    rc = _chat_stream_turn(client, _CONV_ID, _RUN_ID, _ask_from(_scripted(["approve"])))
    assert rc == 0
    # the approval was answered by POSTing an approve decision to the same thread.
    assert posted == [{"decision": "approve", "content": ""}]
    out = capsys.readouterr().out
    assert "assistant: Refunding order" in out
    assert "assistant: done" in out


# -- full REPL loop -------------------------------------------------------------


def test_chat_loop_scripted_conversation(capsys: pytest.CaptureFixture[str]) -> None:
    turn = _sse(
        [
            ("token", {"delta": "Hi! "}),
            ("awaiting_human", {"kind": "approval", "prompt": "look up the order?"}),
            ("token", {"delta": "found it"}),
            ("run_complete", {"status": "succeeded"}),
        ]
    )
    messages: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/conversations":
            return httpx.Response(
                201,
                json={
                    "id": _CONV_ID,
                    "flow_id": _FLOW_ID,
                    "current_workflow_id": None,
                    "created_at": "2026-07-24T00:00:00+00:00",
                },
            )
        if path.endswith("/message"):
            messages.append(json.loads(request.content))
            return httpx.Response(202, json={"run_id": _RUN_ID})
        if path == f"/v1/runs/{_RUN_ID}/stream":
            return httpx.Response(200, content=turn)
        return httpx.Response(404)

    client = httpx.Client(base_url="http://t.test", transport=httpx.MockTransport(handler))
    # UUID flow ref skips the flow-list resolve; asks: user line, approval, then exit.
    ask = _ask_from(_scripted(["look up order 42", "approve", ""]))
    rc = _chat_loop(client, _FLOW_ID, ask)
    assert rc == 0
    # one user message + one approval decision routed to the conversation.
    assert messages == [
        {"content": "look up order 42"},
        {"decision": "approve", "content": ""},
    ]
    out = capsys.readouterr().out
    assert "conversation" in out
    assert "assistant: Hi!" in out
    assert "assistant: found it" in out
    assert "chat ended" in out
