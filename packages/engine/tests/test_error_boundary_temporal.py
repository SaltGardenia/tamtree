"""Acceptance, under a real Temporal environment.

The motivating incident replayed: a crew segment whose activity raises the
`sqlalchemy → asyncpg UndefinedColumnError` chain. What must hold is not just
"the run fails" but *how* it fails — once, typed, and with nothing of the
original exception in anything Temporal serializes.
"""

import logging
from collections.abc import AsyncIterator, Callable
from datetime import datetime
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    CrewRunInput,
    CrewWorkflow,
    EngineSettings,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    RuntimeContext,
    StepRecord,
    UsageTotals,
)
from tamtree_engine.lifecycle import RunLifecycleStatus
from tamtree_engine.models import ErrorReport
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.errors import TamtreeRunError
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ActivityError, ApplicationError
from temporalio.testing import WorkflowEnvironment

from .poll_store_stubs import PollStoreStubs

WS = "ws-boundary"

#: The incident's innermost cause, without depending on asyncpg being installed.
UndefinedColumnError: type[Exception] = type(
    "UndefinedColumnError", (Exception,), {"__module__": "asyncpg.exceptions"}
)
ProgrammingError: type[Exception] = type(
    "ProgrammingError", (Exception,), {"__module__": "sqlalchemy.exc"}
)

_SQL = (
    "(asyncpg.exceptions.UndefinedColumnError) column at.allow_autonomous does not "
    "exist\n[SQL: SELECT at.tool_id, at.allow_autonomous FROM agent_tools at]"
)


class AgentRootNode:
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "test.agent_root",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            "params": [],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


def crew_flow() -> FlowDefinition:
    return FlowDefinition.model_validate(
        {
            "flow_type": "crew",
            "nodes": [
                {"id": "lead", "type": "test.agent_root", "position": (0.0, 0.0), "params": {}}
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )


class DriftingRunner:
    """SegmentRunner double that raises the incident's exact exception chain,
    counting attempts so the retry behavior is observable."""

    def __init__(self) -> None:
        self.attempts = 0

    async def run_segment(
        self, segment: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        self.attempts += 1
        try:
            raise UndefinedColumnError("column at.allow_autonomous does not exist")
        except Exception as cause:
            raise ProgrammingError(_SQL) from cause

    async def extract_memory(self, payload: dict[str, Any]) -> None:
        return None

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        return None


class HealthyRunner(DriftingRunner):
    """The concurrent run that must keep succeeding while the other fails."""

    async def run_segment(
        self, segment: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        heartbeat()
        self.attempts += 1
        return {"kind": "final_answer", "turns_used": 1, "answer": "fine"}


#: LiteLLM's wrapper, matched by module like every driver error (the engine's
#: tests cannot import `tamtree_ai`).
APIConnectionError: type[Exception] = type(
    "APIConnectionError", (Exception,), {"__module__": "litellm.exceptions"}
)

#: What `tamtree_ai.providers.models.provider_failure` raises for the incident.
_DENIAL = (
    "Amazon Bedrock refused model profile “Bedrock_Haiku”: Model access is denied due to"
    " IAM user or service role is not authorized to perform the required AWS Marketplace"
    " actions (aws-marketplace:ViewSubscriptions, aws-marketplace:Subscribe)."
)


class ProviderRefusedRunner(DriftingRunner):
    """The lead's model call refused by its provider, as `translating` raises
    it from inside the harness."""

    code = "resource.model_access_denied"
    message = _DENIAL

    async def run_segment(
        self, segment: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        self.attempts += 1
        try:
            raise APIConnectionError("litellm.APIConnectionError: BedrockException - …")
        except APIConnectionError as cause:
            raise TamtreeRunError.of(
                self.code, self.message, model_profile="Bedrock_Haiku"
            ) from cause


class ProviderBusyRunner(ProviderRefusedRunner):
    code = "transient.llm_provider"
    message = "OpenRouter refused model profile “Free”: Rate limit exceeded: free-models-per-min."


class SpyRunStore(PollStoreStubs):
    def __init__(self) -> None:
        self.transitions: list[tuple[str, RunLifecycleStatus, dict[str, str] | None]] = []

    async def transition_run(
        self,
        workspace_id: str,
        run_id: str,
        status: RunLifecycleStatus,
        *,
        error: dict[str, str] | None = None,
        output_ref: str | None = None,
    ) -> None:
        self.transitions.append((run_id, status, error))

    async def record_step(self, record: StepRecord) -> None:
        return None

    async def budget_exceeded(self, workspace_id: str) -> bool:
        return False

    async def usage_totals(self, workspace_id: str, run_id: str) -> UsageTotals:
        return UsageTotals()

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


class CollectingReporter:
    def __init__(self) -> None:
        self.reports: list[ErrorReport] = []

    async def report(self, report: ErrorReport) -> None:
        self.reports.append(report)

    async def purge_expired(self, *, now: datetime, retention_days: int) -> int:
        return 0


class CollectingEvents:
    """The stream, collected in-process — what an SSE client would have
    received, without standing up Redis to find out."""

    def __init__(self) -> None:
        self.published: list[Any] = []
        self.closed: list[str] = []

    async def publish(self, event: Any, *, workspace_id: str) -> str:
        self.published.append(event)
        return f"{len(self.published)}-0"

    async def publish_token(self, event: Any) -> None:
        return None

    async def close_run(self, run_id: str) -> None:
        self.closed.append(run_id)


def _runtime(
    runner: Any,
    reporter: CollectingReporter | None = None,
    events: CollectingEvents | None = None,
) -> RuntimeContext:
    registry = PluginRegistry()
    root = AgentRootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-crew", 1): crew_flow()}),
        runs=SpyRunStore(),
        crew=runner,
        errors=reporter,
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


def _run(run_id: str) -> CrewRunInput:
    return CrewRunInput(
        run_id=run_id,
        flow_id="flow-crew",
        flow_version=1,
        workspace_id=WS,
        conversation_id=f"conv-{run_id}",
    )


async def _execute(client: Client, ctx: RuntimeContext, run: CrewRunInput) -> Any:
    async with create_worker(client, ctx, TQ_DEFAULT):
        return await client.execute_workflow(
            CrewWorkflow.run, run, id=f"wf-{run.run_id}", task_queue=TQ_DEFAULT
        )


def _application_cause(error: BaseException) -> ApplicationError:
    cause: BaseException | None = error
    while cause is not None:
        if isinstance(cause, ApplicationError):
            return cause
        cause = cause.__cause__
    raise AssertionError(f"no ApplicationError in {error!r}")


async def test_a_deterministic_fault_fails_the_activity_exactly_once(client: Client) -> None:
    """`run_crew_segment` retries up to 3 times by policy. A
    non-retryable classification short-circuits that — three identical
    attempts of a deterministic failure is the noise this change removes."""
    runner = DriftingRunner()
    with pytest.raises(WorkflowFailureError):
        await _execute(client, _runtime(runner), _run("run-drift-1"))
    assert runner.attempts == 1


async def test_the_failure_reaches_the_workflow_typed(client: Client) -> None:
    runner = DriftingRunner()
    with pytest.raises(WorkflowFailureError) as raised:
        await _execute(client, _runtime(runner), _run("run-drift-2"))

    cause = _application_cause(raised.value)
    assert cause.type == "platform.schema_drift"
    assert cause.non_retryable


async def test_nothing_of_the_original_exception_is_serialized(client: Client) -> None:
    """At the Temporal boundary: the failure payload is visible to anyone
    with namespace access, so it must carry no SQL, no parameters, no frames."""
    with pytest.raises(WorkflowFailureError) as raised:
        await _execute(client, _runtime(DriftingRunner()), _run("run-drift-3"))

    serialized = repr(raised.value)
    for leak in ("allow_autonomous", "agent_tools", "SELECT", "Traceback", "run_segment"):
        assert leak not in serialized, serialized


async def test_the_run_row_records_the_classified_error(client: Client) -> None:
    """The run reaches a terminal status carrying the structured error."""
    ctx = _runtime(DriftingRunner())
    with pytest.raises(WorkflowFailureError):
        await _execute(client, ctx, _run("run-drift-4"))

    store = ctx.runs
    assert isinstance(store, SpyRunStore)
    terminal = [t for t in store.transitions if t[1] == "failed"]
    assert terminal, store.transitions
    message = str(terminal[-1][2])
    assert "allow_autonomous" not in message
    assert "ERR-" in message


async def test_the_stream_tells_the_workspace_whose_fault_it_was(client: Client) -> None:
    """Acceptance: the incident's `run_failed` frame — taxonomy code,
    blame, support handle, and a sentence with none of the SQL in it."""
    events = CollectingEvents()
    with pytest.raises(WorkflowFailureError):
        await _execute(client, _runtime(DriftingRunner(), events=events), _run("run-drift-sse"))

    failures = [event for event in events.published if event.event == "run_failed"]
    assert len(failures) == 1
    failed = failures[0]
    assert failed.error_code == "platform.schema_drift"
    assert failed.category == "platform"
    assert failed.ref is not None and failed.ref.startswith("ERR-")
    assert failed.ref in failed.message  # the tenant can quote it in a ticket
    for leak in ("allow_autonomous", "SELECT", "Traceback", "asyncpg"):
        assert leak not in failed.model_dump_json()
    assert events.closed == ["run-drift-sse"]  # post-terminal TTL started


async def test_the_operator_report_holds_what_the_tenant_never_sees(client: Client) -> None:
    """Capture-once. The traceback the tenant is spared is on file."""
    reporter = CollectingReporter()
    with pytest.raises(WorkflowFailureError):
        await _execute(client, _runtime(DriftingRunner(), reporter), _run("run-drift-5"))

    assert len(reporter.reports) == 1
    report = reporter.reports[0]
    assert report.code == "platform.schema_drift"
    assert report.workspace_id == WS
    assert report.run_id == "run-drift-5"
    assert report.activity == "run_crew_segment"
    assert "allow_autonomous" in report.message
    assert "Traceback" in report.traceback


async def test_the_worker_keeps_serving_other_runs(client: Client) -> None:
    """A per-run fault never takes the worker down, or looks like it did."""
    healthy = HealthyRunner()
    async with create_worker(client, _runtime(DriftingRunner()), TQ_DEFAULT):
        with pytest.raises(WorkflowFailureError):
            await client.execute_workflow(
                CrewWorkflow.run,
                _run("run-drift-6"),
                id="wf-run-drift-6",
                task_queue=TQ_DEFAULT,
            )

    async with create_worker(client, _runtime(healthy), TQ_DEFAULT):
        output = await client.execute_workflow(
            CrewWorkflow.run, _run("run-ok-1"), id="wf-run-ok-1", task_queue=TQ_DEFAULT
        )
    assert output.status == "succeeded"
    assert healthy.attempts == 1


def _no_root_runtime() -> RuntimeContext:
    """A crew flow with no Agent root — the tenant's defect, raised from
    `load_crew`, the activity the inner segment handler never covered."""
    base = _runtime(HealthyRunner())
    empty = FlowDefinition.model_validate(
        {"flow_type": "crew", "nodes": [], "connections": [], "nodes_in_order": []}
    )
    return RuntimeContext(
        registry=base.registry,
        settings=base.settings,
        object_store=base.object_store,
        flows=InMemoryFlowProvider({("flow-crew", 1): empty}),
        runs=SpyRunStore(),
        crew=base.crew,
    )


async def test_a_tenant_fault_completes_the_workflow_with_a_failed_output(
    client: Client,
) -> None:
    """A tenant's broken config is a business outcome, not a workflow
    bug. The workflow *completes*, so "workflow failed" in the Temporal
    namespace stays a pure operator signal."""
    output = await _execute(client, _no_root_runtime(), _run("run-noroot-1"))
    assert output.status == "failed"
    assert "no Agent root node" in str(output.error)


async def test_the_load_crew_gap_is_closed(client: Client) -> None:
    """Before, a `load_crew` failure had no finalize anywhere — the
    run row sat non-terminal forever with nothing in the workspace."""
    ctx = _no_root_runtime()
    await _execute(client, ctx, _run("run-noroot-2"))

    store = ctx.runs
    assert isinstance(store, SpyRunStore)
    terminal = [t for t in store.transitions if t[1] == "failed"]
    assert terminal, store.transitions
    assert "no Agent root node" in str(terminal[-1][2])


async def test_a_platform_fault_still_fails_the_workflow(client: Client) -> None:
    """The other side: our faults keep failing the workflow, which is
    what makes the failure metric alertable."""
    with pytest.raises(WorkflowFailureError) as raised:
        await _execute(client, _runtime(DriftingRunner()), _run("run-drift-7"))
    assert isinstance(raised.value.cause, ActivityError)
    assert _application_cause(raised.value).type == "platform.schema_drift"


# -- The pipeline's own outer catch-all ---------------------------------


class BrokenFlowProvider(InMemoryFlowProvider):
    """A flow source that fails the way the plan load would."""

    def __init__(self, error: Exception) -> None:
        super().__init__({})
        self._error = error

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition:
        raise self._error


def _pipeline_runtime(error: Exception) -> RuntimeContext:
    base = _runtime(HealthyRunner())
    return RuntimeContext(
        registry=base.registry,
        settings=base.settings,
        object_store=base.object_store,
        flows=BrokenFlowProvider(error),
        runs=SpyRunStore(),
    )


async def _execute_pipeline(client: Client, ctx: RuntimeContext, run_id: str) -> Any:
    from tamtree_engine import PipelineWorkflow, RunInput

    async with create_worker(client, ctx, TQ_DEFAULT):
        return await client.execute_workflow(
            PipelineWorkflow.run,
            RunInput(run_id=run_id, flow_id="flow-1", flow_version=1, workspace_id=WS),
            id=f"wf-{run_id}",
            task_queue=TQ_DEFAULT,
        )


async def test_a_plan_load_failure_still_terminalizes_the_pipeline_run(client: Client) -> None:
    """For the pipeline: `load_execution_plan` sits outside every per-node
    handler, so before the fix a failure there left the run row non-terminal."""
    ctx = _pipeline_runtime(RuntimeError("plan store unreachable"))
    with pytest.raises(WorkflowFailureError):
        await _execute_pipeline(client, ctx, "run-plan-1")

    store = ctx.runs
    assert isinstance(store, SpyRunStore)
    terminal = [t for t in store.transitions if t[1] == "failed"]
    assert terminal, store.transitions
    assert "ERR-" in str(terminal[-1][2])
    assert "plan store unreachable" not in str(terminal[-1][2])


async def test_a_tenant_plan_fault_completes_the_pipeline_workflow(client: Client) -> None:
    """On the pipeline path: an unpublished sub-flow is the tenant's to
    fix, so the workflow completes with a failed `RunOutput`."""
    ctx = _pipeline_runtime(
        TamtreeRunError.of("resource.flow_unpublished", "publish flow 'flow-1' first")
    )
    output = await _execute_pipeline(client, ctx, "run-plan-2")
    assert output.status == "failed"
    assert output.error == "publish flow 'flow-1' first"

    store = ctx.runs
    assert isinstance(store, SpyRunStore)
    assert [t for t in store.transitions if t[1] == "failed"]


async def test_a_failing_finalize_is_logged_not_looped(client: Client) -> None:
    """If finalize is itself what broke, raising again would replace one lost
    run with two. The sweep is the reconciler of last resort."""

    class UnwritableStore(SpyRunStore):
        async def transition_run(
            self,
            workspace_id: str,
            run_id: str,
            status: RunLifecycleStatus,
            *,
            error: dict[str, str] | None = None,
            output_ref: str | None = None,
        ) -> None:
            raise RuntimeError("runs table unreachable")

    ctx = _pipeline_runtime(RuntimeError("plan store unreachable"))
    ctx = RuntimeContext(
        registry=ctx.registry,
        settings=ctx.settings,
        object_store=ctx.object_store,
        flows=ctx.flows,
        runs=UnwritableStore(),
    )
    # The original fault surfaces; the finalize failure does not replace it.
    with pytest.raises(WorkflowFailureError):
        await _execute_pipeline(client, ctx, "run-plan-3")


# -- What the operator actually sees in the worker log ------------------


async def test_a_failed_run_is_one_warning_line_not_three_tracebacks(
    client: Client, caplog: pytest.LogCaptureFixture
) -> None:
    """The incident's actual symptom. Before the fix this produced three
    ~100-line tracebacks (one per attempt) and read as "the worker is
    broken"; it is now a single structured line naming the run."""
    from tamtree_engine.worklog import install_worker_log_hygiene

    install_worker_log_hygiene()
    caplog.set_level(logging.WARNING)
    # A reporter is wired, as on a real worker. Without one the boundary's
    # fallback deliberately dumps the whole payload to the log instead — which
    # is the *other* thing that must never go missing, and is asserted
    # separately in `test_error_boundary.py`.
    with pytest.raises(WorkflowFailureError):
        await _execute(
            client, _runtime(DriftingRunner(), CollectingReporter()), _run("run-drift-log")
        )

    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    ours = [r for r in warnings if "run activity failed" in r.getMessage()]
    assert len(ours) == 1, [r.getMessage() for r in warnings]

    line = ours[0].getMessage()
    assert "code=platform.schema_drift" in line
    assert "category=platform" in line
    assert "ref=ERR-" in line
    assert "run=run-drift-log" in line
    assert "attempt=1" in line

    # And nothing at WARNING carries the traceback temporalio would have
    # printed — the whole point of the demotion.
    for record in warnings:
        assert "allow_autonomous" not in record.getMessage()
        assert record.exc_info is None or record.levelno < logging.WARNING


# -- Provider errors ------------


async def test_a_provider_refusal_fails_the_crew_once_with_its_own_sentence(
    client: Client,
) -> None:
    """The incident: a crew whose lead's Bedrock profile was refused. It used
    to end `platform.unexpected` behind the apology. Translated, it is the
    workspace's to fix: the workflow completes, the run fails on the first
    attempt, and the provider's sentence reaches the run row."""
    runner = ProviderRefusedRunner()
    ctx = _runtime(runner)
    output = await _execute(client, ctx, _run("run-denied-1"))

    assert runner.attempts == 1
    assert output.status == "failed"
    assert "Model access is denied" in str(output.error)
    store = ctx.runs
    assert isinstance(store, SpyRunStore)
    terminal = [t for t in store.transitions if t[1] == "failed"]
    assert terminal, store.transitions
    error = terminal[-1][2]
    assert error is not None
    assert error["code"] == "resource.model_access_denied"
    assert error["category"] == "resource"
    assert "“Bedrock_Haiku”" in error["message"]
    # What the banner links to, carried through the boundary to the row.
    assert error["model_profile"] == "Bedrock_Haiku"


async def test_a_busy_provider_retries_the_segment_within_its_budget(client: Client) -> None:
    """`transient.llm_provider` is the one provider code that retries. A crew
    segment resumes from its last checkpoint, so a retry repeats the failing
    call, not the turns already paid for, and `_SEGMENT_RETRY` bounds it at
    three attempts. The tenant still gets the transient sentence."""
    runner = ProviderBusyRunner()
    with pytest.raises(WorkflowFailureError) as raised:
        await _execute(client, _runtime(runner), _run("run-busy-1"))

    assert runner.attempts == 3
    assert _application_cause(raised.value).type == "transient.llm_provider"
    assert "free-models-per-min" not in repr(raised.value)
