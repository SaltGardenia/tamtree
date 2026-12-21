"""The ephemeral Test step.

`POST /api/flows/{id}/nodes/{node}/test-step` runs one step of the draft as
edited (unsaved changes included) and answers in the request: output by port,
logs, the Sent record, duration and cost, and the run plan it used. It is not a
run: no `runs` row, nothing in the runs panel. The bench keeps the attempt.

The step runs on the worker (`StepTestWorkflow`), through the pipeline's own
step machinery, so a Test step and a run of the same step cannot disagree and
tenant code never executes in the API process. This module stages what that
workflow reads, under the test's own id and in exactly the keys a run uses: the
definition snapshot, the `RunOptions` doc (dry run and live list), the outputs
already known (pins, the selected case's mocks, a past run's records) and the
inline inputs. Upstream steps with no known output run first, under the guard,
and are named in the plan.
"""

from collections.abc import Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field
from tamtree_engine import (
    RunOptions,
    ScopedPlan,
    draft_definition_key,
    pin_output_doc,
    run_options_key,
    step_output_key,
)
from tamtree_kernel import FlowDefinition

__all__ = [
    "EPHEMERAL_ROLES",
    "StepTestIn",
    "StepTestOut",
    "StepTestSource",
    "StepTestStepOut",
    "ancestor_ids",
    "inputs_key",
    "stage_step_test",
]

#: Node types a Test step cannot finish in a request: they wait, ask a human,
#: or start child runs. The editor starts a real `scope=step` run instead.
EPHEMERAL_ROLES: frozenset[str] = frozenset(
    {
        "tamtree.wait",
        "tamtree.approval",
        "tamtree.crew",
        "tamtree.subworkflow",
        "tamtree.loop",
    }
)


class StepTestSource(BaseModel):
    """The Test with selection: a past run, or (later) a test case."""

    run_id: str | None = None
    case_id: str | None = None


class StepTestIn(BaseModel):
    #: The draft as edited, unsaved changes included. Omitted: the saved draft.
    definition: dict[str, Any] | None = None
    source: StepTestSource | None = None
    #: Items passed inline by input port, normally the previous step's latest
    #: attempt. Set, nothing upstream runs.
    inputs: dict[str, list[dict[str, Any]]] | None = None
    #: The test mode menu: `dry_run` (the default) guards every side-effecting
    #: step; `live` sends this step for real (confirmed in the editor) while
    #: still guarding upstream; `pinned` runs nothing and returns the pin.
    mode: Literal["dry_run", "live", "pinned"] = "dry_run"
    #: Only this input item (the bench's item stepper), 0-based.
    item: int | None = None
    #: Upstream steps the author allowed to run live as well.
    live: list[str] = Field(default_factory=list)


class StepTestStepOut(BaseModel):
    """An upstream step that ran first, in brief."""

    node_id: str
    status: str
    duration_ms: int = 0
    error: str | None = None
    dry_run: bool = False


class StepTestOut(BaseModel):
    node_id: str
    status: Literal["succeeded", "failed", "needs_run"]
    ports: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    logs: list[str] | None = None
    sent: dict[str, Any] | None = None
    dry_run: bool = False
    duration_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float | None = None
    cost_source: str | None = None
    error: str | None = None
    error_field: str | None = None
    #: Where the output came from when nothing ran (`pinned` mode).
    pinned: bool = False
    upstream: list[StepTestStepOut] = Field(default_factory=list)
    #: Every earlier step's output this test used or produced, by node id then
    #: port: the trigger's test data, mocks, pins, recorded and fresh outputs.
    #: The bench shows them as the step's input, so one Test step fills it.
    upstream_outputs: dict[str, dict[str, list[dict[str, Any]]]] = Field(default_factory=dict)
    plan: list[Any] = Field(default_factory=list)


def ancestor_ids(definition: FlowDefinition, node_id: str) -> list[str]:
    """Every step that feeds `node_id`, directly or not, in flow order."""
    seen: set[str] = set()
    frontier = [node_id]
    while frontier:
        current = frontier.pop()
        for connection in definition.connections:
            if connection.to_node == current and connection.from_node not in seen:
                seen.add(connection.from_node)
                frontier.append(connection.from_node)
    order = [nid for nid in definition.nodes_in_order if nid in seen]
    return order + sorted(seen.difference(order))


def inputs_key(workspace_id: str, test_id: str) -> str:
    """Where a Test step's inline inputs are staged, beside its other keys."""
    return f"ws/{workspace_id}/runs/{test_id}/inputs.json"


async def stage_step_test(
    store: Any,
    *,
    workspace_id: str,
    test_id: str,
    definition: FlowDefinition,
    options: RunOptions,
    plan: ScopedPlan,
    inputs: Mapping[str, list[dict[str, Any]]] | None,
) -> str | None:
    """Write what `StepTestWorkflow` reads, under the test's own id, in the
    keys a run uses. Returns the inline-inputs key, when there are inputs."""
    await store.put_json(
        draft_definition_key(workspace_id, test_id),
        definition.model_dump(mode="json", by_alias=True),
    )
    await store.put_json(
        run_options_key(workspace_id, test_id),
        options.model_dump(mode="json", exclude_defaults=True),
    )
    nodes = {node.id: node for node in definition.nodes}
    for node_id, source in plan.sources.items():
        doc: dict[str, Any] | None = None
        if source == "mocked":
            mock = options.mocks[node_id]
            doc = {mock.port: list(mock.items)}
        elif source == "pinned":
            doc = pin_output_doc(
                nodes[node_id].type,
                [
                    item.model_dump(mode="json", by_alias=True)
                    for item in definition.pinned_data[node_id]
                ],
            )
        elif source == "recorded" and options.source_run_id is not None:
            doc = await store.get_json(
                step_output_key(workspace_id, options.source_run_id, node_id)
            )
        if isinstance(doc, dict):
            await store.put_json(step_output_key(workspace_id, test_id, node_id), doc)
    if inputs is None:
        return None
    key = inputs_key(workspace_id, test_id)
    await store.put_json(key, {port: list(items) for port, items in inputs.items()})
    return key
