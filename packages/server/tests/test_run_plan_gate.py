"""Continue from here and Start at never execute a
step before their start. The gate says which start is blocked, why, and which
step to start at instead; before the start, nothing has a Run default."""

from typing import Any

from tamtree_engine import StepMock, scoped_plan
from tamtree_kernel import FlowDefinition
from tamtree_nodes.http import HttpRequestNode
from tamtree_nodes.utility import IfNode, ManualTriggerNode, SetNode
from tamtree_server.runs.plan import (
    PlanCostOut,
    PlanGateOut,
    RecordedStep,
    plan_steps,
    recorded_steps,
    start_gate,
    start_gates,
)

MANIFESTS = {
    impl.manifest.name: impl.manifest
    for impl in (ManualTriggerNode, SetNode, HttpRequestNode, IfNode)
}


def _stickstage(pinned: dict[str, Any] | None = None) -> FlowDefinition:
    # trigger → settings → voice (POST) → render → upload; render also reads
    # settings through `$node()`, not a wire.
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
                {"id": "settings", "type": "tamtree.set", "position": [1.0, 0.0]},
                {
                    "id": "voice",
                    "type": "tamtree.http_request",
                    "position": [2.0, 0.0],
                    "params": {"method": "POST", "url": "https://tts.example.com/v1"},
                },
                {
                    "id": "render",
                    "type": "tamtree.set",
                    "position": [3.0, 0.0],
                    "params": {"fields": {"q": "{{ $node('settings').json.quality }}"}},
                },
                {"id": "upload", "type": "tamtree.set", "position": [4.0, 0.0]},
            ],
            "connections": [
                {"from_node": "start", "to_node": "settings"},
                {"from_node": "settings", "to_node": "voice"},
                {"from_node": "voice", "to_node": "render"},
                {"from_node": "render", "to_node": "upload"},
            ],
            "nodes_in_order": ["start", "settings", "voice", "render", "upload"],
            "pinned_data": pinned or {},
        }
    )


def _branching() -> FlowDefinition:
    # trigger → has_email (If) → yes (true) / no (false).
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
                {"id": "has_email", "type": "tamtree.if", "position": [1.0, 0.0]},
                {"id": "yes", "type": "tamtree.set", "position": [2.0, 0.0]},
                {"id": "no", "type": "tamtree.set", "position": [2.0, 1.0]},
            ],
            "connections": [
                {"from_node": "start", "to_node": "has_email"},
                {"from_node": "has_email", "from_port": "true", "to_node": "yes"},
                {"from_node": "has_email", "from_port": "false", "to_node": "no"},
            ],
            "nodes_in_order": ["start", "has_email", "yes", "no"],
        }
    )


ITEM = [{"json": {"quality": "final"}}]
ALL_RECORDED = {"start": {"main": 1}, "settings": {"main": 1}, "voice": {"main": 1}}


def _gate(
    definition: FlowDefinition,
    start: str,
    *,
    recorded: dict[str, dict[str, int]] | None = None,
    mocks: dict[str, StepMock] | None = None,
    has_source: bool = True,
    rerun: tuple[str, ...] = (),
) -> PlanGateOut | None:
    recorded = recorded or {}
    mocks = mocks or {}
    plan = scoped_plan(
        definition,
        MANIFESTS,
        scope="from",
        start_node_id=start,
        mocked=mocks,
        recorded=recorded,
        rerun=rerun,
    )
    return start_gate(
        definition,
        MANIFESTS,
        plan,
        start,
        mocks=mocks,
        recorded=recorded,
        has_source=has_source,
        rerun=rerun,
    )


def test_everything_before_the_start_recorded_continues() -> None:
    assert _gate(_stickstage(), "render", recorded=ALL_RECORDED) is None


def test_a_wired_step_that_did_not_run_blocks_and_is_named() -> None:
    recorded = {"start": {"main": 1}, "settings": {"main": 1}}
    gate = _gate(_stickstage(), "render", recorded=recorded)
    assert gate == PlanGateOut(node_id="render", reason="no_saved_output", step="voice")


def test_a_step_read_only_through_node_blocks_too() -> None:
    # voice is recorded, so the wire is covered; render's `$node('settings')`
    # still needs settings, which the run did not record (or has expired).
    recorded = {"start": {"main": 1}, "voice": {"main": 1}}
    gate = _gate(_stickstage(), "render", recorded=recorded)
    assert gate is not None and (gate.reason, gate.step) == ("no_saved_output", "settings")


def test_the_earliest_missing_step_is_the_one_named() -> None:
    gate = _gate(_stickstage(), "render", recorded={"start": {"main": 1}})
    assert gate is not None and gate.step == "settings"


def test_no_run_or_case_picked_says_no_data() -> None:
    gate = _gate(_stickstage(), "render", has_source=False)
    assert gate is not None and (gate.reason, gate.step) == ("no_data", "settings")


def test_an_authors_pin_stands_in() -> None:
    definition = _stickstage(pinned={"settings": ITEM, "voice": ITEM})
    assert _gate(definition, "render", has_source=False) is None


def test_a_trigger_is_never_a_missing_step() -> None:
    # A test case supplies the trigger's items, so the trigger runs; that is
    # the case's data, not an earlier step executing.
    gate = _gate(_stickstage(), "settings", mocks={"voice": StepMock(items=ITEM)})
    assert gate is None


def test_a_step_the_author_names_to_rerun_does_not_block() -> None:
    recorded = {"start": {"main": 1}, "settings": {"main": 1}}
    assert _gate(_stickstage(), "render", recorded=recorded, rerun=("voice",)) is None


def test_the_other_branch_of_an_if_sent_nothing() -> None:
    recorded = {"start": {"main": 1}, "has_email": {"true": 2, "false": 0}}
    assert _gate(_branching(), "yes", recorded=recorded) is None
    gate = _gate(_branching(), "no", recorded=recorded)
    assert gate == PlanGateOut(node_id="no", reason="sent_nothing", step="has_email")


def test_a_test_case_that_picks_a_branch_blocks_the_other() -> None:
    mocks = {"has_email": StepMock(port="false", items=ITEM)}
    assert _gate(_branching(), "no", mocks=mocks) is None
    gate = _gate(_branching(), "yes", mocks=mocks)
    assert gate is not None and gate.reason == "sent_nothing"


def test_start_at_lists_every_blocked_step_in_run_order() -> None:
    recorded = {"start": {"main": 1}, "settings": {"main": 1}}
    gates = start_gates(_stickstage(), MANIFESTS, mocks={}, recorded=recorded, has_source=True)
    # settings and voice can start (what they need is recorded); render and
    # upload need voice, which the run did not record.
    assert [(gate.node_id, gate.step) for gate in gates] == [
        ("render", "voice"),
        ("upload", "voice"),
    ]


def test_before_the_start_a_step_with_no_stand_in_has_no_default_and_no_choice() -> None:
    definition = _stickstage()
    recorded = {"start": {"main": 1}, "settings": {"main": 1}}
    plan = scoped_plan(
        definition, MANIFESTS, scope="from", start_node_id="render", recorded=recorded
    )
    rows = {
        step.node_id: step
        for step in plan_steps(
            definition,
            MANIFESTS,
            plan,
            start_node_id="render",
            recorded={node_id: RecordedStep(cost=PlanCostOut()) for node_id in recorded},
        )
    }
    assert rows["settings"].default == "reuse"
    # voice sends and has nothing recorded: once it needed a choice;
    # now the plan is blocked instead, and nothing is offered.
    assert rows["voice"].default is None
    assert rows["voice"].needs_choice is False


class _Store:
    def __init__(self, docs: dict[str, Any]) -> None:
        self.docs = docs

    async def get_json(self, key: str) -> Any | None:
        return self.docs.get(key)


async def test_recorded_steps_counts_items_per_port_and_skips_expired() -> None:
    store = _Store(
        {
            "ws/w/runs/r/steps/has_email/output.json": {"true": ITEM * 2, "false": []},
            "ws/w/runs/r/steps/start/output.json": {"main": ITEM},
        }
    )
    found = await recorded_steps(store, "w", "r", ["start", "has_email", "yes"])
    assert found == {"start": {"main": 1}, "has_email": {"true": 2, "false": 0}}
