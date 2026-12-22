"""One-shot jobs: knowledge ingest, composer, step test, skill scan, package resolve,
privacy erase.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
)

# Aliased, never imported under its own name. `temporalio.exceptions.TimeoutError`
# is **not** a subclass of the builtin — it descends from `FailureError` — and the
# two `except TimeoutError:` clauses below are catching the *builtin* one that
# `workflow.wait_condition(timeout=...)` raises. Importing it plainly would
# silently rebind those clauses to a class they can never see.
from temporalio.exceptions import TimeoutError as ActivityTimeoutError

with workflow.unsafe.imports_passed_through():
    from tamtree_engine.activities.codepackages import CodePackageActivities
    from tamtree_engine.activities.composer import ComposerActivities
    from tamtree_engine.activities.crew import CrewActivities
    from tamtree_engine.activities.knowledge import KbIngestActivities
    from tamtree_engine.activities.pipeline import PipelineActivities
    from tamtree_engine.activities.skillscan import SkillScanActivities
    from tamtree_engine.models import (
        CodePackageResolveFail,
        CodePackageResolveInput,
        CodePackageResolveResult,
        ComposerTurnFail,
        ComposerTurnInput,
        ComposerTurnResult,
        IngestPlan,
        IngestResult,
        KbIngestComplete,
        KbIngestFail,
        KbIngestInput,
        PrivacyEraseInput,
        SkillScanFail,
        SkillScanInput,
        SkillScanResult,
        StepTestInput,
        StepTestOutcome,
        StepTestRun,
    )


from tamtree_engine.workflows._shared import (
    _HOUSEKEEPING_RETRY,
    _HOUSEKEEPING_TIMEOUT,
    _error_message,
)

_INGEST_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2), backoff_coefficient=2.0, maximum_attempts=3
)
_INGEST_TIMEOUT = timedelta(minutes=30)
_INGEST_HEARTBEAT = timedelta(seconds=90)
# One composer turn: a bounded agent loop (MAX_MODEL_CALLS) over tool
# calls that only touch an in-memory draft, so 10 minutes is generous. Single
# attempt — see `ComposerWorkflow`.
_COMPOSER_TIMEOUT = timedelta(minutes=10)
_COMPOSER_HEARTBEAT = timedelta(seconds=90)
_COMPOSER_RETRY = RetryPolicy(maximum_attempts=1)


def _ingest_error_message(error: ActivityError, plan: IngestPlan) -> str:
    """The message a KB document's `error` field carries.

    Everything but a timeout reads better as whatever the pipeline raised, so
    that is the default. A timeout does not: what reached the user was
    `activity Heartbeat timeout`, which names a Temporal mechanism, says nothing
    about their document, and gives no hint that size was the cause. It was the
    single most confusing thing about the 20 MB PDF failure — three identical
    lines naming a concept the user has never heard of.

    Named rather than inlined at the call site so the string is testable without
    a workflow environment.

    Matched against `ActivityTimeoutError` — Temporal's, not the builtin. They
    are unrelated classes (see the import), so testing this against the builtin
    would pass while the real heartbeat timeout fell straight through to the
    default branch and printed the very string this exists to replace.
    """
    cause = error.cause
    if isinstance(cause, ActivityTimeoutError):
        what = plan.title or plan.uri or "This document"
        return (
            f"{what} took too long to process and was stopped after"
            f" {int(_INGEST_TIMEOUT.total_seconds() // 60)} minutes."
            " Very large or scanned documents can exceed it — try splitting it into"
            " smaller documents, or removing pages that are images rather than text."
        )
    return _error_message(error)


@workflow.defn
class KbIngestWorkflow:
    """Durable KB document ingestion (tamtree-system namespace). Flips the
    document to `ingesting`, runs the heavy fetch → parse → chunk → embed →
    upsert pipeline (retried, heartbeated), and records the terminal status
    (`ready` + chunk_count, or `error`) so the KB UI reflects progress even
    across worker restarts. Ingestion shares no run row with the run engine —
    it is system work, not a user run."""

    @workflow.run
    async def run(self, inp: KbIngestInput) -> IngestResult:
        plan = await workflow.execute_activity_method(
            KbIngestActivities.prepare_ingest,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        try:
            result: IngestResult = await workflow.execute_activity_method(
                KbIngestActivities.run_ingest,
                plan,
                start_to_close_timeout=_INGEST_TIMEOUT,
                heartbeat_timeout=_INGEST_HEARTBEAT,
                retry_policy=_INGEST_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                KbIngestActivities.fail_ingest,
                KbIngestFail(
                    workspace_id=inp.workspace_id,
                    document_id=inp.document_id,
                    error=_ingest_error_message(error, plan),
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            raise
        await workflow.execute_activity_method(
            KbIngestActivities.complete_ingest,
            KbIngestComplete(
                workspace_id=inp.workspace_id,
                document_id=inp.document_id,
                chunk_count=result.chunk_count,
            ),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        return result


@workflow.defn
class ComposerWorkflow:
    """One workflow-composer turn (tamtree-system namespace).

    A single activity, wrapped so that *every* failure path still terminates
    the panel's SSE stream. The runner reports its own failures on the stream
    (`composer_done(status="failed")` + `run_failed`) and only raises for the
    crashes it cannot narrate — a missing input document, an unresolvable model
    profile, a worker lost mid-turn. `fail_composer_turn` is the backstop for
    exactly those: without it the panel would tail an open connection forever.

    Single attempt: a composer turn has no checkpoint, so a retry re-spends
    tokens redoing edits the user has already watched stream in. Fail loud.

    Composing shares no run row with the run engine — it is an editing session,
    not a run, so there is no status to transition and nothing to
    finalize beyond the stream itself."""

    @workflow.run
    async def run(self, inp: ComposerTurnInput) -> ComposerTurnResult:
        try:
            result: ComposerTurnResult = await workflow.execute_activity_method(
                ComposerActivities.run_composer_turn,
                inp,
                start_to_close_timeout=_COMPOSER_TIMEOUT,
                heartbeat_timeout=_COMPOSER_HEARTBEAT,
                retry_policy=_COMPOSER_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                ComposerActivities.fail_composer_turn,
                ComposerTurnFail(
                    turn_id=inp.turn_id,
                    workspace_id=inp.workspace_id,
                    # Sanitized: the raw cause can carry a provider error body,
                    # and this string is rendered in the panel.
                    message="The composer could not finish this turn.",
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            workflow.logger.warning("composer turn failed: %s", _error_message(error))
            raise
        return result


#: A Test step is answered in a request, so it is bounded
#: like one — longer than a model call, far shorter than a run's step.
_STEP_TEST_TIMEOUT = timedelta(minutes=5)


@workflow.defn
class StepTestWorkflow:
    """One ephemeral Test step, on the worker that
    runs the flow's steps, through the same step machinery a run uses — so a
    Test step and a run of the same step cannot behave differently, and tenant
    code never executes in the API process.

    Not a run: no run row, no step record, no event. The unknown upstream
    steps run first, in order, then the tested step; it stops at the first
    step that does not succeed. One attempt each: a retry would repeat a live
    send the author confirmed once."""

    @workflow.run
    async def run(self, inp: StepTestRun) -> StepTestOutcome:
        outcome = StepTestOutcome()
        variables = dict(inp.variables)
        for index, node_id in enumerate(inp.steps):
            last = index == len(inp.steps) - 1
            result = await workflow.execute_activity_method(
                PipelineActivities.test_step,
                StepTestInput(
                    run=inp.run,
                    node_id=node_id,
                    inputs_ref=inp.inputs_ref if last else None,
                    item_index=inp.item_index if last else None,
                    variables=variables,
                ),
                start_to_close_timeout=_STEP_TEST_TIMEOUT,
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
            outcome.results.append(result)
            if result.status != "succeeded":
                break
            if result.variables_after is not None:
                variables = dict(result.variables_after)
        return outcome


@workflow.defn
class PrivacyEraseWorkflow:
    """GDPR erase (tamtree-system): the worker-only slice of a subject
    erase — deletes the LangGraph thread store for the subject's conversations.
    Run history, memories, KB docs, and the end_user rows are purged
    synchronously by `POST /api/privacy/erase`; only the `threads` schema is
    unreachable from the API role, so it is erased here."""

    @workflow.run
    async def run(self, inp: PrivacyEraseInput) -> None:
        if not inp.conversation_ids:
            return
        await workflow.execute_activity_method(
            CrewActivities.erase_threads,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class SkillScanWorkflow:
    """Async skill scan (tamtree-system). Upgrades the interim
    synchronous scan: load the SKILL.md version, run the secret/entropy +
    injection heuristics + size scan behind the `SkillScanGateway` seam, persist
    the verdict, and — on a clean/pending → quarantined flip — detach the version
    from every agent and write an audit row. Dispatched best-effort on skill
    create/edit and on a workspace policy change; it shares no run row with the
    run engine (system housekeeping, not a user run).

    One bounded activity does the work (scanning markdown is fast). Fail-closed:
    if the scan cannot complete after retries, the version is left
    `pending` — still non-attachable per the attach checks — never `clean`."""

    @workflow.run
    async def run(self, inp: SkillScanInput) -> SkillScanResult:
        try:
            return await workflow.execute_activity_method(
                SkillScanActivities.run_skill_scan,
                inp,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                SkillScanActivities.mark_scan_failed,
                SkillScanFail(
                    workspace_id=inp.workspace_id,
                    skill_version_id=inp.skill_version_id,
                    error=_error_message(error),
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            raise


@workflow.defn
class CodePackageResolveWorkflow:
    """Async package resolution (tamtree-system). Query the public
    registry for each declared package, fill a blank version with the newest
    available **once**, and record exact versions plus registry hashes as a
    lockfile on the `code_package_sets` row. Dispatched best-effort on flow save;
    it shares no run row with the run engine (system housekeeping).

    One bounded activity does the work (a handful of registry metadata calls).
    Fail-closed: if resolution cannot complete after retries the set is
    marked `failed`, never `ready` — and execution against a non-ready set is a
    plain node error, so an unresolvable package can never become an implicit
    registry fetch inside a run."""

    @workflow.run
    async def run(self, inp: CodePackageResolveInput) -> CodePackageResolveResult:
        try:
            return await workflow.execute_activity_method(
                CodePackageActivities.resolve_code_packages,
                inp,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError as error:
            await workflow.execute_activity_method(
                CodePackageActivities.mark_resolve_failed,
                CodePackageResolveFail(
                    workspace_id=inp.workspace_id,
                    package_set_id=inp.package_set_id,
                    error=_error_message(error),
                ),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            raise
