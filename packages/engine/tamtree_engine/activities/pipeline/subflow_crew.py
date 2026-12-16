"""Staging a crew's or a subflow's input and persisting its output."""

from temporalio import activity

from tamtree_engine.activities.boundary import (
    run_error_boundary,
)
from tamtree_engine.activities.pipeline.base import (
    SUBWORKFLOW_TRIGGER_TYPES,
    _check_input_contract,
    _child_output,
    _PipelineBase,
    _trigger_ids,
)
from tamtree_engine.models import (
    CrewStage,
    PersistCrewNodeOutputInput,
    PersistSubflowNodeOutputInput,
    StageCrewInput,
    StageSubflowInput,
    StepRecord,
    StepResult,
    SubflowStage,
    untrusted_trigger,
)
from tamtree_engine.stores import (
    nested_trigger_input_key,
    step_output_key,
)


class SubflowCrewActivities(_PipelineBase):
    """Staging a crew's or a subflow's input and persisting its output."""

    @activity.defn
    @run_error_boundary
    async def persist_crew_node_output(self, inp: PersistCrewNodeOutputInput) -> StepResult:
        """A crew-as-node child's final answer, persisted as the crew
        node's "main" output — one text Item, the same shape any node emits,
        so downstream input loading and `$node()` reads stay uniform. The
        child's own delegation/usage steps already ledgered under the shared
        run (prefixed), so no usage is re-recorded here."""
        ref = self._output_key(inp.run, inp.node_id)
        # Attach any binary the crew's tools produced (refs only)
        # so a downstream Save Asset can persist it; None when the crew emitted
        # no binary, preserving the prior text-only item shape.
        binary = (
            {name: b.model_dump(mode="json") for name, b in inp.binary.items()}
            if inp.binary
            else None
        )
        # A crew with an `output_schema` answered with an object, and
        # its fields are the item — what `$json["field"]` downstream reads.
        payload = inp.structured if inp.structured is not None else {"answer": inp.answer}
        item = {"json": payload, "binary": binary}
        await self._store().put_json(ref, {"main": [item]})
        definition = await self._definition(inp.run)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type="tamtree.crew",
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # A crew node's answer is one item on `main`, whatever the
                # child crew did internally — its own steps are rows of their
                # own under this node's prefix and carry their own counts.
                items_out=1,
                ports={"main": 1},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=1,
            emitted_ports=["main"],
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )

    @activity.defn
    @run_error_boundary
    async def stage_crew_input(self, inp: StageCrewInput) -> CrewStage:
        """Stage a crew node's upstream items as the child crew's
        trigger doc, so the crew opens on the data the pipeline computed for
        it instead of an empty conversation.

        The crew branch of `_run_crew_child` had no counterpart to
        `stage_subflow_input`: it started the child from run coordinates
        alone. An agent told (by its own instructions) to expect an input item
        got none, so its only moves were to hallucinate a source or call
        `request_human_input` — which in a pipeline parks the run somewhere
        nobody can answer it.

        Written under the node's step prefix, the same namespacing every other
        nested child uses, so at-least-once retries overwrite one doc and
        sibling crew nodes never collide.

        Also reports whether the run came in on an external channel, so
        the child crew gates side-effecting tools on approval. The trigger's
        data is the crew's opening message; a webhook body is someone else's
        text.
        """
        definition = await self._definition(inp.run)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        prefix = f"{inp.run.step_prefix}{inp.node_id}."
        await self._store().put_json(
            nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, prefix),
            {"main": [item.model_dump(mode="json", by_alias=True) for item in items]},
        )
        # Open the node's step row here too. A crew node wrote nothing until it
        # *finished*, so for its whole (often long) life the run tree simply
        # stopped at the step before it — the run looked stalled at exactly the
        # moment the crew was the only thing working. This is also the only
        # place that knows the node's real `step_index`: the child crew carries
        # the crew flow's coordinates, not the parent pipeline's ordering.
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="running",
                items_in=len(items),
            )
        )
        origin = (
            None
            if self._ctx.runs is None
            else await self._ctx.runs.run_origin(inp.run.workspace_id, inp.run.run_id)
        )
        return CrewStage(untrusted_channel=untrusted_trigger(origin))

    @activity.defn
    @run_error_boundary
    async def stage_subflow_input(self, inp: StageSubflowInput) -> SubflowStage:
        """Validate + stage one Execute Sub-workflow step. Assembles the
        node's input items, enforces the child trigger's `input_schema`
        contract, and writes the items as the child's trigger doc under the
        node's step prefix. Contract violations come back as `SubflowStage.
        error` so the node fails through its on_error matrix without ever
        starting the child."""
        definition = await self._definition(inp.run)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        if child.flow_type != "pipeline":
            return SubflowStage(error=f"flow {inp.flow_id!r} is a crew — use a Crew step to run it")
        trigger = next(
            (node for node in child.nodes if node.type in SUBWORKFLOW_TRIGGER_TYPES), None
        )
        if trigger is None:
            return SubflowStage(
                error=(
                    f"flow {inp.flow_id!r} has no Sub-workflow Trigger, so it cannot run as a step"
                )
            )
        error = _check_input_contract(trigger.params.get("input_schema"), items)
        if error is not None:
            return SubflowStage(error=error)
        prefix = f"{inp.run.step_prefix}{inp.node_id}."
        await self._store().put_json(
            nested_trigger_input_key(inp.run.workspace_id, inp.run.run_id, prefix),
            {"main": [item.model_dump(mode="json", by_alias=True) for item in items]},
        )
        return SubflowStage()

    @activity.defn
    @run_error_boundary
    async def persist_subflow_node_output(self, inp: PersistSubflowNodeOutputInput) -> StepResult:
        """After a sub-workflow child completes, persist the child's
        result — the "main" items of the last node (in stored order) that
        produced an output doc under the node's prefix — as this node's own
        output doc (the `collect_pipeline_call` rule). The child's steps
        already ledgered under the shared run (prefixed), so no usage is
        re-recorded here."""
        prefix = f"{inp.run.step_prefix}{inp.node_id}."
        child = await self._flows().load(inp.run.workspace_id, inp.flow_id, inp.flow_version)
        output = _child_output(
            [
                (
                    node_id,
                    await self._store().get_json(
                        step_output_key(inp.run.workspace_id, inp.run.run_id, prefix + node_id)
                    ),
                )
                for node_id in reversed(child.nodes_in_order)
            ],
            _trigger_ids(child),
        )
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(ref, {"main": output})
        definition = await self._definition(inp.run)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type="tamtree.subworkflow",
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # What the child flow handed back. The sub-flow's own steps
                # are separate rows under this node's prefix, so the tree can
                # show both this one number and the whole story behind it.
                items_out=len(output),
                ports={"main": len(output)},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=len(output),
            emitted_ports=["main"] if output else [],
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )
