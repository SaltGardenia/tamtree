"""`ToolArgumentsMiddleware`: a tool call's malformed arguments become a tool
error or a repaired call, never a failed run (incident run 01a1a43a)."""

import json
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from tamtree_ai.tools.arguments import (
    INVALID_ARGUMENTS,
    TRUNCATED,
    ToolArgumentsMiddleware,
    normalize_envelope,
)
from tamtree_plugin_sdk.tools import ToolSpec

_FETCH = ToolSpec(
    id="web_fetch",
    kind="native",
    input_schema={
        "type": "object",
        "properties": {"url": {"type": "string"}},
        "required": ["url"],
    },
)
_SEARCH = ToolSpec(
    id="web_search",
    kind="native",
    input_schema={
        "type": "object",
        "properties": {"query": {"type": "string"}, "k": {"type": "integer"}},
        "required": ["query"],
    },
)
_OPEN = ToolSpec(id="lookup", kind="native")


def test_a_well_formed_envelope_is_left_alone() -> None:
    args = {"input": {"url": "https://example.com"}}
    assert normalize_envelope(args, _FETCH) is args


def test_a_bare_string_fills_the_one_required_field() -> None:
    assert normalize_envelope({"input": "https://example.com"}, _FETCH) == {
        "input": {"url": "https://example.com"}
    }
    assert normalize_envelope({"input": "halal food"}, _SEARCH) == {
        "input": {"query": "halal food"}
    }


def test_a_leaked_field_tag_is_stripped() -> None:
    """Seen in the incident: `{"input": "url>https://…"}`."""
    assert normalize_envelope({"input": "url>https://www.foodstandards.gov.au/"}, _FETCH) == {
        "input": {"url": "https://www.foodstandards.gov.au/"}
    }


def test_a_flat_call_is_wrapped() -> None:
    assert normalize_envelope({"query": "halal", "k": 3}, _SEARCH) == {
        "input": {"query": "halal", "k": 3}
    }
    assert normalize_envelope({"anything": 1}, _OPEN) == {"input": {"anything": 1}}
    assert normalize_envelope({}, _OPEN) == {"input": {}}


def test_an_envelope_merged_into_a_field_name_is_split() -> None:
    """Seen in the incident: `current_datetime` called with
    `{"inputtimezone": "Australia/Sydney"}`."""
    clock = ToolSpec(
        id="current_datetime",
        kind="native",
        input_schema={"type": "object", "properties": {"timezone": {"type": "string"}}},
    )
    for key in ("inputtimezone", "input_timezone", "input.timezone"):
        assert normalize_envelope({key: "Australia/Sydney"}, clock) == {
            "input": {"timezone": "Australia/Sydney"}
        }
    unknown = {"inputzone": "x"}
    assert normalize_envelope(unknown, clock) is unknown


def test_a_field_named_input_reads_as_flat() -> None:
    spec = ToolSpec(
        id="echo",
        kind="native",
        input_schema={"type": "object", "properties": {"input": {"type": "string"}}},
    )
    assert normalize_envelope({"input": "hi"}, spec) == {"input": {"input": "hi"}}


def test_an_ambiguous_call_passes_through_for_validation() -> None:
    unknown = {"site": "example.com"}
    assert normalize_envelope(unknown, _FETCH) is unknown
    # A bare string with no single field to put it in.
    bare = {"input": "something"}
    assert normalize_envelope(bare, _OPEN) is bare
    integer_only = ToolSpec(
        id="count",
        kind="native",
        input_schema={
            "type": "object",
            "properties": {"n": {"type": "integer"}},
            "required": ["n"],
        },
    )
    assert normalize_envelope({"input": "3"}, integer_only) == {"input": "3"}


class _Handler:
    def __init__(self) -> None:
        self.requests: list[ToolCallRequest] = []

    async def __call__(self, request: ToolCallRequest) -> ToolMessage:
        self.requests.append(request)
        return ToolMessage(content="ran", tool_call_id=str(request.tool_call["id"]))


def _request(name: str, args: dict[str, Any]) -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": name, "args": args, "id": "call-1", "type": "tool_call"},
        tool=None,
        state={},
        runtime=None,  # type: ignore[arg-type]
    )


async def test_unparseable_arguments_answer_with_an_error_and_never_run() -> None:
    handler = _Handler()
    middleware = ToolArgumentsMiddleware({"web_fetch": _FETCH})
    reply = await middleware.awrap_tool_call(
        _request("web_fetch", {INVALID_ARGUMENTS: '{"input": https://x}', TRUNCATED: False}),
        handler,
    )
    assert handler.requests == []
    assert isinstance(reply, ToolMessage)
    assert reply.status == "error"
    assert reply.tool_call_id == "call-1"
    error = json.loads(str(reply.content))["error"]
    assert "not a valid JSON object" in error
    assert '{"input": {"url": "..."}}' in error


async def test_truncated_arguments_say_so() -> None:
    middleware = ToolArgumentsMiddleware({})
    reply = await middleware.awrap_tool_call(
        _request("place_order", {INVALID_ARGUMENTS: '{"order_id": "4', TRUNCATED: True}),
        _Handler(),
    )
    assert isinstance(reply, ToolMessage)
    assert "cut off" in json.loads(str(reply.content))["error"]


async def test_a_repairable_call_runs_with_the_repaired_arguments() -> None:
    handler = _Handler()
    middleware = ToolArgumentsMiddleware({"web_fetch": _FETCH})
    await middleware.awrap_tool_call(_request("web_fetch", {"input": "https://x"}), handler)
    [request] = handler.requests
    assert request.tool_call["args"] == {"input": {"url": "https://x"}}
    assert request.tool_call["id"] == "call-1"


async def test_a_tool_outside_the_envelope_is_not_reshaped() -> None:
    handler = _Handler()
    middleware = ToolArgumentsMiddleware({"web_fetch": _FETCH})
    await middleware.awrap_tool_call(_request("code_run", {"code": "print(1)"}), handler)
    [request] = handler.requests
    assert request.tool_call["args"] == {"code": "print(1)"}
