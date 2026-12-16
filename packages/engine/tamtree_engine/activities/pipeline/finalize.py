"""The end of a run: its output, error run, record claims and final state."""

from datetime import UTC, datetime

from tamtree_kernel import AuditEntry
from tamtree_kernel.events import (
    RunCompleteEvent,
    RunFailedEvent,
)
from temporalio import activity

from tamtree_engine.activities.boundary import (
    run_error_boundary,
    worker_misconfigured,
)
from tamtree_engine.activities.pipeline.base import _PipelineBase
from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext
from tamtree_engine.models import (
    DeliveryRequest,
    EmitOutputInput,
    ErrorRunInput,
    FinalizeRunInput,
    RunOutput,
    TriggeredRun,
)
from tamtree_engine.stores import (
    WorkspaceObjectStore,
    trigger_input_key,
)

#: Where a top-level crew turn's answer is kept: the
#: lead's step id, which its `llm_call` events already carry as `step_id`.
CREW_ANSWER_NODE_ID = "crew"


class FinalizeActivities(_PipelineBase):
    """The end of a run: its output, error run, record claims and final state."""

    async def _audit_budget_kill(self, inp: FinalizeRunInput) -> None:
        """A budget kill-switch trip is a security-relevant event —
        record it through the audit sink. Workers booted without hooks
        (bare test registries) skip the entry rather than failing the
        finalize activity."""
        try:
            sink = self._ctx.registry.audit_sink()
        except KeyError:
            return
        await sink.record(
            AuditEntry(
                workspace_id=inp.run.workspace_id,
                principal="system:engine",
                action="budget.kill_switch",
                resource_type="run",
                resource_id=inp.run.run_id,
                detail={"flow_id": inp.run.flow_id, "flow_version": inp.run.flow_version},
            )
        )

    @activity.defn
    @run_error_boundary
    async def create_error_run(self, inp: ErrorRunInput) -> TriggeredRun | None:
        """Error workflows: create the handler run for a failed
        top-level run and stage the error payload as its trigger items. The
        store guards the skips (unpublished/non-pipeline handler, budget,
        error-run cascade); None means no handler run starts. The payload doc
        write is idempotent (deterministic key, replayed run id)."""
        if self._ctx.runs is None:
            raise worker_misconfigured("a run store")
        start = await self._ctx.runs.create_error_run(
            inp.run.workspace_id,
            inp.error_flow_id,
            failed_run_id=inp.run.run_id,
            idempotency_key=f"errflow:{inp.run.run_id}",
        )
        if start is None:
            return None
        payload = {
            "error": {"message": inp.message, "node_id": inp.failed_node_id or ""},
            "run_id": inp.run.run_id,
            "flow_id": inp.run.flow_id,
            "flow_version": inp.run.flow_version,
        }
        await self._store().put_json(
            trigger_input_key(inp.run.workspace_id, start.run_id),
            {"main": [{"json": payload, "binary": None}]},
        )
        return start

    @activity.defn
    @run_error_boundary
    async def emit_output(self, inp: EmitOutputInput) -> None:
        """Deliver one run edge to the flow's callback.
        No configured deliverer (editor test runs, CLI) is a no-op.

        Runs inside `CallbackDeliveryWorkflow`, never inside the run's own
        workflow, so a slow receiver cannot hold the run up. The deliverer
        raises typed `ApplicationError`s: a refused destination is final, and
        a receiver that did not answer 2xx is retried."""
        if self._ctx.deliverer is None:
            return
        await self._ctx.deliverer.deliver(
            inp.run.run_id,
            inp.idempotency_key,
            DeliveryRequest(
                event=inp.event, workspace_id=inp.run.workspace_id, flow_id=inp.run.flow_id
            ),
        )

    @activity.defn
    @run_error_boundary
    async def release_record_claims(self, inp: FinalizeRunInput) -> int:
        """sheet-records: give back the records a failed or cancelled run took.

        Every Take next record step in the flow is asked, through its node's
        `release_claims`, with a context built from the step's own params and
        credentials — so the release reads and writes exactly what the claim
        did. A step that never ran holds nothing and lets go of nothing.

        Best effort by design: a source that is down must not stand between a
        failed run and its terminal row, and a claim not given back still runs
        out after its lease. So each step's failure is logged and skipped.
        """
        definition = await self._definition(inp.run)
        manifests = await self._manifests(inp.run.workspace_id)
        reason = inp.error.message if inp.error is not None else None
        released = 0
        for node in definition.nodes:
            manifest = manifests.get(node.type)
            impl = None if manifest is None else self._node_impl(node.type, manifest)
            release = getattr(impl, "release_claims", None)
            if release is None:
                continue
            ctx = _NodeExecutionContext(
                run=inp.run,
                node=node,
                inputs={"main": []},
                node_items={},
                store=WorkspaceObjectStore(self._store(), inp.run.workspace_id),
                credential_provider=self._credential_provider(),
                egress_block_private=self._ctx.settings.egress_block_private,
                record_sources=self._ctx.registry.record_sources(),
                public_url=self._ctx.settings.public_url,
            )
            try:
                released += await release(ctx, outcome=inp.status, error=reason)
            except Exception:
                activity.logger.warning(
                    "run %s: could not give back the records step %s took",
                    inp.run.run_id,
                    node.id,
                    exc_info=True,
                )
        return released

    async def _persist_run_answer(self, inp: FinalizeRunInput) -> str | None:
        """Chat run grouping: a succeeded crew turn's answer, written as
        the run's output in the item shape a crew node already emits
        (`persist_crew_node_output`), so `GET …/runs/{id}/output` and the
        conversation view read it like any run's. Keyed per run, so a retried
        finalize overwrites the same doc. `None` — and the run's output is
        assembled from its steps as before — when there is no answer."""
        if inp.status != "succeeded" or (inp.answer is None and inp.structured is None):
            return None
        if self._ctx.object_store is None:
            return None
        ref = self._output_key(inp.run, CREW_ANSWER_NODE_ID)
        payload = inp.structured if inp.structured is not None else {"answer": inp.answer}
        await self._store().put_json(ref, {"main": [{"json": payload}]})
        return ref

    @activity.defn
    @run_error_boundary
    async def finalize_run(self, inp: FinalizeRunInput) -> RunOutput:
        """Terminal bookkeeping: the worker writes the terminal
        status (single writer), emits the terminal event, and starts
        the stream's post-terminal TTL. Idempotent under retries.

         nesting: a nested pipeline-as-tool call shares the parent run
        row and stream, so it records no terminal status, event, or audit —
        the parent owns the run's lifecycle. It still returns the outcome so
        the calling crew workflow can propagate a budget cancel."""
        if inp.run.nested:
            return RunOutput(
                run_id=inp.run.run_id,
                status=inp.status,
                failed_node_id=inp.failed_node_id,
                error=inp.message,
                run_error=inp.error,
            )
        error: dict[str, str] | None = None
        if inp.error is not None:
            # The whole classified record lands in `runs.error` jsonb —
            # code, category, ref and coordinates, not just a sentence. The
            # `node_id` key keeps the shape existing readers expect.
            error = {
                key: str(value)
                for key, value in inp.error.model_dump(mode="json").items()
                if value is not None
            }
            error["node_id"] = inp.failed_node_id or inp.error.node_id or ""
        elif inp.status == "cancelled" and inp.cancel_reason:
            error = {"message": inp.cancel_reason, "node_id": inp.failed_node_id or ""}
        run_output_ref: str | None = None
        answer_ref = await self._persist_run_answer(inp)
        if self._ctx.runs is not None:
            run_output_ref = await self._ctx.runs.transition_run(
                inp.run.workspace_id,
                inp.run.run_id,
                inp.status,
                error=error,
                output_ref=answer_ref,
            )
        if inp.status == "cancelled" and inp.cancel_reason == "budget_exceeded":
            await self._audit_budget_kill(inp)
        if inp.status == "failed":
            await self._publish(
                RunFailedEvent(
                    run_id=inp.run.run_id,
                    seq=0,
                    ts=datetime.now(UTC),
                    # The stream carries the same classified record the run
                    # row got, so a client watching the SSE and a client polling
                    # `GET /runs/{id}` converge on one truth rather than two
                    # paraphrases of it.
                    error_code=inp.error.code if inp.error else "platform.unexpected",
                    message=inp.message or "",
                    category=inp.error.category if inp.error else None,
                    ref=inp.error.ref if inp.error else None,
                    node_id=inp.failed_node_id or (inp.error.node_id if inp.error else None),
                    attempt=inp.error.attempt if inp.error else 1,
                    field=inp.error.field if inp.error else None,
                ),
                workspace_id=inp.run.workspace_id,
            )
        else:
            total_cost = 0.0
            if self._ctx.runs is not None:  # Record_usage: ledger rollup
                totals = await self._ctx.runs.usage_totals(inp.run.workspace_id, inp.run.run_id)
                total_cost = float(totals.total_cost_usd)
            await self._publish(
                RunCompleteEvent(
                    run_id=inp.run.run_id,
                    seq=0,
                    ts=datetime.now(UTC),
                    status=inp.status,
                    output_ref=run_output_ref,
                    duration_ms=0,
                    total_cost_usd=total_cost,
                ),
                workspace_id=inp.run.workspace_id,
            )
        if self._ctx.events is not None:
            await self._ctx.events.close_run(inp.run.run_id)
        return RunOutput(
            run_id=inp.run.run_id,
            status=inp.status,
            failed_node_id=inp.failed_node_id,
            error=inp.message,
            run_error=inp.error,
        )
