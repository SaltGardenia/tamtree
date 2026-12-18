"""Loop nodes: staging each pass, collecting it, and the loop's output."""

from typing import Any

from tamtree_plugin_sdk import (
    Item,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.activities.boundary import (
    run_error_boundary,
)
from tamtree_engine.activities.pipeline.base import (
    SUBWORKFLOW_TRIGGER_TYPES,
    _check_input_contract,
    _child_output,
    _PipelineBase,
    _returned_outcome,
    _trigger_ids,
)
from tamtree_engine.expressions import ExpressionError, ExpressionScope, resolve_string
from tamtree_engine.models import (
    CollectLoopIterationInput,
    EvaluateLoopConditionInput,
    FinalizeLoopOutputInput,
    LoopCollected,
    LoopStage,
    RunInput,
    StageLoopIterationInput,
    StepRecord,
    StepResult,
)
from tamtree_engine.stores import (
    nested_trigger_input_key,
    step_output_key,
)


class LoopActivities(_PipelineBase):
    """Loop nodes: staging each pass, collecting it, and the loop's output."""

    def _loop_pass_id(self, node_id: str, iteration: int) -> str:
        """The pseudo-node id a pass's output is stored under. A colon, never a
        dot: `MAX_NESTING_DEPTH` counts dots in a step prefix, so a
        500-pass loop must still charge exactly one nesting level. The colon is
        therefore load-bearing in object keys — `stores._KEY_SEGMENT` (and its
        S3 mirror) must keep accepting it; `_LOOP_ID_RE` in `graph.py` forbids
        `:` in a loop node's own id, so `{node}:{k}` can never be ambiguous."""
        return f"{node_id}:{iteration}"

    async def _loop_pass_items(self, run: RunInput, node_id: str, iteration: int) -> list[Item]:
        doc = await self._store().get_json(
            self._output_key(run, self._loop_pass_id(node_id, iteration))
        )
        if not isinstance(doc, dict):
            return []
        return [Item.model_validate(raw) for raw in doc.get("main", [])]

    @activity.defn
    @run_error_boundary
    async def stage_loop_iteration(self, inp: StageLoopIterationInput) -> LoopStage:
        """Loop: assemble and stage one pass's input.

        `for_each` slices the loop node's own input items — re-loaded every
        pass rather than carried through history, which is both cheaper and
        deterministic, since output docs are immutable once written. An empty
        slice means the items ran out: `exhausted`, not an error.

        `while` feeds pass k-1's collected output in as pass k's input (the
        loop-carried value); pass 0 starts from the node's own inputs like
        `for_each` does.

        Either way the batch is checked against the body trigger's
        `input_schema` before the child starts, so a contract violation fails
        the node through its on_error matrix with nothing half-run.

        Pass 0 of a `for_each` also reports `total_items` — the length of the
        node's whole input, which this activity has already loaded to slice it.
        The count rides back on the existing return rather than a preflight
        activity of its own: an extra workflow command would break Temporal
        replay for every loop already in flight."""
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        if child.flow_type != "pipeline":
            return LoopStage(error=f"flow {inp.flow_id!r} is a crew — a loop body must be a flow")
        trigger = next(
            (node for node in child.nodes if node.type in SUBWORKFLOW_TRIGGER_TYPES), None
        )
        if trigger is None:
            return LoopStage(
                error=(
                    f"flow {inp.flow_id!r} has no Sub-workflow Trigger, so it cannot"
                    " run as a loop body"
                )
            )
        # None on every path but pass 0 of a `for_each` — a `while` has no list
        # to count, and later `for_each` passes would only re-report what pass 0
        # already settled.
        total_items: int | None = None
        if inp.mode == "while" and inp.iteration > 0:
            items = await self._loop_pass_items(inp.run, inp.node_id, inp.iteration - 1)
        else:
            definition = await self._definition(inp.run)
            manifests = await self._manifests(inp.run.workspace_id)
            items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
                "main", []
            )
            if inp.mode == "for_each":
                if inp.iteration == 0:
                    total_items = len(items)
                start = inp.iteration * inp.batch_size
                items = items[start : start + inp.batch_size]
                if not items:
                    return LoopStage(exhausted=True, total_items=total_items)
        error = _check_input_contract(trigger.params.get("input_schema"), items)
        if error is not None:
            return LoopStage(error=error, contract_violation=True, total_items=total_items)
        prefix = f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, inp.iteration)}."
        await self._store().put_json(
            nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, prefix),
            {"main": [item.model_dump(mode="json", by_alias=True) for item in items]},
        )
        return LoopStage(total_items=total_items)

    @activity.defn
    @run_error_boundary
    async def collect_loop_iteration(self, inp: CollectLoopIterationInput) -> LoopCollected:
        """Loop: persist one finished pass under its `{node}:{k}` pseudo
        id, by the same "last node in stored order with a main output" rule
        `persist_subflow_node_output` uses. No StepRecord is written here — the
        loop node gets exactly one, in `finalize_loop_output`, so a 200-pass
        loop is one step in the run's timeline and not two hundred (the passes'
        own inner steps are already there, prefixed)."""
        prefix = f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, inp.iteration)}."
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        docs = [
            (
                node_id,
                await self._store().get_json(
                    step_output_key(inp.run.workspace_id, inp.run.run_id, prefix + node_id)
                ),
            )
            for node_id in reversed(child.nodes_in_order)
        ]
        output = _child_output(docs, _trigger_ids(child))
        status, message = _returned_outcome(output)
        ref = self._output_key(inp.run, self._loop_pass_id(inp.node_id, inp.iteration))
        await self._store().put_json(ref, {"main": output})
        return LoopCollected(
            items_count=len(output), output_ref=ref, status=status, message=message
        )

    @activity.defn
    @run_error_boundary
    async def evaluate_loop_condition(self, inp: EvaluateLoopConditionInput) -> bool:
        """Loop,: does a `while` loop go round again?

        Resolved here and not in workflow code, which has no evaluator — the
        Phase 6 trap. The scope is deliberately narrow: `$json` is the
        first item the pass emitted (an empty item when it emitted none) and
        `$vars` is the run's snapshot, so the only thing that can change
        between passes is what the body produced. A malformed expression is an
        authoring error, not a runtime condition, so it fails non-retryably
        naming the node rather than burning the retry budget."""
        items = await self._loop_pass_items(inp.run, inp.node_id, inp.iteration)
        scope = ExpressionScope(
            item=items[0] if items else Item(),
            workflow_id=inp.run.flow_id,
            execution_id=inp.run.run_id,
            variables=inp.variables,
        )
        try:
            # `resolve_string`, not `evaluate`: the stored param is a `{{ }}`
            # expression exactly as If and Filter take one, so an author writes
            # the same thing here as everywhere else on the canvas.
            return bool(resolve_string(inp.condition, scope))
        except ExpressionError as error:
            raise ApplicationError(
                f"loop node {inp.node_id!r} has a condition that could not be read: {error}",
                non_retryable=True,
            ) from error

    @activity.defn
    @run_error_boundary
    async def finalize_loop_output(self, inp: FinalizeLoopOutputInput) -> StepResult:
        """Loop: the passes are done — assemble the loop node's own output
        doc and record its single step.

        `for_each` concatenates every pass's items in iteration order;
        `while` takes the last pass only, because the loop is a fold and
        concatenating would emit the loop-carried value once per round. Zero
        items on "main" emits nothing, so a loop over an empty list prunes its
        downstream exactly as an empty node output does anywhere else."""
        main: list[Any] = []
        if inp.mode == "while":
            if inp.iterations > 0:
                doc = await self._store().get_json(
                    self._output_key(inp.run, self._loop_pass_id(inp.node_id, inp.iterations - 1))
                )
                main = list(doc["main"]) if isinstance(doc, dict) else []
        else:
            skipped = {failure.iteration for failure in inp.failures}
            for iteration in range(inp.iterations):
                if iteration in skipped:
                    continue
                doc = await self._store().get_json(
                    self._output_key(inp.run, self._loop_pass_id(inp.node_id, iteration))
                )
                if isinstance(doc, dict):
                    main.extend(doc.get("main", []))
        failed: list[Any] = []
        for failure in inp.failures:
            # The batch that failed, read back off the doc that was staged for
            # it — an author looking at the `failed` port needs to see *which*
            # items bounced, not only that something did.
            staged = await self._store().get_json(
                nested_trigger_input_key(
                    inp.run.workspace_id,
                    inp.run.run_id,
                    f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, failure.iteration)}.",
                )
            )
            batch = staged.get("main", []) if isinstance(staged, dict) else []
            failed.append(
                {
                    "json": {
                        "error": failure.error,
                        "iteration": failure.iteration,
                        "items": [raw.get("json") for raw in batch],
                    },
                    "binary": None,
                }
            )
        status_items: list[Any] = []
        for record in inp.passes:
            # Both halves read back off the docs the pass already wrote, which
            # is what lets an author see the item that went in beside whatever
            # came out of it — the correlation neither `main` nor `failed` can
            # express on its own.
            staged = await self._store().get_json(
                nested_trigger_input_key(
                    inp.run.workspace_id,
                    inp.run.run_id,
                    f"{inp.run.step_prefix}{self._loop_pass_id(inp.node_id, record.iteration)}.",
                )
            )
            produced = await self._store().get_json(
                self._output_key(inp.run, self._loop_pass_id(inp.node_id, record.iteration))
            )
            status_items.append(
                {
                    "json": {
                        "iteration": record.iteration,
                        "status": record.status,
                        "message": record.message,
                        "error": record.error,
                        "input": [
                            raw.get("json")
                            for raw in (staged.get("main", []) if isinstance(staged, dict) else [])
                        ],
                        "output": [
                            raw.get("json")
                            for raw in (
                                produced.get("main", []) if isinstance(produced, dict) else []
                            )
                        ],
                        "items_out": (
                            len(produced.get("main", [])) if isinstance(produced, dict) else 0
                        ),
                        "duration_ms": record.duration_ms,
                    },
                    "binary": None,
                }
            )
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(ref, {"main": main, "failed": failed, "status": status_items})
        definition = await self._definition(inp.run)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type="tamtree.loop",
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # A loop collects onto two ports, and the split between them
                # is the answer to "did every pass work?" — `main: 48,
                # failed: 2` says more at a glance than the succeeded status
                # this row carries regardless.
                items_out=len(main) + len(failed),
                ports={"main": len(main), "failed": len(failed), "status": len(status_items)},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=len(main),
            emitted_ports=(
                (["main"] if main else [])
                + (["failed"] if failed else [])
                + (["status"] if status_items else [])
            ),
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )
