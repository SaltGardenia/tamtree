"""Structured output for Agent and Crew steps.

An `output_schema` on a Crew step, a crew's Agent root or an Agent step asks
the agent to answer with an object of that shape rather than a paragraph, so
the next step's `$json["field"]` has fields to read.

The agent answers by calling one extra tool, `final_answer`, whose arguments
are the answer. A tool call rather than native JSON mode, so it works on any
provider with tool calling. The arguments are checked against the schema here:
on a mismatch the agent gets one corrective turn naming the errors, and a
second mismatch fails the step with `workflow.output_schema_mismatch`, naming
the first schema error. The same rule as the `schema` param on the AI
nodes (`nodes._structured_completion`): retry once, then fail.

Not langchain's `create_agent(response_format=ToolStrategy(...))`, for two
reasons. It does not validate a raw JSON Schema at all (`_parse_with_schema`
returns the arguments untouched), and it keeps `structured_response` in the
checkpointed state, so in a multi-turn crew thread the previous turn's answer
ends the next turn's loop early.

Two users of the helpers here:

- `StructuredAnswerMiddleware` for the crew lead (`harness`). Its `after_model`
  hook answers the `final_answer` call itself and ends the turn, or corrects
  it. The count of corrections is read from the transcript since the last
  human message, so a segment replayed from its checkpoint decides the same.
- The Agent step's own tool loop (`nodes.AgentStepNode`), which calls
  `check_answer` and `correction` directly.
"""

from __future__ import annotations

from typing import Any

import jsonschema
from langchain.agents.middleware.types import AgentMiddleware, AgentState, hook_config
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.runtime import Runtime
from tamtree_kernel.contract import output_schema
from tamtree_kernel.errors import TamtreeRunError

__all__ = [
    "ANSWER_TOOL",
    "StructuredAnswerMiddleware",
    "answer_tool_description",
    "check_answer",
    "correction",
    "mismatch_error",
    "output_schema",
    "structured_answer",
]

#: The tool the agent answers with. Not a catalog id, and outside the
#: `builtin_tools` set, so no attachment can collide with it.
ANSWER_TOOL = "final_answer"

#: Marks the `ToolMessage`/`HumanMessage` a correction is sent as, so the next
#: model call can count them from the transcript alone.
_CORRECTION_MARK = "tamtree_answer_correction"
_RECORDED = "Answer recorded."


def answer_tool_description() -> str:
    return (
        "Give your final answer. Call this once, when you are done, with the answer as"
        " the arguments; it ends your turn. Do not answer in plain text."
    )


def check_answer(schema: dict[str, Any], value: Any) -> list[str]:
    """Every way `value` misses `schema`, the first one first; empty when it
    matches. Each names where in the answer it went wrong."""
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(value), key=lambda error: list(error.absolute_path))
    return [_describe(error) for error in errors]


def _describe(error: jsonschema.ValidationError) -> str:
    path = "".join(
        f"[{part}]" if isinstance(part, int) else f".{part}" for part in error.absolute_path
    )
    return f"{path.lstrip('.') or 'the answer'}: {error.message}"


def correction(errors: list[str]) -> str:
    """What the agent is told on its one corrective turn."""
    listed = "; ".join(errors[:5]) if errors else "it was not given as a final_answer call"
    return (
        f"Your answer did not match the required shape: {listed}. Call {ANSWER_TOOL}"
        " again with a corrected answer."
    )


def mismatch_error(errors: list[str]) -> TamtreeRunError:
    first = errors[0] if errors else f"the agent did not answer with {ANSWER_TOOL}"
    return TamtreeRunError.of(
        "workflow.output_schema_mismatch",
        f"The agent's answer did not match this step's output shape after one correction: {first}.",
    )


def answer_tool(schema: dict[str, Any]) -> BaseTool:
    """`final_answer` as a tool the lead's model is bound to. It never runs:
    `StructuredAnswerMiddleware.after_model` answers every call before the
    tool node is reached. Registered so `create_agent` binds and routes it."""

    def _unreachable(**_: Any) -> str:
        return _RECORDED

    return StructuredTool.from_function(
        func=_unreachable,
        name=ANSWER_TOOL,
        description=answer_tool_description(),
        args_schema=schema,
    )


def structured_answer(messages: list[Any]) -> dict[str, Any] | None:
    """The accepted answer a turn ended on, or None. The middleware ends an
    accepted turn on `[AIMessage(final_answer call), ToolMessage(recorded)]`,
    so a turn that ended any other way has none."""
    if len(messages) < 2:
        return None
    reply, ack = messages[-2], messages[-1]
    if not (
        isinstance(ack, ToolMessage)
        and ack.name == ANSWER_TOOL
        and not ack.additional_kwargs.get(_CORRECTION_MARK)
        and isinstance(reply, AIMessage)
    ):
        return None
    for call in reply.tool_calls:
        if call["name"] == ANSWER_TOOL and call["id"] == ack.tool_call_id:
            return dict(call["args"])
    return None


class StructuredAnswerMiddleware(AgentMiddleware[AgentState[Any], Any]):
    """Accepts, corrects or refuses the crew lead's answer (see the module
    docstring). Appended last in the lead's stack, so its `after_model` runs
    first and an accepted answer ends the turn before any other hook."""

    def __init__(self, schema: dict[str, Any]) -> None:
        super().__init__()
        self.schema = schema
        self.tools = [answer_tool(schema)]

    @hook_config(can_jump_to=["model", "end"])
    def after_model(self, state: AgentState[Any], runtime: Runtime[Any]) -> dict[str, Any] | None:
        messages = list(state["messages"])
        reply = messages[-1] if messages else None
        if not isinstance(reply, AIMessage):
            return None
        answers = [call for call in reply.tool_calls if call["name"] == ANSWER_TOOL]
        others = [call for call in reply.tool_calls if call["name"] != ANSWER_TOOL]
        if others:
            if not answers:
                return None  # an ordinary tool step
            # An answer alongside other calls: let those run, and ask again.
            # Not a correction of the answer's shape, so it is not counted.
            return {
                "messages": [
                    ToolMessage(
                        content=(
                            f"Call {ANSWER_TOOL} on its own, once your other tool calls"
                            " have returned."
                        ),
                        tool_call_id=call["id"],
                        name=ANSWER_TOOL,
                        status="error",
                    )
                    for call in answers
                ]
            }
        if not answers:
            # Prose instead of the tool: one corrective turn, like a mismatch.
            self._refuse_if_corrected(messages, [])
            return {
                "messages": [
                    HumanMessage(
                        content=correction([]),
                        additional_kwargs={_CORRECTION_MARK: True},
                    )
                ],
                "jump_to": "model",
            }
        call = answers[0]
        errors = check_answer(self.schema, call["args"])
        if not errors and len(answers) == 1:
            return {
                "messages": [
                    ToolMessage(content=_RECORDED, tool_call_id=call["id"], name=ANSWER_TOOL)
                ],
                "jump_to": "end",
            }
        if not errors:
            errors = [f"{ANSWER_TOOL} was called more than once"]
        self._refuse_if_corrected(messages, errors)
        return {
            "messages": [_tool_correction(each, correction(errors)) for each in answers],
            "jump_to": "model",
        }

    @staticmethod
    def _refuse_if_corrected(messages: list[Any], errors: list[str]) -> None:
        """Raise when this turn has already had its one correction."""
        for message in reversed(messages):
            if isinstance(message, HumanMessage) and not message.additional_kwargs.get(
                _CORRECTION_MARK
            ):
                return
            if message.additional_kwargs.get(_CORRECTION_MARK) and not isinstance(
                message, AIMessage
            ):
                raise mismatch_error(errors)


def _tool_correction(call: Any, text: str) -> ToolMessage:
    return ToolMessage(
        content=text,
        tool_call_id=call["id"],
        name=ANSWER_TOOL,
        status="error",
        additional_kwargs={_CORRECTION_MARK: True},
    )
