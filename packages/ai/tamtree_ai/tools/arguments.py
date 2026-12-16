"""Tool-call arguments a model got wrong, turned into something the model can
recover from instead of something that fails the run.

A crew advertises every runtime tool behind the `input` envelope
(`harness._args_schema`): `web_fetch` is offered as `{"input": {"url": …}}`.
Strong models follow it. Weaker ones, often several in one crew, get it wrong
in three ways, and before this module each one either failed the run or
burned a turn on a validation error the model rarely understood:

- **Unparseable JSON** (`{"input": https://…}`). The provider adapter used to
  raise, which killed the whole segment as `platform.unexpected` (incident
  run `01a1a43a`). `providers._tool_calls` now marks such a call with
  `INVALID_ARGUMENTS` instead, and this middleware answers it with a tool
  error naming the shape it wanted. The call never runs.
- **A bare string for a one-field tool** (`{"input": "https://…"}`). Wrapped
  into the tool's only field. A leaked `url>` tag prefix, seen from models
  whose native tool format is XML-ish, is stripped first.
- **A flat object** (`{"url": "https://…"}`). Wrapped into the envelope, the
  same leniency the step path's `nodes._tool_arguments` already has. A key
  that runs the envelope into a field (`{"inputtimezone": "…"}`) is read as
  that field.

Anything else passes through unchanged, so a genuinely wrong call still gets
the schema's own validation error.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from tamtree_plugin_sdk.tools import ToolSpec

from tamtree_ai.tools.envelope import ENVELOPE as _ENVELOPE
from tamtree_ai.tools.envelope import advertised_properties as _properties
from tamtree_ai.tools.envelope import normalize_envelope

__all__ = ["INVALID_ARGUMENTS", "TRUNCATED", "ToolArgumentsMiddleware", "normalize_envelope"]

# The args key `providers._tool_calls` puts the raw text under when it is not
# JSON. Never a real field name: a tool schema cannot reach it, and it
# serializes back to the provider as valid JSON on the next turn.
INVALID_ARGUMENTS = "__tamtree_invalid_arguments__"
# Set beside it when the reply stopped on `max_tokens`, which changes the
# advice: the call was cut off, not malformed.
TRUNCATED = "__tamtree_truncated__"


ToolHandler = Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]]


class ToolArgumentsMiddleware(AgentMiddleware[Any, Any, Any]):
    """Repairs or rejects a tool call's arguments before the tool sees them.

    `envelope_specs` names the tools advertised behind the `input` envelope
    (runtime tools); only those are reshaped. An unparseable call is answered
    for any tool."""

    def __init__(self, envelope_specs: Mapping[str, ToolSpec]) -> None:
        super().__init__()
        self._specs = dict(envelope_specs)

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        call = request.tool_call
        args = call.get("args") or {}
        name = str(call.get("name", ""))
        spec = self._specs.get(name)
        if INVALID_ARGUMENTS in args:
            return ToolMessage(
                content=json.dumps({"error": _invalid_message(name, spec, args)}),
                tool_call_id=str(call.get("id") or ""),
                name=name,
                status="error",
            )
        if spec is None:
            return await handler(request)
        normalized = normalize_envelope(args, spec)
        if normalized is args:
            return await handler(request)
        return await handler(request.override(tool_call={**call, "args": normalized}))


def _invalid_message(name: str, spec: ToolSpec | None, args: dict[str, Any]) -> str:
    if args.get(TRUNCATED):
        problem = (
            f"Your call to {name} was cut off before its arguments were complete,"
            " because the reply reached its output limit. The call did not run."
            " Call it again with shorter arguments."
        )
    else:
        problem = (
            f"The arguments for {name} were not a valid JSON object, so the call did not run."
            " Call it again with a JSON object, quoting every string."
        )
    if spec is None:
        return problem
    fields = _properties(spec)
    required = spec.advertised_input_schema().get("required") or list(fields)[:1]
    if not required:
        return problem
    example = json.dumps({_ENVELOPE: {str(field): "..." for field in required}})
    return f"{problem} For example: {example}"
