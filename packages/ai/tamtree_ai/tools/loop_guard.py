"""Loop guards: an agent repeating a call that cannot change.

An agent retrying a failing call looks alive to the stall watchdog: every
call is progress (`crew/progress.py`). Only `think_tool`'s soft nudge could
catch it, and an agent stuck in a loop often ignores the nudge too. The guard
catches two shapes:

- **Fail loop.** The same tool, with the same arguments, failing with the
  same error, `threshold - 1` times. The next identical call does not run:
  the agent reads `REFUSED_TEXT` in its place.
- **Poll loop.** The same read (a tool that is not side-effecting), with the
  same arguments, returning the same result `threshold - 1` times since the
  last side-effecting call anywhere in the thread. A side-effecting call
  can change what a read returns, so it starts the count again.

An identical call after a refusal ends the step with `workflow.tool_loop`,
naming the tool. That code is not retried, because a retry would loop again.

The history is read from the thread the call is made in, never kept on the
guard, so a retried or resumed segment counts exactly what its thread holds
(as `crew/reflection.py` does). Interleaved calls to other tools do not reset
a fail loop: an agent alternating between two failing calls is still looping.

Used by the crew harness (`LoopGuardMiddleware`) and by the pipeline Agent
step's tool loop (`nodes._run_tool_loop`), which share `verdict`.
"""

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Literal

from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from tamtree_kernel.errors import TamtreeRunError

from tamtree_ai.tools.failures import ToolHandler

__all__ = [
    "DEFAULT_THRESHOLD",
    "GUARD_CODE",
    "CallRecord",
    "LoopGuardMiddleware",
    "Verdict",
    "args_key",
    "clamp_threshold",
    "loop_error",
    "outcome_of",
    "parsed_arguments",
    "records_from_dicts",
    "records_from_messages",
    "refused_text",
    "verdict",
]

DEFAULT_THRESHOLD = 3
_MIN_THRESHOLD = 2
_MAX_THRESHOLD = 100

#: The `code` on a refused call's result, so the next call can tell a
#: refusal from an ordinary failure.
GUARD_CODE = "loop_guard"

# Calls that gather nothing and change nothing: the harness's own
# bookkeeping, asking a person, the structured answer. Never guarded.
_UNGUARDED = frozenset(
    {"think_tool", "write_todos", "request_human_input", "final_answer", "current_datetime"}
)
# The scratch filesystem's writes: not `ToolSpec`s, but they change what a
# later `read_file` returns.
_HARNESS_WRITES = frozenset({"write_file", "edit_file"})

Verdict = Literal["run", "refuse", "stop"]
LoopKind = Literal["fail", "poll"]


@dataclass(frozen=True)
class CallRecord:
    """One finished call, as the guard sees it."""

    name: str
    args: str  # `args_key`
    failed: bool
    outcome: str  # `outcome_of`'s key: what came back, minus per-call noise
    refused: "LoopKind | None" = None  # answered by this guard, not run


def clamp_threshold(value: int) -> int:
    return max(_MIN_THRESHOLD, min(_MAX_THRESHOLD, value))


def args_key(args: Any) -> str:
    """The arguments, canonical: sorted keys, `{}` when missing."""
    canonical = json.dumps(args if args is not None else {}, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def outcome_of(content: Any, *, status: str | None = None) -> tuple[bool, str, LoopKind | None]:
    """(failed, key, refused) for a tool result; `refused` is the loop this
    guard refused the call for, if it did.

    A failure is an error-status message or the runtime's `{"error": …}`
    envelope. Its key is the error and code only: `ToolFailureMiddleware`
    mints a fresh `ref` per failure, which would make every failure look new.
    """
    text = content if isinstance(content, str) else json.dumps(content, default=str)
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        parsed = None
    if isinstance(parsed, dict) and "error" in parsed:
        loop = parsed.get("loop")
        refused: LoopKind | None = (
            loop if parsed.get("code") == GUARD_CODE and loop in ("fail", "poll") else None
        )
        error = str(parsed.get("error"))
        ref = parsed.get("ref")
        if isinstance(ref, str) and ref:
            # A platform failure's sentence names its ref too ("… Ref: ERR-…").
            error = error.replace(ref, "")
        essence = json.dumps([error, parsed.get("code")], default=str)
        return True, hashlib.sha256(essence.encode()).hexdigest(), refused
    return status == "error", hashlib.sha256(text.encode()).hexdigest(), None


def verdict(
    history: list[CallRecord],
    name: str,
    args: str,
    *,
    side_effecting: frozenset[str],
    threshold: int = DEFAULT_THRESHOLD,
) -> tuple[Verdict, LoopKind | None]:
    """Whether the call `name(args)` should run, given the calls before it."""
    if name in _UNGUARDED:
        return "run", None
    writes = side_effecting | _HARNESS_WRITES
    same = [
        index for index, record in enumerate(history) if record.name == name and record.args == args
    ]
    if not same:
        return "run", None
    last = history[same[-1]]
    if last.refused is not None:
        # Repeated after a refusal. A write since a poll refusal can change
        # what the read returns, so that counts afresh below.
        written = any(record.name in writes for record in history[same[-1] + 1 :])
        if last.refused == "fail" or not written:
            return "stop", last.refused
        return "run", None
    if last.failed:
        # Fail loop: the trailing run of identical failures.
        streak = 0
        for index in reversed(same):
            record = history[index]
            if not record.failed or record.outcome != last.outcome:
                break
            streak += 1
        return ("refuse", "fail") if streak >= threshold - 1 else ("run", None)
    if name in side_effecting:
        return "run", None
    # Poll loop: identical results since the last write anywhere.
    streak = 0
    for record in reversed(history):
        if record.name in writes:
            break
        if record.name != name or record.args != args:
            continue
        if record.failed or record.outcome != last.outcome:
            break
        streak += 1
    return ("refuse", "poll") if streak >= threshold - 1 else ("run", None)


def refused_text(name: str, kind: LoopKind, count: int) -> str:
    """What the agent reads in place of the refused call's result."""
    if kind == "fail":
        what = f"has failed {count} times with the same error"
        then = "Change the input, use another tool, or ask the person."
    else:
        what = f"has returned the same result {count} times"
        then = "Its result will not change by asking again. Use it, or move on."
    return json.dumps(
        {
            "error": f"This exact call to {name} {what}, so it was not run again. {then}"
            " Repeating it ends the step.",
            "code": GUARD_CODE,
            "loop": kind,
        }
    )


def loop_error(name: str, kind: LoopKind) -> TamtreeRunError:
    what = "failing with the same error" if kind == "fail" else "returning the same result"
    return TamtreeRunError.of(
        "workflow.tool_loop",
        f"The agent kept calling {name} with the same input, {what}, after it was"
        " told to stop. Check the tool's settings and the agent's instructions.",
    )


def records_from_messages(messages: Iterable[Any]) -> list[CallRecord]:
    """The thread's finished calls in call order, paired by tool call id."""
    results: dict[str, ToolMessage] = {}
    calls: list[tuple[str, str, str]] = []
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls or []:
                calls.append(
                    (
                        str(call.get("id") or ""),
                        str(call.get("name", "")),
                        args_key(call.get("args")),
                    )
                )
        elif isinstance(message, ToolMessage):
            results[str(message.tool_call_id)] = message
    records: list[CallRecord] = []
    for call_id, name, args in calls:
        result = results.get(call_id)
        if result is None:
            continue  # still running, or the call being decided now
        failed, outcome, refused = outcome_of(result.content, status=result.status)
        records.append(CallRecord(name, args, failed, outcome, refused))
    return records


def records_from_dicts(messages: Iterable[Any]) -> list[CallRecord]:
    """`records_from_messages` for OpenAI-shaped message dicts (the pipeline
    Agent step's loop), whose arguments are a JSON string."""
    results: dict[str, Any] = {}
    calls: list[tuple[str, str, str]] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("role") == "assistant":
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                calls.append(
                    (
                        str(call.get("id") or ""),
                        str(function.get("name", "")),
                        args_key(parsed_arguments(function.get("arguments"))),
                    )
                )
        elif message.get("role") == "tool":
            results[str(message.get("tool_call_id") or "")] = message.get("content")
    records: list[CallRecord] = []
    for call_id, name, args in calls:
        if call_id not in results:
            continue
        failed, outcome, refused = outcome_of(results[call_id])
        records.append(CallRecord(name, args, failed, outcome, refused))
    return records


def parsed_arguments(raw: Any) -> Any:
    """A JSON argument string as data, so key order does not matter; the
    string itself when it is not JSON."""
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return raw


def _messages(state: Any) -> list[Any]:
    if isinstance(state, dict):
        return list(state.get("messages") or [])
    return list(getattr(state, "messages", None) or [])


class LoopGuardMiddleware(AgentMiddleware[Any, Any, Any]):
    """The guard on one agent's tool calls. One instance per agent per segment.

    Sits after `ToolArgumentsMiddleware` (so it sees the arguments the tool
    would get) and ahead of every approval gate, so a looping call is refused
    before anyone is asked to approve it."""

    def __init__(
        self, side_effecting: Iterable[str], *, threshold: int = DEFAULT_THRESHOLD
    ) -> None:
        super().__init__()
        self._side_effecting = frozenset(side_effecting)
        self._threshold = clamp_threshold(threshold)

    async def awrap_tool_call(
        self, request: ToolCallRequest, handler: ToolHandler
    ) -> ToolMessage | Command[Any]:
        call = request.tool_call
        name = str(call.get("name", ""))
        decision, kind = verdict(
            records_from_messages(_messages(request.state)),
            name,
            args_key(call.get("args")),
            side_effecting=self._side_effecting,
            threshold=self._threshold,
        )
        if decision == "run" or kind is None:
            return await handler(request)
        if decision == "stop":
            raise loop_error(name, kind)
        return ToolMessage(
            content=refused_text(name, kind, self._threshold - 1),
            tool_call_id=str(call.get("id") or ""),
            name=name,
            status="error",
        )
