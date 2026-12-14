"""`EvalGateway` backed by Postgres — the server-side seam the
`EvalRunWorkflow` activities call. Everything catalog-shaped lives here
(rule 4 forbids the engine importing `tamtree_evals`): assertion
parsing, `evaluate_case`/`suite_score`, the judge chat callable (suite
`judge_profile_name` override → workspace `eval_judge_model_profile`
fallback, same LiteLLM glue as the guardrail judge), and the `no_pii`
bridge to the registry's guardrail pii detector.

Every statement runs inside a transaction carrying `app.workspace_id`
(RLS); the worker roles hold SELECT on the eval config tables,
INSERT on `runs` (they already create scheduled runs), and UPDATE on
`eval_runs` (0026).
"""

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import (
    CaseRunRefused,
    CaseTurnResult,
    CaseTurnRun,
    EvalCaseOutcome,
    EvalPlan,
    ObjectStore,
    OnlineEvalTarget,
    OnlineJudgeOutcome,
    OnlineRollupResult,
    OnlineSampleRun,
    RunOptions,
    StepMock,
    draft_definition_key,
    run_options_key,
    tool_calls_key,
    trigger_input_key,
)
from tamtree_evals import (
    AnyAssertion,
    CasePage,
    CaseResult,
    CaseTurn,
    EvalContext,
    FlowFixture,
    RetrievedPassage,
    RunResult,
    StepResult,
    ToolCall,
    applied_overrides,
    case_turns,
    mentioned_steps,
    replayed_mocks,
    suite_score,
)
from tamtree_evals import case_input as case_input_model
from tamtree_evals import evaluate_case as evals_evaluate_case
from tamtree_evals import parse_assertions as evals_parse_assertions
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.extensions import DetectorVerdict, GuardrailContext

from tamtree_server.ask.crew import (
    case_definition_ref,
    member_handles,
    mentioned,
    with_context,
)
from tamtree_server.db.tenant import set_tenant
from tamtree_server.evals.case_issues import case_issues, incompatible_message
from tamtree_server.evals.case_seeding import replayed_in_evals
from tamtree_server.models.usage_ledger import NS_EVAL, node_id, record_usage
from tamtree_server.runs.concurrency import concurrency_exceeded
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run

__all__ = ["PgEvalGateway"]

logger = logging.getLogger(__name__)

_JUDGE_SETTING = "eval_judge_model_profile"

# Online quality: workspace settings written by the
# `/api/eval-suites/online-config` endpoints (evals_api.py mirrors these keys).
_SAMPLE_PCT_SETTING = "online_eval_sample_pct"
_DRIFT_DELTA_SETTING = "online_eval_drift_delta"
_DEFAULT_DRIFT_DELTA = 0.1

_ONLINE_RUBRIC = "The response is helpful, accurate, and fully addresses the user's request."
_SAMPLE_BATCH_LIMIT = 200  # per workspace per tick — bounds one tick's judge spend
_DRIFT_MIN_SAMPLES = 5  # rolling scores over fewer samples are noise, never an alert
_ROLLUP_WINDOW_DAYS = 8  # recompute window: the 7-day drift window plus today


def _longest_text(doc: Any) -> str:
    """The rendered answer of an output document: its longest string leaf
    (mirrors `_document_texts` in the guardrails activity and the
    seed-from-run reference extraction)."""
    leaves: list[str] = []

    def _walk(value: Any) -> None:
        if isinstance(value, str):
            if value:
                leaves.append(value)
        elif isinstance(value, dict):
            for child in value.values():
                _walk(child)
        elif isinstance(value, list):
            for child in value:
                _walk(child)

    _walk(doc)
    return max(leaves, key=len) if leaves else ""


def _case_input_text(case_input: dict[str, Any]) -> str:
    """The case input as the judge sees it — the same key preference the
    harness applies to a trigger doc (`message`/`text`/`prompt`, else the
    whole payload as JSON)."""
    for key in ("message", "text", "prompt"):
        value = case_input.get(key)
        if isinstance(value, str) and value:
            return value
    return json.dumps(case_input, ensure_ascii=False) if case_input else ""


def _turn_conversation(eval_run_id: str, case_id: str, turns: list[CaseTurn], turn: int) -> str:
    """The thread a conversation case's turn runs on: one per topic, a new
    one at each `new_topic`. A fixed uuid, so a retried turn finds it, and
    not a `conversations` row, so finishing a turn touches no real thread."""
    topic = sum(1 for t in turns[1 : turn + 1] if t.new_topic)
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"tamtree:eval:{eval_run_id}:{case_id}:{topic}"))


def _as_json(value: Any, default: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value if value is not None else default


@dataclass(frozen=True)
class _AskCase:
    definition: Any
    handles: set[str]
    page: CasePage | None

    def message(self, content: str) -> str:
        """`content` with the context lines Ask's routes add (`@handles`
        routed, the page named), from the same code."""
        return with_context(content, handles=mentioned(content, self.handles), page=self.page)


@dataclass(frozen=True)
class _CaseSetup:
    turns: list[CaseTurn]
    definition_ref: Any
    ask: _AskCase | None


class _OverConcurrencyCap(Exception):
    """Internal control flow: unwinds the child-run admission
    transaction — rolling back and releasing the per-workspace advisory
    lock — so the skip can be audited in its own transaction."""


class PgEvalGateway:
    def __init__(
        self,
        engine: AsyncEngine,
        *,
        registry: PluginRegistry,
        object_store: ObjectStore,
        models: Any = None,
    ) -> None:
        # `models` is the boot-time ModelResolver (decrypts profile keys);
        # None disables the judge (judge assertions then fail closed).
        self._engine = engine
        self._registry = registry
        self._store = object_store
        self._models = models

    @staticmethod
    async def _begin(conn: AsyncConnection, workspace_id: str) -> None:
        await set_tenant(conn, workspace_id)

    # -- plan -------------------------------------------------------------

    async def load_plan(self, workspace_id: str, eval_run_id: str) -> EvalPlan:
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT r.suite_id, r.flow_id, r.flow_version, r.case_ids,"
                        " s.judge_profile_name"
                        " FROM eval_runs r JOIN eval_suites s ON s.id = r.suite_id"
                        " WHERE r.id = :id"
                    ),
                    {"id": eval_run_id},
                )
            ).first()
            if row is None:
                raise ValueError(f"eval run {eval_run_id} not found")
            flow = (
                await conn.execute(
                    text("SELECT flow_type, task_queue FROM flows WHERE id = :id"),
                    {"id": str(row.flow_id)},
                )
            ).first()
            if flow is None:
                raise ValueError(f"eval run {eval_run_id}: flow {row.flow_id} no longer exists")
            cases = (
                await conn.execute(
                    text("SELECT id FROM eval_cases WHERE suite_id = :sid ORDER BY created_at"),
                    {"sid": str(row.suite_id)},
                )
            ).all()
            # An eval run on a chosen subset of cases.
            if row.case_ids is not None:
                chosen = {str(case_id) for case_id in row.case_ids}
                cases = [case for case in cases if str(case.id) in chosen]
            await conn.execute(
                text("UPDATE eval_runs SET status = 'running' WHERE id = :id"),
                {"id": eval_run_id},
            )
        return EvalPlan(
            workspace_id=workspace_id,
            eval_run_id=eval_run_id,
            flow_id=str(row.flow_id),
            flow_version=int(row.flow_version),
            flow_type=str(flow.flow_type),
            task_queue=str(flow.task_queue),
            judge_profile_name=(str(row.judge_profile_name) if row.judge_profile_name else None),
            case_ids=[str(case.id) for case in cases],
        )

    # -- child runs ---------------------------------------------------------

    async def _case_setup(
        self,
        conn: AsyncConnection,
        case_input: Any,
        *,
        flow_id: str,
        case_id: str,
        eval_run_id: str,
        turn: int,
    ) -> "_CaseSetup | CaseRunRefused":
        """A case's turns (none for a one-message case), its eval run's draft
        snapshot and, against an Ask flow, its page and roster. `CaseRunRefused`
        when the turns are invalid or need a crew, or the Ask case cannot run."""
        try:
            turns = case_turns(case_input) if isinstance(case_input, dict) else []
        except ValidationError as exc:
            reason = exc.errors()[0]["msg"]
            return CaseRunRefused(detail=f"the case's turns are not valid: {reason}")
        flow = (
            await conn.execute(
                text("SELECT flow_type, owner_kind FROM flows WHERE id = :id"),
                {"id": flow_id},
            )
        ).first()
        if turns:
            if flow is None or flow.flow_type != "crew":
                return CaseRunRefused(
                    detail="a conversation case of several turns runs against a crew"
                )
            if not 0 <= turn < len(turns):
                raise ValueError(f"eval case {case_id} has no turn {turn}")
        definition_ref = (
            await conn.execute(
                text("SELECT definition_ref FROM eval_runs WHERE id = :id"),
                {"id": eval_run_id},
            )
        ).scalar_one_or_none()
        ask: _AskCase | None = None
        if flow is not None and flow.owner_kind == "assistant":
            try:
                ask = await self._ask_case(case_input, definition_ref, case_id)
            except ValueError as exc:
                return CaseRunRefused(detail=str(exc))
        return _CaseSetup(turns, definition_ref, ask)

    async def _stage_case_input(
        self,
        workspace_id: str,
        run_id: str,
        flow_id: str,
        flow_version: int,
        definition_ref: Any,
        *,
        raw_fixture: Any,
        case_input: Any,
        message: str | None,
        ask: _AskCase | None,
    ) -> CaseRunRefused | None:
        """Stage a case run's trigger doc (and a workflow case's run options)
        before its row lands. `message`: the turn a conversation case opens
        on. `CaseRunRefused` when a workflow case no longer fits the flow."""
        input_ref = trigger_input_key(workspace_id, run_id)
        if isinstance(raw_fixture, dict):
            # A workflow case. Its trigger items are the
            # run's input, and its scope, mocks, variables, step overrides (the
            # case's configuration) and live list ride the run's options doc —
            # always guarded: every side-effecting step not mocked or live
            # dry-runs, or is refused.
            fixture = FlowFixture.model_validate(raw_fixture)
            definition = await self._case_definition(
                workspace_id, flow_id, flow_version, definition_ref
            )
            manifests = {name: impl.manifest for name, impl in self._registry.nodes().items()}
            if definition is not None:
                issues = case_issues(fixture, definition, manifests)
                if issues:
                    return CaseRunRefused(detail=incompatible_message(issues))
            # A pin saved from a run replays here only on a step
            # that sends something, or marked Keep in Evals; a hand-written
            # stub always does. Without the definition, every pin replays.
            replayed = (
                replayed_in_evals(fixture, definition, manifests)
                if definition is not None
                else set(replayed_mocks(fixture))
            )
            items = fixture.trigger.items if fixture.trigger is not None else []
            await self._store.put_json(input_ref, {"main": items} if items else {})
            options = RunOptions(
                start_node_id=fixture.scope.node,
                scope=fixture.scope.kind if fixture.scope.kind != "flow" else None,
                mocks={
                    node: StepMock(port=mock.port, items=mock.items)
                    for node, mock in fixture.mocks.items()
                    if node in replayed
                },
                variables=fixture.variables,
                overrides=applied_overrides(fixture),
                live=fixture.live,
                dry_run=True,
            )
            await self._store.put_json(
                run_options_key(workspace_id, run_id),
                options.model_dump(mode="json", exclude_defaults=True),
            )
        elif message is not None:
            # The crew opens on the message itself; the doc is what Runs shows.
            await self._store.put_json(input_ref, {"main": [{"json": {"message": message}}]})
        elif ask is not None and isinstance(case_input, dict):
            # The main agent reads the message as Ask's drawer would send it.
            doc = {k: v for k, v in case_input.items() if k != "ask"}
            doc["message"] = ask.message(str(doc.get("message", "")))
            await self._store.put_json(input_ref, {"main": [{"json": doc}]})
        else:
            await self._store.put_json(input_ref, {"main": [{"json": case_input}]})
        return None

    async def create_case_run(
        self,
        workspace_id: str,
        *,
        eval_run_id: str,
        case_id: str,
        flow_id: str,
        flow_version: int,
        turn: int = 0,
    ) -> str | CaseTurnRun | CaseRunRefused | None:
        """One queued child run per (eval_run, case), idempotent via the runs
        table's (workspace_id, idempotency_key) uniqueness — an activity
        retry replays the original run. The case input is staged as the
        run's trigger doc before the row lands, so a run that starts
        immediately always finds its input. Returns None when the
        concurrent-run quota refuses the admit (skip + audit, budget-style);
        the activity then fails the case closed. `CaseRunRefused`, and no run,
        when a workflow case no longer fits the flow it runs against.

        A conversation case of several turns (`turns` in its input) answers
        `CaseTurnRun` for `turn`, each turn its own run and idempotency key."""
        idempotency_key = f"eval:{eval_run_id}:{case_id}" + (f":t{turn}" if turn else "")
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            case = (
                await conn.execute(
                    text("SELECT input, fixture FROM eval_cases WHERE id = :id"), {"id": case_id}
                )
            ).first()
            if case is None:
                raise ValueError(f"eval case {case_id} not found")
            case_input = _as_json(case.input, {})
            setup = await self._case_setup(
                conn,
                case_input,
                flow_id=flow_id,
                case_id=case_id,
                eval_run_id=eval_run_id,
                turn=turn,
            )
            if isinstance(setup, CaseRunRefused):
                return setup
            turns, definition_ref, ask = setup.turns, setup.definition_ref, setup.ask

            def answer(run_id: str) -> str | CaseTurnRun:
                if not turns:
                    return run_id
                message = turns[turn].message
                return CaseTurnRun(
                    run_id=run_id,
                    message=ask.message(message) if ask else message,
                    conversation_id=_turn_conversation(eval_run_id, case_id, turns, turn),
                    turns=len(turns),
                )

            existing = (
                await conn.execute(
                    text("SELECT id FROM runs WHERE idempotency_key = :key"),
                    {"key": idempotency_key},
                )
            ).first()
            if existing is not None:
                return answer(str(existing.id))
        run_id = str(uuid7())
        input_ref = trigger_input_key(workspace_id, run_id)
        refused = await self._stage_case_input(
            workspace_id,
            run_id,
            flow_id,
            flow_version,
            definition_ref,
            raw_fixture=_as_json(case.fixture, None),
            case_input=case_input,
            message=turns[turn].message if turns else None,
            ask=ask,
        )
        if refused is not None:
            return refused
        if flow_version == 0 and definition_ref:
            # 2.4: a draft eval run. Every case runs the snapshot taken when the
            # eval run started, staged where a draft run's definition lives;
            # an Ask case with its own roster runs the crew built for it.
            snapshot = (
                ask.definition
                if ask is not None
                else await self._store.get_json(str(definition_ref))
            )
            if snapshot is None:
                raise ValueError(f"eval run {eval_run_id}: draft snapshot is missing")
            await self._store.put_json(draft_definition_key(workspace_id, run_id), snapshot)
        try:
            async with self._engine.begin() as conn:
                await self._begin(conn, workspace_id)
                # Concurrent-run quota, in the INSERT's own transaction
                # (advisory-lock exact). Eval children count and are gated
                # like every other run; a retry whose original run is live
                # already returned it above, so this refusal is always a
                # fresh admit — skip + audit, and the case fails closed.
                if await concurrency_exceeded(conn, workspace_id):
                    raise _OverConcurrencyCap
                # Run trigger: eval case children are engine-fired
                # runs too; same tx, so a lost retry race rolls it back.
                await admit_run(
                    conn,
                    NewRun(
                        id=run_id,
                        workspace_id=workspace_id,
                        flow_id=flow_id,
                        flow_version=flow_version,
                        trigger_type="eval",
                        idempotency_key=idempotency_key,
                        input_ref=input_ref,
                    ),
                    audit=RunAudit(
                        metadata={"eval_run_id": eval_run_id, "case_id": case_id}
                        | ({"turn": turn + 1} if turns else {})
                    ),
                )
        except _OverConcurrencyCap:
            # The unwind rolled the admission transaction back (releasing
            # the advisory lock); the skip is audited in its own transaction.
            await self._audit_concurrency_skip(
                workspace_id, flow_id, eval_run_id=eval_run_id, case_id=case_id
            )
            return None
        except IntegrityError:  # lost the retry race: replay the original
            async with self._engine.begin() as conn:
                await self._begin(conn, workspace_id)
                existing = (
                    await conn.execute(
                        text("SELECT id FROM runs WHERE idempotency_key = :key"),
                        {"key": idempotency_key},
                    )
                ).first()
            if existing is None:
                raise
            return answer(str(existing.id))
        return answer(run_id)

    async def _ask_case(self, case_input: Any, definition_ref: Any, case_id: str) -> "_AskCase":
        """A case run against an Ask assistant: the crew it runs (its own
        roster's, or the eval run's) and the page it is asked from. Raises
        ValueError, worded for the case's result, when either is missing."""
        try:
            ask = case_input_model(case_input).ask if isinstance(case_input, dict) else None
        except ValidationError as exc:
            raise ValueError(f"the case's input is not valid: {exc.errors()[0]['msg']}") from exc
        if not definition_ref:
            raise ValueError("an Ask eval run needs its crew snapshot")
        ref = str(definition_ref)
        if ask is not None and ask.agents is not None:
            ref = case_definition_ref(ref, case_id)
        definition = await self._store.get_json(ref)
        if definition is None:
            raise ValueError("this case's crew was not prepared; start the eval run again")
        return _AskCase(
            definition=definition,
            handles=member_handles(definition),
            page=ask.page if ask is not None else None,
        )

    async def _case_definition(
        self,
        workspace_id: str,
        flow_id: str,
        flow_version: int,
        definition_ref: Any,
    ) -> FlowDefinition | None:
        """The definition this eval run runs — its draft snapshot, or the
        published version — that a case is checked against and whose
        side-effecting steps keep their pins. None when it
        can't be read: the run reports what's wrong."""
        if flow_version == 0:
            doc = await self._store.get_json(str(definition_ref)) if definition_ref else None
        else:
            async with self._engine.begin() as conn:
                await self._begin(conn, workspace_id)
                doc = (
                    await conn.execute(
                        text(
                            "SELECT definition FROM flow_versions"
                            " WHERE flow_id = :f AND version = :v"
                        ),
                        {"f": flow_id, "v": flow_version},
                    )
                ).scalar_one_or_none()
        if isinstance(doc, str):
            doc = json.loads(doc)
        try:
            return FlowDefinition.model_validate(doc)
        except ValidationError:
            return None

    async def _audit_concurrency_skip(
        self, workspace_id: str, flow_id: str, *, eval_run_id: str, case_id: str
    ) -> None:
        """budget-precedent shape: an eval child refused by the
        concurrent-run quota leaves a denied `run.concurrency_skip` row (the
        case fails closed activity-side; there is no HTTP caller to 429).
        Its own best-effort transaction — the skip itself must never fail."""
        try:
            async with self._engine.begin() as conn:
                await self._begin(conn, workspace_id)
                await conn.execute(
                    text(
                        "INSERT INTO audit_log (workspace_id, actor_role, action,"
                        " target_type, target_id, outcome, metadata)"
                        " VALUES (:ws, 'system', 'run.concurrency_skip', 'flow', :flow,"
                        " 'denied', CAST(:metadata AS jsonb))"
                    ),
                    {
                        "ws": workspace_id,
                        "flow": flow_id,
                        "metadata": json.dumps(
                            {
                                "trigger": "eval",
                                "reason": "fire_skipped",
                                "eval_run_id": eval_run_id,
                                "case_id": case_id,
                            }
                        ),
                    },
                )
        except Exception:
            logger.warning("run.concurrency_skip audit write failed", exc_info=True)

    # -- evaluation ---------------------------------------------------------

    async def _judge_chat(
        self, workspace_id: str, judge_profile_name: str | None, *, scope: str = "online"
    ) -> Callable[[str, str], Awaitable[str]] | None:
        """The `context["chat"]` callable for `LlmJudge`: the suite's
        profile override, else the workspace's `eval_judge_model_profile`
        setting; None (judge assertions fail closed) when neither resolves.

        `scope` names the thing being judged, and keys the judge's own spend
        in the ledger. Deliberately **not** the evaluated run: scoring a
        run costs money, but it is the workspace's spend on evaluation, not
        the run's own cost, and charging it to the run would make a run look
        more expensive for having been judged. So these rows carry a NULL
        `run_id`, like knowledge ingest — counted by the workspace total and
        the budget, attributed to no step."""
        profile_name = judge_profile_name
        if not profile_name:
            async with self._engine.begin() as conn:
                await self._begin(conn, workspace_id)
                row = (
                    await conn.execute(
                        text(
                            "SELECT settings->>:key AS profile_name"
                            " FROM workspaces WHERE id = :workspace_id"
                        ),
                        {"key": _JUDGE_SETTING, "workspace_id": workspace_id},
                    )
                ).first()
            profile_name = row.profile_name if row is not None else None
        if not profile_name or self._models is None:
            return None
        raw = await self._models.resolve_profile(workspace_id, str(profile_name))
        if raw is None:
            return None

        # One row per judge call; see `PgGuardrailGateway.judge` for why the
        # counter is what keeps the `(run_id, node_id)` dedupe from collapsing
        # N calls into one.
        calls = 0

        async def _complete(system: str, user: str) -> str:
            # Lazy: litellm loads only when a judge assertion actually runs.
            from tamtree_ai.providers.models import (
                ModelProfile,
                billed_cost_of_response,
                build_router,
            )

            nonlocal calls
            calls += 1
            profile = ModelProfile.model_validate(raw)
            router = build_router([profile])
            response = await router.acompletion(
                model=profile.name,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            )
            usage = getattr(response, "usage", None)
            await record_usage(
                self._engine,
                workspace_id=workspace_id,
                node_id=node_id(NS_EVAL, scope, str(calls)),
                provider=profile.provider,
                model=profile.model,
                tokens_in=int(getattr(usage, "prompt_tokens", 0) or 0),
                tokens_out=int(getattr(usage, "completion_tokens", 0) or 0),
                # What the provider says it charged, off the same response.
                # `None` when it offers no figure, which drops the row back
                # onto `record_usage`'s ladder exactly as before.
                cost_usd=billed_cost_of_response(response),
            )
            return str(response.choices[0].message.content or "")

        return _complete

    def _pii_check(self, workspace_id: str) -> Callable[[str], Awaitable[DetectorVerdict]] | None:
        """The `no_pii` seam: the registry's guardrail pii detector, or None
        (the assertion then fails closed with 'no pii detector wired')."""
        detector = self._registry.guardrails().get("pii")
        if detector is None:
            return None

        async def _check(text_: str) -> DetectorVerdict:
            return await detector.check(
                text_, GuardrailContext(workspace_id=workspace_id, direction="out")
            )

        return _check

    async def _step_results(
        self, conn: AsyncConnection, run_id: str, wanted: dict[str, set[str]]
    ) -> dict[str, StepResult]:
        """2.3: only the steps the case's assertions mention, and only the
        documents they read, so a 40-step flow costs a few reads per case."""
        if not wanted:
            return {}
        rows = (
            await conn.execute(
                text(
                    "SELECT node_id, status, output_ref, variables, sent, error"
                    " FROM run_steps WHERE run_id = :id AND node_id = ANY(:nodes)"
                ),
                {"id": run_id, "nodes": list(wanted)},
            )
        ).all()
        steps: dict[str, StepResult] = {}
        for row in rows:
            status = str(row.status)
            ports: dict[str, list[dict[str, Any]]] = {}
            if "output" in wanted.get(str(row.node_id), set()) and row.output_ref:
                doc = await self._store.get_json(str(row.output_ref))
                if isinstance(doc, dict):
                    ports = {k: v for k, v in doc.items() if isinstance(v, list)}
            error = _as_json(row.error, None)
            sent = _as_json(row.sent, None)
            steps[str(row.node_id)] = StepResult(
                status=(
                    "succeeded"
                    if status == "succeeded"
                    else "failed"
                    if status == "failed"
                    else "skipped"
                ),
                ports=ports,
                variables_after=_as_json(row.variables, None),
                sent=sent if isinstance(sent, dict) else None,
                dry_run=bool(isinstance(sent, dict) and sent.get("dry_run")),
                error=(error.get("message") or json.dumps(error))
                if isinstance(error, dict)
                else (str(error) if error else None),
            )
        return steps

    async def _run_result(
        self,
        workspace_id: str,
        run_id: str,
        answer: str | None,
        assertions: list[AnyAssertion] | None = None,
    ) -> RunResult:
        """The finished child run as the evaluator sees it: output text/json
        (the crew's final answer, or the pipeline's last output doc), the
        simulate-recorder's tool calls, and the run's captured metrics."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            run = (
                await conn.execute(
                    text("SELECT output_ref, started_at, completed_at FROM runs WHERE id = :id"),
                    {"id": run_id},
                )
            ).first()
            usage = (
                await conn.execute(
                    text(
                        "SELECT COALESCE(SUM(tokens_in + tokens_out), 0) AS tokens,"
                        " COALESCE(SUM(cost_usd), 0) AS cost"
                        " FROM run_steps WHERE run_id = :id"
                    ),
                    {"id": run_id},
                )
            ).first()
            output_ref = run.output_ref if run is not None else None
            if output_ref is None:
                step = (
                    await conn.execute(
                        text(
                            "SELECT output_ref FROM run_steps"
                            " WHERE run_id = :id AND output_ref IS NOT NULL"
                            " ORDER BY step_index DESC LIMIT 1"
                        ),
                        {"id": run_id},
                    )
                ).first()
                output_ref = step.output_ref if step is not None else None
            steps = await self._step_results(conn, run_id, mentioned_steps(assertions or []))

        output_text = answer or ""
        output_json: Any = None
        if output_ref:
            doc = await self._store.get_json(output_ref)
            if doc is not None:
                if not output_text:
                    output_text = _longest_text(doc)
                main = doc.get("main") if isinstance(doc, dict) else None
                if isinstance(main, list) and main and isinstance(main[0], dict):
                    output_json = main[0].get("json")

        tool_calls: list[ToolCall] = []
        recorded = await self._store.get_json(tool_calls_key(workspace_id, run_id))
        if isinstance(recorded, list):
            tool_calls = [
                ToolCall(name=str(call.get("name", "")), args=dict(call.get("args") or {}))
                for call in recorded
                if isinstance(call, dict)
            ]
        # The passages retrieval tools returned, in the order they came
        # back across the run — what the retrieval assertions rank.
        retrieved: list[RetrievedPassage] = []
        if isinstance(recorded, list):
            for call in recorded:
                passages = call.get("retrieved") if isinstance(call, dict) else None
                if isinstance(passages, list):
                    retrieved.extend(
                        RetrievedPassage.model_validate(passage)
                        for passage in passages
                        if isinstance(passage, dict) and passage.get("id") is not None
                    )

        latency_ms: int | None = None
        if run is not None and run.started_at is not None and run.completed_at is not None:
            latency_ms = int((run.completed_at - run.started_at).total_seconds() * 1000)
        return RunResult(
            output_text=output_text,
            output_json=output_json,
            tool_calls=tool_calls,
            cost_usd=float(usage.cost) if usage is not None else None,
            latency_ms=latency_ms,
            tokens=int(usage.tokens) if usage is not None else None,
            steps=steps,
            retrieved=retrieved,
        )

    async def evaluate_case_run(
        self,
        workspace_id: str,
        *,
        case_id: str,
        run_id: str,
        judge_profile_name: str | None,
        run_status: str,
        run_error: str | None = None,
        answer: str | None = None,
        turns: list[CaseTurnResult] | None = None,
    ) -> EvalCaseOutcome:
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            case = (
                await conn.execute(
                    text(
                        "SELECT name, input, assertions, weight, fixture"
                        " FROM eval_cases WHERE id = :id"
                    ),
                    {"id": case_id},
                )
            ).first()
        if case is None:
            return EvalCaseOutcome(
                case_id=case_id, run_id=run_id, passed=False, detail="eval case no longer exists"
            )
        name = str(case.name or "")
        weight = float(case.weight)
        try:
            parsed = evals_parse_assertions(_as_json(case.assertions, []))
        except Exception:
            parsed = []
        # 2.3: a workflow case may expect a step to fail (`step_status`,
        # `error_matches`), so a failed run is evaluated, not failed outright,
        # whenever its assertions speak about steps.
        speaks_about_steps = case.fixture is not None and bool(mentioned_steps(parsed))
        if run_status != "succeeded" and not (run_status == "failed" and speaks_about_steps):
            # Fail-closed: a failed/cancelled child run fails the case.
            detail = f"case run {run_status}"
            if run_error:
                detail += f": {run_error}"
            return EvalCaseOutcome(
                case_id=case_id,
                run_id=run_id,
                name=name,
                passed=False,
                weight=weight,
                detail=detail,
            )
        try:
            assertions = evals_parse_assertions(_as_json(case.assertions, []))
        except Exception as exc:  # fail-closed: stored assertions went stale
            return EvalCaseOutcome(
                case_id=case_id,
                run_id=run_id,
                name=name,
                passed=False,
                weight=weight,
                detail=f"stored assertions failed to parse: {exc}",
            )
        case_input = _as_json(case.input, {})
        input_text = _case_input_text(case_input if isinstance(case_input, dict) else {})
        ran: list[tuple[RunResult, str]] = []
        if turns:
            # A conversation case: each turn's run, with its own message.
            try:
                messages = [t.message for t in case_turns(case_input)]
            except (ValidationError, AttributeError):
                messages = []
            for index, done in enumerate(turns):
                turn_result = await self._run_result(
                    workspace_id, done.run_id, done.answer, assertions
                )
                ran.append((turn_result, messages[index] if index < len(messages) else ""))
            run_result, input_text = ran[-1]
        else:
            run_result = await self._run_result(workspace_id, run_id, answer, assertions)
        chat = await self._judge_chat(workspace_id, judge_profile_name, scope=f"case:{case_id}")
        ctx = EvalContext(
            judges=self._registry.judges(),
            judge_context={"chat": chat} if chat is not None else {},
            pii_check=self._pii_check(workspace_id),
        )
        result = await evals_evaluate_case(
            assertions, run_result, ctx, case_input=input_text, turns=ran
        )
        return EvalCaseOutcome(
            case_id=case_id,
            run_id=run_id,
            name=name,
            passed=result.passed,
            weight=weight,
            results=[item.model_dump(mode="json") for item in result.results],
        )

    # -- terminal write -------------------------------------------------------

    async def record_results(
        self,
        workspace_id: str,
        eval_run_id: str,
        *,
        outcomes: list[EvalCaseOutcome],
        error: str | None = None,
    ) -> float:
        score = 0.0
        if error is None:
            score = suite_score(
                CaseResult(passed=outcome.passed, weight=outcome.weight) for outcome in outcomes
            )
        results = [outcome.model_dump(mode="json") for outcome in outcomes]
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            await conn.execute(
                text(
                    "UPDATE eval_runs SET status = :status, score = :score, error = :error,"
                    " results = CAST(:results AS jsonb), completed_at = now()"
                    " WHERE id = :id"
                ),
                {
                    "status": "failed" if error is not None else "succeeded",
                    "score": score if error is None else None,
                    "error": error,
                    "results": json.dumps(results),
                    "id": eval_run_id,
                },
            )
        return score

    # -- Online quality ----------------------------------------------------

    async def list_online_targets(self) -> list[OnlineEvalTarget]:
        """Workspaces with sampling enabled. `workspaces` is the tenant root
        (no RLS on it — the policy column *is* its id), so this is the one
        deliberately cross-workspace read; the worker roles hold SELECT on it
        since 0022."""
        async with self._engine.begin() as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id,"
                        " COALESCE((settings->>CAST(:sample_key AS text))::double precision, 0)"
                        " AS sample_pct,"
                        " COALESCE((settings->>CAST(:delta_key AS text))::double precision,"
                        " CAST(:default_delta AS double precision)) AS drift_delta"
                        " FROM workspaces"
                        " WHERE COALESCE((settings->>CAST(:sample_key AS text))"
                        "::double precision, 0) > 0"
                    ),
                    {
                        "sample_key": _SAMPLE_PCT_SETTING,
                        "delta_key": _DRIFT_DELTA_SETTING,
                        "default_delta": _DEFAULT_DRIFT_DELTA,
                    },
                )
            ).all()
        return [
            OnlineEvalTarget(
                workspace_id=str(row.id),
                sample_pct=min(float(row.sample_pct), 100.0),
                drift_delta=float(row.drift_delta),
            )
            for row in rows
        ]

    async def sample_online_runs(
        self, workspace_id: str, *, sample_pct: float, lookback_hours: float
    ) -> list[OnlineSampleRun]:
        """N% of the window's completed prod runs: succeeded, not an eval
        child (`trigger_type != 'eval'`), a real published version
        (`flow_version >= 1` — editor test runs insert version 0), and not
        yet sampled. The NOT EXISTS anti-join is the idempotency mechanism:
        a re-run tick or an overlapping lookback re-offers only unjudged
        runs."""
        fraction = min(max(sample_pct, 0.0), 100.0) / 100.0
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            rows = (
                await conn.execute(
                    text(
                        "SELECT r.id, r.flow_id, r.flow_version FROM runs r"
                        " WHERE r.status = 'succeeded' AND r.trigger_type != 'eval'"
                        " AND r.flow_version >= 1"
                        " AND r.completed_at > now() - make_interval(hours => :lookback)"
                        " AND NOT EXISTS (SELECT 1 FROM online_eval_samples s"
                        "  WHERE s.run_id = r.id)"
                        " AND random() < :fraction"
                        " ORDER BY r.completed_at LIMIT :batch"
                    ),
                    {
                        "lookback": lookback_hours,
                        "fraction": fraction,
                        "batch": _SAMPLE_BATCH_LIMIT,
                    },
                )
            ).all()
        return [
            OnlineSampleRun(
                run_id=str(row.id), flow_id=str(row.flow_id), flow_version=int(row.flow_version)
            )
            for row in rows
        ]

    async def _online_input_text(self, workspace_id: str, run_id: str) -> str:
        """The sampled run's trigger input as the judge sees it (best-effort —
        an unreadable input just means the judge scores output-only)."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            row = (
                await conn.execute(
                    text("SELECT input_ref FROM runs WHERE id = :id"), {"id": run_id}
                )
            ).first()
        if row is None or not row.input_ref:
            return ""
        doc = await self._store.get_json(str(row.input_ref))
        if isinstance(doc, dict):
            main = doc.get("main")
            if isinstance(main, list) and main and isinstance(main[0], dict):
                payload = main[0].get("json")
                if isinstance(payload, dict):
                    return _case_input_text(payload)
        return ""

    async def _record_online_sample(
        self,
        workspace_id: str,
        *,
        run: "dict[str, Any]",
        score: float | None,
        rationale: str | None,
        error: str | None,
    ) -> None:
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            await conn.execute(
                text(
                    "INSERT INTO online_eval_samples"
                    " (workspace_id, run_id, flow_id, flow_version, score, rationale, error)"
                    " VALUES (:ws, :run_id, :flow_id, :version, :score, :rationale, :error)"
                ),
                {
                    "ws": workspace_id,
                    "run_id": run["run_id"],
                    "flow_id": run["flow_id"],
                    "version": run["flow_version"],
                    "score": score,
                    "rationale": (rationale or "")[:2_000] or None,
                    "error": error,
                },
            )

    async def judge_online_sample(
        self, workspace_id: str, *, run_id: str, flow_id: str, flow_version: int
    ) -> OnlineJudgeOutcome:
        """Score one sampled run 0..1 against the generic quality rubric via
        the workspace's eval judge profile and record the sample row.
        Fail-soft: any judge problem records an *error* row — the sample is
        consumed (the anti-join stops re-offering it) but never scored, so it
        cannot drag a rollup down. Idempotent: an activity retry that finds
        the row recorded replays it."""
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            existing = (
                await conn.execute(
                    text(
                        "SELECT score, error FROM online_eval_samples WHERE run_id = :run_id"
                        " ORDER BY created_at LIMIT 1"
                    ),
                    {"run_id": run_id},
                )
            ).first()
        if existing is not None:
            return OnlineJudgeOutcome(
                run_id=run_id,
                score=float(existing.score) if existing.score is not None else None,
                error=str(existing.error) if existing.error else None,
            )

        run = {"run_id": run_id, "flow_id": flow_id, "flow_version": flow_version}
        score: float | None = None
        rationale: str | None = None
        error: str | None = None
        try:
            result = await self._run_result(workspace_id, run_id, None)
            if not result.output_text:
                error = "run has no readable output"
            else:
                judge = self._registry.judges().get("llm")
                chat = await self._judge_chat(workspace_id, None, scope=f"online:{run_id}")
                if judge is None or chat is None:
                    error = "no eval judge model configured (eval_judge_model_profile setting)"
                else:
                    input_text = await self._online_input_text(workspace_id, run_id)
                    verdict = await judge.score(
                        _ONLINE_RUBRIC, input_text, result.output_text, {"chat": chat}
                    )
                    score = (min(5.0, max(1.0, float(verdict.score))) - 1.0) / 4.0
                    rationale = verdict.rationale
        except Exception as exc:  # fail-soft: observability must never raise
            error = f"judge failed: {exc}"
        await self._record_online_sample(
            workspace_id, run=run, score=score, rationale=rationale, error=error
        )
        return OnlineJudgeOutcome(run_id=run_id, score=score, error=error)

    async def rollup_quality(self, workspace_id: str, *, drift_delta: float) -> OnlineRollupResult:
        """Recompute the recent `quality_rollups` from the samples, then flag
        drift: a version whose 7-day sample-weighted rolling score sits more
        than `drift_delta` below its promotion-gate baseline
        (`flow_versions.eval_score`; no baseline — ungated publish — means no
        drift signal). Alerting is edge-triggered: the audit row lands only
        when no rollup in the window was already flagged."""
        alerts: list[str] = []
        async with self._engine.begin() as conn:
            await self._begin(conn, workspace_id)
            upserted = await conn.execute(
                text(
                    "INSERT INTO quality_rollups"
                    " (workspace_id, flow_id, flow_version, day, sample_count, avg_score,"
                    "  updated_at)"
                    " SELECT :ws, s.flow_id, s.flow_version,"
                    "  (s.created_at AT TIME ZONE 'UTC')::date,"
                    "  COUNT(s.score), AVG(s.score), now()"
                    " FROM online_eval_samples s"
                    " WHERE s.created_at > now() - make_interval(days => :window)"
                    "  AND s.score IS NOT NULL"
                    " GROUP BY s.flow_id, s.flow_version, (s.created_at AT TIME ZONE 'UTC')::date"
                    " ON CONFLICT (workspace_id, flow_id, flow_version, day)"
                    " DO UPDATE SET sample_count = EXCLUDED.sample_count,"
                    "  avg_score = EXCLUDED.avg_score, updated_at = now()"
                ),
                {"ws": workspace_id, "window": _ROLLUP_WINDOW_DAYS},
            )
            rolling = (
                await conn.execute(
                    text(
                        "SELECT r.flow_id, r.flow_version,"
                        " SUM(r.avg_score * r.sample_count)"
                        "  / NULLIF(SUM(r.sample_count), 0) AS rolling,"
                        " SUM(r.sample_count) AS samples,"
                        " BOOL_OR(r.drift_alert) AS already_alerting,"
                        " v.eval_score AS baseline"
                        " FROM quality_rollups r"
                        " JOIN flow_versions v"
                        "  ON v.flow_id = r.flow_id AND v.version = r.flow_version"
                        " WHERE r.day > (now() AT TIME ZONE 'UTC')::date - 7"
                        " GROUP BY r.flow_id, r.flow_version, v.eval_score"
                    )
                )
            ).all()
            for row in rolling:
                if row.baseline is None or row.rolling is None:
                    continue
                if int(row.samples) < _DRIFT_MIN_SAMPLES:
                    continue
                if float(row.baseline) - float(row.rolling) <= drift_delta:
                    continue
                await conn.execute(
                    text(
                        "UPDATE quality_rollups SET drift_alert = true, updated_at = now()"
                        " WHERE flow_id = :flow_id AND flow_version = :version"
                        "  AND day = (SELECT MAX(day) FROM quality_rollups"
                        "   WHERE flow_id = :flow_id AND flow_version = :version"
                        "    AND day > (now() AT TIME ZONE 'UTC')::date - 7)"
                    ),
                    {"flow_id": str(row.flow_id), "version": int(row.flow_version)},
                )
                if not row.already_alerting:
                    await conn.execute(
                        text(
                            "INSERT INTO audit_log (workspace_id, actor_role, action,"
                            " target_type, target_id, outcome, metadata)"
                            " VALUES (:ws, 'system', 'online_eval.drift_alert', 'flow',"
                            " :target, 'success', CAST(:metadata AS jsonb))"
                        ),
                        {
                            "ws": workspace_id,
                            "target": str(row.flow_id),
                            "metadata": json.dumps(
                                {
                                    "flow_version": int(row.flow_version),
                                    "rolling_score": round(float(row.rolling), 4),
                                    "baseline_score": round(float(row.baseline), 4),
                                    "drift_delta": drift_delta,
                                    "samples": int(row.samples),
                                }
                            ),
                        },
                    )
                    alerts.append(f"{row.flow_id}:{row.flow_version}")
        return OnlineRollupResult(rollups=int(upserted.rowcount or 0), drift_alerts=alerts)
