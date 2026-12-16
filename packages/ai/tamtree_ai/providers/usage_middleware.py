"""Per-member usage capture: the only seam that can see a crew member's
model spend.

A member runs as a `SubAgentMiddleware` subagent (`harness.py`), which means
its graph executes **inside** the lead's `task` tool call. The lead is driven
with `astream(stream_mode="updates")`, under which a subagent's `AIMessage`s
never surface — `map_stream_chunk` only ever sees the lead's own messages and
the resulting `ToolMessage`. So member spend is not mis-attributed by the
stream; it is invisible to it, and no amount of work on the stream side can
recover it.

Model-call-wrapping middleware can, because it runs inside the member's own
agent. `MemberUsageMiddleware` is appended **last** to each member's middleware
list — innermost, closest to the model — so it counts every call the member
actually makes, including the second one a guardrail `regenerate` provokes
(both were paid for).

Two months of lost crew spend came down to nobody being able to tell "spent
nothing" from "lost the record", so this reports every call, `(0, 0)` included;
`CrewEventEmitter` keeps the call count next to the tokens and the harness
warns when they disagree.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from langchain.agents.middleware.types import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
)
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.outputs import LLMResult
from tamtree_kernel.pricing import step_cost_usd

from tamtree_ai.crew.events import usage_from_message

__all__ = [
    "COST_CAP_REPLY",
    "RESERVED_OUTPUT_TOKENS",
    "CostReservationMiddleware",
    "MemberUsageMiddleware",
    "SummaryMeter",
    "estimate_call_usd",
    "output_allowance",
]

ReportUsage = Callable[[str, int, int], Awaitable[None]]

#: What a member answers instead of calling its model once the run is
#: over its cost cap. It ends the member's loop, so the delegation returns and
#: the segment stops at the lead's next superstep rather than after however
#: long the member would otherwise have kept going.
COST_CAP_REPLY = "Stopped: this run reached its cost limit."


class MemberUsageMiddleware(AgentMiddleware[Any, Any, Any]):
    """One instance per member per segment: reports that member's token usage
    to the segment's emitter."""

    def __init__(
        self,
        *,
        member: str,
        report: ReportUsage,
        over_budget: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__()
        self._member = member
        self._report = report
        self._over_budget = over_budget

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        if self._over_budget is not None and self._over_budget():
            return ModelResponse(result=[AIMessage(content=COST_CAP_REPLY)])
        response = await handler(request)
        tokens_in = 0
        tokens_out = 0
        for message in response.result:
            if isinstance(message, AIMessage):
                delta_in, delta_out = usage_from_message(message)
                tokens_in += delta_in
                tokens_out += delta_out
        await self._report(self._member, tokens_in, tokens_out)
        return response


#: Crew step mode: the output a reservation allows for one call. Profiles
#: carry no output limit, so this is the allowance (estimate E-a).
RESERVED_OUTPUT_TOKENS = 4096

Reserve = Callable[[float], Awaitable[bool]]


def estimate_call_usd(
    request: ModelRequest,
    rates: dict[str, Any] | None,
    output_tokens: int = RESERVED_OUTPUT_TOKENS,
) -> float:
    """What one call may cost: the prompt's tokens (approximate) at the
    input rate, plus `output_tokens` at the output rate (crew economy: the
    agent's allowance, `output_allowance`; `RESERVED_OUTPUT_TOKENS` by
    default). An unpriced model reserves nothing, so the cap still holds for
    the spend recorded."""
    if rates is None:
        return 0.0
    messages = list(request.messages)
    if request.system_message is not None:
        messages.insert(0, request.system_message)
    return float(
        step_cost_usd(
            count_tokens_approximately(messages),
            output_tokens,
            input_per_1k=rates["input_per_1k"],
            output_per_1k=rates["output_per_1k"],
        )
    )


def output_allowance(profile_limit: Any, recorded: int | None) -> int:
    """Crew economy: what one call of an agent is held for. The model
    profile's own output limit (`params.max_tokens`) when it sets one — the
    call cannot write more. Otherwise what the run recorded for this agent
    (already x1.25, by the activity), never below `RESERVED_OUTPUT_TOKENS`;
    an agent's first call has no record and gets the floor."""
    if isinstance(profile_limit, int) and not isinstance(profile_limit, bool) and profile_limit > 0:
        return profile_limit
    return max(RESERVED_OUTPUT_TOKENS, recorded or 0)


class CostReservationMiddleware(AgentMiddleware[Any, Any, Any]):
    """Crew step mode: before each model call, reserve its estimate
    against the run's cost cap (`reserve`, the activity's atomic store call).
    A step's calls share one reservation, which grows with each: a guardrail
    `regenerate` is a second call of the same step. Refused, the call is not
    made: the agent reads `COST_CAP_REPLY`, and `refuse` stops the step as the
    cap does today (`over_cost_budget`). Innermost, beside the model."""

    def __init__(
        self,
        *,
        reserve: Reserve,
        rates: Callable[[], dict[str, Any] | None],
        refuse: Callable[[], None],
        output_tokens: int = RESERVED_OUTPUT_TOKENS,
    ) -> None:
        super().__init__()
        self._reserve = reserve
        self._rates = rates
        self._refuse = refuse
        self._output_tokens = output_tokens
        self._held = 0.0

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        if not await self.hold(estimate_call_usd(request, self._rates(), self._output_tokens)):
            return ModelResponse(result=[AIMessage(content=COST_CAP_REPLY)])
        return await handler(request)

    async def hold(self, usd: float) -> bool:
        """Add `usd` to the step's reservation. Refused, the step stops as at
        the cap. Crew economy: a summary call, made outside this wrap,
        holds its estimate here too (`SummaryMeter`)."""
        total = self._held + usd
        if not await self._reserve(total):
            self._refuse()
            return False
        self._held = total
        return True


class SummaryRefused(RuntimeError):
    """A summary call refused before it was made: the run is at its cost cap."""


class SummaryMeter(AsyncCallbackHandler):
    """Crew economy: meters and reserves an agent's summary calls.

    The summariser's model call is made inside the summarisation middleware's
    own wrap, so it never reaches the agent's `CostReservationMiddleware` or
    `MemberUsageMiddleware`, and its reply is not on the lead's stream. This
    handler sits on the summary model instead: it holds the call's estimate on
    the agent's reservation before the call, and reports what it spent after,
    under `name` (registered with the summary model's own rates).

    Refused, it raises, so no unreserved call is made. The middleware then
    keeps its dropped messages unsummarised ("Error generating summary"), and
    the agent's own call meets the same cap and answers `COST_CAP_REPLY`."""

    raise_error = True

    def __init__(
        self,
        *,
        name: str,
        report: ReportUsage,
        rates: Callable[[], dict[str, Any] | None],
        over_budget: Callable[[], bool],
        reservation: CostReservationMiddleware | None = None,
    ) -> None:
        super().__init__()
        self._name = name
        self._report = report
        self._rates = rates
        self._over_budget = over_budget
        self._reservation = reservation

    async def on_chat_model_start(
        self, serialized: dict[str, Any], messages: list[list[BaseMessage]], **kwargs: Any
    ) -> None:
        if self._over_budget():
            raise SummaryRefused(COST_CAP_REPLY)
        if self._reservation is None:
            return
        rates = self._rates()
        if rates is None:
            return  # an unpriced model reserves nothing (as `estimate_call_usd`)
        prompt = [message for batch in messages for message in batch]
        usd = float(
            step_cost_usd(
                count_tokens_approximately(prompt),
                RESERVED_OUTPUT_TOKENS,
                input_per_1k=rates["input_per_1k"],
                output_per_1k=rates["output_per_1k"],
            )
        )
        if not await self._reservation.hold(usd):
            raise SummaryRefused(COST_CAP_REPLY)

    async def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        tokens_in = tokens_out = 0
        for generations in response.generations:
            for generation in generations:
                message = getattr(generation, "message", None)
                if isinstance(message, AIMessage):
                    delta_in, delta_out = usage_from_message(message)
                    tokens_in += delta_in
                    tokens_out += delta_out
        await self._report(self._name, tokens_in, tokens_out)
