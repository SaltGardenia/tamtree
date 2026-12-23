"""System sweeps: orphan binaries, asset trash and expiry, trace
retention, resume tokens, partitions, the search index, Target re-checks.
"""

import functools
from datetime import UTC, datetime, timedelta

from temporalio import activity

from tamtree_engine.activities.boundary import (
    run_error_boundary,
)
from tamtree_engine.activities.pipeline.base import _PipelineBase
from tamtree_engine.assets import (
    expire_assets,
    finished_run_ids,
    live_asset_keys,
    sweep_asset_trash,
)
from tamtree_engine.models import (
    AssetExpiryInput,
    AssetExpiryResult,
    AssetTrashPurgeInput,
    AssetTrashPurgeResult,
    BinaryGcInput,
    BinaryGcResult,
    PartitionMaintenanceInput,
    PartitionMaintenanceResult,
    ResumeTokenSweepInput,
    ResumeTokenSweepResult,
    SearchReconcileInput,
    SearchReconcileResult,
    TraceRetentionInput,
    TraceRetentionResult,
)
from tamtree_engine.stores import (
    gc_orphan_objects,
)
from tamtree_engine.targets.models import TargetRecheckInput, TargetRecheckResult
from tamtree_engine.targets.store import recheck_verified
from tamtree_engine.targets.verify import default_verifiers

# Expired idempotency keys the daily maintenance tick deletes at most. A
# backlog past this clears over the following days rather than in one long
# statement.
IDEMPOTENCY_SWEEP_BATCH = 50_000


class MaintenanceActivities(_PipelineBase):
    """System sweeps: orphan binaries, asset trash and expiry, trace
    retention, resume tokens, partitions, the search index."""

    @activity.defn
    @run_error_boundary
    async def sweep_orphan_binaries(self, inp: BinaryGcInput) -> BinaryGcResult:
        """Reclaim run-orphan `ws/{ws}/binary/{id}` scratch across all
        workspaces (a maintenance context, so the raw store — not a
        `WorkspaceObjectStore`). TTL-based, never reference-traced: see
        `gc_orphan_objects` in `stores.py` for why the TTL alone is safe.

        The same pass drops asset bytes whose row is gone, and
        run-scoped scratch of runs finished more than the TTL ago, both checked
        against the DB per workspace. A worker with no DB handle skips those."""
        asset_db = self._ctx.asset_db
        counts = await gc_orphan_objects(
            self._store(),
            now=datetime.now(UTC),
            ttl=timedelta(days=inp.ttl_days),
            max_deletes=inp.max_deletes,
            live_asset_keys=(
                functools.partial(live_asset_keys, asset_db) if asset_db is not None else None
            ),
            finished_run_ids=(
                functools.partial(finished_run_ids, asset_db) if asset_db is not None else None
            ),
        )
        return BinaryGcResult(
            deleted=counts.binaries,
            assets_deleted=counts.assets,
            run_binaries_deleted=counts.run_binaries,
        )

    @activity.defn
    @run_error_boundary
    async def purge_asset_trash(self, inp: AssetTrashPurgeInput) -> AssetTrashPurgeResult:
        """Move stale run outputs to the trash where a workspace
        has retention on, then delete what has been in the trash past the
        window — rows first, then bytes. A worker with no DB handle has no
        library and reports zero."""
        if self._ctx.asset_db is None:
            return AssetTrashPurgeResult()
        sweep = await sweep_asset_trash(
            self._ctx.asset_db,
            self._store(),
            now=datetime.now(UTC),
            trash_window=timedelta(days=inp.trash_days),
            max_per_workspace=inp.max_per_workspace,
        )
        return AssetTrashPurgeResult(trashed=sweep.trashed, purged=sweep.purged)

    @activity.defn
    @run_error_boundary
    async def sweep_expired_assets(self, inp: AssetExpiryInput) -> AssetExpiryResult:
        """Move live assets past their `expires_at` to the trash. A worker
        with no DB handle has no library and reports zero."""
        if self._ctx.asset_db is None:
            return AssetExpiryResult()
        expired = await expire_assets(
            self._ctx.asset_db,
            now=datetime.now(UTC),
            max_per_workspace=inp.max_per_workspace,
        )
        return AssetExpiryResult(expired=expired)

    @activity.defn
    @run_error_boundary
    async def recheck_targets(self, inp: TargetRecheckInput) -> TargetRecheckResult:
        """Check every verified Target again; one that fails twice in a row
        lapses, and steps refuse it until a member verifies it again. A worker
        with no DB handle has no Targets and reports zero."""
        if self._ctx.asset_db is None:
            return TargetRecheckResult()
        checked, lapsed = await recheck_verified(
            self._ctx.asset_db,
            default_verifiers(block_private=self._ctx.settings.egress_block_private),
            now=datetime.now(UTC),
            max_per_workspace=inp.max_per_workspace,
        )
        return TargetRecheckResult(checked=checked, lapsed=lapsed)

    @activity.defn
    @run_error_boundary
    async def purge_expired_traces(self, inp: TraceRetentionInput) -> TraceRetentionResult:
        """Drop `run_events` rows (and the LLM payloads they reference)
        past each workspace's `trace_retention_days` window. A worker booted
        without the trace seam — the CLI local runner, the kernel smoke — has
        nothing to sweep and reports zero rather than failing the schedule."""
        now = datetime.now(UTC)
        deleted = 0
        if self._ctx.traces is not None:
            deleted = await self._ctx.traces.purge_expired_events(
                now=now, max_deletes_per_workspace=inp.max_deletes_per_workspace
            )
        # The same daily tick expires `error_reports`. Their window is a
        # deployment setting, not a per-workspace one — they are operator data
        # about our failures, and a tenant has no say over how long we keep a
        # traceback of our own bug.
        reports = 0
        if self._ctx.errors is not None:
            reports = await self._ctx.errors.purge_expired(
                now=now, retention_days=self._ctx.settings.error_report_retention_days
            )
        return TraceRetentionResult(deleted=deleted, error_reports_deleted=reports)

    @activity.defn
    @run_error_boundary
    async def sweep_resume_tokens(self, inp: ResumeTokenSweepInput) -> ResumeTokenSweepResult:
        """Revoke `prepared` resume tokens whose activity
        died (the backstop) and prune rows past retention with their
        callback bodies. A worker booted without the token seam has
        minted none and reports zero.

        Rows go before objects, so a failed body delete leaves an orphaned
        object, never a row pointing at absent bytes."""
        tokens = self._ctx.resume_tokens
        if tokens is None:
            return ResumeTokenSweepResult()
        now = datetime.now(UTC)
        revoked, deleted, refs = await tokens.sweep(
            prepared_before=now - timedelta(seconds=inp.prepared_ttl_s),
            expired_before=now - timedelta(days=inp.retention_days),
            limit_per_workspace=inp.max_per_workspace,
        )
        bodies = 0
        if self._ctx.object_store is not None:
            for ref in refs:
                try:
                    await self._ctx.object_store.delete(ref)
                except Exception as exc:  # never fail the sweep over one body
                    activity.logger.warning("resume sweep: could not delete %s: %s", ref, exc)
                    continue
                bodies += 1
        return ResumeTokenSweepResult(revoked=revoked, deleted=deleted, bodies_deleted=bodies)

    @activity.defn
    @run_error_boundary
    async def ensure_partitions(self, inp: PartitionMaintenanceInput) -> PartitionMaintenanceResult:
        """Create the monthly partitions the append-heavy
        tables are missing, so no insert ever meets "no partition of relation
        ... found for row". A worker booted without the seam — the CLI local
        runner, the kernel smoke — has no database to maintain and reports
        zero, exactly like the retention sweep above."""
        if self._ctx.partitions is None:
            return PartitionMaintenanceResult(created=0)
        created = await self._ctx.partitions.ensure_partitions(
            now=datetime.now(UTC), months_ahead=inp.months_ahead
        )
        # The same daily tick checks the budget gate's month-to-date totals
        # against the ledger they summarise, and corrects any that drifted.
        corrected = await self._ctx.partitions.reconcile_usage_month_totals()
        if corrected:
            activity.logger.warning(
                "corrected %d month-to-date spend totals from the ledger", corrected
            )
        # And the listings' daily run rollup over yesterday and today.
        days_corrected = await self._ctx.partitions.reconcile_flow_run_days(days=2)
        if days_corrected:
            activity.logger.warning(
                "corrected %d flow run-day rollup rows from runs", days_corrected
            )
        # And expired idempotency keys, which reads already ignore: each holds
        # a stored tool result, and nothing else ever deletes them.
        keys_deleted = await self._ctx.partitions.sweep_idempotency_keys(
            max_rows=IDEMPOTENCY_SWEEP_BATCH
        )
        return PartitionMaintenanceResult(
            created=created,
            month_totals_corrected=corrected,
            flow_run_days_corrected=days_corrected,
            idempotency_keys_deleted=keys_deleted,
        )

    @activity.defn
    @run_error_boundary
    async def reconcile_search_index(self, inp: SearchReconcileInput) -> SearchReconcileResult:
        """Insert `search_documents` rows a trigger never wrote
        and delete rows whose entity is gone, in every workspace. A worker
        booted without the seam has no index to repair and reports zero. A
        non-zero count is logged: it means some write path missed a trigger."""
        if self._ctx.search_index is None:
            return SearchReconcileResult()
        workspaces, inserted, deleted = await self._ctx.search_index.reconcile_all()
        if inserted or deleted:
            activity.logger.warning(
                "search reconcile fixed %d missing and %d orphaned rows", inserted, deleted
            )
        return SearchReconcileResult(workspaces=workspaces, inserted=inserted, deleted=deleted)
