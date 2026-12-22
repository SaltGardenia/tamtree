"""Trigger workflows: schedule and poll fires, poll samples, digests."""

import asyncio
import contextlib
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    CancelledError,
    WorkflowAlreadyStartedError,
)

with workflow.unsafe.imports_passed_through():
    from tamtree_engine.activities.digest import DigestActivities
    from tamtree_engine.activities.pipeline import PipelineActivities
    from tamtree_engine.digest import release_due_at
    from tamtree_engine.models import (
        DigestReleaseInput,
        DigestSignal,
        DigestWorkflowInput,
        FinalizeRunInput,
        PollFireInput,
        PollSampleInput,
        PollSampleOutcome,
        RecordPollErrorInput,
        RunInput,
        ScheduleFireInput,
    )


from tamtree_engine.workflows._shared import (
    _HOUSEKEEPING_RETRY,
    _HOUSEKEEPING_TIMEOUT,
    _RETRY_CEILING,
    _error_message,
    _run_error,
)
from tamtree_engine.workflows.pipeline import (
    PipelineWorkflow,
)

#: A polling trigger's fetch reaches a tenant's own endpoint, so it backs off
#: further before giving up and recording a fail-soft health error.
_POLL_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    backoff_coefficient=2.0,
    maximum_interval=_RETRY_CEILING,
    maximum_attempts=3,
)

#: A sample fetch is one request with no retries; the editor waits on it.
_POLL_SAMPLE_TIMEOUT = timedelta(seconds=60)


async def _fail_undispatched_run(run: RunInput, error: BaseException) -> None:
    """Terminalize a run row whose workflow never started.

    The trigger workflows commit the run row in an activity and *then* start
    the child. Between those two steps the run belongs to nobody: if the
    dispatch fails, no `PipelineWorkflow` exists to finalize it. Best-effort —
    the fire is failing anyway, and a second failure here helps no one.
    """
    err = _run_error(error)
    try:
        await workflow.execute_activity_method(
            PipelineActivities.finalize_run,
            FinalizeRunInput(run=run, status="failed", error=err),
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
    except Exception:
        workflow.logger.warning(
            "could not finalize undispatched run %s (ref=%s)", run.run_id, err.ref, exc_info=True
        )


@workflow.defn
class ScheduleFireWorkflow:
    """One Temporal-Schedule fire: create the run row ("created
    by the schedule"), then start the `PipelineWorkflow` child on the flow's
    queue and complete — ABANDON keeps the child running, so the Schedule's
    skip overlap policy meters *fires*, never long pipelines."""

    @workflow.run
    async def run(self, inp: ScheduleFireInput) -> str | None:
        start = await workflow.execute_activity_method(
            PipelineActivities.create_scheduled_run,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        if start is None:  # deactivated/unpublished between fire and run
            return None
        run = RunInput(
            run_id=start.run_id,
            flow_id=inp.flow_id,
            flow_version=start.flow_version,
            workspace_id=inp.workspace_id,
        )
        try:
            # A replayed fire may find its run already started — idempotent.
            with contextlib.suppress(WorkflowAlreadyStartedError):
                await workflow.start_child_workflow(
                    PipelineWorkflow.run,
                    run,
                    id=f"run-{start.run_id}",
                    task_queue=start.task_queue,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                )
        except (asyncio.CancelledError, CancelledError):
            raise
        except Exception as error:
            # The run row is already committed. If the child never
            # starts, nothing else will ever finalize it — it would sit
            # `queued` forever, which every surface reads as "about to run".
            await _fail_undispatched_run(run, error)
            raise
        return start.run_id


@workflow.defn
class PollFireWorkflow:
    """One polling-trigger fire: fetch + dedupe in an activity,
    then — only when there is something new — start the `PipelineWorkflow`
    child on the flow's queue (`ScheduleFireWorkflow` pattern: the run row and
    cursor advance commit atomically in the activity, ABANDON keeps the child
    running so the Schedule's SKIP overlap policy meters *fires*, never
    pipelines).

    Fail-soft: the fetch/dedupe activity retries a bounded number of times;
    on final failure the workflow records a sanitized error on `trigger_state`
    and completes, so one broken endpoint never blocks the Schedule or other
    tenants. `per_item` mode returns several runs — one child each.
    """

    @workflow.run
    async def run(self, inp: PollFireInput) -> list[str]:
        try:
            triggered = await workflow.execute_activity_method(
                PipelineActivities.execute_poll,
                inp,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=_POLL_RETRY,
            )
        except ActivityError as error:
            # Bounded retries exhausted: record the sanitized error and complete
            # (observability never blocks execution).
            await workflow.execute_activity_method(
                PipelineActivities.record_poll_error,
                RecordPollErrorInput(fire=inp, message=_error_message(error)),
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            return []
        started: list[str] = []
        for run in triggered:
            child = RunInput(
                run_id=run.run_id,
                flow_id=inp.flow_id,
                flow_version=run.flow_version,
                workspace_id=inp.workspace_id,
            )
            try:
                # A replayed fire may find its run already started — idempotent;
                # ABANDON keeps the child running so SKIP overlap meters *fires*.
                with contextlib.suppress(WorkflowAlreadyStartedError):
                    await workflow.start_child_workflow(
                        PipelineWorkflow.run,
                        child,
                        id=f"run-{run.run_id}",
                        task_queue=run.task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    )
            except (asyncio.CancelledError, CancelledError):
                raise
            except Exception as error:  # See `ScheduleFireWorkflow`
                await _fail_undispatched_run(child, error)
                raise
            started.append(run.run_id)
        return started


# Continue-As-New bound for `DigestWorkflow`: each added item is one signal and
# usually one status read, so 200 keeps a busy key's history to roughly a
# thousand events however long the client keeps commenting.
_DIGEST_SIGNALS_BEFORE_CONTINUE = 200


@workflow.defn
class PollSampleWorkflow:
    """ "Fetch sample now" — one fetch of a polling
    trigger's source on the draft, answered to the API in the request. Runs on
    tq-io like a fire (fairness: a sample is a poll), but it is not a fire:
    no Schedule, no trigger row, no run. One attempt — the author pressed a
    button once, and a retry would be a second request to their endpoint."""

    @workflow.run
    async def run(self, inp: PollSampleInput) -> PollSampleOutcome:
        return await workflow.execute_activity_method(
            PipelineActivities.sample_poll,
            inp,
            start_to_close_timeout=_POLL_SAMPLE_TIMEOUT,
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


@workflow.defn
class DigestWorkflow:
    """Digest: one workflow per `(workspace, digest name, key)`,
    started by the first *Add to Digest* for the key and signalled by every
    later one (`signal_with_start`). Temporal handles one workflow id at a
    time, which is what makes concurrent adds to one key safe without a lock.

    The items are rows, not history: a signal says only *when*, and the
    loop re-reads the key's count and first/last times from the database. It
    releases at `min(last + quiet, first + max_wait)`, at once when
    `max_items` are waiting, or on a `release_now` signal (DG3, *Release
    now*). A release claims the rows and creates the run in one activity
    transaction, then starts `PipelineWorkflow` exactly as `PollFireWorkflow`
    does. When nothing is waiting, the workflow ends — it only exists while
    items do.

    A digest that is no longer active (deactivated, unpublished) ends the
    workflow and leaves its rows waiting; activation starts it again."""

    def __init__(self) -> None:
        self._signals = 0  # this run's signals, for the Continue-As-New bound
        self._unseen = 0  # signals since the last status read
        self._release_now = False

    @workflow.signal
    def item_added(self, signal: DigestSignal) -> None:
        self._signals += 1
        self._unseen += 1

    @workflow.signal
    def release_now(self) -> None:
        self._release_now = True

    @workflow.run
    async def run(self, inp: DigestWorkflowInput) -> int:
        key = inp.key
        release_seq = inp.release_seq
        started = 0
        release_at_once = False
        while True:
            if (
                self._signals >= _DIGEST_SIGNALS_BEFORE_CONTINUE
                or workflow.info().is_continue_as_new_suggested()
            ):
                # The items are in the database, so nothing is carried but the
                # release counter that keeps idempotency keys unique.
                workflow.continue_as_new(DigestWorkflowInput(key=key, release_seq=release_seq))
            self._unseen = 0
            status = await workflow.execute_activity_method(
                DigestActivities.digest_status,
                key,
                start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            settings = status.settings
            if settings is None or status.count == 0 or status.first_at is None:
                if self._unseen:
                    continue  # an add landed while we were reading
                return started
            due_now = release_at_once or self._release_now or status.count >= settings.max_items
            if not due_now:
                due = release_due_at(
                    first_at=status.first_at,
                    last_at=status.last_at or status.first_at,
                    settings=settings,
                )
                remaining = (due - workflow.now()).total_seconds()
                if remaining > 0:
                    try:
                        await workflow.wait_condition(
                            lambda: self._unseen > 0 or self._release_now,
                            timeout=timedelta(seconds=remaining),
                        )
                        continue  # a new item restarts the quiet period: read again
                    except TimeoutError:
                        pass
            self._release_now = False
            release = await workflow.execute_activity_method(
                DigestActivities.release_digest,
                DigestReleaseInput(key=key, release_seq=release_seq),
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=_HOUSEKEEPING_RETRY,
            )
            if release.retry_after_s is not None:
                # Admission refused (budget, quota, inactive flow): nothing was
                # claimed. Ask again later, or sooner on *Release now*.
                with contextlib.suppress(TimeoutError):
                    await workflow.wait_condition(
                        lambda: self._release_now,
                        timeout=timedelta(seconds=release.retry_after_s),
                    )
                release_at_once = True
                continue
            release_at_once = release.more_waiting
            if not release.runs or release.flow_id is None:
                continue
            release_seq += 1
            for triggered in release.runs:
                child = RunInput(
                    run_id=triggered.run_id,
                    flow_id=release.flow_id,
                    flow_version=triggered.flow_version,
                    workspace_id=key.workspace_id,
                )
                try:
                    # ABANDON: the release is done once the run has started; the
                    # run's own retries and error flow take it from there.
                    with contextlib.suppress(WorkflowAlreadyStartedError):
                        await workflow.start_child_workflow(
                            PipelineWorkflow.run,
                            child,
                            id=f"run-{triggered.run_id}",
                            task_queue=triggered.task_queue,
                            parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        )
                except (asyncio.CancelledError, CancelledError):
                    raise
                except Exception as error:  # See `ScheduleFireWorkflow`
                    # The rows belong to this run now, so the failed run is
                    # where the author finds them; the key carries on.
                    await _fail_undispatched_run(child, error)
                    continue
                started += 1
