"""In a pipeline — the run parks until a person decides.

Time-skipping workflow tests over the real park: the run transitions to
`awaiting_human`, `PipelineWorkflow` waits on the same `human_input` signal a
crew parks on, and the decision routes the step's items to `approved` or
`rejected` while the other branch prunes. Silence rejects unless the author
deliberately chose otherwise (an approval gate is never auto-approved).
"""

import asyncio
from collections.abc import AsyncIterator, Iterator
from decimal import Decimal
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    PipelineWorkflow,
    RunInput,
    RuntimeContext,
    StepRecord,
    UsageTotals,
    step_output_key,
)
from tamtree_engine.activities.pipeline import PipelineActivities
from tamtree_engine.lifecycle import RunLifecycleStatus, validate_transition
from tamtree_engine.models import HumanMessage
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.events import RunEvent
from tamtree_nodes.utility import ApprovalNode, SubworkflowNode, SubworkflowTriggerNode
from tamtree_plugin_sdk import BinaryRef, ExecutionContext, Item, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowFailureError, WorkflowHandle
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ActivityError, CancelledError
from temporalio.testing import WorkflowEnvironment

from .poll_store_stubs import PollStoreStubs

# -- doubles ----------------------------------------------------------------


class RecordingRunStore(PollStoreStubs):
    """RunStore double: records every status transition and step row, so a
    test can assert the path `running → awaiting_human → running`."""

    def __init__(self) -> None:
        self.status: RunLifecycleStatus = "queued"
        self.transitions: list[RunLifecycleStatus] = []
        self.steps: list[StepRecord] = []

    async def transition_run(
        self,
        workspace_id: str,
        run_id: str,
        status: RunLifecycleStatus,
        *,
        error: dict[str, str] | None = None,
        output_ref: str | None = None,
    ) -> None:
        if validate_transition(self.status, status):
            self.status = status
            self.transitions.append(status)

    async def record_step(self, record: StepRecord) -> None:
        self.steps.append(record)

    async def budget_exceeded(self, workspace_id: str) -> bool:
        return False

    async def usage_totals(self, workspace_id: str, run_id: str) -> UsageTotals:
        return UsageTotals(total_cost_usd=Decimal(0), tokens_in=0, tokens_out=0)

    async def clear_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str
    ) -> None:
        return None

    async def advance_conversation(
        self, workspace_id: str, conversation_id: str, *, workflow_id: str, temporal: object
    ) -> str | None:
        # Nothing ever waits in this fake's queue: an advance clears the pointer.
        await self.clear_conversation(workspace_id, conversation_id, workflow_id=workflow_id)
        return None

    async def claim_queued_reply(
        self, workspace_id: str, conversation_id: str, *, run_id: str
    ) -> None:
        return None

    async def take_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> None:
        return None

    async def deliver_message(
        self, workspace_id: str, conversation_id: str, message_id: str, *, run_id: str
    ) -> bool:
        return True

    async def create_triggered_run(
        self,
        workspace_id: str,
        flow_id: str,
        trigger_type: str,
        *,
        idempotency_key: str,
        trigger_id: str | None = None,
    ) -> None:
        return None

    async def create_error_run(
        self, workspace_id: str, flow_id: str, *, failed_run_id: str, idempotency_key: str
    ) -> None:
        return None


class RecordingEvents:
    """Sink double — the banner the run detail draws is built from the
    `awaiting_human` frame, so the frame's payload is part of the contract."""

    def __init__(self) -> None:
        self.published: list[RunEvent] = []

    async def publish(self, event: RunEvent, *, workspace_id: str) -> str:
        self.published.append(event)
        return "0-0"

    async def publish_token(self, event: Any) -> None:
        return None

    async def close_run(self, run_id: str) -> None:
        return None


def _manifest(name: str) -> NodeManifest:
    return NodeManifest.model_validate(
        {
            "name": name,
            "display_name": name,
            "description": "test node",
            "category": "test",
            "kind": "action",
            "inputs": [{"name": "main"}],
            "outputs": [{"name": "main"}],
            "params": [],
        }
    )


class SourceNode:
    """Emits two items carrying the amount an approval message quotes back."""

    manifest: ClassVar[NodeManifest] = _manifest("test.source")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {
            "main": [
                Item.model_validate({"json": {"amount": 40}}),
                Item.model_validate({"json": {"amount": 2}}),
            ]
        }


class ProbeNode:
    received: ClassVar[dict[str, list[Item]]] = {}
    manifest: ClassVar[NodeManifest] = _manifest("test.probe")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        ProbeNode.received[ctx.node_id] = ctx.input_items()
        return {"main": ctx.input_items()}


def _flow(**params: Any) -> FlowDefinition:
    """Source → Approval, with a probe on each of the two decision ports."""
    return FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "src", "type": "test.source", "position": (0.0, 0.0)},
                {
                    "id": "ap",
                    "type": "tamtree.approval",
                    "position": (1.0, 0.0),
                    "params": params,
                },
                {"id": "yes", "type": "test.probe", "position": (2.0, 0.0)},
                {"id": "no", "type": "test.probe", "position": (2.0, 1.0)},
            ],
            "connections": [
                {"from_node": "src", "from_port": "main", "to_node": "ap", "to_port": "main"},
                {"from_node": "ap", "from_port": "approved", "to_node": "yes", "to_port": "main"},
                {"from_node": "ap", "from_port": "rejected", "to_node": "no", "to_port": "main"},
            ],
            "nodes_in_order": ["src", "ap", "yes", "no"],
        }
    )


def _gate_in_a_subflow() -> tuple[FlowDefinition, FlowDefinition]:
    """A parent whose sub-workflow body holds the gate — the shape the park
    refuses, because a decision can only be signalled to the run's own
    workflow and a child is a different execution."""
    parent = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "src", "type": "test.source", "position": (0.0, 0.0)},
                {
                    "id": "sub",
                    "type": "tamtree.subworkflow",
                    "position": (1.0, 0.0),
                    "params": {"flow_id": "flow-body"},
                },
            ],
            "connections": [
                {"from_node": "src", "from_port": "main", "to_node": "sub", "to_port": "main"}
            ],
            "nodes_in_order": ["src", "sub"],
        }
    )
    body = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "t", "type": "tamtree.subworkflow_trigger", "position": (0.0, 0.0)},
                {"id": "ap", "type": "tamtree.approval", "position": (1.0, 0.0), "params": {}},
            ],
            "connections": [
                {"from_node": "t", "from_port": "main", "to_node": "ap", "to_port": "main"}
            ],
            "nodes_in_order": ["t", "ap"],
        }
    )
    return parent, body


def _registry() -> PluginRegistry:
    registry = PluginRegistry()
    for impl in (
        SourceNode(),
        ProbeNode(),
        ApprovalNode(),
        SubworkflowNode(),
        SubworkflowTriggerNode(),
    ):
        registry.register(GROUP_NODES, impl.manifest.name, impl, plugin="test-plugin")
    return registry


def _ctx(
    flows: dict[tuple[str, int], FlowDefinition],
    runs: RecordingRunStore,
    store: InMemoryObjectStore,
    events: RecordingEvents,
) -> RuntimeContext:
    return RuntimeContext(
        registry=_registry(),
        settings=EngineSettings(),
        object_store=store,
        flows=InMemoryFlowProvider(flows),
        runs=runs,
        events=events,
    )


@pytest.fixture(scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture
def client(env: WorkflowEnvironment) -> Client:
    return env.client


@pytest.fixture(autouse=True)
def _reset() -> Iterator[None]:
    ProbeNode.received.clear()
    yield


class _Run:
    """One test run's doubles, kept together so a test can assert on the
    transitions, the steps, the published events and the stored docs."""

    def __init__(self) -> None:
        self.runs = RecordingRunStore()
        self.store = InMemoryObjectStore()
        self.events = RecordingEvents()


def _run_input(run_id: str, *, flow_id: str = "flow-1", step_prefix: str = "") -> RunInput:
    return RunInput(
        run_id=run_id,
        flow_id=flow_id,
        flow_version=1,
        workspace_id="ws-1",
        step_prefix=step_prefix,
    )


async def _decide(
    client: Client,
    flows: dict[tuple[str, int], FlowDefinition],
    *,
    run_id: str,
    messages: list[HumanMessage],
    doubles: _Run | None = None,
) -> tuple[Any, _Run]:
    """Start a run, deliver `messages` as `human_input` signals, wait for the
    result. The signals land before the client starts skipping time, so the
    park sees the inbox rather than racing its own timeout."""
    doubles = doubles or _Run()
    ctx = _ctx(flows, doubles.runs, doubles.store, doubles.events)
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle: WorkflowHandle[Any, Any] = await client.start_workflow(
            PipelineWorkflow.run,
            _run_input(run_id),
            id=f"run-{run_id}",
            task_queue=TQ_DEFAULT,
        )
        for message in messages:
            await handle.signal(PipelineWorkflow.human_input, message)
        output = await handle.result()
    return output, doubles


async def _wait_out(
    client: Client,
    flows: dict[tuple[str, int], FlowDefinition],
    *,
    run_id: str,
    doubles: _Run | None = None,
) -> tuple[Any, _Run]:
    """Start a run and let the park time out — nobody signals, so the
    time-skipping environment jumps straight to the deadline."""
    doubles = doubles or _Run()
    ctx = _ctx(flows, doubles.runs, doubles.store, doubles.events)
    async with create_worker(client, ctx, TQ_DEFAULT):
        output = await client.execute_workflow(
            PipelineWorkflow.run,
            _run_input(run_id),
            id=f"run-{run_id}",
            task_queue=TQ_DEFAULT,
        )
    return output, doubles


def _stamp(item: Item) -> dict[str, Any]:
    approval = item.json_["_approval"]
    assert isinstance(approval, dict)
    return approval


# -- the decision -----------------------------------------------------------


async def test_approve_routes_to_the_approved_port_and_prunes_the_other(client: Client) -> None:
    output, doubles = await _decide(
        client,
        {("flow-1", 1): _flow()},
        run_id="ap-yes",
        messages=[HumanMessage(decision="approve", content="fine by me", decided_by="user:ada")],
    )
    assert output.status == "succeeded"
    # The items pass through untouched apart from the stamp.
    assert [item.json_["amount"] for item in ProbeNode.received["yes"]] == [40, 2]
    assert "no" not in ProbeNode.received  # nothing on `rejected` → that branch pruned
    stamp = _stamp(ProbeNode.received["yes"][0])
    assert stamp["decision"] == "approve"
    assert stamp["message"] == "fine by me"
    assert stamp["decided_by"] == "user:ada"
    assert stamp["timed_out"] is False
    assert stamp["decided_at"]
    # The run parked and came back, and the gate is one step, not two.
    assert doubles.runs.transitions == ["running", "awaiting_human", "running", "succeeded"]
    assert [record.status for record in doubles.runs.steps if record.node_id == "ap"] == [
        "running",
        "succeeded",
    ]


async def test_reject_routes_to_the_rejected_port(client: Client) -> None:
    output, doubles = await _decide(
        client,
        {("flow-1", 1): _flow()},
        run_id="ap-no",
        messages=[HumanMessage(decision="reject", content="numbers do not add up")],
    )
    assert output.status == "succeeded"
    assert "yes" not in ProbeNode.received
    assert [item.json_["amount"] for item in ProbeNode.received["no"]] == [40, 2]
    assert _stamp(ProbeNode.received["no"][0])["decision"] == "reject"
    doc = await doubles.store.get_json(step_output_key("ws-1", "ap-no", "ap"))
    assert doc is not None and set(doc) == {"rejected"}


async def test_anything_that_is_not_approve_is_a_reject(client: Client) -> None:
    """A gate that treats an ambiguous answer as consent is not a gate: a
    plain reply typed into the wrong surface carries no decision at all."""
    output, _ = await _decide(
        client,
        {("flow-1", 1): _flow()},
        run_id="ap-vague",
        messages=[HumanMessage(content="who is asking?")],
    )
    assert output.status == "succeeded"
    assert "yes" not in ProbeNode.received
    assert _stamp(ProbeNode.received["no"][0])["decision"] == "reject"


async def test_a_second_answer_is_ignored(client: Client) -> None:
    """Two reviewers racing is the expected case. The first message decides;
    the second stays in the inbox and never emits a second time."""
    output, doubles = await _decide(
        client,
        {("flow-1", 1): _flow()},
        run_id="ap-race",
        messages=[
            HumanMessage(decision="approve", decided_by="user:ada"),
            HumanMessage(decision="reject", decided_by="user:bob"),
        ],
    )
    assert output.status == "succeeded"
    assert "no" not in ProbeNode.received
    assert _stamp(ProbeNode.received["yes"][0])["decided_by"] == "user:ada"
    assert [record.status for record in doubles.runs.steps if record.node_id == "ap"] == [
        "running",
        "succeeded",
    ]


# -- the wait ---------------------------------------------------------------


async def test_silence_rejects_by_default(client: Client) -> None:
    output, doubles = await _wait_out(
        client, {("flow-1", 1): _flow(timeout_s=60)}, run_id="ap-timeout"
    )
    assert output.status == "succeeded"
    assert "yes" not in ProbeNode.received
    stamp = _stamp(ProbeNode.received["no"][0])
    assert stamp["decision"] == "reject"
    assert stamp["timed_out"] is True
    assert stamp["decided_by"] == ""
    assert doubles.runs.transitions == ["running", "awaiting_human", "running", "succeeded"]


async def test_silence_approves_only_when_the_author_said_so(client: Client) -> None:
    output, _ = await _wait_out(
        client,
        {("flow-1", 1): _flow(timeout_s=60, on_timeout="approve")},
        run_id="ap-timeout-yes",
    )
    assert output.status == "succeeded"
    assert _stamp(ProbeNode.received["yes"][0])["timed_out"] is True


async def test_zero_timeout_waits_for_an_answer_however_long(client: Client) -> None:
    """`timeout_s: 0` is "wait forever": the time-skipping environment would
    fire any deadline that existed, so a run that still resumes on the signal
    proves there is none."""
    output, _ = await _decide(
        client,
        {("flow-1", 1): _flow(timeout_s=0)},
        run_id="ap-forever",
        messages=[HumanMessage(decision="approve")],
    )
    assert output.status == "succeeded"
    assert "yes" in ProbeNode.received


# -- what the reviewer sees -------------------------------------------------


async def test_the_park_publishes_what_the_reviewer_needs(client: Client) -> None:
    _, doubles = await _decide(
        client,
        {
            ("flow-1", 1): _flow(
                title="Refund {{ $json['amount'] }}?",
                message="Approved refunds go out tonight.",
            )
        },
        run_id="ap-event",
        messages=[HumanMessage(decision="approve")],
    )
    (parked,) = [event for event in doubles.events.published if event.event == "awaiting_human"]
    assert parked.kind == "approval"
    # Resolved against the step's first input item — the whole reason the
    # strings are read in an activity and not in workflow code.
    assert parked.prompt == "Refund 40?"
    assert parked.payload is not None
    assert parked.payload["node_id"] == "ap"
    assert parked.payload["step_id"] == "ap"
    assert parked.payload["message"] == "Approved refunds go out tonight."
    assert parked.payload["workflow_id"] == "run-ap-event"
    assert parked.payload["items_count"] == 2
    # The park names its own deadline, so the approvals inbox
    # can say when silence decides and which way (defaults: a day, reject).
    assert parked.payload["timeout_s"] == 86400.0
    assert parked.payload["on_timeout"] == "reject"


async def test_the_park_names_what_is_being_approved(client: Client) -> None:
    """`subject` resolves like the message and rides the frame, so the
    reviewer sees — and the audit row records — exactly what was decided."""
    _, doubles = await _decide(
        client,
        {("flow-1", 1): _flow(subject="refund #{{ $json['amount'] }}")},
        run_id="ap-subject",
        messages=[HumanMessage(decision="approve")],
    )
    (parked,) = [event for event in doubles.events.published if event.event == "awaiting_human"]
    assert parked.payload is not None
    assert parked.payload["subject"] == "refund #40"
    # The source's items carry no media, so nothing is offered for preview.
    assert parked.payload["attachments"] == []


def _ref(ref_id: str, mime: str) -> BinaryRef:
    return BinaryRef(
        id=ref_id,
        file_name=f"{ref_id}.bin",
        mime_type=mime,
        size_bytes=10,
        storage_key=f"ws/ws-1/binary/{ref_id}",
    )


def test_the_preview_offers_media_and_nothing_else() -> None:
    items = [
        Item.model_validate(
            {
                "json": {},
                "binary": {
                    "video": _ref("v1", "video/mp4"),
                    "sheet": _ref("x1", "application/pdf"),
                    # A document that can carry script, not a picture.
                    "logo": _ref("s1", "image/svg+xml"),
                    "poster": _ref("p1", "image/png"),
                },
            }
        ),
        Item.model_validate({"json": {}, "binary": {"voice": _ref("a1", "audio/wav")}}),
    ]
    listed = PipelineActivities._approval_attachments(items, "")

    assert [(e["binary_id"], e["attachment"], e["item_index"]) for e in listed] == [
        ("v1", "video", 0),
        ("p1", "poster", 0),
        ("a1", "voice", 1),
    ]
    # The server serves bytes by this key, so it must come from the engine.
    assert listed[0]["storage_key"] == "ws/ws-1/binary/v1"


async def test_an_external_preview_is_fetched_at_park_and_a_failed_one_left_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server serves stored bytes only, so a preview still
    outside Tamtree is fetched when the run parks. One that can't be fetched is
    left out rather than listed as something the reviewer could not play."""
    from types import SimpleNamespace

    from tamtree_engine import InMemoryObjectStore
    from tamtree_engine.activities.pipeline import approval as pipeline
    from tamtree_plugin_sdk import NodeConfigurationError, UrlSource

    def external(binary_id: str) -> BinaryRef:
        return _ref(binary_id, "video/mp4").model_copy(
            update={"source": UrlSource(kind="url", url=f"https://cdn.example/{binary_id}")}
        )

    items = [
        Item.model_validate(
            {
                "json": {},
                "binary": {
                    "held": _ref("h1", "video/mp4"),
                    "fine": external("e1"),
                    "broken": external("e2"),
                },
            }
        )
    ]
    attachments = PipelineActivities._approval_attachments(items, "")

    async def materialize(ref: BinaryRef, **kwargs: Any) -> str:
        if ref.id == "e2":
            raise NodeConfigurationError("Tamtree did not make it")
        return f"ws/ws-1/runs/r1/binary/{ref.id}"

    monkeypatch.setattr(pipeline, "materialize_binary", materialize)
    activities = SimpleNamespace(
        _store=InMemoryObjectStore,
        _credential_provider=lambda: None,
        _ctx=SimpleNamespace(settings=SimpleNamespace(egress_block_private=True)),
    )
    run = SimpleNamespace(workspace_id="ws-1", run_id="r1")
    shown = await PipelineActivities._materialize_previews(
        activities,  # type: ignore[arg-type]
        run,  # type: ignore[arg-type]
        items,
        attachments,
    )
    assert {entry["binary_id"]: entry["storage_key"] for entry in shown} == {
        "h1": "ws/ws-1/binary/h1",
        "e1": "ws/ws-1/runs/r1/binary/e1",
    }


def test_the_preview_can_be_narrowed_to_one_attachment() -> None:
    """A render's item also carries its sources — the gate names the one to
    watch rather than offering every clip."""
    item = Item.model_validate(
        {
            "json": {},
            "binary": {
                "clip-01": _ref("c1", "video/mp4"),
                "narration": _ref("n1", "audio/wav"),
                "video": _ref("d1", "video/mp4"),
            },
        }
    )
    listed = PipelineActivities._approval_attachments([item], "video")

    assert [e["binary_id"] for e in listed] == ["d1"]


def test_the_preview_is_bounded() -> None:
    items = [
        Item.model_validate({"json": {}, "binary": {"img": _ref(f"i{n}", "image/jpeg")}})
        for n in range(50)
    ]

    assert len(PipelineActivities._approval_attachments(items, "")) == 6


async def test_an_unreadable_message_fails_the_run_before_it_parks(client: Client) -> None:
    doubles = _Run()
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _decide(
            client,
            # The dotted form the evaluator has never supported.
            {("flow-1", 1): _flow(message="{{ $json.amount }}")},
            run_id="ap-bad",
            messages=[],
            doubles=doubles,
        )
    # The activity error wraps the real message one level down.
    cause = excinfo.value.cause
    assert isinstance(cause, ActivityError)
    assert "could not be read" in str(cause.cause)
    assert doubles.runs.transitions[-1] == "failed"
    assert "awaiting_human" not in doubles.runs.transitions


async def test_cancelling_a_parked_run_finalizes_it(client: Client) -> None:
    """A gate can sit for a day, so a parked run is the one an operator
    actually cancels. `awaiting_human -> cancelled` is an allowed
    transition — the run must not be left reading "waiting for you" forever."""
    doubles = _Run()
    ctx = _ctx({("flow-1", 1): _flow()}, doubles.runs, doubles.store, doubles.events)
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle: WorkflowHandle[Any, Any] = await client.start_workflow(
            PipelineWorkflow.run,
            _run_input("ap-cancel"),
            id="run-ap-cancel",
            task_queue=TQ_DEFAULT,
        )
        for _ in range(200):
            if doubles.runs.status == "awaiting_human":
                break
            await asyncio.sleep(0.05)
        assert doubles.runs.status == "awaiting_human", "the run never parked"
        await handle.cancel()
        with pytest.raises(WorkflowFailureError) as excinfo:
            await handle.result()
        assert isinstance(excinfo.value.cause, CancelledError)
    assert doubles.runs.transitions == ["running", "awaiting_human", "cancelled"]
    assert "yes" not in ProbeNode.received
    assert "no" not in ProbeNode.received


async def test_a_cancel_while_the_gate_parks_ends_cancelled_not_failed(client: Client) -> None:
    """The run reads `awaiting_human` as soon as `park_for_approval` writes it,
    but the workflow only reaches its wait once that activity has returned. A
    cancel in between reached the workflow as `ActivityError(cause=
    CancelledError)` and was finalized `failed`; it is a cancel. The store
    holds the park open right after the write, which is that window."""
    parked, release = asyncio.Event(), asyncio.Event()

    class HoldingRunStore(RecordingRunStore):
        async def transition_run(
            self,
            workspace_id: str,
            run_id: str,
            status: RunLifecycleStatus,
            *,
            error: dict[str, str] | None = None,
            output_ref: str | None = None,
        ) -> None:
            await super().transition_run(
                workspace_id, run_id, status, error=error, output_ref=output_ref
            )
            if status == "awaiting_human":
                parked.set()
                await release.wait()

    doubles = _Run()
    doubles.runs = HoldingRunStore()
    ctx = _ctx({("flow-1", 1): _flow()}, doubles.runs, doubles.store, doubles.events)
    async with create_worker(client, ctx, TQ_DEFAULT):
        handle: WorkflowHandle[Any, Any] = await client.start_workflow(
            PipelineWorkflow.run,
            _run_input("ap-cancel-parking"),
            id="run-ap-cancel-parking",
            task_queue=TQ_DEFAULT,
        )
        await asyncio.wait_for(parked.wait(), timeout=10)
        await handle.cancel()
        with pytest.raises(WorkflowFailureError) as excinfo:
            await handle.result()
        release.set()
    assert isinstance(excinfo.value.cause, CancelledError)
    assert doubles.runs.transitions == ["running", "awaiting_human", "cancelled"]


async def test_a_gate_inside_a_sub_workflow_is_refused(client: Client) -> None:
    """A decision is signalled to `run-{run_id}`; a sub-workflow child is a
    different execution under the same run, which that address cannot reach.
    Parking there would wait out the whole timeout with nobody able to answer,
    so the park refuses instead."""
    parent, body = _gate_in_a_subflow()
    doubles = _Run()
    with pytest.raises(WorkflowFailureError) as excinfo:
        await _decide(
            client,
            {("flow-1", 1): parent, ("flow-body", 1): body},
            run_id="ap-nested",
            messages=[],
            doubles=doubles,
        )
    assert "the flow the run started from" in str(excinfo.value.cause)
    assert "awaiting_human" not in doubles.runs.transitions
