"""Crew guardrail middleware (inline tier): every crew LLM call —
lead and members — passes guardrail-in/out as model-call-wrapping middleware
(adoption matrix: guardrails are Build, implemented exactly here).

Semantics per the table:

- **in**: the untrusted messages appended since the previous assistant turn
  (human replies, tool observations) are checked before the model sees them.
  `redact` rewrites the message content for this call; `block` short-circuits
  the call with a refusal message (the injected content never reaches the
  model); `escalate_to_human` parks the run via `interrupt()` (the
  crew surfaces it as `awaiting_human`, the accept-path for "escalation
  parks the run"). A `block` on a **tool result** is narrower (crew segment
  resilience): that one result is replaced, in the thread as well as in
  this call, by a notice saying it was withheld, and the agent goes on. One
  bad fetched page no longer throws away a member's whole delegation.
- **out**: the assistant reply is checked before it is committed to the
  thread. `redact` rewrites it, `regenerate` re-invokes the model exactly
  once then blocks, `block` replaces the reply with a refusal,
  `escalate_to_human` parks the run.

`interrupt()` re-executes this wrapper on resume (langgraph node-replay
semantics, same as the HiL tool-approval middleware): deterministic local
detectors re-check for free; an escalation raised by an inline-opted judge
re-calls the judge once on resume. Decisions re-emitted on that replay are
an accepted v1 cost, recorded in the project's design notes.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import (
    AgentMiddleware,
    ExtendedModelResponse,
    ModelRequest,
    ModelResponse,
)
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.types import Command, interrupt
from tamtree_kernel import GuardrailDecision, GuardrailOutcome, GuardrailRunner
from tamtree_plugin_sdk.extensions import GuardrailContext

__all__ = ["GuardrailMiddleware"]

EmitDecision = Callable[[GuardrailDecision], Awaitable[None]]


def _message_text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "\n".join(parts)
    return ""


def _withheld(decision: GuardrailDecision, message: ToolMessage) -> str:
    tool = f"The {message.name} result" if message.name else "This tool result"
    return (
        f"{tool} was withheld by the {decision.detector!r} guardrail"
        f" ({decision.detail or 'no detail'}). Carry on without it."
    )


def _refusal(decision: GuardrailDecision, direction: str) -> str:
    subject = "This request" if direction == "in" else "The reply"
    return (
        f"{subject} was stopped by the {decision.detector!r} guardrail"
        f" ({decision.detail or 'no detail'})."
    )


class GuardrailMiddleware(AgentMiddleware[Any, Any, Any]):
    """One instance per segment, shared by the lead and every member agent
    (the runner and emit sink are segment-scoped, not agent-scoped)."""

    def __init__(
        self,
        *,
        runner: GuardrailRunner,
        workspace_id: str,
        run_id: str,
        emit: EmitDecision,
        judge: Callable[[str, str], Awaitable[str]] | None = None,
    ) -> None:
        super().__init__()
        self._runner = runner
        self._workspace_id = workspace_id
        self._run_id = run_id
        self._emit = emit
        self._judge = judge

    def _ctx(self, direction: str) -> GuardrailContext:
        return GuardrailContext(
            workspace_id=self._workspace_id,
            direction=direction,  # type: ignore[arg-type]
            run_id=self._run_id,
            judge=self._judge,
        )

    async def _check(self, text: str, direction: str) -> GuardrailOutcome:
        outcome = await self._runner.check(text, tier="inline", ctx=self._ctx(direction))
        for decision in outcome.decisions:
            await self._emit(decision)
        return outcome

    async def _check_in(
        self, request: ModelRequest
    ) -> tuple[ModelRequest | AIMessage, list[ToolMessage]]:
        """Check the messages appended since the last assistant turn. Returns
        the (possibly redacted) request, or a refusal AIMessage that
        short-circuits the model call on a block, together with the blocked
        tool results to replace in the thread."""
        messages = list(request.messages)
        changed = False
        withheld: list[ToolMessage] = []
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if isinstance(message, AIMessage):
                break  # everything earlier was checked on a previous call
            if not isinstance(message, HumanMessage | ToolMessage):
                continue
            text = _message_text(message)
            if not text:
                continue
            outcome = await self._check(text, "in")
            blocking = outcome.blocking_decision
            if blocking is not None:
                if blocking.action == "escalate_to_human":
                    interrupt(
                        {
                            "kind": "input",
                            "prompt": (
                                "A guardrail escalated this input for review: "
                                f"{blocking.detail or blocking.detector}. Reply to continue."
                            ),
                        }
                    )
                    continue  # human reviewed — proceed with the original
                if isinstance(message, ToolMessage):
                    replacement = message.model_copy(
                        update={"content": _withheld(blocking, message)}
                    )
                    messages[index] = replacement
                    changed = True
                    if message.id is not None:
                        withheld.append(replacement)
                    continue
                return AIMessage(content=_refusal(blocking, "in")), withheld
            if outcome.text != text and isinstance(message.content, str):
                messages[index] = message.model_copy(update={"content": outcome.text})
                changed = True
        if changed:
            return request.override(messages=messages), withheld
        return request, withheld

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | AIMessage | ExtendedModelResponse[Any]:
        checked, withheld = await self._check_in(request)
        response = (
            ModelResponse(result=[checked])
            if isinstance(checked, AIMessage)
            else await self._call_and_check_out(checked, handler)
        )
        if not withheld:
            return response
        # Same ids, so `add_messages` replaces the blocked results in the
        # thread: the next model call must not see them either.
        return ExtendedModelResponse(
            model_response=response, command=Command(update={"messages": withheld})
        )

    async def _call_and_check_out(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        response = await handler(request)
        for attempt in (0, 1):
            index = next(
                (
                    i
                    for i in range(len(response.result) - 1, -1, -1)
                    if isinstance(response.result[i], AIMessage)
                ),
                None,
            )
            if index is None:
                return response
            message = response.result[index]
            text = _message_text(message)
            if not text:
                return response
            outcome = await self._check(text, "out")
            blocking = outcome.blocking_decision
            if blocking is None:
                if outcome.text != text and isinstance(message.content, str):
                    response.result[index] = message.model_copy(update={"content": outcome.text})
                return response
            if blocking.action == "regenerate":
                if attempt == 0:
                    response = await handler(request)
                    continue
                blocked = blocking.model_copy(update={"action": "block"})
                await self._emit(blocked)
                response.result[index] = message.model_copy(
                    update={"content": _refusal(blocked, "out"), "tool_calls": []}
                )
                return response
            if blocking.action == "escalate_to_human":
                interrupt(
                    {
                        "kind": "input",
                        "prompt": (
                            "A guardrail escalated this reply for review: "
                            f"{blocking.detail or blocking.detector}. Reply to continue."
                        ),
                    }
                )
                return response  # human reviewed — release the reply
            response.result[index] = message.model_copy(
                update={"content": _refusal(blocking, "out"), "tool_calls": []}
            )
            return response
        return response
