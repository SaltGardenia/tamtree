"""Harness composition — the ONE seam that builds the deepagents
middleware stack from crew config, and the `run_crew_segment` body behind
the engine's `SegmentRunner` dict seam.

Adopted: todo-list middleware, filesystem middleware over
`ObjectStoreBackend`, summarization middleware, subagent middleware with
crew members as **named** subagents (`delegate_to_agent` = the harness
`task` tool constrained to that list; ad-hoc general-purpose subagents are
off unless the crew opts in), HiL middleware (side-effecting tool
approval) plus a `request_human_input` interrupt tool. Built here: model
access through the `providers.py` adapter only, tool execution through
`ToolRuntime` shims (idempotency key `"{run_id}:{turn}:{tool_call_id}"`),
durability through `TenantCheckpointer` (checkpoint per superstep,
so a retried segment resumes instead of re-spending).

Crew members are full configured subagents: each carries its own
`tools` and `skills`, materialized through the same `ToolRuntime`/`SkillStore`
seams as the lead, and a member's side-effecting tool parks on the same
approval gate on an untrusted channel. Members are **depth-1**: they receive
no `SubAgentMiddleware`, so a member cannot itself delegate (deeper
composition goes through crew-as-node / pipeline-as-tool, `MAX_NESTING_DEPTH`).

Fan-out (verified): when the lead emits several `task` calls in
one turn, LangGraph's ToolNode runs them **concurrently** (overlapping
wall-clock). A member or tool that raises is answered with an error result
for the lead (`tool_failures.ToolFailureMiddleware`), so
its siblings finish instead of being cancelled with the segment. A cancel or
a worker going away still ends the segment, which then retries under the
 exactly-once contract, and a member that was mid-run resumes from its
own checkpoints.

Member attribution + spend: the segment streams with
`stream_mode="updates"` (interrupt-safe), under which a subagent runs entirely
inside the `tools` node and its **internal** messages never surface to the
parent stream. What the stream itself attributes: the delegation (`act` with
`act_type="delegate"`, `target=member`) and the member's **returned result**
(the `task` ToolMessage → an `observe` stamped with `member`).

A member's own steps stream live, without `subgraphs=True` (which would
rewrite this interrupt/budget/exactly-once loop): `MemberEventMiddleware`
(`member_events.py`) sits outermost in each member's stack and reports its
think / act / observe, stamped with `member` and the `delegation_id` of the
lead's `task` call, which `DelegationScopeMiddleware` in the lead's stack
scopes. They never count as turns. A member's token deltas are dropped rather
than streamed unattributed as the lead's.

Member **spend**, however, is metered separately, and not through the stream:
`MemberUsageMiddleware` (`usage_middleware.py`) sits innermost in each
member's own middleware stack, so it wraps the member's model call from inside
the subagent where the stream cannot reach. Each member that ran returns its
own `crew.usage` step, keyed `crew-usage:{segment_seq}:{member}` and priced at
that member's own profile; the lead's `crew-usage:{segment_seq}` row carries
the lead's spend alone. The two sets are disjoint and may be summed. Before
 a crew's member tokens were not mis-attributed — they were lost.

Nothing outside `packages/ai` imports deepagents/langchain (rule 3);
the engine reaches this through `RuntimeContext.crew`. The LangGraph
stream -> `RunEvent` adapter lands at.

This module holds `CrewSegmentRunner` and `run_segment`. The runner's
other parts are classes it inherits: `base._RunnerBase` (its state and
shared reads), `memory._MemoryRunner`, `graph._GraphRunner` (the stacks
described above) and `interrupts._Interrupts`. The crew's config, seams,
tool shims, citations and segment payloads have modules of their own.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from tamtree_kernel import PluginRegistry
from tamtree_kernel.contract import answer_text
from tamtree_kernel.errors import TamtreeRunError
from tamtree_plugin_sdk.items import BinaryRef
from tamtree_plugin_sdk.tools import ToolRuntime

from tamtree_ai.crew.citations import _TurnClock
from tamtree_ai.crew.config import CrewConfig, MemberConfig, crew_config_from_flow
from tamtree_ai.crew.delegate import delegate_call_view
from tamtree_ai.crew.events import (
    CrewEventEmitter,
    Delegation,
    EventSink,
    fresh_updates,
    map_stream_chunk,
    reset_activity_hook,
    reset_capture_sink,
    reset_delegation,
    reset_provider_retries,
    reset_result_writer,
    reset_token_sink,
    set_activity_hook,
    set_capture_sink,
    set_delegation,
    set_provider_retries,
    set_result_writer,
    set_token_sink,
)
from tamtree_ai.crew.fsbackend import ObjectStoreBackend, crew_fs_key, crew_member_fs_key
from tamtree_ai.crew.graph import _GraphRunner
from tamtree_ai.crew.interrupts import (
    _MODEL_NODE,
    _has_message,
    _interrupt_only,
    _Interrupts,
    _is_chat_turn,
    tool_call_view,
)
from tamtree_ai.crew.progress import heartbeating
from tamtree_ai.crew.runtime_tools import (
    _drop_unavailable_builtins,
    request_human_input,
    run_pipeline,
    runtime_tool,
)
from tamtree_ai.crew.seams import (
    AgentSource,
    FlowSource,
    GuardrailSource,
    ObjectStore,
    ProfileSource,
    SkillStore,
    ThreadStore,
)
from tamtree_ai.crew.segment import _crew_rates, _SegmentInput, _usage_steps, _warn_unenforced_cap
from tamtree_ai.providers.chat_model import get_chat_model
from tamtree_ai.providers.models import ModelProfile
from tamtree_ai.providers.rate_limits import (
    ProviderLimiter,
    reset_provider_limiter,
    set_provider_limiter,
)
from tamtree_ai.providers.usage_middleware import (
    CostReservationMiddleware,
    Reserve,
    output_allowance,
)
from tamtree_ai.retrieval.structured_answer import (
    output_schema,
    structured_answer,
)
from tamtree_ai.tools.code_run import (
    code_run_view,
)
from tamtree_ai.tools.runtime import SimulatedToolRuntime
from tamtree_ai.tools.untrusted import (
    UntrustedLedger,
)

__all__ = [
    "CrewConfig",
    "CrewSegmentRunner",
    "GuardrailSource",
    "MemberConfig",
    "crew_config_from_flow",
    "request_human_input",
    "run_pipeline",
    "runtime_tool",
]


_log = logging.getLogger(__name__)


def _delegation_step_ids(delegations: list[tuple[int, str]]) -> list[tuple[str, int]]:
    """`delegate:{turn}:{member}` per hand-off, keyed by the run's turn so a
    later segment never reuses an earlier one's id (`run_steps` keeps one row
    per id, so a reused id overwrote the earlier trace row). The same member
    handed two tasks in one turn gets `-2`, `-3`… on the later ones."""
    seen: dict[str, int] = {}
    ids: list[tuple[str, int]] = []
    for turn, member in delegations:
        base = f"delegate:{turn}:{member}"
        seen[base] = seen.get(base, 0) + 1
        ids.append((base if seen[base] == 1 else f"{base}-{seen[base]}", turn))
    return ids


# -- the runner ---------------------------------------------------------------


@dataclass
class _Streamed:
    """What streaming a segment's graph found on the way."""

    turns_used: int = 0
    delegations: list[tuple[int, str]] = field(default_factory=list)  # (the run's turn, member)
    interrupted: bool = False
    cost_capped: bool = False
    pending_interrupt: tuple[str, str, dict[str, Any] | None] | None = None
    # Crew step mode: the segment stopped at the breakpoint before the
    # lead's next model call. A step boundary, not a wait.
    at_step_boundary: bool = False


class CrewSegmentRunner(_GraphRunner, _Interrupts):
    """`RuntimeContext.crew` implementation: one call = one segment on
    the deepagents harness, checkpointed per superstep under the
    tenant-derived thread key."""

    def __init__(
        self,
        *,
        registry: PluginRegistry,
        flows: FlowSource,
        models: ProfileSource,
        object_store: ObjectStore,
        threads: ThreadStore,
        tool_runtime: ToolRuntime | None = None,
        model_factory: Callable[[dict[str, Any]], BaseChatModel] | None = None,
        events: EventSink | None = None,
        skills: SkillStore | None = None,
        agents: AgentSource | None = None,
        guardrails: GuardrailSource | None = None,
        provider_limiter: ProviderLimiter | None = None,
        provider_rpm: int | None = None,
    ) -> None:
        self._registry = registry
        # H-5b: the shared per-provider-key limit, for step-mode calls only.
        self._provider_limiter = provider_limiter
        self._provider_rpm = provider_rpm
        self._flows = flows
        self._models = models
        self._store = object_store
        self._threads = threads
        self._tool_runtime = tool_runtime
        self._events = events
        self._skills = skills
        self._agents = agents
        self._guardrails = guardrails
        self._model_factory = model_factory or (
            lambda profile: get_chat_model(ModelProfile.model_validate(profile))
        )

    # -- Per-end-user memory ----------------------------------------

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: Reserve | None = None,
    ) -> dict[str, Any]:
        """One crew segment. `reserve` (crew step mode): the activity's
        atomic hold on the run's cost cap, asked before every model call with
        that step's estimate so far; given only in step mode with a cap."""
        seg = _SegmentInput.model_validate(segment)
        run = seg.run
        definition = await self._definition(run)
        config = await crew_config_from_flow(
            definition, self._registry, agents=self._agents, workspace_id=run.workspace_id
        )

        member_step = seg.member  # A member's step in its own child workflow
        files = await self._segment_files(seg)
        backend = files[1]
        # Phase H: the run's turn count at this segment, not at this
        # workflow generation. `start_turns` moves only on Continue-As-New, so
        # every segment between restarted the clock: the idempotency key
        # and the delegation step ids repeated across segments.
        first_turn = max(seg.segment_seq, run.start_turns)
        clock = _TurnClock(first_turn)
        # Refs for any binary a tool wrote this segment, shared across
        # the lead and every member (like `clock`); attached to the crew's
        # final-answer output so a downstream Save Asset can persist them.
        binary_sink: dict[str, BinaryRef] = {}
        # Everything in the segment prices at the lead profile's rate —
        # the primary (first) candidate of the lead's route. A cascade
        # that fails over to a cheaper/pricier profile mid-segment is a flat
        # approximation in v1, same class as the existing single-rate estimate.
        lead_route = await self._models.resolve_route(
            run.workspace_id, tier=config.model_tier, profile_name=config.model_profile
        )
        lead_profile = lead_route[0] if lead_route else None
        rates = None
        if lead_profile is not None:
            rates = await _crew_rates(
                self._models, str(lead_profile["provider"]), str(lead_profile["model"])
            )
        # The emitter exists before the graph: the guardrail middleware
        # publishes its decisions through it.
        emitter = self._segment_emitter(seg, first_turn, rates)
        # Simulate mode: wrap the runtime so side-effecting tools return
        # mocks (never real effects) and every call is recorded for the
        # eval assertions.
        recorder: SimulatedToolRuntime | None = None
        tool_runtime = self._tool_runtime
        if run.simulate:
            recorder = SimulatedToolRuntime(inner=tool_runtime)
            tool_runtime = recorder
        await _drop_unavailable_builtins(config, tool_runtime, run.workspace_id)
        reservation = await self._reservation(seg, config, emitter, lead_profile, reserve)
        graph, ledger = await self._segment_graph(
            seg, config, backend, clock, emitter, tool_runtime, binary_sink, reservation
        )
        if seg.cost_budget_usd is not None and seg.segment_seq == 0 and member_step is None:
            await _warn_unenforced_cap(emitter, lead_profile, rates)
        thread_cfg = self._threads.config_for(run.workspace_id, seg.thread_id)

        state = await graph.aget_state(thread_cfg)
        # The passages earlier steps numbered, so this step's answer can
        # cite them and its own searches number on from them.
        clock.citations.seed((getattr(state, "values", None) or {}).get("messages", []))
        if member_step is None:
            # The delegations this step may close were made in an earlier one.
            emitter.remember_delegations((getattr(state, "values", None) or {}).get("messages", []))
        input_ = await self._segment_input(seg, state)

        # A member's step runs inside its delegation, as it does inside
        # the lead's `task` call in process: its tokens are not the lead's
        # answer, and its events and guardrail decisions name the delegation.
        delegation = (
            Delegation(member_step.call_id, member_step.name) if member_step is not None else None
        )

        def beat() -> None:
            # Every beat carries the usage so far. Temporal keeps the last
            # details across attempts, so an attempt that dies without
            # returning still has its spend recorded (`run_crew_segment`).
            heartbeat({"usage_steps": _usage_steps(run, seg, emitter, lead_profile, warn=False)})

        streamed = await self._stream_segment(
            seg, graph, thread_cfg, input_, state, emitter, clock, files, delegation, beat, recorder
        )
        await self._save_files(*files)
        if recorder is not None and recorder.calls:
            await self._persist_tool_calls(run, recorder)

        state = await graph.aget_state(thread_cfg)
        result: dict[str, Any] = {"turns_used": streamed.turns_used}
        result |= await self._segment_outcome(seg, config, state, emitter, clock, streamed)
        if delegation is not None:
            result |= await self._member_outcome(result, state, emitter, delegation, ledger)
        if binary_sink:
            # Refs only. Attach on EVERY segment kind — a
            # segment that produced binary then parked (awaiting_human,
            # pipeline_call) or hit the turn budget must still surface its
            # refs. The workflow accumulates them across segments so the crew
            # node's output item carries the full set (a downstream Save Asset
            # then persists the bytes).
            result["binary"] = {
                name: ref.model_dump(mode="json") for name, ref in binary_sink.items()
            }
        result["steps"] = [
            {
                "run_id": run.run_id,
                "workspace_id": run.workspace_id,
                "node_id": node_id,
                "node_type": "crew.delegate",
                "step_index": turn,
                "status": "succeeded",
            }
            for node_id, turn in _delegation_step_ids(streamed.delegations)
        ]
        result["steps"].extend(_usage_steps(run, seg, emitter, lead_profile, warn=True))
        await self._prune_thread(thread_cfg)
        return result

    async def _stream_segment(
        self,
        seg: _SegmentInput,
        graph: Any,
        thread_cfg: dict[str, Any],
        input_: Any,
        state: Any,
        emitter: CrewEventEmitter,
        clock: _TurnClock,
        files: tuple[str, ObjectStoreBackend],
        delegation: Delegation | None,
        beat: Callable[[], None],
        recorder: SimulatedToolRuntime | None = None,
    ) -> _Streamed:
        """Streams the graph from `input_` to where the segment stops,
        beating as it goes, and returns what it found on the way."""
        streamed = _Streamed()

        async def _emit_interrupt() -> None:
            if streamed.pending_interrupt is not None:
                return  # several calls interrupted in one step: asked once
            state_now = await graph.aget_state(thread_cfg)
            pending = self._pending_interrupt(state_now)
            if pending is None:
                streamed.at_step_boundary = True
                return
            if pending is None or self._is_tool_call(pending):
                # A pipeline-as-tool or `code_run` call is not a human wait —
                # no awaiting_human event; the workflow drives it.
                return
            streamed.pending_interrupt = self._interrupt_view(pending)
            human_kind, prompt, pending_tool = streamed.pending_interrupt
            await emitter.on_awaiting_human(kind=human_kind, prompt=prompt, payload=pending_tool)

        # What the thread already held, so a node that re-emits the history
        # cannot count it again (`fresh_updates`).
        seen: set[str] = {
            message.id
            for message in (getattr(state, "values", None) or {}).get("messages", [])
            if getattr(message, "id", None)
        }
        # Crew step mode: one model call per step. The graph stops at a
        # breakpoint before the lead's model node, so a step is one call plus
        # the tools it made (parked ones park). Resuming from the
        # breakpoint passes it; a segment that starts on a new message or a
        # resume reaches it before any call, and goes on once (below).
        interrupt_before = [_MODEL_NODE]
        if _MODEL_NODE not in graph.nodes:
            raise TamtreeRunError.of(
                "platform.unexpected", f"step mode needs the lead's {_MODEL_NODE!r} node"
            )
        reset_context = self._segment_context(seg, emitter, delegation)

        # Crew segment resilience: the per-superstep beat below is not
        # enough on its own — a parallel delegation is one superstep, as long
        # as its slowest member — so a ticker beats while anything moves, and
        # fails the segment itself when nothing does (`progress.py`).
        steps = self._stream_steps(
            graph,
            input_,
            thread_cfg,
            interrupt_before,
            lambda: streamed.at_step_boundary and streamed.turns_used == 0,
        )
        async with heartbeating(beat, emitter.progress):
            try:
                async for chunk in steps:
                    update = fresh_updates(chunk, seen)
                    streamed.at_step_boundary = False
                    if seg.member is None:
                        stopped = await map_stream_chunk(
                            emitter, update, on_interrupt=_emit_interrupt
                        )
                    else:
                        # A member's steps, spend and result are reported
                        # by its own middleware, as in process. The
                        # lead's mapping would count them as the lead's.
                        stopped = await _interrupt_only(update, _emit_interrupt)
                    # Per superstep, once the chunk is counted: the SDK
                    # sends the first beat at once and throttles the rest (to
                    # 60 s here), so the first must already carry the spend.
                    beat()
                    if stopped and streamed.at_step_boundary:
                        continue  # `_stream_steps` decides whether to go on
                    if stopped:
                        # Read on to the end of the superstep. LangGraph
                        # reports each task's interrupt as it happens, so
                        # breaking at the first one closed the stream and
                        # cancelled a parallel call still on its way to its
                        # own interrupt; it re-ran a step later, after its
                        # siblings, instead of beside them.
                        streamed.interrupted = True
                        continue
                    streamed.turns_used += _count_turns(
                        update,
                        clock,
                        streamed.delegations,
                        # Simulate mode: the lead's hand-offs are what a
                        # routing eval checks (a member's step has none).
                        recorder if seg.member is None else None,
                        seg.run.run_id,
                    )
                    await self._save_files(*files)
                    if emitter.over_cost_budget:
                        # Stop at this superstep. Members stopped calling
                        # their models the moment the cap was crossed; this ends
                        # the lead's loop too. The usage rows below still record
                        # everything that was spent.
                        streamed.cost_capped = True
                        break
            finally:
                # The freshest totals: an attempt that fails records these.
                beat()
                reset_context()
                # Closes the graph stream now, not when the generator is
                # collected (see `_stream_steps`).
                await steps.aclose()

        return streamed

    async def _segment_files(self, seg: _SegmentInput) -> tuple[str, ObjectStoreBackend]:
        """The key of the files the segment works on, and those files."""
        run, member_step = seg.run, seg.member
        # Crew economy: a member's step reads and writes only its own doc.
        # Members run at once and a doc is written back whole, so a shared one
        # would keep only the last writer's files.
        fs_key = (
            crew_member_fs_key(
                run.workspace_id, run.run_id, member_step.lead_turn, member_step.call_id
            )
            if member_step is not None
            else crew_fs_key(run.workspace_id, run.run_id)
        )
        return fs_key, ObjectStoreBackend(await self._store.get_json(fs_key) or {})

    async def _save_files(self, fs_key: str, backend: ObjectStoreBackend) -> None:
        if backend.dirty:
            await self._store.put_json(fs_key, backend.files)
            backend.dirty = False

    def _segment_emitter(
        self, seg: _SegmentInput, first_turn: int, rates: dict[str, Any] | None
    ) -> CrewEventEmitter:
        run, member_step = seg.run, seg.member
        emitter = CrewEventEmitter(
            run_id=run.run_id,
            workspace_id=run.workspace_id,
            sink=self._events,
            rates=rates,
            cost_budget_usd=(
                Decimal(str(seg.cost_budget_usd)) if seg.cost_budget_usd is not None else None
            ),
            usage_base=(
                (seg.usage_base.tokens_in, seg.usage_base.tokens_out, seg.usage_base.total_cost_usd)
                if seg.usage_base is not None
                else None
            ),
            iteration_base=member_step.lead_turn if member_step is not None else first_turn,
        )
        if member_step is not None:
            emitter.carry_member_events(
                member_step.call_id, member_step.events_shown, member_step.events_hidden
            )
        return emitter

    async def _reservation(
        self,
        seg: _SegmentInput,
        config: CrewConfig,
        emitter: CrewEventEmitter,
        lead_profile: dict[str, Any] | None,
        reserve: Reserve | None,
    ) -> CostReservationMiddleware | None:
        if reserve is None:
            return None
        member_step = seg.member
        return CostReservationMiddleware(
            reserve=reserve,
            rates=lambda: emitter.rates_for(member_step.name if member_step else None),
            refuse=emitter.refuse_cost,
            output_tokens=output_allowance(
                (await self._agent_profile(seg.run.workspace_id, config, member_step, lead_profile))
                .get("params", {})
                .get("max_tokens"),
                seg.output_allowance,
            ),
        )

    async def _segment_graph(
        self,
        seg: _SegmentInput,
        config: CrewConfig,
        backend: ObjectStoreBackend,
        clock: _TurnClock,
        emitter: CrewEventEmitter,
        tool_runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef],
        reservation: CostReservationMiddleware | None,
    ) -> tuple[Any, UntrustedLedger | None]:
        """The graph the segment streams: the member's own, or the lead's
        crew. Only a member's comes with the ledger it reports back on."""
        run, member_step = seg.run, seg.member
        if member_step is not None:
            return await self._member_graph(
                config,
                run,
                member_step,
                clock,
                emitter,
                tool_runtime,
                binary_sink,
                reservation,
                backend,
            )
        recall_query = await self._current_user_message(seg, run)
        graph = await self._build_graph(
            config,
            run,
            backend,
            clock,
            recall_query,
            emitter,
            tool_runtime,
            binary_sink,
            reservation,
        )
        return graph, None

    async def _segment_input(self, seg: _SegmentInput, state: Any) -> Any:
        """What the graph is streamed with: a resume, a new message, a
        member's brief, or `None` to go on from the checkpoint."""
        run, member_step = seg.run, seg.member
        waiting = self._pending_interrupts(state)
        pending = self._parked(waiting)
        if pending is not None and self._abandoned(waiting, seg.resume_value):
            # The message goes in as a new one (or, on a retry, is found
            # already there) and the calls are answered as interrupted.
            pending = None
        has_checkpoint = bool(getattr(state, "values", None))
        # Crew segment resilience: the segment's user message carries an id
        # that is the same on every attempt, so a retry can tell that its
        # message already went in and resume from the checkpoint instead.
        # Appending it again made `PatchToolCallsMiddleware` cancel every
        # delegation the dead attempt had in flight — finished ones included.
        message_id = (
            run.input_message_id or run.retry_message_id or f"{run.run_id}:{seg.segment_seq}"
        )
        if pending is not None:
            # Resume = `Command(resume=value)` against the same thread;
            # timeout defaults arrive here exactly like a human reply.
            return self._resume_for(waiting, pending, seg.resume_value)
        if member_step is not None:
            # A member's thread opens on its brief, once. Its id is the
            # delegation's, so a retried first step finds it already there.
            # After that a step only goes on from the checkpoint.
            return (
                None
                if has_checkpoint
                else {
                    "messages": [
                        {
                            "role": "user",
                            "content": member_step.brief,
                            "id": f"{member_step.call_id}:brief",
                        }
                    ]
                }
            )
        if not has_checkpoint:
            return await self._opening_input(seg, message_id)
        if seg.resume_value is not None and not _is_chat_turn(seg.resume_value):
            # A retried step whose resume already went in: what it answered is
            # checkpointed and nothing waits. Its value is the workflow's (the
            # parked calls' answers, a pipeline's or `code_run`'s outcome, a
            # decision), never a message, so it goes on from the checkpoint.
            return None
        if seg.resume_value is not None and _has_message(state, message_id):
            # A retry: an earlier attempt already added this segment's message.
            # `None` re-runs only what the checkpoint left pending — the `task`
            # calls that had not returned; those that had are pending writes.
            return None
        if seg.resume_value is not None:
            attachments = self._resume_attachments(seg.resume_value)
            content_text = (
                seg.resume_value
                if isinstance(seg.resume_value, str)
                else str(seg.resume_value.get("message", ""))
            )
            return {
                "messages": [
                    {
                        "role": "user",
                        "content": await self._user_content(content_text, attachments),
                        "id": message_id,
                    }
                ]
            }
        return None  # continue from the last checkpoint (turn-budget rollover)

    async def _opening_input(self, seg: _SegmentInput, message_id: str) -> dict[str, Any]:
        """A new thread's first message, after any turns its case replays."""
        run = seg.run
        attachments = self._resume_attachments(seg.resume_value)
        if isinstance(seg.resume_value, str):
            opener = seg.resume_value
        elif isinstance(seg.resume_value, dict):
            opener = str(seg.resume_value.get("message") or "")
        else:
            opener = ""
        # An image-only turn keeps an empty opener (just the image blocks);
        # a truly empty non-chat opener still falls back to the trigger doc.
        from_trigger = not opener and not attachments
        text_ = opener or ("" if attachments else await self._initial_message(run))
        # A case saved from a later turn
        # replays the turns before it, from the trigger doc, ahead of
        # its message.
        history = await self._trigger_history(run) if from_trigger else []
        return {
            "messages": [
                *(
                    {
                        "role": turn["role"],
                        "content": turn["content"],
                        "id": f"{message_id}:h{i}",
                    }
                    for i, turn in enumerate(history)
                ),
                {
                    "role": "user",
                    "content": await self._user_content(text_, attachments),
                    "id": message_id,
                },
            ]
        }

    def _segment_context(
        self, seg: _SegmentInput, emitter: CrewEventEmitter, delegation: Delegation | None
    ) -> Callable[[], None]:
        """Sets what the segment's model and tool calls read from context,
        and returns what resets it."""
        token_token = set_token_sink(emitter.on_token_delta)
        delegation_token = set_delegation(delegation) if delegation is not None else None
        # Answer delivery: every frame a lead or member call streams stamps
        # progress, so a long silent-looking call is not taken for a hang.
        activity_token = set_activity_hook(emitter.progress.touch)
        # A step makes one try: its retry is the activity's, so the provider
        # limiter (H-5b) sees every call.
        retries_token = set_provider_retries(0)
        limiter_token = set_provider_limiter(self._provider_limiter, rpm=self._provider_rpm)
        capture_token = (
            set_capture_sink(self._capture_sink(seg, emitter)) if seg.capture_prompts else None
        )
        result_token = set_result_writer(self._result_writer(seg)) if seg.capture_prompts else None

        def reset() -> None:
            reset_token_sink(token_token)
            if delegation_token is not None:
                reset_delegation(delegation_token)
            reset_activity_hook(activity_token)
            reset_provider_retries(retries_token)
            reset_provider_limiter(limiter_token)
            if capture_token is not None:
                reset_capture_sink(capture_token)
            if result_token is not None:
                reset_result_writer(result_token)

        return reset

    async def _segment_outcome(
        self,
        seg: _SegmentInput,
        config: CrewConfig,
        state: Any,
        emitter: CrewEventEmitter,
        clock: _TurnClock,
        streamed: _Streamed,
    ) -> dict[str, Any]:
        """How the segment ended: the result's `kind` and what goes with it."""
        waiting = self._pending_interrupts(state)
        pending = self._parked(waiting)
        pipeline_call = self._pipeline_call_view(pending) if pending is not None else None
        code_call = code_run_view(pending) if pending is not None else None
        # Several calls parked at once. `_parked` puts a wait for a person
        # first, so this holds only when every waiting interrupt is a call.
        # A parked tool always goes this way, even alone: `tool_calls` is
        # the one kind that carries it.
        tool_calls = (
            [self._tool_call_view(item) for item in waiting]
            if pending is not None
            and self._is_tool_call(pending)
            and (
                len(waiting) > 1
                or tool_call_view(pending) is not None
                or delegate_call_view(pending) is not None
            )
            else []
        )
        # What the lead last said, for a segment that stops short of an
        # answer — the run may end on it (a cost cap, or a turn limit whose
        # author chose "Return the last answer").
        last_said = next(
            (
                str(message.content)
                for message in reversed(state.values.get("messages", []))
                if isinstance(message, AIMessage) and message.content
            ),
            "",
        )
        if streamed.cost_capped:
            return {"kind": "cost_cap", "answer": last_said}
        if tool_calls:
            # The workflow runs each call and resumes this thread with
            # `{interrupt_id: result}` for all of them in one step.
            return {"kind": "tool_calls", "tool_calls": tool_calls}
        if pipeline_call is not None:
            # Parked on a `run_pipeline` call — the workflow runs the
            # child pipeline and resumes this segment with its result.
            return {"kind": "pipeline_call", "pipeline_call": pipeline_call}
        if code_call is not None:
            # Parked on a `code_run` call — the workflow runs it on
            # engine-workers and resumes this segment with the result.
            return {"kind": "code_run", "code_run": code_call}
        if pending is not None or streamed.interrupted:
            if streamed.pending_interrupt is not None:
                human_kind, prompt, pending_tool = streamed.pending_interrupt
            elif pending is not None:
                human_kind, prompt, pending_tool = self._interrupt_view(pending)
                await emitter.on_awaiting_human(
                    kind=human_kind, prompt=prompt, payload=pending_tool
                )
            else:
                human_kind, prompt, pending_tool = "input", "Waiting for you.", None
            return {
                "kind": "awaiting_human",
                "prompt": prompt,
                "human_kind": human_kind,
                "pending_tool": pending_tool,
            }
        if getattr(state, "next", ()):
            return {"kind": "turn_budget", "answer": last_said}
        return await _final_answer(seg, config, state, emitter, clock)

    @staticmethod
    async def _member_outcome(
        result: dict[str, Any],
        state: Any,
        emitter: CrewEventEmitter,
        delegation: Delegation,
        ledger: UntrustedLedger | None,
    ) -> dict[str, Any]:
        """What a member's step adds to its result for the lead."""
        added: dict[str, Any] = {}
        # The cap's counts go on to the member's next step.
        shown, hidden = emitter.member_events(delegation.delegation_id)
        added["member_events"] = {"shown": shown, "hidden": hidden}
        if result.get("kind") == "final_answer":
            # Whether the member read outside content travels back
            # to the lead with its reply.
            # The ledger is filled by the detector's `before_model`, which
            # runs in the step that reaches the breakpoint, not always the
            # one that answers: after an in-process tool call (`think`,
            # `read_file`) the answering step starts at the model node. The
            # thread's checkpointed flag holds across steps.
            added["read_untrusted"] = bool(state.values.get("untrusted_read")) or (
                ledger is not None and delegation.delegation_id in ledger.delegations
            )
            await emitter.close_member_delegation(delegation)
        return added


def _count_turns(
    update: dict[str, Any],
    clock: _TurnClock,
    delegations: list[tuple[int, str]],
    recorder: SimulatedToolRuntime | None = None,
    run_id: str = "",
) -> int:
    """The lead's model calls in one superstep's update; each moves the
    run's turn on, and each `task` call in them is a delegation at that turn.
    With a simulate-mode `recorder`, each delegation is also recorded as the
    `task` call it is, keyed by the call id so a replayed segment records it
    once."""
    turns = 0
    for payload in update.values():
        messages = payload.get("messages") if isinstance(payload, dict) else None
        for message in messages or []:
            if isinstance(message, AIMessage):
                turns += 1  # one lead model call = one turn
                clock.turn += 1
                for call in message.tool_calls:
                    if call.get("name") == "task":
                        args = call.get("args", {})
                        member = str(args.get("subagent_type", "unknown"))
                        delegations.append((clock.turn, member))
                        if recorder is not None:
                            recorder.record_delegation(
                                member=member,
                                brief=str(args.get("description", "")),
                                key=f"{run_id}:task:{call.get('id')}",
                            )
    return turns


async def _final_answer(
    seg: _SegmentInput,
    config: CrewConfig,
    state: Any,
    emitter: CrewEventEmitter,
    clock: _TurnClock,
) -> dict[str, Any]:
    """The segment's answer: a structured one with its text, or the lead's
    last words, and the passages its `[n]` markers cite."""
    run = seg.run
    result: dict[str, Any]
    messages = state.values.get("messages", [])
    structured = structured_answer(messages)
    if structured is not None:
        # The object is the step's output; the chat still gets
        # text — what the lead said with it, or its prose field.
        said = messages[-2].text.strip()
        answer = said or answer_text(
            structured, output_schema(run.output_schema or config.output_schema)
        )
        if not said:
            # Answer delivery: nothing streamed with the call, so
            # the chat would close an empty bubble. Publish the text
            # through the emitter: the segment's token sink is reset.
            await emitter.on_token_delta(answer)
        result = {"kind": "final_answer", "answer": answer, "structured": structured}
    else:
        answer = next(
            (
                str(message.content)
                for message in reversed(messages)
                if isinstance(message, AIMessage) and message.content
            ),
            "",
        )
        result = {"kind": "final_answer", "answer": answer}
    # The passages the answer's `[n]` markers point to, published
    # after its tokens and carried on the result.
    cited = clock.citations.resolve(answer)
    if cited:
        result["citations"] = cited
        await emitter.on_citations(cited)
    return result
