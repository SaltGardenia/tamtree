"""§17.4 crew harness event adapter (P4.6).

Maps LangGraph `astream` chunks to `RunEvent`s and fans them out through a
plain callback seam — the harness never imports Redis (§20.2 rule 3).

Token deltas ride a `ContextVar` sink wired for the segment's duration so
the harness can keep `stream_mode="updates"` (interrupt-safe) while models
stream through `_astream`.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from tamtree_kernel.events import (
    CREW_STEP_ID,
    ActEvent,
    AwaitingHumanEvent,
    CitationsEvent,
    GuardrailEvent,
    LlmCallEvent,
    ObserveEvent,
    RunEvent,
    ThinkEvent,
    TokenEvent,
    UsageEvent,
)
from tamtree_kernel.pricing import step_cost_usd

from tamtree_ai.progress import SegmentProgress

__all__ = [
    "ARGUMENTS_MAX",
    "CAPTURE_MAX_BYTES",
    "MEMBER_EVENT_CAP",
    "CapturedLlmCall",
    "CrewEventEmitter",
    "Delegation",
    "EventSink",
    "MemberUsage",
    "ResultWriter",
    "act_arguments",
    "capture_llm_call",
    "capture_payload",
    "current_delegation",
    "fresh_updates",
    "map_stream_chunk",
    "observe_fields",
    "reset_capture_sink",
    "reset_delegation",
    "reset_result_writer",
    "reset_token_sink",
    "result_payload",
    "retrieval_of",
    "set_capture_sink",
    "set_delegation",
    "set_result_writer",
    "set_token_sink",
    "usage_from_message",
]

_CREW_STEP_ID = CREW_STEP_ID  # re-exported spelling; the SDK owns the value
_WRITE_TODOS = "write_todos"
# Crew segment resilience C1: `reflection.THINK_TOOL`, spelled here because
# `reflection` imports the middleware types this module stays free of.
_THINK_TOOL = "think_tool"
_DELEGATE_TOOL = "task"
_OBSERVE_MAX = 500
# CE2: one delegation streams at most this many member events. A member that
# loops on a tool would otherwise flood the stream and the persisted event log;
# the rest are counted and reported as one marker when the delegation returns.
MEMBER_EVENT_CAP = 60

TokenSink = Callable[[str], Awaitable[None]]
_token_sink: ContextVar[TokenSink | None] = ContextVar("crew_token_sink", default=None)


def set_token_sink(sink: TokenSink | None) -> Token[TokenSink | None]:
    return _token_sink.set(sink)


def reset_token_sink(token: Token[TokenSink | None]) -> None:
    _token_sink.reset(token)


async def emit_token_delta(delta: str) -> None:
    """Called from model `_astream` implementations during a crew segment.

    A member's model call runs in the lead's task context, so it sees the
    lead's sink too. Its deltas are dropped (CE1, D3): unattributed, they would
    stream a member's draft into the chat as the lead's reply. A member's work
    reaches the stream as its think / act / observe events instead."""
    sink = _token_sink.get()
    if sink is not None and delta and _delegation.get() is None:
        await sink(delta)


# -- Answer delivery B1: stream activity ---------------------------------------

ActivityHook = Callable[[], None]
_activity_hook: ContextVar[ActivityHook | None] = ContextVar("crew_activity_hook", default=None)


def set_activity_hook(hook: ActivityHook | None) -> Token[ActivityHook | None]:
    return _activity_hook.set(hook)


def reset_activity_hook(token: Token[ActivityHook | None]) -> None:
    _activity_hook.reset(token)


def streams_activity() -> bool:
    """Whether a crew segment is listening for stream activity — the lead
    and every member, which run in its task context. A model call then
    streams from the provider even when it answers whole, so a long call
    shows it is alive."""
    return _activity_hook.get() is not None


def note_stream_activity() -> None:
    """Called on every raw frame a provider streams — content, reasoning or
    a tool-call delta. Stamps the segment's progress and emits nothing, so a
    member's call keeps the segment alive without reaching the chat."""
    hook = _activity_hook.get()
    if hook is not None:
        hook()


# -- Crew step mode S4: provider retries --------------------------------------

_provider_retries: ContextVar[int | None] = ContextVar("crew_provider_retries", default=None)


def set_provider_retries(retries: int | None) -> Token[int | None]:
    """Crew step mode S4: how many times LiteLLM may retry a model call made
    in this context. Step mode sets 0, because Temporal's retry policy owns
    retries there: 3 activity attempts on top of the router's own 2 would
    spend tokens nobody planned for. None leaves the router's default."""
    return _provider_retries.set(retries)


def reset_provider_retries(token: Token[int | None]) -> None:
    _provider_retries.reset(token)


def provider_retries() -> int | None:
    return _provider_retries.get()


# -- CE1 delegation scope --------------------------------------------------------


@dataclass(frozen=True)
class Delegation:
    """The lead's `task` call a member is running inside: its tool call id
    and the member it named."""

    delegation_id: str
    member: str


# Set by `DelegationScopeMiddleware` around each lead `task` call. LangGraph's
# ToolNode runs parallel calls as separate asyncio tasks, so each delegation
# sees its own value (CW4) and the member's graph inherits it.
_delegation: ContextVar[Delegation | None] = ContextVar("crew_delegation", default=None)


def set_delegation(delegation: Delegation | None) -> Token[Delegation | None]:
    return _delegation.set(delegation)


def reset_delegation(token: Token[Delegation | None]) -> None:
    _delegation.reset(token)


def current_delegation() -> Delegation | None:
    return _delegation.get()


# -- OB-T2 prompt/response capture (opt-in, off by default) ---------------------

# One captured body. 256 KB is generous for a transcript and small enough that
# a chatty run cannot fill the object store; over it, the body is truncated
# with a marker rather than dropped, because a partial prompt still answers
# "what did we send it?".
CAPTURE_MAX_BYTES = 256 * 1024


@dataclass(frozen=True)
class CapturedLlmCall:
    """One completed model call, as the capture sink receives it."""

    messages: list[dict[str, Any]]
    completion: dict[str, Any]
    model: str
    provider: str
    tokens_in: int
    tokens_out: int
    duration_ms: int


CaptureSink = Callable[[CapturedLlmCall], Awaitable[None]]
# Set for a segment's duration only when the workspace opted in (OB-D2). Unset
# — the default — makes `capture_llm_call` a cheap ContextVar read and nothing
# else, so capture-off behaviour is identical to before the feature existed.
_capture_sink: ContextVar[CaptureSink | None] = ContextVar("crew_capture_sink", default=None)


def set_capture_sink(sink: CaptureSink | None) -> Token[CaptureSink | None]:
    return _capture_sink.set(sink)


def reset_capture_sink(token: Token[CaptureSink | None]) -> None:
    _capture_sink.reset(token)


def capture_enabled() -> bool:
    """Whether a model call should assemble a capture payload at all — the
    providers check this before doing any serialization work."""
    return _capture_sink.get() is not None


async def capture_llm_call(call: CapturedLlmCall) -> None:
    """Called from model implementations after one completed call."""
    sink = _capture_sink.get()
    if sink is not None:
        await sink(call)


# -- Conversation debugging T6b: tool arguments and whole results ---------------
#
# With capture on, the trace's own rows say what a tool was asked and what it
# returned in full. Arguments ride inline on the `act` event (cut at
# `ARGUMENTS_MAX`); a result whose summary was cut is written whole beside the
# captured model calls, and its key rides on the `observe` event. Both follow
# the capture setting: with it off, nothing here runs.

ARGUMENTS_MAX = 4000

# `(call_id, whole result text)` → the object-store key it was written to, or
# `None` when the write failed (observability: the event still goes out).
ResultWriter = Callable[[str | None, str], Awaitable[str | None]]
_result_writer: ContextVar[ResultWriter | None] = ContextVar("crew_result_writer", default=None)


def set_result_writer(writer: ResultWriter | None) -> Token[ResultWriter | None]:
    return _result_writer.set(writer)


def reset_result_writer(token: Token[ResultWriter | None]) -> None:
    _result_writer.reset(token)


def act_arguments(args: Any) -> str | None:
    """A tool call's arguments as JSON text for its `act` event, or `None` with
    capture off or when the call took none."""
    if not capture_enabled() or not args:
        return None
    text = args if isinstance(args, str) else json.dumps(args, default=str, ensure_ascii=False)
    if len(text) <= ARGUMENTS_MAX:
        return text
    return text[: ARGUMENTS_MAX - 1] + "…"


def said_text(content: Any) -> str:
    """What the lead said in one reply, for its `think` event (B1): the
    content's text, or the text blocks of a content list. Reasoning blocks are
    not what it said. Cut at `ARGUMENTS_MAX`; the whole reply is the run's
    output."""
    if isinstance(content, str):
        text = content.strip()
    elif isinstance(content, list):
        parts = [
            block if isinstance(block, str) else str(block.get("text") or "")
            for block in content
            if isinstance(block, str) or (isinstance(block, dict) and block.get("type") == "text")
        ]
        text = "".join(parts).strip()
    else:
        text = ""
    if len(text) <= ARGUMENTS_MAX:
        return text
    return text[: ARGUMENTS_MAX - 1] + "…"


async def observe_fields(content: Any, call_id: str | None) -> tuple[str, str | None]:
    """An `observe` event's summary, and the key of the whole result when the
    summary had to be cut and capture is on."""
    text = content if isinstance(content, str) else json.dumps(content, default=str)
    if len(text) <= _OBSERVE_MAX:
        return text, None
    summary = text[: _OBSERVE_MAX - 1] + "…"
    writer = _result_writer.get()
    if writer is None or not capture_enabled():
        return summary, None
    return summary, await writer(call_id, text)


def retrieval_of(message: Any) -> dict[str, Any] | None:
    """5.6: the retrieval digest a knowledge search's tool message carries in
    its `artifact` (`harness.tool_reply`), or `None`."""
    artifact = getattr(message, "artifact", None)
    value = artifact.get("retrieval") if isinstance(artifact, dict) else None
    return value if isinstance(value, dict) else None


def result_payload(text: str) -> bytes:
    """The stored body of a whole tool result: `{"content", "truncated"}`,
    capped at `CAPTURE_MAX_BYTES` like a model call, always valid JSON."""
    encoded = text.encode()
    truncated = len(encoded) > CAPTURE_MAX_BYTES
    if truncated:
        text = encoded[:CAPTURE_MAX_BYTES].decode("utf-8", "ignore") + "…"
    return json.dumps({"content": text, "truncated": truncated}).encode()


def capture_payload(call: CapturedLlmCall) -> tuple[str, bool]:
    """The stored body as JSON, plus whether it had to be truncated. Truncation
    replaces the message bodies rather than cutting the JSON mid-string, so the
    stored document always parses."""
    document: dict[str, Any] = {
        "messages": call.messages,
        "completion": call.completion,
        "model": call.model,
        "provider": call.provider,
        "usage": {"tokens_in": call.tokens_in, "tokens_out": call.tokens_out},
    }
    encoded = json.dumps(document, default=str)
    if len(encoded.encode()) <= CAPTURE_MAX_BYTES:
        return encoded, False
    document["truncated"] = True
    document["messages"] = [_truncated_message(message) for message in call.messages]
    document["completion"] = _truncated_message({"role": "assistant", **call.completion})
    return json.dumps(document, default=str), True


def _truncated_message(message: dict[str, Any]) -> dict[str, Any]:
    """A message's head, keeping what pairs it (T6a): the calls a turn made
    and the call a tool result answered, with each call's arguments cut."""
    out: dict[str, Any] = {
        "role": message.get("role", ""),
        "content": _truncate_content(message.get("content")),
    }
    if isinstance(message.get("tool_call_id"), str):
        out["tool_call_id"] = message["tool_call_id"]
    calls = message.get("tool_calls")
    if isinstance(calls, list):
        out["tool_calls"] = [
            {
                **call,
                "function": {
                    **call.get("function", {}),
                    "arguments": _truncate_content(call.get("function", {}).get("arguments", "")),
                },
            }
            for call in calls
            if isinstance(call, dict)
        ]
    return out


def _truncate_content(content: Any) -> str:
    text = content if isinstance(content, str) else json.dumps(content, default=str)
    limit = CAPTURE_MAX_BYTES // 16  # every message keeps a readable head
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


@runtime_checkable
class EventSink(Protocol):
    """Minimal publish seam — wired to `EventPublisher` at worker boot, whose
    signature it must mirror: `workspace_id` is required because the persisting
    sink (OB-T1) writes an RLS-scoped `run_events` row and a `RunEvent` carries
    only its `run_id`."""

    async def publish(self, event: RunEvent, *, workspace_id: str) -> str: ...

    async def publish_token(self, event: TokenEvent) -> None: ...


def _now() -> datetime:
    return datetime.now(UTC)


def usage_from_message(message: BaseMessage) -> tuple[int, int]:
    """The message's token counts, or `(0, 0)` when it carries none.

    Subscript, not `getattr`: LangChain's `UsageMetadata` is a **TypedDict**,
    so `message.usage_metadata` is a plain `dict` at runtime and
    `getattr(usage, "input_tokens", 0)` silently returns the default on every
    call. That is exactly what this function did until 2026-09-05, and it cost
    the crew path 100% of its spend for two months — `emitter.tokens_*` stayed
    at zero, so `harness.py` never appended a `crew.usage` step and not one
    crew segment ever reached `usage_ledger`. The `Mapping` check keeps it
    honest if the annotation ever becomes a real object again."""
    usage = getattr(message, "usage_metadata", None)
    if not isinstance(usage, Mapping):
        return 0, 0
    tokens_in = int(usage.get("input_tokens", 0) or 0)
    tokens_out = int(usage.get("output_tokens", 0) or 0)
    return tokens_in, tokens_out


def _call_id(call: Mapping[str, Any]) -> str | None:
    value = call.get("id")
    return value if isinstance(value, str) and value else None


def _observe_summary(content: Any) -> str:
    text = content if isinstance(content, str) else json.dumps(content, default=str)
    if len(text) <= _OBSERVE_MAX:
        return text
    return text[: _OBSERVE_MAX - 1] + "…"


@dataclass
class MemberUsage:
    """One crew member's spend within a segment (T4).

    A member runs as a `SubAgentMiddleware` subagent, so its model calls
    execute *inside* the lead's `task` tool call and its `AIMessage`s never
    reach the lead's `stream_mode="updates"` stream. Nothing on that stream
    can see this spend; it is reported by `MemberUsageMiddleware`, which sits
    innermost in the member's own middleware stack, and accumulates here.

    Aggregated per member per segment rather than per delegation: the ledger
    dedupes on `(run_id, node_id)` under at-least-once activity retries, and
    only a per-segment key is deterministic across a replay — a replayed
    segment may delegate a different number of times, so per-call rows would
    either duplicate or vanish.

    `rates` is the member's own `model_pricing` row (its profile's, or the
    lead's when it did not set one), so a member on a cheap model is not
    billed at the lead's rate. None leaves cost at 0."""

    member: str
    provider: str
    model: str
    rates: dict[str, Decimal] | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    model_calls: int = 0

    @property
    def cost_usd(self) -> Decimal:
        if self.rates is None or not (self.tokens_in or self.tokens_out):
            return Decimal(0)
        return step_cost_usd(
            self.tokens_in,
            self.tokens_out,
            input_per_1k=self.rates["input_per_1k"],
            output_per_1k=self.rates["output_per_1k"],
        )


class CrewEventEmitter:
    """Stateful per-segment emitter: tracks iteration and cumulative usage.

    `rates` is the lead profile's `model_pricing` row as
    `{"input_per_1k": Decimal, "output_per_1k": Decimal}` (P4.9). None leaves
    cost at 0.

    `tokens_in`/`tokens_out`/`cost_usd` are the **lead's** spend only, because
    that is what the segment's own `crew.usage` row carries; each member's is
    kept separately in `member_usage` and ledgered as its own row (T4). The
    two sets never overlap, so a rollup may sum them. The live `UsageEvent`
    does exactly that — it reports the run's spend, which includes members."""

    def __init__(
        self,
        *,
        run_id: str,
        workspace_id: str,
        sink: EventSink | None,
        rates: dict[str, Decimal] | None = None,
        cost_budget_usd: Decimal | None = None,
        usage_base: tuple[int, int, Decimal] | None = None,
        iteration_base: int = 0,
    ) -> None:
        self._run_id = run_id
        self._workspace_id = workspace_id
        self._sink = sink
        self._rates = rates
        # CE13: what this segment may still spend before the run's cost cap.
        self._cost_budget_usd = cost_budget_usd
        # Answer delivery C1: (tokens in, tokens out, cost) the run recorded
        # before this attempt. Added to the published `usage` event only —
        # the segment's own usage rows must not count it again.
        self._usage_base = usage_base or (0, 0, Decimal(0))
        self._iteration = 0
        # Phase H S2: the run's turn count when this segment started. Events
        # publish `iteration` as the run's turn, not the segment's, so a run
        # split into segments numbers its turns as one run would (the server
        # pairs an act with its observe by it). `model_calls` stays this
        # segment's own count.
        self._iteration_base = iteration_base
        self._tokens_in = 0
        self._tokens_out = 0
        self._streamed_this_turn = False
        # CW5: `task` tool_call_id -> member name, so the member's returned
        # result (the ToolMessage for that call) is attributed to the member.
        self._member_by_call: dict[str, str] = {}
        # T4: member name -> that member's spend this segment. Registered at
        # graph-build time (so the provider/model/rates are the member's own,
        # resolved once) and filled in by `MemberUsageMiddleware`.
        self._member_usage: dict[str, MemberUsage] = {}
        # CE2: delegation id -> member events streamed / held back over the cap.
        self._member_events: dict[str, int] = {}
        self._member_hidden: dict[str, int] = {}
        self._cost_refused = False  # S4d: see `refuse_cost`
        # Crew segment resilience A1: what the heartbeat ticker reads. Every
        # event counts as progress, including the ones the cap holds back.
        self.progress = SegmentProgress()

    @property
    def model_calls(self) -> int:
        """How many model replies this segment saw. The signal that separates
        "this segment spent nothing" from "this segment lost its usage" — a
        zero-token segment with calls on the clock is a defect, not a free
        run, and `harness.py` records it as one rather than dropping it."""
        return self._iteration

    @property
    def tokens_in(self) -> int:
        return self._tokens_in

    @property
    def tokens_out(self) -> int:
        return self._tokens_out

    @property
    def rates(self) -> dict[str, Decimal] | None:
        """The lead's rates; None when its model is unpriced (C2)."""
        return self._rates

    @property
    def cost_usd(self) -> Decimal:
        """The **lead's** cost this segment at the configured rates (P4.9).
        Members price separately, at their own rates — see `total_cost_usd`."""
        if self._rates is None or not (self._tokens_in or self._tokens_out):
            return Decimal(0)
        return step_cost_usd(
            self._tokens_in,
            self._tokens_out,
            input_per_1k=self._rates["input_per_1k"],
            output_per_1k=self._rates["output_per_1k"],
        )

    @property
    def member_usage(self) -> list[MemberUsage]:
        """Each registered member's spend, in registration order. Members that
        were never delegated to have `model_calls == 0`; the harness skips
        those rather than writing an empty ledger row for every member a crew
        merely *could* have used."""
        return list(self._member_usage.values())

    @property
    def total_tokens_in(self) -> int:
        return self._tokens_in + sum(u.tokens_in for u in self._member_usage.values())

    @property
    def total_tokens_out(self) -> int:
        return self._tokens_out + sum(u.tokens_out for u in self._member_usage.values())

    @property
    def total_cost_usd(self) -> Decimal:
        """Lead + members, each priced at its own profile's rate."""
        return self.cost_usd + sum(
            (u.cost_usd for u in self._member_usage.values()), start=Decimal(0)
        )

    @property
    def over_cost_budget(self) -> bool:
        """CE13: the segment has spent what was left under the run's cap —
        lead and members, each at its own rate. False when there is no cap."""
        if self._cost_refused:
            return True  # S4d: a reservation was refused; the cap is reached
        return self._cost_budget_usd is not None and self.total_cost_usd >= self._cost_budget_usd

    def refuse_cost(self) -> None:
        """S4d: a call's reservation would cross the run's cap. The step
        stops as at the cap (`over_cost_budget`)."""
        self._cost_refused = True

    def rates_for(self, member: str | None) -> dict[str, Decimal] | None:
        """S4d: the rates one agent's calls are priced at: the lead's, or a
        registered member's own."""
        if member is None:
            return self._rates
        usage = self._member_usage.get(member)
        return usage.rates if usage is not None else None

    def register_member(
        self,
        member: str,
        *,
        provider: str,
        model: str,
        rates: dict[str, Decimal] | None = None,
    ) -> None:
        """Declare a member whose spend this segment may need to account for
        (T4). Called once per member as the graph is built, so the profile
        resolution happens once rather than on every model call."""
        self._member_usage.setdefault(
            member, MemberUsage(member=member, provider=provider, model=model, rates=rates)
        )

    async def on_member_usage(self, member: str, tokens_in: int, tokens_out: int) -> None:
        """One member model call, reported by `MemberUsageMiddleware`.

        Recorded even at `(0, 0)`: the call count is what separates "this
        member did no work" from "this member's usage was lost", exactly as
        `model_calls` does for the lead — the distinction whose absence hid
        the crew capture bug for two months.

        An unregistered member (the ad-hoc general-purpose subagent when the
        harness did not register it, or a name that changed under us) is still
        recorded, with an empty provider/model, rather than dropped.
        """
        usage = self._member_usage.get(member)
        if usage is None:
            usage = MemberUsage(member=member, provider="", model="")
            self._member_usage[member] = usage
        usage.model_calls += 1
        usage.tokens_in += tokens_in
        usage.tokens_out += tokens_out
        if tokens_in or tokens_out:
            await self._publish(self._usage_event())

    def _usage_event(self) -> UsageEvent:
        """The run's live spend readout: totals, not the lead's own (a crew
        that delegates spends most of it inside its members), on top of what
        the run recorded before this attempt (C1)."""
        base_in, base_out, base_cost = self._usage_base
        return UsageEvent(
            run_id=self._run_id,
            seq=0,
            ts=_now(),
            tokens_in=base_in + self.total_tokens_in,
            tokens_out=base_out + self.total_tokens_out,
            cost_usd=float(base_cost + self.total_cost_usd),
        )

    async def _publish(self, event: RunEvent) -> None:
        self.progress.touch()
        if self._sink is None:
            return
        await self._sink.publish(event, workspace_id=self._workspace_id)

    async def _publish_token(self, event: TokenEvent) -> None:
        self.progress.touch()
        if self._sink is None:
            return
        await self._sink.publish_token(event)

    async def on_ai_message(self, message: AIMessage) -> None:
        self._iteration += 1
        content = message.content
        if isinstance(content, str) and content and not self._streamed_this_turn:
            await self.on_token_delta(content)
        self._streamed_this_turn = False
        tokens_in, tokens_out = usage_from_message(message)
        if tokens_in or tokens_out:
            self._tokens_in += tokens_in
            self._tokens_out += tokens_out
            await self._publish(self._usage_event())
        said = said_text(content)
        if said:
            # B1: tokens are never stored, so without this the trace ended on
            # the lead's last model call and its reply was nowhere in it. A
            # member's narration is stored the same way (`on_member_think`).
            await self._publish(
                ThinkEvent(
                    run_id=self._run_id,
                    seq=0,
                    ts=_now(),
                    iteration=self._iteration_base + self._iteration,
                    summary=said,
                    said=True,
                )
            )
        for call in message.tool_calls or []:
            name = str(call.get("name", ""))
            if name == _WRITE_TODOS:
                todos = call.get("args", {}).get("todos", [])
                summary = json.dumps(todos, default=str) if todos else "updated todos"
                await self._publish(
                    ThinkEvent(
                        run_id=self._run_id,
                        seq=0,
                        ts=_now(),
                        iteration=self._iteration_base + self._iteration,
                        summary=summary,
                    )
                )
                continue
            if name == _THINK_TOOL:
                # C1: a reflection reads as reasoning in the trace, not a tool row.
                await self._publish(
                    ThinkEvent(
                        run_id=self._run_id,
                        seq=0,
                        ts=_now(),
                        iteration=self._iteration_base + self._iteration,
                        summary=_observe_summary(_reflection(call)),
                    )
                )
                continue
            act_type: Literal["tool", "delegate"] = "delegate" if name == _DELEGATE_TOOL else "tool"
            target = (
                str(call.get("args", {}).get("subagent_type", name))
                if act_type == "delegate"
                else name
            )
            if act_type == "delegate":
                call_id = call.get("id")
                if isinstance(call_id, str) and call_id:
                    # Attribute this delegation's returned result (CW5).
                    self._member_by_call[call_id] = target
            await self._publish(
                ActEvent(
                    run_id=self._run_id,
                    seq=0,
                    ts=_now(),
                    iteration=self._iteration_base + self._iteration,
                    act_type=act_type,
                    target=target,
                    call_id=_call_id(call),
                    arguments=act_arguments(call.get("args")),
                )
            )

    async def on_tool_message(self, message: ToolMessage) -> None:
        # CW5: a `task` result is the member's returned work — attribute it.
        # The member's own steps streamed while it ran (CE1, `on_member_*`);
        # this is the delegation closing.
        if getattr(message, "name", None) == _THINK_TOOL:
            return  # C1: shown once, as the think event when it was called
        call_id = str(getattr(message, "tool_call_id", "")) or None
        member = self._member_by_call.get(call_id or "")
        hidden = self._member_hidden.pop(call_id or "", 0)
        if member is not None and hidden:
            await self._publish(
                ThinkEvent(
                    run_id=self._run_id,
                    seq=0,
                    ts=_now(),
                    iteration=self._iteration_base + self._iteration,
                    summary=f"{hidden} more {'step' if hidden == 1 else 'steps'} hidden",
                    member=member,
                    delegation_id=call_id,
                )
            )
        summary, result_ref = await observe_fields(message.content, call_id)
        await self._publish(
            ObserveEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                iteration=self._iteration_base + self._iteration,
                summary=summary,
                member=member,
                call_id=call_id,
                result_ref=result_ref,
                retrieval=retrieval_of(message),
            )
        )

    # -- CE1: a member's own steps ------------------------------------------------
    #
    # Reported by `MemberEventMiddleware` from inside the member, where the
    # lead's `updates` stream cannot see. Each carries the member's name and the
    # delegation it ran inside; `iteration` is the lead's, the turn that
    # delegated. None of them counts toward the turn budget — that is counted
    # from the lead's own `AIMessage`s in the harness loop.

    def remember_delegations(self, messages: list[Any]) -> None:
        """Crew step mode S4b: name the member behind each `task` call already
        on the thread. In step mode the step that made the call is not the
        step its result comes back in, so the emitter that closes the
        delegation (CW5) never saw it made."""
        for message in messages:
            if not isinstance(message, AIMessage):
                continue
            for call in message.tool_calls:
                call_id = call.get("id")
                if call.get("name") == _DELEGATE_TOOL and isinstance(call_id, str) and call_id:
                    member = str(call.get("args", {}).get("subagent_type", ""))
                    self._member_by_call.setdefault(call_id, member)

    def carry_member_events(self, delegation_id: str, shown: int, hidden: int) -> None:
        """S4b: a member stepping in its own child gets a new emitter each
        step. The CE2 cap counts the whole delegation, so its counts come in
        from the step before."""
        self._member_events[delegation_id] = shown + hidden
        if hidden:
            self._member_hidden[delegation_id] = hidden

    def member_events(self, delegation_id: str) -> tuple[int, int]:
        """S4b: (shown, held back) for a delegation, for its next step."""
        hidden = self._member_hidden.get(delegation_id, 0)
        return self._member_events.get(delegation_id, 0) - hidden, hidden

    async def close_member_delegation(self, delegation: Delegation) -> None:
        """S4b: in step mode the member's own last step says how many of its
        steps the cap held back (in process the lead's `task` result does,
        `on_tool_message`, but the lead's emitter never counted them)."""
        hidden = self._member_hidden.pop(delegation.delegation_id, 0)
        if not hidden:
            return
        await self._publish(
            ThinkEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                iteration=self._iteration_base + self._iteration,
                summary=f"{hidden} more {'step' if hidden == 1 else 'steps'} hidden",
                member=delegation.member,
                delegation_id=delegation.delegation_id,
            )
        )

    def _admit_member_event(self, delegation: Delegation | None, member: str) -> bool:
        # Before the cap: a member looping on a tool is still alive, and it is
        # the one most likely to be over it.
        self.progress.touch()
        key = delegation.delegation_id if delegation is not None else member
        count = self._member_events.get(key, 0) + 1
        self._member_events[key] = count
        if count <= MEMBER_EVENT_CAP:
            return True
        self._member_hidden[key] = self._member_hidden.get(key, 0) + 1
        return False

    async def on_member_think(self, member: str, summary: str) -> None:
        delegation = _delegation.get()
        if not summary or not self._admit_member_event(delegation, member):
            return
        await self._publish(
            ThinkEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                iteration=self._iteration_base + self._iteration,
                summary=_observe_summary(summary),
                member=member,
                delegation_id=delegation.delegation_id if delegation is not None else None,
            )
        )

    async def on_member_reflect(self, member: str, reflection: str) -> None:
        """C1: a member's `think_tool` call. Never hidden by the event cap and
        never counted toward it: a member deep in a loop is the one whose
        reflections matter most."""
        self.progress.touch()
        delegation = _delegation.get()
        await self._publish(
            ThinkEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                iteration=self._iteration_base + self._iteration,
                summary=_observe_summary(reflection or "reflected"),
                member=member,
                delegation_id=delegation.delegation_id if delegation is not None else None,
            )
        )

    async def on_member_act(
        self, member: str, tool: str, call_id: str | None, args: Any = None
    ) -> None:
        delegation = _delegation.get()
        if not self._admit_member_event(delegation, member):
            return
        await self._publish(
            ActEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                iteration=self._iteration_base + self._iteration,
                act_type="tool",
                target=tool,
                member=member,
                delegation_id=delegation.delegation_id if delegation is not None else None,
                call_id=call_id,
                arguments=act_arguments(args),
            )
        )

    async def on_member_observe(
        self,
        member: str,
        content: Any,
        call_id: str | None,
        retrieval: dict[str, Any] | None = None,
    ) -> None:
        delegation = _delegation.get()
        if not self._admit_member_event(delegation, member):
            return
        summary, result_ref = await observe_fields(content, call_id)
        await self._publish(
            ObserveEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                iteration=self._iteration_base + self._iteration,
                summary=summary,
                member=member,
                delegation_id=delegation.delegation_id if delegation is not None else None,
                call_id=call_id,
                result_ref=result_ref,
                retrieval=retrieval,
            )
        )

    async def on_citations(self, citations: list[dict[str, Any]]) -> None:
        """E2: the sources behind the final answer, after its tokens.

        5.7: without the passage `text`. The run stream reaches the public
        widget and `/v1` alike, and what a reader needs to see a source is its
        title, place and snippet. The whole passage stays on the result, where
        the groundedness check reads it (G3)."""
        public = [
            {key: value for key, value in citation.items() if key != "text"}
            for citation in citations
        ]
        await self._publish(CitationsEvent(run_id=self._run_id, seq=0, ts=_now(), citations=public))

    async def on_token_delta(self, delta: str) -> None:
        if not delta:
            return
        self._streamed_this_turn = True
        await self._publish_token(
            TokenEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                step_id=_CREW_STEP_ID,
                delta=delta,
            )
        )

    async def on_awaiting_human(
        self, *, kind: str, prompt: str, payload: dict[str, Any] | None
    ) -> None:
        await self._publish(
            AwaitingHumanEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                kind=kind,  # type: ignore[arg-type]
                prompt=prompt,
                payload=payload,
            )
        )

    async def on_llm_call(
        self,
        call: CapturedLlmCall,
        *,
        payload_ref: str | None,
        step_id: str = _CREW_STEP_ID,
        member: str | None = None,
    ) -> None:
        """OB-T2: one captured model call. Priced at the lead's rate like every
        other crew token (P4.9). Only reached when capture is on, so the event
        type never appears in a default-configured workspace.

        Conversation debugging T6a: a call made inside a delegation is that
        member's — the lead's `task` call in process, or a member's step in
        step mode both set it — so the trace can name it and find its model,
        and group it under its delegation."""
        delegation = current_delegation()
        if member is None:
            member = delegation.member if delegation is not None else None
        cost = Decimal(0)
        if self._rates is not None and (call.tokens_in or call.tokens_out):
            cost = step_cost_usd(
                call.tokens_in,
                call.tokens_out,
                input_per_1k=self._rates["input_per_1k"],
                output_per_1k=self._rates["output_per_1k"],
            )
        await self._publish(
            LlmCallEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                step_id=step_id,
                iteration=self._iteration_base + self._iteration,
                member=member,
                model=call.model,
                provider=call.provider,
                tokens_in=call.tokens_in,
                tokens_out=call.tokens_out,
                cost_usd=float(cost),
                duration_ms=call.duration_ms,
                payload_ref=payload_ref,
                # F-T6-2: so the trace draws it inside the delegation, beside
                # the member's tool calls.
                delegation_id=delegation.delegation_id if delegation is not None else None,
            )
        )

    async def on_guardrail(
        self,
        *,
        rule: str,
        action: str,
        detail: str | None,
        direction: Literal["in", "out"] | None = None,
    ) -> None:
        """P7.1 WS4: one guardrail decision from the crew middleware — the
        §17.4 `guardrail` event (inline badge on the affected step). A member
        shares the lead's guardrail middleware but runs inside its delegation,
        so the decision is stamped with the member it was made for."""
        delegation = current_delegation()
        await self._publish(
            GuardrailEvent(
                run_id=self._run_id,
                seq=0,
                ts=_now(),
                rule=rule,
                action=action,
                detail=detail,
                member=delegation.member if delegation else None,
                delegation_id=delegation.delegation_id if delegation else None,
                direction=direction,
            )
        )


def _reflection(call: Any) -> str:
    reflection = call.get("args", {}).get("reflection")
    return str(reflection) if reflection else "reflected"


def fresh_updates(chunk: Any, seen: set[str]) -> Any:
    """An `updates` chunk without the messages this segment has already seen,
    recording the rest as seen.

    Crew segment resilience A5: a node that rewrites the history —
    `PatchToolCallsMiddleware`, and summarization's compaction — emits
    `[RemoveMessage(REMOVE_ALL), *every message]`, so every old `AIMessage`
    came round again and was counted again: its tokens, a lead turn, and each
    `task` call as another delegation. `seen` starts as the checkpoint's ids.
    Only replies and tool results are filtered — what is counted and streamed;
    a message with no id cannot be matched, so it is kept."""
    if not isinstance(chunk, dict):
        return chunk
    fresh: dict[str, Any] = {}
    for node, payload in chunk.items():
        messages = payload.get("messages") if isinstance(payload, dict) else None
        if not isinstance(messages, list):
            fresh[node] = payload
            continue
        kept: list[Any] = []
        for message in messages:
            message_id = getattr(message, "id", None)
            if isinstance(message, AIMessage | ToolMessage) and message_id:
                if message_id in seen:
                    continue
                seen.add(message_id)
            kept.append(message)
        fresh[node] = {**payload, "messages": kept}
    return fresh


async def map_stream_chunk(
    emitter: CrewEventEmitter,
    chunk: Any,
    *,
    on_interrupt: Callable[[], Awaitable[None]] | None = None,
) -> bool:
    """Map one `astream` updates chunk. Returns True when interrupted."""
    update = chunk
    if not isinstance(update, dict):
        return False
    if "__interrupt__" in update:
        if on_interrupt is not None:
            await on_interrupt()
        return True

    for node_payload in update.values():
        if not isinstance(node_payload, dict):
            continue
        messages = node_payload.get("messages")
        if not isinstance(messages, list):
            continue
        for message in messages:
            if isinstance(message, AIMessage):
                await emitter.on_ai_message(message)
            elif isinstance(message, ToolMessage):
                await emitter.on_tool_message(message)
    return False
