"""A crew segment's payloads and the usage rows it returns."""

import logging
import re
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from tamtree_kernel.pricing import catalog_rates, resolve_cost

from tamtree_ai.crew.events import (
    CrewEventEmitter,
)
from tamtree_ai.crew.seams import ProfileSource

_log = logging.getLogger(__name__)


class _SegmentRun(BaseModel):
    run_id: str
    flow_id: str
    flow_version: int
    workspace_id: str
    conversation_id: str
    # Dot-terminated prefix for a crew running as a pipeline node, so
    # `_initial_message` reads the trigger doc the crew node staged for it
    # rather than the parent pipeline's own. Empty for a top-level run.
    step_prefix: str = ""
    untrusted_channel: bool = False
    end_user_id: str | None = None  # Per-end-user memory
    simulate: bool = False  # Mock side-effecting tools, record calls
    start_turns: int = 0
    resume_value: str | dict[str, Any] | None = None
    # Chat midturn message: the message this turn answers, first segment
    # only. Crew segment resilience reuses it as the user message's id.
    input_message_id: str | None = None
    # Answer delivery: a retry run re-runs this message's failed turn. It
    # is the user message's id, so a message the failed turn already added is
    # not added again, and the graph resumes what that turn left unfinished.
    # Never claimed: the message was delivered to the failed run.
    retry_message_id: str | None = None
    # A Crew step's own `output_schema`, which wins over the crew's.
    output_schema: dict[str, Any] | None = None


class _UsageBase(BaseModel):
    """The engine's `UsageTotals`, as the segment input carries it."""

    tokens_in: int = 0
    tokens_out: int = 0
    total_cost_usd: Decimal = Decimal(0)


class _MemberStep(BaseModel):
    """Crew step mode: this segment is one step of a member, run by its
    `CrewMemberWorkflow` child on its own thread, named by the workflow under
    the conversation's (`<conversation>/m/<run>/<lead turn>/<call id>`), so a
    privacy erase of the conversation finds it."""

    name: str
    call_id: str  # the lead's `task` call: the delegation's id
    brief: str
    # The lead's turn that delegated. The member's events carry it as their
    # `iteration`, as they do in process.
    lead_turn: int = 0
    # The delegation's event cap, carried from step to step (the
    # emitter is new each step). Shown, then held back.
    events_shown: int = 0
    events_hidden: int = 0
    # Crew economy: the delegation's last allowed step (answer now).
    last_step: bool = False

    @property
    def scope(self) -> str:
        """What keys this delegation's tools and usage rows. Some providers
        number call ids per reply, so a call id alone repeats from turn to
        turn; the lead's turn with it does not, within a run."""
        return f"m:{self.lead_turn}:{self.call_id}:"


class _SegmentInput(BaseModel):
    run: _SegmentRun
    thread_id: str
    # A plain reply for `input` interrupts; a decision dict
    # ({"decision", "message"?, "args"?}) for `approval` gates.
    resume_value: str | dict[str, Any] | None = None
    turn_budget: int
    segment_seq: int = 0  # deterministic usage-step key
    capture_prompts: bool = False  # Opt-in prompt/response capture
    # What this segment may spend before the run's cost cap; None = no cap.
    cost_budget_usd: float | None = None
    # Answer delivery: the run's recorded spend before this attempt.
    usage_base: _UsageBase | None = None
    # Crew economy: set by the activity when the step reserves.
    output_allowance: int | None = None
    # Crew step mode: set when the segment is a member's step.
    member: _MemberStep | None = None


async def _crew_rates(models: ProfileSource, provider: str, model: str) -> dict[str, Any] | None:
    """Answer delivery: the rates a crew call prices at, on the ladder a
    pipeline step's cost walks (`resolve_cost`): the price book, then exactly
    zero for a provider that never bills, then LiteLLM's catalog. None is
    **unpriced** — the evidence run's model priced at `$0`, read as free, and
    its cost cap could never trip. `source` labels the usage rows."""
    listed = await models.resolve_pricing(provider, model)
    if listed is not None:
        return {**listed, "source": listed.get("source") or "listed"}
    _, source = resolve_cost(tokens_in=1, tokens_out=1, provider=provider, model=model)
    if source == "free":
        return {"input_per_1k": Decimal(0), "output_per_1k": Decimal(0), "source": "free"}
    catalog = catalog_rates(provider, model)
    if catalog is not None:
        per_token_in, per_token_out = catalog
        return {
            "input_per_1k": per_token_in * 1000,
            "output_per_1k": per_token_out * 1000,
            "source": "catalog",
        }
    return None


async def _warn_unenforced_cap(
    emitter: CrewEventEmitter, lead_profile: dict[str, Any] | None, rates: dict[str, Any] | None
) -> None:
    """A cost cap over a model with no price spends without limit, so
    say so once per run — beside the moderation line, and without failing
    the run: the author may want the crew whatever it costs."""
    unpriced: list[str] = []
    if lead_profile is not None and rates is None:
        unpriced.append(f"{lead_profile['provider']}/{lead_profile['model']}")
    for usage in emitter.member_usage:
        name = f"{usage.provider}/{usage.model}"
        if usage.rates is None and usage.provider and name not in unpriced:
            unpriced.append(name)
    if unpriced:
        await emitter.on_guardrail(
            rule="cost limit", action="not enforced", detail=f"no price for {', '.join(unpriced)}"
        )


def _priced(rates: dict[str, Any] | None, cost: Decimal) -> dict[str, Any]:
    """A usage row's cost columns: unpriced is a NULL cost, never a zero."""
    if rates is None:
        return {"cost_usd": None, "cost_source": "unpriced"}
    return {"cost_usd": str(cost), "cost_source": str(rates.get("source") or "listed")}


def _capture_key(seg: "_SegmentInput", kind: str, name: str) -> str:
    """Where a captured model call (`llm`) or a cut tool result (`tools`)
    lives, under the run's prefix. A member's step shares its
    `segment_seq` with the lead's segment and counts its calls from 0, so
    without the delegation's scope its bodies landed on the lead's keys and
    overwrote them. Deterministic, so an
    activity retry still overwrites rather than orphans."""
    scope = re.sub(r"[^A-Za-z0-9_-]", "_", _usage_scope(seg))
    run = seg.run
    return f"ws/{run.workspace_id}/runs/{run.run_id}/{kind}/{scope}{seg.segment_seq}-{name}.json"


def _usage_scope(seg: "_SegmentInput") -> str:
    """A member's step counts its own steps, so its usage keys carry its
    delegation (`m:<lead turn>:<call id>:`) and never meet the lead's or
    another's."""
    return seg.member.scope if seg.member is not None else ""


def _usage_steps(
    run: _SegmentRun,
    seg: _SegmentInput,
    emitter: CrewEventEmitter,
    lead_profile: dict[str, Any] | None,
    *,
    warn: bool,
) -> list[dict[str, Any]]:
    """The segment's usage rows so far: the lead's, then one per member that
    ran. Built on return (`warn=True`), and on every heartbeat as its details
    (crew segment resilience), so an attempt that dies still has its spend
    recorded — by the next attempt, or by the workflow."""
    steps: list[dict[str, Any]] = []
    if emitter.model_calls:
        # The segment's spend as one usage step — keyed by the
        # workflow's deterministic `segment_seq` so at-least-once retries
        # upsert (and ledger) exactly once per segment.
        #
        # Gated on *calls made*, not tokens counted. The old gate was
        # `if emitter.tokens_in or emitter.tokens_out`, which made a usage
        # bug indistinguishable from a segment that did no work: when
        # `usage_from_message` was reading a TypedDict with `getattr` and
        # returning `(0, 0)` for everything, this branch simply never ran
        # and two months of crew spend left no trace anywhere to notice.
        # A segment that called a model and counted nothing is now recorded
        # with zero tokens and shouted about, so the next occurrence shows
        # up in a day rather than a quarter.
        if warn and not (emitter.tokens_in or emitter.tokens_out):
            _log.warning(
                "crew segment %s made %d model call(s) but reported no tokens "
                "(provider=%s model=%s) — usage capture is broken for this provider; "
                "the run's cost will read as zero",
                seg.segment_seq,
                emitter.model_calls,
                lead_profile["provider"] if lead_profile else "?",
                lead_profile["model"] if lead_profile else "?",
            )
        steps.append(
            {
                "run_id": run.run_id,
                "workspace_id": run.workspace_id,
                "node_id": f"crew-usage:{_usage_scope(seg)}{seg.segment_seq}",
                "node_type": "crew.usage",
                "step_index": seg.segment_seq,
                "status": "succeeded",
                "tokens_in": emitter.tokens_in,
                "tokens_out": emitter.tokens_out,
                **_priced(emitter.rates, emitter.cost_usd),
                "provider": str(lead_profile["provider"]) if lead_profile else "",
                "model": str(lead_profile["model"]) if lead_profile else "",
            }
        )
    # One more usage row per member that actually ran, keyed
    # `crew-usage:{segment_seq}:{member}` — deterministic per segment, so
    # an at-least-once activity retry upserts (and ledgers) each member
    # exactly once, and distinct from the lead's key, so the two never
    # collide. The rows do not overlap: `emitter.tokens_*` above is the
    # lead's own spend, and a member's messages never reach the stream it
    # is built from, so a rollup may sum lead and members freely.
    #
    # Per member, not per delegation, on purpose. A replayed segment may
    # delegate a different number of times — per-call keys would either
    # duplicate spend or lose it, and the ledger has no way to tell which.
    for usage in emitter.member_usage:
        if not usage.model_calls:
            continue  # a member the lead never called costs nothing
        if warn and not (usage.tokens_in or usage.tokens_out):
            _log.warning(
                "crew member %r in segment %s made %d model call(s) but reported no "
                "tokens (provider=%s model=%s) — usage capture is broken for this "
                "provider; the member's spend will read as zero",
                usage.member,
                seg.segment_seq,
                usage.model_calls,
                usage.provider or "?",
                usage.model or "?",
            )
        steps.append(
            {
                "run_id": run.run_id,
                "workspace_id": run.workspace_id,
                "node_id": f"crew-usage:{_usage_scope(seg)}{seg.segment_seq}:{usage.member}",
                "node_type": "crew.usage",
                "step_index": seg.segment_seq,
                "status": "succeeded",
                "tokens_in": usage.tokens_in,
                "tokens_out": usage.tokens_out,
                **_priced(usage.rates, usage.cost_usd),
                "provider": usage.provider,
                "model": usage.model,
            }
        )
    return steps
