"""Each run-plan row says what it could pick, what changed
since the source run, what that run cost, and its default."""

from typing import Any

from tamtree_engine import scoped_plan
from tamtree_kernel import FlowDefinition
from tamtree_nodes.connectors.launch import S3PutObjectNode
from tamtree_nodes.http import HttpRequestNode
from tamtree_nodes.utility import ManualTriggerNode, SetNode
from tamtree_server.runs.plan import PlanCostOut, RecordedStep, field_changes, plan_steps

MANIFESTS = {
    impl.manifest.name: impl.manifest
    for impl in (ManualTriggerNode, SetNode, HttpRequestNode, S3PutObjectNode)
}


def _flow(quality: str) -> FlowDefinition:
    # StickStage's shape: trigger → settings → voice (POST) → render → upload.
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
                {
                    "id": "settings",
                    "type": "tamtree.set",
                    "position": [1.0, 0.0],
                    "params": {"fields": {"quality": quality}},
                },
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
                {
                    "id": "upload",
                    "type": "tamtree.s3_put_object",
                    "position": [4.0, 0.0],
                    "params": {"bucket": "out", "key": "v.mp4"},
                },
            ],
            "connections": [
                {"from_node": "start", "to_node": "settings"},
                {"from_node": "settings", "to_node": "voice"},
                {"from_node": "voice", "to_node": "render"},
                {"from_node": "render", "to_node": "upload"},
            ],
            "nodes_in_order": ["start", "settings", "voice", "render", "upload"],
        }
    )


RAN = _flow("final")
DRAFT = _flow("draft")
RECORDED = {
    "start": RecordedStep(cost=PlanCostOut()),
    "settings": RecordedStep(cost=PlanCostOut(duration_ms=3)),
    "voice": RecordedStep(cost=PlanCostOut(duration_ms=74000, cost_usd=0.02)),
}


def _rows(**kwargs: Any) -> dict[str, Any]:
    plan = scoped_plan(
        DRAFT,
        MANIFESTS,
        scope="from",
        start_node_id="render",
        recorded=set(RECORDED),
        rerun=kwargs.pop("rerun", ()),
    )
    steps = plan_steps(
        DRAFT,
        MANIFESTS,
        plan,
        source_run_id="run-e8f61d",
        start_node_id="render",
        ran_definition=RAN,
        recorded=RECORDED,
        **kwargs,
    )
    return {step.node_id: step for step in steps}


def _options(step: Any) -> dict[str, bool]:
    return {option.source: option.available for option in step.options}


def test_a_changed_step_names_its_fields() -> None:
    assert [(c.path, c.before, c.after) for c in field_changes(RAN.nodes[1], DRAFT.nodes[1])] == [
        ("params.fields.quality", "final", "draft")
    ]
    rows = _rows()
    assert [c.path for c in rows["settings"].changed] == ["params.fields.quality"]
    assert rows["voice"].changed == []


def test_before_the_start_every_recorded_step_reuses_changed_or_not() -> None:
    rows = _rows()
    assert rows["start"].default == "reuse"
    # Changed: still reused, the run starts later.
    assert rows["settings"].default == "reuse"
    assert rows["settings"].needs_choice is False
    # Fed by a step that changed, and a sender with a cost: reused all the same,
    # never Send by default before the start.
    assert rows["voice"].input_changed == ["settings"]
    assert rows["voice"].default == "reuse"
    assert rows["voice"].needs_choice is False
    assert rows["voice"].recorded_cost == PlanCostOut(duration_ms=74000, cost_usd=0.02)


def test_from_the_start_on_a_sender_previews_if_it_can_else_stops_before() -> None:
    rows = _rows()
    assert rows["render"].default == "run"  # the start, sends nothing
    # Render reads Settings through `$node()`, not a wire: still an input change.
    assert "settings" in rows["render"].input_changed
    upload = rows["upload"]
    expected = "preview" if MANIFESTS["tamtree.s3_put_object"].supports_dry_run else "stop"
    assert upload.default == expected
    assert _options(upload)["stop"] is True


def test_options_list_only_what_is_possible_and_say_why_not() -> None:
    rows = _rows()
    voice = _options(rows["voice"])
    assert voice["reuse"] is True
    assert voice["send"] is True
    assert voice["run"] is False
    assert voice["stop"] is False  # before the start
    assert voice["case"] is False
    reasons = {option.source: option.reason for option in rows["voice"].options}
    assert reasons["run"] == "This step sends: choose Send or Preview only"
    assert reasons["stop"] == "Only steps after the start can be stopped before"
    assert _options(rows["render"])["reuse"] is False  # the start never reuses itself


def test_without_a_source_run_rows_still_have_options_but_nothing_to_reuse() -> None:
    plan = scoped_plan(DRAFT, MANIFESTS, scope="flow", start_node_id=None)
    rows = {step.node_id: step for step in plan_steps(DRAFT, MANIFESTS, plan)}
    assert rows["settings"].changed == []
    assert rows["settings"].default == "run"
    reasons = {option.source: option.reason for option in rows["settings"].options}
    assert reasons["reuse"] == "No run picked in Data from"
