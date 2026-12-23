"""Building a segment's graph: the lead's deepagents stack and each
member's subagent.
"""

from dataclasses import dataclass
from typing import Any

from deepagents.middleware import (
    FilesystemMiddleware,
    SubAgentMiddleware,
    SummarizationMiddleware,
)
from deepagents.middleware.subagents import GENERAL_PURPOSE_SUBAGENT, SubAgent
from deepagents.middleware.summarization import compute_summarization_defaults
from langchain.agents import create_agent
from langchain.agents.middleware import (
    HumanInTheLoopMiddleware,
    InterruptOnConfig,
    TodoListMiddleware,
)
from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from tamtree_kernel.errors import TamtreeRunError
from tamtree_kernel.guardrails import (
    GuardrailDecision,
    GuardrailEventRecord,
    GuardrailRunner,
)
from tamtree_plugin_sdk.items import BinaryRef
from tamtree_plugin_sdk.tools import ToolRuntime, ToolSpec

from tamtree_ai.crew.call_ids import UniqueToolCallIdsMiddleware
from tamtree_ai.crew.citations import _TurnClock
from tamtree_ai.crew.config import CrewConfig, MemberConfig, _without_always_gated
from tamtree_ai.crew.delegate import parking_task_tool
from tamtree_ai.crew.events import (
    CrewEventEmitter,
)
from tamtree_ai.crew.fsbackend import ObjectStoreBackend
from tamtree_ai.crew.interrupted_calls import InterruptedCallsMiddleware
from tamtree_ai.crew.last_step import LastStepMiddleware, forbids_tools_by_choice
from tamtree_ai.crew.member_events import DelegationScopeMiddleware, MemberEventMiddleware
from tamtree_ai.crew.memory import _LONG_TERM_MEMORY_MODES, _MemoryRunner
from tamtree_ai.crew.progress import ProgressMiddleware
from tamtree_ai.crew.prompt import ContextBudgeter, PromptAssemblyInput, assemble_system_prompt
from tamtree_ai.crew.reflection import ReflectionCadenceMiddleware, think_tool
from tamtree_ai.crew.runtime_tools import (
    TOOL_RESULT_EVICT_TOKENS,
    _envelope_specs,
    _human_input_tool,
    _member_filesystem,
    _run_pipeline_tool,
    runtime_tool,
)
from tamtree_ai.crew.segment import _MemberStep, _SegmentRun
from tamtree_ai.guardrails.middleware import GuardrailMiddleware
from tamtree_ai.providers.usage_middleware import (
    CostReservationMiddleware,
    MemberUsageMiddleware,
    SummaryMeter,
)
from tamtree_ai.retrieval.structured_answer import (
    StructuredAnswerMiddleware,
    output_schema,
)
from tamtree_ai.tools.arguments import ToolArgumentsMiddleware
from tamtree_ai.tools.builtin import (
    with_builtin_tools,
)
from tamtree_ai.tools.code_run import (
    CODE_RUN_ENTRYPOINT,
    always_gate,
    code_run_tool,
)
from tamtree_ai.tools.failures import ToolFailureMiddleware
from tamtree_ai.tools.loop_guard import LoopGuardMiddleware
from tamtree_ai.tools.untrusted import (
    UntrustedContentMiddleware,
    UntrustedLedger,
    egress_gate,
    untrusted_gate,
)


@dataclass(frozen=True)
class _MemberKit:
    """What every member's stack shares with the lead's in one segment:
    the lead's model (a member with no profile of its own uses it), the
    heartbeat ticker, the failure wrap, the guardrail, and the ledger."""

    lead_model: BaseChatModel
    lead_profile: dict[str, Any]
    progress: ProgressMiddleware
    failures: ToolFailureMiddleware
    guard: GuardrailMiddleware | None
    untrusted_ids: set[str]
    ledger: UntrustedLedger
    # Each member profile's rates, looked up once per segment.
    rates_by_profile: dict[tuple[str, str], dict[str, Any] | None]
    # Crew economy: the crew's context policy; members follow the lead's.
    budgeter: ContextBudgeter | None = None


def _side_effecting_ids(specs: list[ToolSpec]) -> list[str]:
    """Tools whose call can change what a later read returns: every
    side-effecting one, `allow_autonomous` or not."""
    return [spec.id for spec in specs if spec.side_effecting]


def _untrusted_ids(config: CrewConfig) -> set[str]:
    """The ids of every `untrusted_source` tool in the crew, the lead's
    and each member's."""
    specs = [
        *with_builtin_tools(config.tools, config.builtin_tools),
        *(
            spec
            for member in config.members
            for spec in with_builtin_tools(member.tools, member.builtin_tools)
        ),
    ]
    return {spec.id for spec in specs if spec.untrusted_source}


class _GraphRunner(_MemoryRunner):
    """Builds a segment's graph: the lead's stack, or one member's."""

    def _runtime_tools(
        self,
        specs: list[ToolSpec],
        run: _SegmentRun,
        clock: _TurnClock,
        runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None = None,
        *,
        park: bool = False,
        key_scope: str = "",
    ) -> list[BaseTool]:
        """Materialize a list of `ToolSpec`s into langchain tools through the
        `ToolRuntime` seam — shared by the lead and every member,
        so a member's tool executes and idempotency-dedups identically. The
        `binary_sink` collects any binary refs the tools emit, shared
        across the whole segment like `clock`."""
        tools: list[BaseTool] = []
        for spec in specs:
            if spec.entrypoint == CODE_RUN_ENTRYPOINT:
                # Parks the segment; the engine runs the code (never here).
                tools.append(code_run_tool())
                continue
            if runtime is None:
                raise ValueError("crew has tools attached but no ToolRuntime is wired")
            tools.append(
                runtime_tool(
                    spec,
                    runtime,
                    run_id=run.run_id,
                    workspace_id=run.workspace_id,
                    clock=clock,
                    object_store=self._store,
                    binary_sink=binary_sink,
                    # S3: a simulate run keeps its tools in process, where the
                    # recorder mocks them.
                    park=park and not run.simulate,
                    key_scope=key_scope,
                    principal=run.end_user_id,
                )
            )
        return tools

    def _tools(
        self,
        config: CrewConfig,
        run: _SegmentRun,
        clock: _TurnClock,
        runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None = None,
    ) -> list[BaseTool]:
        # Every crew can ask a human and delegate a deterministic
        # sub-procedure to a pipeline; both park the segment via an
        # interrupt the workflow drives. Only the lead gets these built-ins —
        # members are depth-1 and never re-delegate.
        return [
            _human_input_tool(),
            _run_pipeline_tool(),
            think_tool(),  # crew segment resilience
            *self._runtime_tools(
                with_builtin_tools(config.tools, config.builtin_tools),
                run,
                clock,
                runtime,
                binary_sink,
                park=True,  # S3: the workflow runs them as `run_tool` activities
            ),
        ]

    @staticmethod
    def _approval_gate(specs: list[ToolSpec]) -> "HumanInTheLoopMiddleware | None":
        """An untrusted-channel approval gate over the
        side-effecting tools in `specs` (the per-attachment `allow_autonomous`
        flag opts a single tool out). None when nothing needs gating — shared
        by the lead and each member, so a member's side-effecting tool
        parks on `awaiting_human: approval` exactly like the lead's."""
        side_effecting: dict[str, bool | InterruptOnConfig] = {
            spec.id: True for spec in specs if spec.side_effecting and not spec.allow_autonomous
        }
        return HumanInTheLoopMiddleware(interrupt_on=side_effecting) if side_effecting else None

    async def _guardrail_middleware(
        self, run: _SegmentRun, emitter: CrewEventEmitter
    ) -> "GuardrailMiddleware | None":
        """The inline tier for this segment: one middleware
        instance shared by the lead and every member, so every crew LLM call
        gets guardrail-in/out. None when no source is wired or no
        detectors are installed — the earlier stack, unchanged."""
        source = self._guardrails
        if source is None:
            return None
        detectors = self._registry.guardrails()
        if not detectors:
            return None
        rules = await source.rules(run.workspace_id)
        judge = await source.judge(run.workspace_id, run_id=run.run_id)

        async def _emit(decision: GuardrailDecision) -> None:
            await source.record_event(
                GuardrailEventRecord.from_decision(
                    decision,
                    workspace_id=run.workspace_id,
                    run_id=run.run_id,
                    step_id="crew",
                    # A crew segment records no step, but it is still a
                    # version of a flow — the one dimension a crew's verdicts
                    # could otherwise never be grouped by.
                    flow_id=run.flow_id,
                    flow_version=run.flow_version,
                )
            )
            await emitter.on_guardrail(
                rule=decision.detector,
                action=decision.action,
                detail=decision.detail,
                direction=decision.direction,
            )

        return GuardrailMiddleware(
            runner=GuardrailRunner(detectors, rules),
            workspace_id=run.workspace_id,
            run_id=run.run_id,
            emit=_emit,
            judge=judge,
        )

    async def _build_graph(
        self,
        config: CrewConfig,
        run: _SegmentRun,
        backend: ObjectStoreBackend,
        clock: _TurnClock,
        recall_query: str,
        emitter: CrewEventEmitter,
        tool_runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None = None,
        reservation: AgentMiddleware[Any, Any, Any] | None = None,
    ) -> Any:
        lead_model, lead_profile = await self._routed_model(
            run.workspace_id, config.model_profile, config.model_tier
        )
        guard = await self._guardrail_middleware(run, emitter)
        middleware: list[AgentMiddleware[Any, Any, Any]] = [
            TodoListMiddleware(),
            FilesystemMiddleware(
                backend=backend, tool_token_limit_before_evict=TOOL_RESULT_EVICT_TOKENS
            ),
        ]
        if config.members or config.allow_general_subagents:
            # Scopes each `task` call so the member's events know which
            # delegation they belong to.
            middleware.append(DelegationScopeMiddleware())
        if guard is not None:
            # First = outermost: the guardrail wrap sees the final
            # request and the final response of every lead model call.
            middleware.insert(0, guard)
        # Crew segment resilience: outermost of all, so every call — even
        # one the guardrail regenerates — keeps the heartbeat ticker live.
        progress = ProgressMiddleware(emitter.progress)
        middleware.insert(0, progress)
        # Answer delivery: just inside the ticker, so a delegation or tool
        # that raised, through any gate, becomes an error result for the lead
        # instead of cancelling its siblings and failing the segment.
        failures = ToolFailureMiddleware()
        middleware.insert(1, failures)
        # Once an agent reads output from an `untrusted_source` tool, its
        # later side-effecting calls park on approval even on a trusted
        # channel. The ledger carries a member's reading back to the lead.
        lead_specs = with_builtin_tools(config.tools, config.builtin_tools)
        # Before any gate, so a gate reads the arguments the tool will get.
        middleware.append(ToolArgumentsMiddleware(_envelope_specs(lead_specs)))
        # Inside the arguments repair, ahead of every gate: a looping call is
        # refused before anyone is asked to approve it.
        middleware.append(LoopGuardMiddleware(_side_effecting_ids(lead_specs)))
        untrusted_ids = _untrusted_ids(config)
        ledger = UntrustedLedger()
        kit = _MemberKit(
            lead_model=lead_model,
            lead_profile=lead_profile,
            progress=progress,
            failures=failures,
            guard=guard,
            untrusted_ids=untrusted_ids,
            ledger=ledger,
            rates_by_profile={},
            budgeter=config.context_budgeter,
        )
        subagents: list[SubAgent] = [
            await self._member_subagent(member, run, clock, emitter, tool_runtime, binary_sink, kit)
            for member in config.members
        ]
        if config.allow_general_subagents:  # per-crew opt-in
            subagents.append(await self._general_subagent(emitter, kit))
        if subagents:
            delegation = SubAgentMiddleware(backend=backend, subagents=subagents)
            # The same `task` tool, parking as a `delegate` request. The
            # workflow runs the member as its own child workflow; the
            # subagents here only describe the members to the lead.
            delegation.tools = [
                parking_task_tool(
                    delegation.tools[0],
                    delegation.subagent_names,
                    object_store=self._store,
                    tracks_untrusted=bool(untrusted_ids),
                )
            ]
            middleware.append(delegation)
        if untrusted_ids:
            # Ahead of summarization, so the evidence is seen before compaction.
            middleware.append(
                UntrustedContentMiddleware(untrusted_tools=untrusted_ids, ledger=ledger)
            )
        middleware.extend(
            [
                await self._summarization(
                    run,
                    backend,
                    emitter,
                    kit,
                    agent="lead",
                    model=lead_model,
                    profile=lead_profile,
                    reservation=reservation,
                ),
                # Dangling tool-call repair, saying why.
                InterruptedCallsMiddleware(),
            ]
        )
        # The approval gate applies to untrusted-channel runs
        # only — editor test-runs and API-key runs execute directly; the
        # per-attachment `allow_autonomous` flag opts a single tool out.
        if run.untrusted_channel:
            lead_gate = self._approval_gate(lead_specs)
            if lead_gate is not None:
                middleware.append(lead_gate)
            # Someone else's text from the first message, so an egress
            # call to an address the model chose parks too.
            lead_egress = egress_gate(lead_specs)
            if lead_egress is not None:
                middleware.append(lead_egress)
        else:
            # `code_run` set to `always` asks every time, so the taint
            # gate below leaves it out rather than asking twice.
            lead_always = always_gate(config.builtin_tools, lead_specs)
            if lead_always is not None:
                middleware.append(lead_always)
            if untrusted_ids:
                # On a trusted channel, gated only after an untrusted read
                # (on an untrusted one the gate above already parks them).
                taint_gate = untrusted_gate(_without_always_gated(lead_specs, lead_always))
                if taint_gate is not None:
                    middleware.append(taint_gate)
        # Last, so its `after_model` runs first and an accepted answer
        # ends the turn before any other hook sees it.
        # After summarization, so it counts the history the model gets,
        # and inside the guardrail, so the nudge is never checked as input.
        middleware.append(ReflectionCadenceMiddleware())
        schema = output_schema(run.output_schema or config.output_schema)
        if schema is not None:
            middleware.append(StructuredAnswerMiddleware(schema))
        # Inside every hook that keys on a call id, so they all see the
        # renamed ones.
        middleware.append(UniqueToolCallIdsMiddleware())
        if reservation is not None:
            # Innermost, beside the model, so every call reserves first.
            middleware.append(reservation)
        system_prompt = assemble_system_prompt(
            PromptAssemblyInput(
                policies=config.policies,
                persona=config.persona,
                instructions=config.instructions,
                skills=await self._skill_bodies(run.workspace_id, config),
                memory_recall=(
                    await self._recall_memory(run, recall_query)
                    if config.memory_mode in _LONG_TERM_MEMORY_MODES
                    else ""
                ),
            )
        )
        return create_agent(
            model=lead_model,
            tools=self._tools(config, run, clock, tool_runtime, binary_sink),
            system_prompt=system_prompt,
            middleware=middleware,
            checkpointer=self._threads.saver,
        )

    async def _member_subagent(
        self,
        member: MemberConfig,
        run: _SegmentRun,
        clock: _TurnClock,
        emitter: CrewEventEmitter,
        tool_runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef] | None,
        kit: _MemberKit,
        *,
        key_scope: str = "",
        reservation: AgentMiddleware[Any, Any, Any] | None = None,
        backend: ObjectStoreBackend | None = None,
        last_step: bool = False,
    ) -> SubAgent:
        """One named member's whole stack, as a deepagents `SubAgent`:
        run in process by the lead's `task` tool, or compiled on its own by a
        member's step (`_member_graph`). In a member's own step its tools
        park like the lead's; in process they never do, because in step
        mode the lead's `task` parks and no member runs in process.

        `backend` (crew economy): the member's own scratch doc, given only
        for a member's step. With it the member offloads large tool results
        and summarises its thread, as the lead does. The lead describing its
        members passes none: nothing runs there."""
        if member.model_profile or member.model_tier:
            member_model, member_profile = await self._routed_model(
                run.workspace_id, member.model_profile, member.model_tier
            )
        else:
            member_model, member_profile = kit.lead_model, kit.lead_profile
        # A member is a full subagent — its own tools (materialized
        # through the same ToolRuntime seam as the lead) and skills (slot ④
        # in its system prompt). The approval gate wraps a member's
        # side-effecting tools on an untrusted channel too, so a
        # member tool never fires unapproved.
        member_specs = with_builtin_tools(member.tools, member.builtin_tools)
        member_tools = [
            *self._runtime_tools(
                member_specs,
                run,
                clock,
                tool_runtime,
                binary_sink,
                park=True,
                key_scope=key_scope,
            ),
            think_tool(),  # crew segment resilience
        ]
        # First = outermost, so it reports what the guardrail let
        # through, not a draft a `regenerate` replaced.
        member_middleware: list[AgentMiddleware[Any, Any, Any]] = [
            kit.progress,
            kit.failures,
            MemberEventMiddleware(member=member.name, sink=emitter),
            ToolArgumentsMiddleware(_envelope_specs(member_specs)),
            LoopGuardMiddleware(_side_effecting_ids(member_specs)),  # as the lead's
            *([kit.guard] if kit.guard is not None else []),
        ]
        if backend is not None:
            member_middleware.append(_member_filesystem(backend))
        member_always = (
            None if run.untrusted_channel else always_gate(member.builtin_tools, member_specs)
        )
        if run.untrusted_channel:
            member_gate = self._approval_gate(member_specs)
            if member_gate is not None:
                member_middleware.append(member_gate)
            member_egress = egress_gate(member_specs)  # as the lead's
            if member_egress is not None:
                member_middleware.append(member_egress)
        elif member_always is not None:
            member_middleware.append(member_always)
        if any(spec.untrusted_source for spec in member_specs):
            member_middleware.append(
                UntrustedContentMiddleware(untrusted_tools=kit.untrusted_ids, ledger=kit.ledger)
            )
            if not run.untrusted_channel:
                member_taint_gate = untrusted_gate(
                    _without_always_gated(member_specs, member_always)
                )
                if member_taint_gate is not None:
                    member_middleware.append(member_taint_gate)
        if backend is not None:
            # After untrusted-content detection, as in the lead's stack, so the
            # evidence is seen before compaction. Crew economy: the summary
            # is written from the whole dropped part, not a trimmed tail that
            # must start on a human message (a member's thread has one).
            member_middleware.append(
                await self._summarization(
                    run,
                    backend,
                    emitter,
                    kit,
                    agent=member.name,
                    model=member_model,
                    profile=member_profile,
                    reservation=reservation,
                )
            )
        # Inside the guardrail, so the nudge is never checked as input.
        # After summarization, so it counts the history the model gets.
        member_middleware.append(ReflectionCadenceMiddleware())
        if last_step:
            # Crew economy: answer now; inside the guardrail like the nudge.
            member_middleware.append(
                LastStepMiddleware(
                    tool_choice_none=forbids_tools_by_choice(
                        str(member_profile.get("provider", ""))
                    )
                )
            )
        # Last = innermost, so it wraps the model call itself and
        # counts a guardrail `regenerate`'s second call too. This is the
        # only place a member's spend is visible — its messages never
        # reach the lead's `updates` stream (see `usage_middleware`).
        await self._register_member_usage(
            emitter, member.name, member_profile, kit.rates_by_profile
        )
        member_middleware.append(
            MemberUsageMiddleware(
                member=member.name,
                report=emitter.on_member_usage,
                over_budget=lambda: emitter.over_cost_budget,
            )
        )
        member_middleware.append(UniqueToolCallIdsMiddleware())  # as the lead's
        if reservation is not None:
            # Innermost of all, beside the model; only in a member's own step.
            member_middleware.append(reservation)
        return SubAgent(
            name=member.name,
            description=member.description or f"Crew member {member.name}.",
            system_prompt=await self._member_prompt(run.workspace_id, member),
            model=member_model,
            tools=member_tools,
            middleware=member_middleware,
        )

    async def _general_subagent(self, emitter: CrewEventEmitter, kit: _MemberKit) -> SubAgent:
        """The ad-hoc general-purpose member (per-crew opt-in).

        It spends the lead's model on the lead's rate but is no more
        visible on the stream than a named member, so it is metered under its
        own name rather than left as the one remaining hole in the segment's
        accounting."""
        general = str(GENERAL_PURPOSE_SUBAGENT["name"])
        await self._register_member_usage(emitter, general, kit.lead_profile, kit.rates_by_profile)
        return SubAgent(
            {
                **GENERAL_PURPOSE_SUBAGENT,
                "model": kit.lead_model,
                "tools": [],
                "middleware": [
                    kit.progress,
                    kit.failures,
                    MemberEventMiddleware(member=general, sink=emitter),
                    ToolArgumentsMiddleware({}),
                    *([kit.guard] if kit.guard is not None else []),
                    MemberUsageMiddleware(
                        member=general,
                        report=emitter.on_member_usage,
                        over_budget=lambda: emitter.over_cost_budget,
                    ),
                ],
            }
        )

    async def _member_graph(
        self,
        config: CrewConfig,
        run: _SegmentRun,
        step: _MemberStep,
        clock: _TurnClock,
        emitter: CrewEventEmitter,
        tool_runtime: ToolRuntime | None,
        binary_sink: dict[str, BinaryRef],
        reservation: AgentMiddleware[Any, Any, Any] | None = None,
        backend: ObjectStoreBackend | None = None,
    ) -> tuple[Any, UntrustedLedger]:
        """Crew step mode: one member's agent as its own checkpointed
        graph, for a step its `CrewMemberWorkflow` child runs. The stack is the
        one the lead's `task` tool runs in process (`_member_subagent`), so the
        two paths cannot drift. Returns the ledger too: whether the member read
        outside content goes back to the lead with its reply."""
        lead_model, lead_profile = await self._routed_model(
            run.workspace_id, config.model_profile, config.model_tier
        )
        kit = _MemberKit(
            lead_model=lead_model,
            lead_profile=lead_profile,
            progress=ProgressMiddleware(emitter.progress),
            failures=ToolFailureMiddleware(),
            guard=await self._guardrail_middleware(run, emitter),
            untrusted_ids=_untrusted_ids(config),
            ledger=UntrustedLedger(),
            rates_by_profile={},
            budgeter=config.context_budgeter,
        )
        member = next((m for m in config.members if m.name == step.name), None)
        if member is not None:
            spec = await self._member_subagent(
                member,
                run,
                clock,
                emitter,
                tool_runtime,
                binary_sink,
                kit,
                key_scope=step.scope,
                reservation=reservation,
                backend=backend,
                last_step=step.last_step,
            )
        elif config.allow_general_subagents and step.name == GENERAL_PURPOSE_SUBAGENT["name"]:
            spec = await self._general_subagent(emitter, kit)
            if reservation is not None:
                spec["middleware"] = [*spec.get("middleware", []), reservation]
        else:
            # The lead's parking `task` refuses an unknown member, so only a
            # crew edited mid-run gets here.
            raise TamtreeRunError.of(
                "workflow.invalid_definition", f"the crew has no member named {step.name!r}"
            )
        graph = create_agent(
            model=spec["model"],
            tools=spec["tools"],
            system_prompt=spec["system_prompt"],
            middleware=spec.get("middleware", []),
            name=spec["name"],
            checkpointer=self._threads.saver,
        )
        return graph, kit.ledger

    async def _agent_profile(
        self,
        workspace_id: str,
        config: CrewConfig,
        member_step: _MemberStep | None,
        lead_profile: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """Crew economy: the profile a step's agent calls on — a member's
        own when it names one, else the lead's — for its output limit."""
        member = (
            next((m for m in config.members if m.name == member_step.name), None)
            if member_step is not None
            else None
        )
        if member is not None and (member.model_profile or member.model_tier):
            route = await self._models.resolve_route(
                workspace_id, tier=member.model_tier, profile_name=member.model_profile
            )
            return dict(route[0]) if route else {}
        return dict(lead_profile or {})

    async def _summarization(
        self,
        run: _SegmentRun,
        backend: ObjectStoreBackend,
        emitter: CrewEventEmitter,
        kit: _MemberKit,
        *,
        agent: str,
        model: BaseChatModel,
        profile: dict[str, Any],
        reservation: AgentMiddleware[Any, Any, Any] | None,
    ) -> SummarizationMiddleware:
        """Crew economy: one agent's summarisation, the lead's or a
        member's, from the crew's `ContextBudgeter` (its defaults when it has
        none). Built from the library's public constructor so the trigger and
        keep are explicit; argument truncation keeps the factory's defaults.

        The summary model is `summarization_profile`'s when set, else the
        agent's own. Its calls are metered under `<agent>-summary` at that
        model's rates and held on the agent's reservation (`SummaryMeter`):
        made inside the middleware's own wrap, they reach neither."""
        budgeter = kit.budgeter or ContextBudgeter()
        summary_model, summary_profile = model, profile
        if budgeter.summarization_profile:
            summary_model, summary_profile = await self._routed_model(
                run.workspace_id, budgeter.summarization_profile
            )
        name = f"{agent}-summary"
        await self._register_member_usage(emitter, name, summary_profile, kit.rates_by_profile)
        meter = SummaryMeter(
            name=name,
            report=emitter.on_member_usage,
            rates=lambda: emitter.rates_for(name),
            over_budget=lambda: emitter.over_cost_budget,
            reservation=reservation if isinstance(reservation, CostReservationMiddleware) else None,
        )
        # A copy: the agent's own calls must not carry the meter.
        metered = summary_model.model_copy(
            update={"callbacks": [*(summary_model.callbacks or []), meter]}  # type: ignore[misc]
        )
        return SummarizationMiddleware(
            metered,
            backend=backend,
            trigger=("tokens", budgeter.summarize_at_tokens),
            keep=("messages", budgeter.keep_recent_turns * 2),
            # Written from everything dropped, not a tail that must start
            # on a human message (a member's thread has one, at the start).
            trim_tokens_to_summarize=None,
            truncate_args_settings=compute_summarization_defaults(model)["truncate_args_settings"],
        )
