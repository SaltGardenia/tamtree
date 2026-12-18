"""What a crew thread waits on, and how a segment resumes it."""

import json
from collections.abc import AsyncGenerator, Awaitable, Callable
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.types import Command
from tamtree_plugin_sdk.items import BinaryRef
from tamtree_plugin_sdk.tools import ToolLimits, ToolSpec

from tamtree_ai.crew.citations import CitationBook
from tamtree_ai.crew.delegate import delegate_call_view
from tamtree_ai.crew.seams import ObjectStore
from tamtree_ai.tools.code_run import (
    code_run_view,
)

#: Crew step mode S3: the interrupt kind of a parked tool call.
TOOL_CALL = "tool"


#: Crew step mode: the lead's model node in the `create_agent` graph. A step
#: ends at a breakpoint before it.
_MODEL_NODE = "model"


def tool_interrupt(
    spec: ToolSpec,
    input: dict[str, Any],
    *,
    call_id: str,
    idempotency_key: str,
    limits: ToolLimits,
) -> dict[str, Any]:
    """The `tool` interrupt payload: everything `run_tool` needs to run the
    call through the `ToolRuntime`, as JSON (it rides workflow history)."""
    return {
        "kind": TOOL_CALL,
        "call_id": call_id,
        "spec": spec.model_dump(mode="json"),
        "input": input,
        "idempotency_key": idempotency_key,
        "limits": limits.model_dump(mode="json"),
    }


def tool_call_view(pending: Any) -> dict[str, Any] | None:
    """The `tool` interrupt payload when the pending interrupt is a parked
    tool call, else None."""
    value = getattr(pending, "value", None)
    if isinstance(value, dict) and value.get("kind") == TOOL_CALL:
        return {key: value[key] for key in value if key != "kind"}
    return None


async def _parked_tool_reply(
    answer: Any,
    tool_call_id: str,
    tool_name: str,
    *,
    object_store: "ObjectStore | None",
    binary_sink: dict[str, BinaryRef] | None,
    citations: CitationBook | None = None,
) -> str | ToolMessage:
    """What the model reads for a call `run_tool` ran: the same JSON the
    in-process path returns. A result too big for workflow history comes back
    as `output_ref`, an object-store key, and is read here. A call that raised
    and was given up on (`failed`) is an error result carrying its code and
    ref, as `ToolFailureMiddleware` gives one that raised in process."""
    if isinstance(answer, dict) and answer.get("failed"):
        return ToolMessage(
            content=json.dumps(
                {"error": answer.get("error"), "code": answer.get("code"), "ref": answer.get("ref")}
            ),
            tool_call_id=tool_call_id,
            name=tool_name,
            status="error",
        )
    result: dict[str, Any] = (
        dict(answer) if isinstance(answer, dict) else {"ok": False, "error": str(answer)}
    )
    if result.get("output_ref") and object_store is not None:
        stored = await object_store.get_json(str(result["output_ref"]))
        if isinstance(stored, dict):
            result.update(stored)
    if not result.get("ok"):
        return json.dumps({"error": result.get("error")})
    binary: dict[str, Any] = result.get("binary") or {}
    if binary_sink is not None:
        for name, ref in binary.items():
            binary_sink[f"{tool_call_id}:{name}"] = BinaryRef.model_validate(ref)
    output = result.get("output")
    if citations is not None and isinstance(output, dict):
        # A parked call's passages are numbered like an in-process one's.
        output = citations.number(output)
    return json.dumps({"output": output, "deduplicated": bool(result.get("deduplicated"))})


async def _interrupt_only(chunk: Any, on_interrupt: Callable[[], Awaitable[None]]) -> bool:
    """`map_stream_chunk` for a member's step: it only notices the
    stop. Returns True when interrupted."""
    if isinstance(chunk, dict) and "__interrupt__" in chunk:
        await on_interrupt()
        return True
    return False


def _is_chat_turn(value: Any) -> bool:
    """Whether a segment's `resume_value` is a person's message: a string, or
    a dict carrying its `message` or `attachments`. The workflow's own
    resumes are dicts without either."""
    return isinstance(value, str) or (
        isinstance(value, dict) and ("message" in value or "attachments" in value)
    )


def _has_message(state: Any, message_id: str) -> bool:
    """Whether the checkpointed thread already holds the message `message_id`."""
    values = getattr(state, "values", None) or {}
    return any(getattr(m, "id", None) == message_id for m in values.get("messages", []))


class _Interrupts:
    """Reading a thread's pending interrupts and resuming them. Stateless:
    the runner inherits these."""

    @staticmethod
    def _pending_interrupts(state: Any) -> list[Any]:
        """Every interrupt still waiting on the thread (Phase H). The lead
        can pause on several calls in one turn — two `run_pipeline` calls,
        say — and each is its own task with its own interrupt. A task that
        already has a result was resumed by an earlier, partial resume:
        LangGraph still lists its interrupt, but it is not waiting."""
        waiting: list[Any] = []
        for task in getattr(state, "tasks", ()) or ():
            if getattr(task, "result", None) is not None:
                continue
            waiting.extend(getattr(task, "interrupts", ()) or ())
        return waiting

    @classmethod
    def _is_tool_call(cls, pending: Any) -> bool:
        """A pause the workflow resolves itself (`run_pipeline`, `code_run`,
        a parked tool in step mode), as opposed to a wait for a person."""
        return (
            cls._pipeline_call_view(pending) is not None
            or code_run_view(pending) is not None
            or tool_call_view(pending) is not None
            or delegate_call_view(pending) is not None
        )

    @classmethod
    def _parked(cls, waiting: list[Any]) -> Any | None:
        """The one interrupt a segment reports when it parks: the first wait
        for a person if there is one, else the first call. A person's answer
        resumes only their wait; the calls beside it pause again on the next
        segment and go to the workflow then."""
        for pending in waiting:
            if not cls._is_tool_call(pending):
                return pending
        return waiting[0] if waiting else None

    @classmethod
    def _abandoned(cls, waiting: list[Any], value: Any) -> bool:
        """Whether the thread's waiting calls were left by a turn that stopped
        (a Stop, a cancel, a failed turn) and this segment brings a chat
        message rather than their answers. In step mode every tool and
        delegation parks, so a turn that never resumed leaves its calls as
        interrupts; resuming them with the next message would hand it to the
        lead as a tool's result. The workflow answers its calls with dicts
        (`{output}`, `{error}`, `{ok, …}`, or keyed by interrupt id); a chat
        turn is a string, or a dict carrying its `message`. A wait for a
        person is never abandoned: a message is how it gets answered."""
        if not waiting or not all(cls._is_tool_call(pending) for pending in waiting):
            return False
        if isinstance(value, str):
            return True
        return (
            isinstance(value, dict)
            and "message" in value
            and not set(value) <= {pending.id for pending in waiting}
        )

    @classmethod
    def _pending_interrupt(cls, state: Any) -> Any | None:
        return cls._parked(cls._pending_interrupts(state))

    @classmethod
    def _tool_call_view(cls, pending: Any) -> dict[str, Any]:
        """One parked call of a `tool_calls` segment: the interrupt id
        the workflow keys its resume value by, and the call's payload."""
        pipeline_call = cls._pipeline_call_view(pending)
        if pipeline_call is not None:
            return {"id": pending.id, "kind": "pipeline_call", "pipeline_call": pipeline_call}
        tool = tool_call_view(pending)
        if tool is not None:
            return {"id": pending.id, "kind": "tool", "tool": tool}
        delegate = delegate_call_view(pending)
        if delegate is not None:
            return {"id": pending.id, "kind": "delegate", "delegate": delegate}
        return {"id": pending.id, "kind": "code_run", "code_run": code_run_view(pending)}

    @staticmethod
    def _pipeline_call_view(pending: Any) -> dict[str, Any] | None:
        """The `run_pipeline` interrupt payload ({"flow_id", "input"}) when
        the pending interrupt is a pipeline-as-tool call — None for
        every other interrupt kind."""
        value = getattr(pending, "value", None)
        if isinstance(value, dict) and value.get("kind") == "pipeline_call":
            return {"flow_id": value.get("flow_id"), "input": value.get("input")}
        return None

    @staticmethod
    def _interrupt_view(pending: Any) -> tuple[str, str, dict[str, Any] | None]:
        """(human_kind, prompt, pending_tool) for a pending interrupt:
        the HiL middleware's HITLRequest is an `approval`; the
        `request_human_input` tool (and anything else) is an `input`."""
        value = getattr(pending, "value", None)
        if isinstance(value, dict) and value.get("action_requests"):
            request = value["action_requests"][0]
            name = str(request.get("name", "tool"))
            args = dict(request.get("args", {}))
            prompt = str(request.get("description") or f"Approve running {name}?")
            return "approval", prompt, {"name": name, "args": args}
        question = value.get("prompt") if isinstance(value, dict) else None
        # `choices` rides the `input` interrupt only when the flow
        # author supplied it (`request_human_input`'s optional arg) — an
        # absent/empty list keeps `pending_tool` exactly `None`, byte-
        # identical to an earlier payload.
        choices = value.get("choices") if isinstance(value, dict) else None
        pending_tool = {"choices": choices} if choices else None
        return "input", str(question or "Waiting for you."), pending_tool

    @classmethod
    def _resume_command(cls, pending: Any, value: str | dict[str, Any] | None) -> Command[Any]:
        """Map the seam's resume value onto what the interrupt expects.
        A pipeline-as-tool call resumes with the child's result dict
        verbatim. `input` interrupts take the reply text. `approval`
        gates take a HITLResponse decision list — one decision applied to
        every gated call of the turn; anything that is not an explicit
        decision (plain text, a timeout default) REJECTS: the gate never
        auto-approves."""
        if cls._is_tool_call(pending):
            return Command(resume=value if value is not None else {})
        kind, _, tool = cls._interrupt_view(pending)
        if kind != "approval":
            if isinstance(value, dict):
                value = str(value.get("message", ""))
            return Command(resume=value if value is not None else "")
        requests = getattr(pending, "value", {}).get("action_requests", [])
        decision_value = value.get("decision") if isinstance(value, dict) else None
        message = value.get("message", "") if isinstance(value, dict) else str(value or "")
        decision: dict[str, Any]
        if decision_value == "approve":
            decision = {"type": "approve"}
        elif decision_value == "edit":
            args = value.get("args") if isinstance(value, dict) else None
            edited = dict(args) if isinstance(args, dict) else (tool or {}).get("args", {})
            decision = {
                "type": "edit",
                "edited_action": {"name": (tool or {}).get("name", ""), "args": edited},
            }
        elif decision_value == "respond":
            decision = {"type": "respond", "message": message}
        else:  # reject — explicit, or any non-decision input
            decision = {"type": "reject"}
            if message:
                decision["message"] = message
        return Command(resume={"decisions": [dict(decision) for _ in requests]})

    @staticmethod
    async def _stream_steps(
        graph: Any,
        input_: Any,
        thread_cfg: Any,
        interrupt_before: list[str] | None,
        go_on: Callable[[], bool],
    ) -> AsyncGenerator[Any, None]:
        """The segment's `updates` stream. In step mode a segment that
        reached the breakpoint before making any model call (it delivered a
        new message, or resumed parked calls) streams once more from it, so
        every step makes its one call. Each stream is closed however the
        caller stops reading: breaking at the budget must not leave the run
        loop (and its pending checkpoint write) dangling on the saver
        connection."""
        for attempt in range(2):
            stream = graph.astream(
                input_ if attempt == 0 else None,
                config=thread_cfg,
                stream_mode="updates",
                interrupt_before=interrupt_before,
            )
            try:
                async for chunk in stream:
                    yield chunk
            finally:
                await stream.aclose()
            if not go_on():
                return

    @classmethod
    def _resume_for(
        cls, waiting: list[Any], parked: Any, value: str | dict[str, Any] | None
    ) -> Command[Any]:
        """The resume for a thread with `waiting` interrupts. A value
        keyed by interrupt id (`{interrupt_id: value}`, a `tool_calls`
        segment's answers) resumes each of those interrupts, each mapped as
        `_resume_command` maps a single one. Any other value answers the
        `parked` interrupt: as a bare value when it is the only one waiting
        (unchanged from before), else keyed to it — LangGraph refuses a
        bare resume while several interrupts wait."""
        by_id = {pending.id: pending for pending in waiting}
        if isinstance(value, dict) and value and set(value) <= set(by_id):
            return Command(
                resume={
                    interrupt_id: cls._resume_command(by_id[interrupt_id], answer).resume
                    for interrupt_id, answer in value.items()
                }
            )
        command = cls._resume_command(parked, value)
        if len(waiting) <= 1:
            return command
        return Command(resume={parked.id: command.resume})
