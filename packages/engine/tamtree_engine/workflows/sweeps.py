"""Periodic sweeps and housekeeping: queues, stranded runs, runtimes, app builds,
garbage collection, retention, partitions, search, guardrail drift.
"""

import asyncio
import contextlib
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    WorkflowAlreadyStartedError,
)

with workflow.unsafe.imports_passed_through():
    from tamtree_engine.activities.app_builds import AppBuildActivities
    from tamtree_engine.activities.conversations import ConversationQueueActivities
    from tamtree_engine.activities.digest import DigestActivities
    from tamtree_engine.activities.guardrails import GuardrailActivities
    from tamtree_engine.activities.knowledge import KbIngestActivities
    from tamtree_engine.activities.pipeline import PipelineActivities
    from tamtree_engine.activities.runtimes import WorkspaceRuntimeActivities
    from tamtree_engine.activities.stranded_runs import StrandedRunActivities
    from tamtree_engine.models import (
        AppBuildInput,
        AppBuildResult,
        AppBuildScan,
        AppBuildSweepInput,
        AppBuildSweepResult,
        AppBuildTarget,
        AppDeploymentReconcileResult,
        AppImageGcInput,
        AppImageGcResult,
        AssetExpiryInput,
        AssetExpiryResult,
        AssetTrashPurgeInput,
        AssetTrashPurgeResult,
        BinaryGcInput,
        BinaryGcResult,
        ConversationQueueSweepInput,
        ConversationQueueSweepResult,
        DigestSweepInput,
        DigestSweepResult,
        EgressGatewayResult,
        GuardrailDriftInput,
        GuardrailDriftTickResult,
        KbIngestInput,
        KbSyncScan,
        KbSyncSweepInput,
        KbSyncSweepResult,
        PartitionMaintenanceInput,
        PartitionMaintenanceResult,
        ResumeTokenSweepInput,
        ResumeTokenSweepResult,
        RuntimeReconcileInput,
        RuntimeReconcileResult,
        RuntimeSweepInput,
        RuntimeSweepResult,
        RuntimeSweepScan,
        SearchReconcileInput,
        SearchReconcileResult,
        StrandedRunSweepInput,
        StrandedRunSweepResult,
        TraceRetentionInput,
        TraceRetentionResult,
    )

    # The sweep names the ingest queue directly. Every other child start
    # here is a *run*, whose queue is chosen per flow by an activity;
    # an ingest has no flow and has always been TQ_HEAVY, so there is nothing
    # to decide and nothing to carry through history. The `code_run`
    # activity names TQ_DEFAULT the same way: where Code steps run.
    from tamtree_engine.runtime import TQ_HEAVY
    from tamtree_engine.targets.models import TargetRecheckInput, TargetRecheckResult

from tamtree_engine.workflows._shared import (
    _HOUSEKEEPING_RETRY,
    _HOUSEKEEPING_TIMEOUT,
)
from tamtree_engine.workflows.jobs import (
    KbIngestWorkflow,
)

# GC sweeps the whole `ws/` listing (bounded by `max_deletes` deletes, but
# the listing itself can be large), so it gets a roomier start-to-close than the
# per-workspace housekeeping calls.
_GC_TIMEOUT = timedelta(minutes=15)


@workflow.defn
class ConversationQueueSweepWorkflow:
    """Chat midturn message (tamtree-system, design): every 60 s, start
    the queued chat turns whose own advance was missed, and expire the ones
    that waited past `queue_ttl`. Overlap SKIP, like the other sweeps: the
    next tick re-reads what is still waiting, so a skipped one loses nothing.
    The advance's compare-and-swap makes a tick racing a turn's own ending
    safe."""

    @workflow.run
    async def run(self, inp: ConversationQueueSweepInput) -> ConversationQueueSweepResult:
        return await workflow.execute_activity_method(
            ConversationQueueActivities.sweep_conversation_queues,
            inp,
            start_to_close_timeout=timedelta(minutes=2),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class StrandedRunSweepWorkflow:
    """(tamtree-system): every 5 minutes, fail the
    `queued` runs whose workflow never started, so their concurrency slots come
    back. Overlap SKIP, like the other sweeps: the next tick re-reads what is
    still stranded."""

    @workflow.run
    async def run(self, inp: StrandedRunSweepInput) -> StrandedRunSweepResult:
        return await workflow.execute_activity_method(
            StrandedRunActivities.sweep_stranded_runs,
            inp,
            start_to_close_timeout=timedelta(minutes=2),
            heartbeat_timeout=timedelta(seconds=30),
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class KbSyncSweepWorkflow:
    """Scheduled KB re-sync (tamtree-system): every 30 minutes, find
    the knowledge bases whose sync period has elapsed and start one
    `KbIngestWorkflow` per re-fetchable document.

    **One schedule for all knowledge bases, not one Schedule each.** Per-KB
    Temporal Schedules would put a create/update/delete/drift-repair lifecycle
    behind a setting whose finest grain is six hours — real ops surface bought
    for no precision. The sweep is the same shape as
    `PartitionMaintenanceWorkflow`: a system tick, overlap SKIP, an idempotent
    scan.

    **The children are abandoned on purpose.** An ingest is a document's own
    durable unit of work — it owns its status machine and its retries — so it
    must outlive the tick that noticed it was due. `ParentClosePolicy.ABANDON`
    says exactly that, and it is what makes a slow sweep safe to skip.

    Fanning out here rather than inside the scan activity is what keeps the seam
    a *query*: `KbSyncScanner` reads rows and stamps rows, and never needs a
    Temporal client of its own.
    """

    @workflow.run
    async def run(self, inp: KbSyncSweepInput) -> KbSyncSweepResult:
        scan: KbSyncScan = await workflow.execute_activity_method(
            KbIngestActivities.scan_due_kbs,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        started = 0
        for kb in scan.kbs:
            for document_id in kb.document_ids:
                # Deterministic per (document, tick): a replay re-derives the
                # same id and the suppression makes the second attempt a no-op,
                # so a worker lost mid-fan-out cannot double-ingest a document
                # it had already started.
                with contextlib.suppress(WorkflowAlreadyStartedError):
                    await workflow.start_child_workflow(
                        KbIngestWorkflow.run,
                        KbIngestInput(workspace_id=kb.workspace_id, document_id=document_id),
                        id=f"kb-sync-{document_id}-{workflow.info().run_id}",
                        task_queue=TQ_HEAVY,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    )
                started += 1
        # Stamped last: see `mark_kbs_synced`. A tick that dies here leaves the
        # KBs due, and the content-hash skip makes the repeat nearly free.
        await workflow.execute_activity_method(
            KbIngestActivities.mark_kbs_synced,
            scan,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        return KbSyncSweepResult(knowledge_bases=len(scan.kbs), documents=started)


# Batch 3: reconciling one runtime is a Helm apply plus a gRPC handshake
# against a pod that may be pulling an image on a cold node. A minute is roomy
# for the steady-state case (one dial) and still short enough that a wedged
# apply is retried rather than holding the tick.
_RUNTIME_RECONCILE_TIMEOUT = timedelta(seconds=60)
# Two attempts, not three: the sweep runs every health interval, so a runtime
# that fails both attempts is retried in under a minute anyway by the next tick.
# Burning more attempts here only lengthens the tick that is already failing.
_RUNTIME_RECONCILE_RETRY = RetryPolicy(maximum_attempts=2)
#: Concurrent reconciles per tick. Each is one Helm apply and one dial, so the
#: ceiling is about being polite to the API server rather than about this
#: worker's CPU.
_RUNTIME_FAN_OUT = 8

#: Batch 6 Pipeline B. A build is a package install and a few layers pushed
#: to a registry — minutes, not seconds, and nothing like the reconcile above.
_APP_BUILD_TIMEOUT = timedelta(minutes=15)
#: One attempt. A build that failed left a reason on the version row, and the
#: publisher is the one who has to act on it; retrying it here would spend
#: fifteen more minutes reproducing a message they can already read. A version
#: whose *worker* died is picked up again by the next scan, which is a different
#: case and the one retries would have been for.
_APP_BUILD_RETRY = RetryPolicy(maximum_attempts=1)
#: Concurrent builds per tick. Bounded by what one BuildKit can usefully do at
#: once, not by this worker — the worker is waiting on a daemon, and letting
#: twenty builds queue inside it would only move the queue somewhere with less
#: visibility.
_APP_BUILD_FAN_OUT = 3


@workflow.defn
class WorkspaceRuntimeSweepWorkflow:
    """Batch 3 App Runtime reconciliation (tamtree-system): the actuator
    behind `workspace_runtimes`.

    Every tick asks which runtimes need attention — anything not `ready`, plus
    the `ready` ones whose health report has aged out — and reconciles each one:
    install or roll the workspace's chart, dial the pod, write back what it
    said about itself. Nothing else writes observed state, which is what lets
    every reader treat the row as fact rather than as an intention.

    **The health interval is a security parameter.** The isolation floor is
    checked at admission against the *stored* isolation report, so a runtime
    that stops meeting the floor keeps admitting work until this sweep notices.
    That is the trade the ledger makes deliberately (admission runs on the API
    process, which has no business dialing a tenant's pod), and this tick is the
    other half of it.

    **One failing runtime is not the fleet's problem.** Each workspace gets its
    own activity, its own retry budget and its own failure: a tenant whose
    cluster is having a bad minute does not delay anyone else's reconcile, and
    the tick reports how many failed rather than failing itself. A sweep that
    raised would be retried whole by the schedule, re-reconciling every healthy
    runtime to get back to the one that was broken.
    """

    @workflow.run
    async def run(self, inp: RuntimeSweepInput) -> RuntimeSweepResult:
        # The gateway first, and the order is the only ordering constraint in
        # this workflow. A runtime installed later in this tick may start making
        # requests the moment its pod is up, and a listener that is not there
        # yet is a tenant's first Code step failing to connect. The reverse — a
        # listener for a pod that does not exist yet — costs nothing.
        #
        # Not gathered with the fan-out, and not allowed to fail the tick: a
        # gateway that could not be applied leaves every tenant on the last
        # policy that rendered, which is a stale allowlist rather than an open
        # one, and no reason to stop reconciling the fleet's health.
        try:
            gateway: EgressGatewayResult = await workflow.execute_activity_method(
                WorkspaceRuntimeActivities.reconcile_egress_gateway,
                inp,
                start_to_close_timeout=_RUNTIME_RECONCILE_TIMEOUT,
                # Two attempts, like a per-workspace reconcile and for the same
                # reason with more force: this is one `helm upgrade` against the
                # whole fleet's policy, the next tick is a minute away, and
                # burning five attempts on a cluster that is refusing applies
                # only lengthens a tick that is already failing.
                retry_policy=_RUNTIME_RECONCILE_RETRY,
            )
        except ActivityError:
            gateway = EgressGatewayResult()
        scan: RuntimeSweepScan = await workflow.execute_activity_method(
            WorkspaceRuntimeActivities.scan_runtimes,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        semaphore = asyncio.Semaphore(_RUNTIME_FAN_OUT)

        async def _one(workspace_id: str) -> RuntimeReconcileResult | None:
            async with semaphore:
                try:
                    return await workflow.execute_activity_method(
                        WorkspaceRuntimeActivities.reconcile_runtime,
                        RuntimeReconcileInput(workspace_id=workspace_id),
                        start_to_close_timeout=_RUNTIME_RECONCILE_TIMEOUT,
                        retry_policy=_RUNTIME_RECONCILE_RETRY,
                    )
                except ActivityError:
                    # Counted, not raised, and deliberately not written to the
                    # row from here: a workflow that could not reach the
                    # reconciler cannot know whether the runtime is unhealthy or
                    # the *worker* is, and marking a healthy tenant's runtime
                    # unhealthy would take their `code_node` away for a fault
                    # that was ours.
                    return None

        outcomes = list(await asyncio.gather(*(_one(ws) for ws in scan.workspace_ids)))
        reconciled = [outcome for outcome in outcomes if outcome is not None]
        return RuntimeSweepResult(
            scanned=len(scan.workspace_ids),
            reconciled=len(reconciled),
            changed=sum(1 for outcome in reconciled if outcome.changed),
            failed=len(outcomes) - len(reconciled),
            gateway_workspaces=gateway.workspaces,
            gateway_applied=gateway.applied,
        )


@workflow.defn
class AppBuildSweepWorkflow:
    """Batch 6 Pipeline B (tamtree-system): published App versions become
    images.

    A publish inserts a version row as `pending` and returns — deliberately, so
    a developer's `tamtree publish` does not hold a connection open for the two
    minutes a cold build takes. This tick is what makes `pending` a promise:
    every version waiting for an image, claimed one at a time, built, scanned,
    and written back as `ready` or `failed` with a reason the publisher can read.

    **A failed build is not this workflow's failure.** An App whose packages
    will not install fails every time it is tried, and a tick that raised on it
    would be retried whole by the schedule, rebuilding everyone else's queue to
    get back to the one that cannot work. So each build is its own activity, its
    outcome is counted, and the version row carries the reason.

    **The queue is first-come.** The scan orders by publish time and the tick is
    capped, so a workspace that publishes twenty Apps in a minute waits behind
    the versions published before them rather than in front of them.
    """

    @workflow.run
    async def run(self, inp: AppBuildSweepInput) -> AppBuildSweepResult:
        scan: AppBuildScan = await workflow.execute_activity_method(
            AppBuildActivities.scan_app_builds,
            inp,
            start_to_close_timeout=_HOUSEKEEPING_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        semaphore = asyncio.Semaphore(_APP_BUILD_FAN_OUT)

        async def _one(target: AppBuildTarget) -> AppBuildResult | None:
            async with semaphore:
                try:
                    return await workflow.execute_activity_method(
                        AppBuildActivities.build_app_version,
                        AppBuildInput(
                            workspace_id=target.workspace_id, version_id=target.version_id
                        ),
                        start_to_close_timeout=_APP_BUILD_TIMEOUT,
                        retry_policy=_APP_BUILD_RETRY,
                    )
                except ActivityError:
                    # Counted, not raised, and deliberately not written to the
                    # row from here: a workflow that could not reach the builder
                    # cannot tell a broken App from a broken worker, and marking
                    # a publisher's version `failed` for a fault that was ours
                    # would make them republish to find out.
                    return None

        outcomes = list(await asyncio.gather(*(_one(target) for target in scan.targets)))
        built = [outcome for outcome in outcomes if outcome is not None]
        # Built is not runnable: a version needs a pod, and the pod
        # is what the workspace runtime forwards to. Reconciled here rather than
        # on a schedule of its own because it is the same promise on the same
        # cadence — a publish becomes callable — and because it converges, so it
        # is cheap to run on a tick that had nothing to build.
        try:
            deployments: AppDeploymentReconcileResult = await workflow.execute_activity_method(
                AppBuildActivities.reconcile_app_deployments,
                inp,
                start_to_close_timeout=_APP_BUILD_TIMEOUT,
                retry_policy=_HOUSEKEEPING_RETRY,
            )
        except ActivityError:
            # Counted as nothing moved, not raised. The builds above already
            # landed and their rows are written; failing the tick here would
            # retry the whole queue to reach a helm that is still unreachable.
            deployments = AppDeploymentReconcileResult()
        return AppBuildSweepResult(
            scanned=len(scan.targets),
            built=len(built),
            ready=sum(1 for outcome in built if outcome.status == "ready"),
            failed=len(outcomes) - len(built) + sum(1 for o in built if o.status == "failed"),
            deployed=deployments.installed,
            retired=deployments.removed,
        )


@workflow.defn
class AppImageGcWorkflow:
    """Batch 6 App-image GC (tamtree-system): the hourly sweep that
    deletes App images nothing can run any more.

    Separate from the build sweep, which runs every thirty seconds: this one
    lists a whole registry catalog, and a superseded image lingering another
    hour costs storage rather than correctness. Fail-soft and idempotent for the
    reason `BinaryGcWorkflow` is — what survives is recomputed from the database
    each time, so a skipped or retried tick converges rather than compounding.

    **What it must never collect is what a flow still pins**, and that rule
    lives behind the seam with the database that can answer it. The workflow's
    only contribution is the cadence.
    """

    @workflow.run
    async def run(self, inp: AppImageGcInput) -> AppImageGcResult:
        return await workflow.execute_activity_method(
            AppBuildActivities.collect_app_images,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class BinaryGcWorkflow:
    """Orphan-scratch GC (tamtree-system): one scheduled sweep that
    reclaims run-orphan `ws/{ws}/binary/{id}` objects older than the TTL. Runs
    on a fixed system Schedule (overlap SKIP, so a slow sweep is never doubled);
    fail-soft — a raising sweep is retried by `_HOUSEKEEPING_RETRY` and the next
    tick catches up (the TTL cutoff makes it idempotent)."""

    @workflow.run
    async def run(self, inp: BinaryGcInput) -> BinaryGcResult:
        return await workflow.execute_activity_method(
            PipelineActivities.sweep_orphan_binaries,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class AssetTrashPurgeWorkflow:
    """(tamtree-system): the daily asset trash sweep — retention
    moves stale run outputs to the trash where a workspace has it on, then
    assets trashed past the window are deleted with their bytes. Fail-soft and
    idempotent like `BinaryGcWorkflow`: every cutoff is absolute."""

    @workflow.run
    async def run(self, inp: AssetTrashPurgeInput) -> AssetTrashPurgeResult:
        return await workflow.execute_activity_method(
            PipelineActivities.purge_asset_trash,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class AssetExpiryWorkflow:
    """(tamtree-system): the hourly asset expiry sweep — live assets past
    their `expires_at` (knowledge uploads, 24 hours) move to the trash. Hourly,
    apart from the daily trash sweep, so a 24-hour clock means 24 hours rather
    than up to 48. Idempotent: the cutoff is absolute."""

    @workflow.run
    async def run(self, inp: AssetExpiryInput) -> AssetExpiryResult:
        return await workflow.execute_activity_method(
            PipelineActivities.sweep_expired_assets,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class TargetRecheckWorkflow:
    """(tamtree-system): the daily Target re-check. Each verified Target is
    checked again; a second failure in a row lapses it. Idempotent: a retried
    tick checks again, and an update applies only if the Target is unchanged
    since it was read."""

    @workflow.run
    async def run(self, inp: TargetRecheckInput) -> TargetRecheckResult:
        return await workflow.execute_activity_method(
            PipelineActivities.recheck_targets,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class TraceRetentionWorkflow:
    """Persisted-trace retention (tamtree-system): the daily sweep that
    drops `run_events` past each workspace's `trace_retention_days` window,
    plus the captured LLM payloads those rows referenced.

    Fail-soft and idempotent for the same reasons as `BinaryGcWorkflow`: the
    cutoff is absolute, so a retried or skipped tick converges — the next one
    simply deletes a slightly larger set."""

    @workflow.run
    async def run(self, inp: TraceRetentionInput) -> TraceRetentionResult:
        return await workflow.execute_activity_method(
            PipelineActivities.purge_expired_traces,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class ResumeTokenSweepWorkflow:
    """(tamtree-system): the hourly `resume_tokens` sweep —
    the backstop that revokes tokens whose activity died before returning,
    and the retention prune. Hourly, because the backstop's cutoff is an
    hour and a revoked-late token is a live URL for that long.

    Fail-soft and idempotent like `TraceRetentionWorkflow`: both cutoffs are
    absolute, so a retried or skipped tick converges."""

    @workflow.run
    async def run(self, inp: ResumeTokenSweepInput) -> ResumeTokenSweepResult:
        return await workflow.execute_activity_method(
            PipelineActivities.sweep_resume_tokens,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class DigestSweepWorkflow:
    """Digest (tamtree-system): the hourly sweep. Re-signals every key
    whose oldest waiting item is older than its `max_wait` plus a grace — its
    signal was lost between the row insert and `signal_with_start` — and
    deletes released rows past retention.

    Fail-soft and idempotent like `ResumeTokenSweepWorkflow`: a re-signal of a
    live key is a no-op signal, and the retention cutoff is absolute."""

    @workflow.run
    async def run(self, inp: DigestSweepInput) -> DigestSweepResult:
        return await workflow.execute_activity_method(
            DigestActivities.sweep_digests,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class GuardrailDriftWorkflow:
    """Guardrail drift (tamtree-system): the daily tick that asks, per
    (workspace, detector, flow, flow_version), whether a check's firing rate
    per run has moved against the window before it.

    Per-workspace fan-out with per-workspace fail isolation, the same shape
    the `OnlineEvalWorkflow` uses: a tenant whose pass raises is skipped for
    this tick and picked up by the next one, because the comparison is over a
    trailing window and nothing about it is cumulative. Observability, never
    enforcement — a drift alert tells someone; it stops nothing."""

    @workflow.run
    async def run(self, inp: GuardrailDriftInput) -> GuardrailDriftTickResult:
        targets = await workflow.execute_activity_method(
            GuardrailActivities.list_drift_targets,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
        result = GuardrailDriftTickResult(workspaces=len(targets.targets))
        for target in targets.targets:
            try:
                pass_result = await workflow.execute_activity_method(
                    GuardrailActivities.detect_guardrail_drift,
                    target,
                    start_to_close_timeout=_GC_TIMEOUT,
                    retry_policy=_HOUSEKEEPING_RETRY,
                )
            except ActivityError:
                workflow.logger.warning(
                    "guardrail drift pass failed; skipping workspace this tick", exc_info=True
                )
                continue
            result.alerts += len(pass_result.alerts)
        return result


@workflow.defn
class PartitionMaintenanceWorkflow:
    """Partition maintenance (tamtree-system): the daily tick that
    keeps the month-partitioned tables' partitions ahead of the clock — the
    owner five migrations deferred to and none of them created.

    Idempotent for a stronger reason than the other housekeeping sweeps: the
    unit of work is "this month exists", so a retried or doubled tick finds
    nothing to do. Unlike them it is not really fail-*soft* — a month that
    never gets created rejects every insert into that table — which is why the
    cadence is daily against a two-month lookahead rather than a single
    monthly attempt."""

    @workflow.run
    async def run(self, inp: PartitionMaintenanceInput) -> PartitionMaintenanceResult:
        return await workflow.execute_activity_method(
            PipelineActivities.ensure_partitions,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )


@workflow.defn
class SearchReconcileWorkflow:
    """(tamtree-system): the nightly repair of the global
    search index. Triggers keep `search_documents` current in each write's own
    transaction; this tick inserts what they missed and deletes orphans.

    Idempotent and fail-soft: the unit of work is "this row exists, that one
    does not", so a retried or skipped tick converges on the next one."""

    @workflow.run
    async def run(self, inp: SearchReconcileInput) -> SearchReconcileResult:
        return await workflow.execute_activity_method(
            PipelineActivities.reconcile_search_index,
            inp,
            start_to_close_timeout=_GC_TIMEOUT,
            retry_policy=_HOUSEKEEPING_RETRY,
        )
