"""Tamtree-system Temporal Schedules, ensured idempotently at API boot.

The `OnlineEvalWorkflow` sampling tick runs on a fixed interval Schedule in
the tamtree-system namespace (overlap policy SKIP — a slow tick is never
doubled; the workflow's lookback covers the gap). The API lifespan calls
`ensure_online_eval_schedule` best-effort right after connecting the system
client: creating a Schedule is the one-time registration the
partition workflow now shares, and the API process is the single
place that already owns system-namespace bootstrap (KB ingest dispatch,
promotion dispatch)."""

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import timedelta

from tamtree_engine import (
    TQ_DEFAULT,
    AppBuildSweepInput,
    AppImageGcInput,
    AssetExpiryInput,
    AssetTrashPurgeInput,
    BinaryGcInput,
    ConversationQueueSweepInput,
    DigestSweepInput,
    GuardrailDriftInput,
    KbSyncSweepInput,
    OnlineEvalTickInput,
    PartitionMaintenanceInput,
    ResumeTokenSweepInput,
    RuntimeSweepInput,
    SearchReconcileInput,
    StrandedRunSweepInput,
    TraceRetentionInput,
)
from tamtree_engine.targets import TargetRecheckInput
from tamtree_engine.workflows.evals import OnlineEvalWorkflow
from tamtree_engine.workflows.sweeps import (
    AppBuildSweepWorkflow,
    AppImageGcWorkflow,
    AssetExpiryWorkflow,
    AssetTrashPurgeWorkflow,
    BinaryGcWorkflow,
    ConversationQueueSweepWorkflow,
    DigestSweepWorkflow,
    GuardrailDriftWorkflow,
    KbSyncSweepWorkflow,
    PartitionMaintenanceWorkflow,
    ResumeTokenSweepWorkflow,
    SearchReconcileWorkflow,
    StrandedRunSweepWorkflow,
    TargetRecheckWorkflow,
    TraceRetentionWorkflow,
    WorkspaceRuntimeSweepWorkflow,
)
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleUpdate,
    ScheduleUpdateInput,
)
from temporalio.service import RPCError, RPCStatusCode

from tamtree_server.platform.settings import Settings

__all__ = [
    "APP_BUILD_SCHEDULE_ID",
    "APP_IMAGE_GC_SCHEDULE_ID",
    "APP_RUNTIME_SCHEDULE_ID",
    "ASSET_EXPIRY_SCHEDULE_ID",
    "ASSET_TRASH_PURGE_SCHEDULE_ID",
    "BINARY_GC_SCHEDULE_ID",
    "CONVERSATION_QUEUE_SWEEP_SCHEDULE_ID",
    "DIGEST_SWEEP_SCHEDULE_ID",
    "GUARDRAIL_DRIFT_SCHEDULE_ID",
    "KB_SYNC_SCHEDULE_ID",
    "ONLINE_EVAL_SCHEDULE_ID",
    "PARTITION_MAINTENANCE_SCHEDULE_ID",
    "RESUME_TOKEN_SWEEP_SCHEDULE_ID",
    "SEARCH_RECONCILE_SCHEDULE_ID",
    "TARGET_RECHECK_SCHEDULE_ID",
    "TRACE_RETENTION_SCHEDULE_ID",
    "ensure_app_build_schedule",
    "ensure_app_image_gc_schedule",
    "ensure_app_runtime_schedule",
    "ensure_asset_expiry_schedule",
    "ensure_asset_trash_purge_schedule",
    "ensure_binary_gc_schedule",
    "ensure_conversation_queue_sweep_schedule",
    "ensure_digest_sweep_schedule",
    "ensure_guardrail_drift_schedule",
    "ensure_kb_sync_schedule",
    "ensure_online_eval_schedule",
    "ensure_partition_maintenance_schedule",
    "ensure_resume_token_sweep_schedule",
    "ensure_search_reconcile_schedule",
    "ensure_stranded_run_sweep_schedule",
    "ensure_target_recheck_schedule",
    "ensure_trace_retention_schedule",
    "remove_schedule",
    "sync_app_build_schedule",
    "sync_app_runtime_schedule",
]


def _intervals(schedule: Schedule) -> list[timedelta]:
    return [interval.every for interval in schedule.spec.intervals]


async def _ensure_schedule(client: Client, schedule_id: str, schedule: Schedule) -> None:
    """Create the Schedule, or bring an existing one up to date.

    Creating alone used to suppress `ScheduleAlreadyRunningError`, so a changed
    interval or overlap policy never reached a deployment that already had the
    Schedule: the first boot's settings were kept forever. Now an existing one
    whose interval or overlap differs is updated in place. Its `state` is kept,
    so a Schedule an operator paused stays paused across a boot; one that
    already matches costs a describe and no write.
    """
    try:
        await client.create_schedule(schedule_id, schedule)
        return
    except ScheduleAlreadyRunningError:
        pass

    def _update(current: ScheduleUpdateInput) -> ScheduleUpdate | None:
        existing = current.description.schedule
        if (
            _intervals(existing) == _intervals(schedule)
            and existing.policy.overlap == schedule.policy.overlap
        ):
            return None
        return ScheduleUpdate(schedule=replace(schedule, state=existing.state))

    await client.get_schedule_handle(schedule_id).update(_update)


ONLINE_EVAL_SCHEDULE_ID = "tamtree-online-eval"

_TICK_MINUTES = 60
# Lookback doubles the interval so a skipped tick leaves no unsampled gap;
# the sampler's anti-join keeps the overlap idempotent.
_LOOKBACK_HOURS = 2.0

BINARY_GC_SCHEDULE_ID = "tamtree-binary-gc"

TRACE_RETENTION_SCHEDULE_ID = "tamtree-trace-retention"

# Retention windows are measured in days (default 30), so a daily tick
# is as fine-grained as the setting can be.
_TRACE_RETENTION_INTERVAL_HOURS = 24

# Orphan-scratch GC runs daily — the TTL is measured in days (default 30d),
# so an hourly cadence would just re-list the bucket for nothing.
_GC_INTERVAL_HOURS = 24

RESUME_TOKEN_SWEEP_SCHEDULE_ID = "tamtree-resume-token-sweep"

# Hourly, because the backstop revokes a `prepared`
# token an hour after it was minted — a slower tick would leave an orphaned
# resume URL live for up to a tick longer than that.
_RESUME_SWEEP_INTERVAL_MINUTES = 60

DIGEST_SWEEP_SCHEDULE_ID = "tamtree-digest-sweep"

# Digest: hourly, like the resume-token sweep. A stranded key is found once
# its oldest item is `max_wait + 10 min` old, so an hour's tick is the most a
# lost signal can add to that.
_DIGEST_SWEEP_INTERVAL_MINUTES = 60

GUARDRAIL_DRIFT_SCHEDULE_ID = "tamtree-guardrail-drift"

# The comparison spans two multi-day windows, so a rate cannot move
# meaningfully between two hourly ticks — a daily cadence is as fine-grained as
# the measure is, and each tick is two aggregate reads per workspace.
_DRIFT_INTERVAL_HOURS = 24

PARTITION_MAINTENANCE_SCHEDULE_ID = "tamtree-partition-maintenance"

SEARCH_RECONCILE_SCHEDULE_ID = "tamtree-search-reconcile"

# Triggers keep the index current in each write's transaction;
# the reconcile is only the safety net, so daily is plenty.
_SEARCH_RECONCILE_INTERVAL_HOURS = 24

# The partitions are monthly, but the tick is **daily** (deviation from
# the plan's "monthly", recorded there). A month that never gets created makes
# every insert into that table fail, so the cadence is chosen for how many
# chances the roll gets, not for how often the work is needed: a daily tick
# against a two-month lookahead gives ~60 attempts before anything can break,
# and each no-op tick is five `to_regclass` lookups. A monthly calendar tick
# would put a hard failure behind a single firing.
_PARTITION_INTERVAL_HOURS = 24


async def ensure_online_eval_schedule(client: Client) -> None:
    """Create the hourly online-eval Schedule if it does not exist yet
    (already-registered means an earlier boot won the one-time setup)."""
    await _ensure_schedule(
        client,
        ONLINE_EVAL_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                OnlineEvalWorkflow.run,
                OnlineEvalTickInput(lookback_hours=_LOOKBACK_HOURS),
                id="online-eval-tick",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(minutes=_TICK_MINUTES))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def ensure_trace_retention_schedule(client: Client) -> None:
    """Create the daily persisted-trace retention Schedule if it does not exist
    yet. Overlap SKIP so a long sweep is never doubled; the per-tick
    delete cap drains a backlog over several days."""
    await _ensure_schedule(
        client,
        TRACE_RETENTION_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                TraceRetentionWorkflow.run,
                TraceRetentionInput(),
                id="trace-retention-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[
                    ScheduleIntervalSpec(every=timedelta(hours=_TRACE_RETENTION_INTERVAL_HOURS))
                ]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def ensure_resume_token_sweep_schedule(client: Client) -> None:
    """Create the hourly resume-token sweep Schedule if it does not exist yet.
    Overlap SKIP so a long sweep is never doubled; the
    per-workspace cap drains a backlog over several ticks."""
    await _ensure_schedule(
        client,
        RESUME_TOKEN_SWEEP_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                ResumeTokenSweepWorkflow.run,
                ResumeTokenSweepInput(),
                id="resume-token-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[
                    ScheduleIntervalSpec(every=timedelta(minutes=_RESUME_SWEEP_INTERVAL_MINUTES))
                ]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def ensure_digest_sweep_schedule(client: Client) -> None:
    """Create the hourly digest sweep Schedule if it does not exist yet: it
    re-signals keys whose signal was lost and deletes released items past
    retention. Overlap SKIP so a long sweep is never doubled."""
    await _ensure_schedule(
        client,
        DIGEST_SWEEP_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                DigestSweepWorkflow.run,
                DigestSweepInput(),
                id="digest-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[
                    ScheduleIntervalSpec(every=timedelta(minutes=_DIGEST_SWEEP_INTERVAL_MINUTES))
                ]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def ensure_partition_maintenance_schedule(client: Client) -> None:
    """Create the daily partition-maintenance Schedule if it does not
    exist yet. Overlap SKIP for symmetry with the other housekeeping
    ticks — the work is idempotent, so a doubled tick would be harmless, but
    there is nothing for a second one to do."""
    await _ensure_schedule(
        client,
        PARTITION_MAINTENANCE_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                PartitionMaintenanceWorkflow.run,
                PartitionMaintenanceInput(),
                id="partition-maintenance-tick",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(hours=_PARTITION_INTERVAL_HOURS))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def ensure_search_reconcile_schedule(client: Client) -> None:
    """Create the daily search-index reconcile Schedule if it does not exist
    yet. Overlap SKIP like the other housekeeping ticks; the
    work is idempotent, so a skipped tick is caught up by the next."""
    await _ensure_schedule(
        client,
        SEARCH_RECONCILE_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                SearchReconcileWorkflow.run,
                SearchReconcileInput(),
                id="search-reconcile-tick",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[
                    ScheduleIntervalSpec(every=timedelta(hours=_SEARCH_RECONCILE_INTERVAL_HOURS))
                ]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def ensure_guardrail_drift_schedule(client: Client) -> None:
    """Create the daily guardrail-drift Schedule if it does not exist yet.
    Overlap SKIP: a slow pass is never doubled, and the next tick
    re-reads the same trailing windows, so nothing is missed by skipping."""
    await _ensure_schedule(
        client,
        GUARDRAIL_DRIFT_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                GuardrailDriftWorkflow.run,
                GuardrailDriftInput(),
                id="guardrail-drift-tick",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(hours=_DRIFT_INTERVAL_HOURS))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def ensure_binary_gc_schedule(client: Client, *, ttl_days: int = 30) -> None:
    """Create the daily orphan-`binary/` GC Schedule if it does not exist yet.
    `ttl_days` (from `TAMTREE_BINARY_GC_TTL_DAYS`) is baked into the
    workflow argument; overlap SKIP so a long sweep is never doubled."""
    await _ensure_schedule(
        client,
        BINARY_GC_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                BinaryGcWorkflow.run,
                BinaryGcInput(ttl_days=float(ttl_days)),
                id="binary-gc-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(hours=_GC_INTERVAL_HOURS))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


ASSET_TRASH_PURGE_SCHEDULE_ID = "tamtree-asset-trash-purge"


async def ensure_asset_trash_purge_schedule(client: Client) -> None:
    """Create the daily asset trash sweep Schedule if it does not exist yet.
    Daily, like the scratch GC: the trash window and the
    retention setting are both measured in days. Overlap SKIP so a long sweep
    is never doubled; the per-workspace cap drains a backlog over several days."""
    await _ensure_schedule(
        client,
        ASSET_TRASH_PURGE_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                AssetTrashPurgeWorkflow.run,
                AssetTrashPurgeInput(),
                id="asset-trash-purge",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(hours=_GC_INTERVAL_HOURS))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


TARGET_RECHECK_SCHEDULE_ID = "tamtree-target-recheck"


async def ensure_target_recheck_schedule(client: Client) -> None:
    """Create the daily verified-Target re-check Schedule if it does not exist
    yet. Daily, so a Target whose token is gone lapses on the second day.
    Overlap SKIP, like the other sweeps."""
    await _ensure_schedule(
        client,
        TARGET_RECHECK_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                TargetRecheckWorkflow.run,
                TargetRecheckInput(),
                id="target-recheck",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(days=1))]),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


ASSET_EXPIRY_SCHEDULE_ID = "tamtree-asset-expiry"


async def ensure_asset_expiry_schedule(client: Client) -> None:
    """Create the hourly asset expiry Schedule if it does not exist yet.
    Hourly, not on the daily trash tick: the clock it serves is 24 hours, and a
    daily sweep would let a knowledge upload outlive it by up to a day. Overlap
    SKIP, like the other sweeps."""
    await _ensure_schedule(
        client,
        ASSET_EXPIRY_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                AssetExpiryWorkflow.run,
                AssetExpiryInput(),
                id="asset-expiry",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=timedelta(hours=1))]),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


KB_SYNC_SCHEDULE_ID = "tamtree-kb-sync"

# A 30-minute tick against frequencies whose finest grain is six
# hours. The mismatch is deliberate and is the same reasoning as the partition
# roll's — the tick is sized for how many chances a due KB gets, not for how
# often the work is needed. A six-hourly KB becomes due at some arbitrary
# moment, so a tick matched to the period would sync it up to a period late;
# ticking twelve times more often bounds the lag at 30 minutes. Each no-op tick
# is one small indexed query per workspace.
_KB_SYNC_INTERVAL_MINUTES = 30


async def ensure_kb_sync_schedule(client: Client) -> None:
    """Create the 30-minute KB re-sync Schedule if it does not exist yet.
    Overlap SKIP: a sweep still fanning out must not be doubled, and
    the next tick re-derives what is due from `last_synced_at`, so skipping
    loses nothing — a KB the skipped tick would have caught is simply still due
    when the next one runs."""
    await _ensure_schedule(
        client,
        KB_SYNC_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                KbSyncSweepWorkflow.run,
                KbSyncSweepInput(),
                id="kb-sync-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(minutes=_KB_SYNC_INTERVAL_MINUTES))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


CONVERSATION_QUEUE_SWEEP_SCHEDULE_ID = "tamtree-conversation-queue-sweep"
# Chat midturn message (design, confirmed 2026-11-05): a minute is the
# longest a person waits on a queued turn whose advance was missed.
_CONVERSATION_QUEUE_SWEEP_INTERVAL = timedelta(seconds=60)


async def ensure_conversation_queue_sweep_schedule(client: Client) -> None:
    """Create the conversation-queue recovery Schedule if it does not exist
    yet. Overlap SKIP: each tick re-reads what is still waiting, so a skipped
    one loses nothing, and the advance's compare-and-swap makes a tick that
    races a turn's own ending harmless."""
    await _ensure_schedule(
        client,
        CONVERSATION_QUEUE_SWEEP_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                ConversationQueueSweepWorkflow.run,
                ConversationQueueSweepInput(),
                id="conversation-queue-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=_CONVERSATION_QUEUE_SWEEP_INTERVAL)]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


STRANDED_RUN_SWEEP_SCHEDULE_ID = "tamtree-stranded-run-sweep"
# A stranded run is found 10 to 15 minutes after
# it was admitted (`StrandedRunSweepInput.stranded_after_s` plus one interval).
_STRANDED_RUN_SWEEP_INTERVAL = timedelta(minutes=5)


async def ensure_stranded_run_sweep_schedule(client: Client) -> None:
    """Create the stranded-run Schedule if it does not exist yet. Overlap SKIP:
    the next tick re-reads what is still stranded, and failing a run re-checks
    its status under a row lock, so a tick racing a late start is harmless."""
    await _ensure_schedule(
        client,
        STRANDED_RUN_SWEEP_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                StrandedRunSweepWorkflow.run,
                StrandedRunSweepInput(),
                id="stranded-run-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(intervals=[ScheduleIntervalSpec(every=_STRANDED_RUN_SWEEP_INTERVAL)]),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


APP_RUNTIME_SCHEDULE_ID = "tamtree-app-runtime-reconcile"


async def ensure_app_runtime_schedule(client: Client, *, interval_s: int = 60) -> None:
    """Create the App Runtime reconcile Schedule if it does not exist yet
    (batch 3). The interval comes from `TAMTREE_APP_RUNTIME_HEALTH_INTERVAL_S`.

    **The cadence is a security parameter**, unlike every other schedule in this
    module. The isolation floor is evaluated at admission against the
    isolation report the reconciler last stored, so a runtime that stops meeting
    the floor keeps admitting work for at most one interval. Every other tick
    here is chosen for how often the work is *needed*; this one is chosen for
    how long a wrong answer may persist.

    Overlap SKIP for the same reason as the others — a tick still fanning out
    must not be doubled — with one consequence worth naming: a sweep that runs
    long stretches that window. The per-workspace activity timeout is what
    bounds it, which is why it is a minute rather than the fleet's patience.
    """
    await _ensure_schedule(
        client,
        APP_RUNTIME_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                WorkspaceRuntimeSweepWorkflow.run,
                RuntimeSweepInput(),
                id="app-runtime-reconcile",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(seconds=interval_s))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def sync_app_runtime_schedule(
    client: Client, settings: Settings, *, has_runtimes: Callable[[], Awaitable[bool]]
) -> None:
    """Install the App Runtime reconcile where runtimes can exist, remove it
    where none do.

    Settings decide first: hosted, a self-host endpoint or a chart always keep
    it, and hosted never pays for the row check. Otherwise it stays only while
    `workspace_runtimes` holds a row, because self-host has rows too: `POST
    /app-runtime` writes one (and ensures this Schedule as it does), and
    `tamtree app-runtime register` addresses it. Checking rows here is what
    stops the next boot from deleting a Schedule that request installed. A
    deployment with no runtimes and none possible drops ~1,440 executions a day.
    """
    if settings.app_runtime_reconcile_configured() or await has_runtimes():
        await ensure_app_runtime_schedule(client, interval_s=settings.app_runtime_health_interval_s)
    else:
        await remove_schedule(client, APP_RUNTIME_SCHEDULE_ID)


APP_BUILD_SCHEDULE_ID = "tamtree-app-build-sweep"


async def ensure_app_build_schedule(client: Client, *, interval_s: int = 120) -> None:
    """Create the Pipeline B build sweep Schedule if it does not exist yet
    (batch 6). The interval comes from `TAMTREE_APP_BUILD_INTERVAL_S`.

    A backstop since: a publish starts its own sweep (`apps_api.
    _kick_build_sweep`), so this tick only catches what that missed, such as a
    version whose packages were still resolving when its sweep ran. Its
    interval bounds that wait. Nothing about the interval is a security parameter — a version
    that is not `ready` is not dispatchable, so a slow sweep costs a wait rather
    than a wrong answer.

    Overlap SKIP: a tick still building must not be doubled, and a build that
    outruns the interval is the normal case rather than the exception.
    """
    await _ensure_schedule(
        client,
        APP_BUILD_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                AppBuildSweepWorkflow.run,
                AppBuildSweepInput(),
                id="app-build-sweep",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(seconds=interval_s))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )


async def sync_app_build_schedule(client: Client, settings: Settings) -> None:
    """Install the build sweep where a builder is configured, remove it where
    not.

    Every tick is a full workflow execution in tamtree-system, not one query:
    at 30 s that was ~2,900 executions a day on a box that could never build
    anything, and most of what Temporal kept in memory and in retention. With no
    builder a `pending` version stays `pending` either way (`_refusal` defers it
    rather than failing it), so the sweep had nothing to do there. Removing the
    schedule, not only skipping its creation, is what stops a deployment that
    was registering it before this.
    """
    if settings.app_builder_configured():
        await ensure_app_build_schedule(client, interval_s=settings.app_build_interval_s)
    else:
        await remove_schedule(client, APP_BUILD_SCHEDULE_ID)


async def remove_schedule(client: Client, schedule_id: str) -> None:
    """Delete a Schedule if it exists; one that is already gone is not an error."""
    try:
        await client.get_schedule_handle(schedule_id).delete()
    except RPCError as error:
        if error.status != RPCStatusCode.NOT_FOUND:
            raise


APP_IMAGE_GC_SCHEDULE_ID = "tamtree-app-image-gc"


async def ensure_app_image_gc_schedule(client: Client, *, interval_s: int = 3600) -> None:
    """Create the App-image GC Schedule if it does not exist yet (batch 6).
    The interval comes from `TAMTREE_APP_IMAGE_GC_INTERVAL_S`.

    Hourly rather than with the builds: the sweep lists a whole registry catalog
    to decide what to delete, and a superseded image lingering another fifty
    minutes costs storage, not correctness. The same reasoning — and the same
    fail-soft, recompute-every-time shape — as the binary GC two schedules up.
    """
    await _ensure_schedule(
        client,
        APP_IMAGE_GC_SCHEDULE_ID,
        Schedule(
            action=ScheduleActionStartWorkflow(
                AppImageGcWorkflow.run,
                AppImageGcInput(),
                id="app-image-gc",
                task_queue=TQ_DEFAULT,
            ),
            spec=ScheduleSpec(
                intervals=[ScheduleIntervalSpec(every=timedelta(seconds=interval_s))]
            ),
            policy=SchedulePolicy(overlap=ScheduleOverlapPolicy.SKIP),
        ),
    )
