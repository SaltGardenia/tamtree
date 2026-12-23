"""Temporal bootstrap: Pydantic payload converter, client factory,
worker factory, and the hello-world workflow that proves the wiring
(pydantic models through history, durable timer, class-based activity
resolving an extension family via `RuntimeContext.registry`).

`PipelineWorkflow` + the pipeline activities registered at;
`CrewWorkflow` lands at."""

import asyncio
from collections.abc import Callable, Mapping
from datetime import timedelta
from typing import Any

from temporalio import activity, workflow

# The workflow sandbox re-imports this module per workflow run; these imports
# are deterministic from workflow code, so pass them through instead of
# letting the sandbox re-validate their whole transitive import graph.
with workflow.unsafe.imports_passed_through():
    import tamtree_kernel
    import tamtree_plugin_sdk
    from pydantic import BaseModel
    from tamtree_kernel.errors import TamtreeRunError
    from temporalio.client import Client
    from temporalio.common import RetryPolicy
    from temporalio.contrib.pydantic import pydantic_data_converter
    from temporalio.worker import Worker
    from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

    from tamtree_engine.activities import (
        AppBuildActivities,
        CodePackageActivities,
        ComposerActivities,
        ConversationQueueActivities,
        CrewActivities,
        DigestActivities,
        EvalActivities,
        GuardrailActivities,
        KbIngestActivities,
        PipelineActivities,
        PromotionActivities,
        SkillScanActivities,
        StrandedRunActivities,
        WorkspaceRuntimeActivities,
    )
    from tamtree_engine.activities.boundary import run_error_boundary
    from tamtree_engine.digest import DigestSignaller
    from tamtree_engine.runtime import NAMESPACE_RUNS, NAMESPACE_SYSTEM, RuntimeContext
    from tamtree_engine.workflows.crew import CrewMemberWorkflow, CrewWorkflow
    from tamtree_engine.workflows.evals import (
        EvalRunWorkflow,
        OnlineEvalWorkflow,
        PromotionWorkflow,
    )
    from tamtree_engine.workflows.jobs import (
        CodePackageResolveWorkflow,
        ComposerWorkflow,
        KbIngestWorkflow,
        PrivacyEraseWorkflow,
        SkillScanWorkflow,
        StepTestWorkflow,
    )
    from tamtree_engine.workflows.pipeline import CallbackDeliveryWorkflow, PipelineWorkflow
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
    from tamtree_engine.workflows.triggers import (
        DigestWorkflow,
        PollFireWorkflow,
        PollSampleWorkflow,
        ScheduleFireWorkflow,
    )
    from tamtree_engine.worklog import install_worker_log_hygiene

# tamtree packages are deterministic from workflow code (the kernel does no
# I/O at import time); without this the sandbox re-validates their whole
# transitive import graph (pydantic -> httpx -> urllib) and refuses to boot.
# The plugin contract is its own package now, and a package missing
# here is re-imported per workflow — a second `Item` class object, and
# `isinstance` failing inside workflows. Named by import, not by string, so a
# rename cannot drop one silently.
_PASSTHROUGH_PACKAGES = ("tamtree_engine", tamtree_kernel.__name__, tamtree_plugin_sdk.__name__)
_WORKFLOW_RUNNER = SandboxedWorkflowRunner(
    restrictions=SandboxRestrictions.default.with_passthrough_modules(*_PASSTHROUGH_PACKAGES)
)


class ResolveExtensionInput(BaseModel):
    family: str  # typed-lookup name, e.g. "guardrails"
    name: str  # registered implementation name


class ResolveExtensionOutput(BaseModel):
    family: str
    name: str
    implementation: str  # qualified class name of the resolved implementation


class HelloInput(BaseModel):
    extension: ResolveExtensionInput
    wait_seconds: float = 0.0


class TestConnectionInput(BaseModel):
    """Test-connection probe payload — no secrets cross the wire, the
    worker resolves + decrypts the credential itself."""

    workspace_id: str
    profile_id: str


class ProbeResult(BaseModel):
    """The engine-side mirror of `tamtree_ai.providers.models.TestConnectionResult`;
    the engine never imports the AI layer's types (sibling layers, rule 1)."""

    ok: bool
    message: str
    latency_ms: int
    #: Vector width from an embedding probe; `None` for every other
    #: modality. Defaulted so a worker on the older shape still deserializes.
    dim: int | None = None


class SystemActivities:
    """Class-based activities receiving the RuntimeContext."""

    def __init__(self, ctx: RuntimeContext) -> None:
        self._ctx = ctx

    @activity.defn
    @run_error_boundary
    async def resolve_extension(self, inp: ResolveExtensionInput) -> ResolveExtensionOutput:
        """Resolve an extension-family implementation through the registry —
        never a concrete import (rule 4)."""
        registry = self._ctx.registry
        lookups: dict[str, Callable[[], Mapping[str, object]]] = {
            "nodes": registry.nodes,
            "guardrails": registry.guardrails,
            "judges": registry.judges,
            "memory_stores": registry.memory_stores,
            "skill_sources": registry.skill_sources,
            "knowledge_sources": registry.knowledge_sources,
            "vector_stores": registry.vector_stores,
            "credential_providers": registry.credential_providers,
        }
        if inp.family not in lookups:
            raise TamtreeRunError.of(
                "platform.worker_misconfigured", f"unknown extension family {inp.family!r}"
            )
        implementations = lookups[inp.family]()
        if inp.name not in implementations:
            # Asking for an extension this worker does not have is a
            # deployment fault, not the tenant's: classify it deliberately so
            # the boundary reports the name and hands the tenant the generic
            # platform sentence.
            raise TamtreeRunError.of(
                "platform.worker_misconfigured",
                f"no {inp.family} implementation named {inp.name!r}",
            )
        implementation = implementations[inp.name]
        return ResolveExtensionOutput(
            family=inp.family,
            name=inp.name,
            implementation=type(implementation).__qualname__,
        )

    @activity.defn
    @run_error_boundary
    async def probe_model_connection(self, inp: TestConnectionInput) -> ProbeResult:
        """Resolve + decrypt the model profile through the
        `ModelResolver` seam (in this worker) and probe the provider. Provider
        errors come back as `ok=False` from the seam, not as activity failures,
        so no retry is warranted."""
        if self._ctx.models is None:
            raise RuntimeError("model resolver unavailable on this worker")
        result = await self._ctx.models.test_connection(inp.workspace_id, inp.profile_id)
        return ProbeResult(**result)


@workflow.defn
class HelloWorkflow:
    """Hello-world: a durable timer plus one activity round-trip, with
    Pydantic models through history via the pydantic payload converter."""

    @workflow.run
    async def run(self, inp: HelloInput) -> ResolveExtensionOutput:
        if inp.wait_seconds > 0:
            await workflow.sleep(inp.wait_seconds)
        return await workflow.execute_activity_method(
            SystemActivities.resolve_extension,
            inp.extension,
            start_to_close_timeout=timedelta(seconds=30),
        )


@workflow.defn
class TestConnectionWorkflow:
    """A one-activity wrapper so the `api` can drive the worker-side
    probe synchronously (`execute_workflow`) without holding any provider
    credential. Single attempt — `probe_model_connection` already turns
    provider failures into a result, so a retry would only repeat a real
    outcome."""

    @workflow.run
    async def run(self, inp: TestConnectionInput) -> ProbeResult:
        return await workflow.execute_activity_method(
            SystemActivities.probe_model_connection,
            inp,
            start_to_close_timeout=timedelta(seconds=15),
            retry_policy=RetryPolicy(maximum_attempts=1),
        )


WORKFLOWS: list[type] = [
    AppBuildSweepWorkflow,
    AppImageGcWorkflow,
    AssetExpiryWorkflow,
    AssetTrashPurgeWorkflow,
    BinaryGcWorkflow,
    CallbackDeliveryWorkflow,
    CodePackageResolveWorkflow,
    ComposerWorkflow,
    CrewMemberWorkflow,
    CrewWorkflow,
    DigestSweepWorkflow,
    DigestWorkflow,
    EvalRunWorkflow,
    GuardrailDriftWorkflow,
    HelloWorkflow,
    KbIngestWorkflow,
    ConversationQueueSweepWorkflow,
    StrandedRunSweepWorkflow,
    KbSyncSweepWorkflow,
    OnlineEvalWorkflow,
    PartitionMaintenanceWorkflow,
    PipelineWorkflow,
    PollFireWorkflow,
    PollSampleWorkflow,
    PrivacyEraseWorkflow,
    PromotionWorkflow,
    ResumeTokenSweepWorkflow,
    ScheduleFireWorkflow,
    SearchReconcileWorkflow,
    SkillScanWorkflow,
    StepTestWorkflow,
    TestConnectionWorkflow,
    TargetRecheckWorkflow,
    TraceRetentionWorkflow,
    WorkspaceRuntimeSweepWorkflow,
]


#: What each namespace's worker registers. Every workflow is started in
#: exactly one namespace (`deps.temporal` → runs, `deps.temporal_system` →
#: system; `test_namespace_registration` holds each call site to it), and its
#: children run in the parent's. A worker on any other namespace (the tests'
#: one, the local runner's, a deployment that renamed them) registers all of
#: `WORKFLOWS`, so a namespace this cannot recognise keeps working as before.
RUNS_WORKFLOWS: list[type] = [
    CallbackDeliveryWorkflow,
    CrewMemberWorkflow,
    CrewWorkflow,
    DigestWorkflow,
    HelloWorkflow,
    PipelineWorkflow,
    PollFireWorkflow,
    PollSampleWorkflow,
    ScheduleFireWorkflow,
    StepTestWorkflow,
    TestConnectionWorkflow,
]
SYSTEM_WORKFLOWS: list[type] = [
    AppBuildSweepWorkflow,
    AppImageGcWorkflow,
    AssetExpiryWorkflow,
    AssetTrashPurgeWorkflow,
    BinaryGcWorkflow,
    CodePackageResolveWorkflow,
    ComposerWorkflow,
    DigestSweepWorkflow,
    EvalRunWorkflow,
    GuardrailDriftWorkflow,
    KbIngestWorkflow,
    ConversationQueueSweepWorkflow,
    StrandedRunSweepWorkflow,
    KbSyncSweepWorkflow,
    OnlineEvalWorkflow,
    PartitionMaintenanceWorkflow,
    PrivacyEraseWorkflow,
    PromotionWorkflow,
    ResumeTokenSweepWorkflow,
    SearchReconcileWorkflow,
    SkillScanWorkflow,
    TargetRecheckWorkflow,
    TraceRetentionWorkflow,
    WorkspaceRuntimeSweepWorkflow,
]

#: The activities those workflows reach, by `Class.method`. Derived from the
#: workflow code and checked against it by `test_namespace_registration`: an
#: activity a namespace's workflow calls but its worker lacks would fail that
#: run with "activity not registered", so the test is the safety net.
RUNS_ACTIVITIES: frozenset[str] = frozenset(
    {
        "CrewActivities.advance_conversation",
        "CrewActivities.collect_pipeline_call",
        "CrewActivities.extract_user_memory",
        "CrewActivities.finalize_conversation",
        "CrewActivities.load_crew",
        "CrewActivities.park_crew_for_human",
        "CrewActivities.prepare_pipeline_call",
        "CrewActivities.record_segment_usage",
        "CrewActivities.resume_crew_from_human",
        "CrewActivities.run_code_tool",
        "CrewActivities.run_crew_segment",
        "CrewActivities.run_tool",
        "CrewActivities.take_turn_input",
        "DigestActivities.digest_status",
        "DigestActivities.release_digest",
        "GuardrailActivities.run_async_guardrails",
        "PipelineActivities.collect_loop_iteration",
        "PipelineActivities.create_error_run",
        "PipelineActivities.create_scheduled_run",
        "PipelineActivities.emit_output",
        "PipelineActivities.evaluate_loop_condition",
        "PipelineActivities.execute_poll",
        "PipelineActivities.finalize_loop_output",
        "PipelineActivities.finalize_run",
        "PipelineActivities.finish_node",
        "PipelineActivities.finish_wait",
        "PipelineActivities.load_execution_plan",
        "PipelineActivities.park_for_approval",
        "PipelineActivities.persist_crew_node_output",
        "PipelineActivities.persist_error_output",
        "PipelineActivities.persist_subflow_node_output",
        "PipelineActivities.poll_node",
        "PipelineActivities.prepare_wait_resume",
        "PipelineActivities.record_poll_error",
        "PipelineActivities.release_record_claims",
        "PipelineActivities.resume_from_approval",
        "PipelineActivities.run_agent_step",
        "PipelineActivities.run_node",
        "PipelineActivities.sample_poll",
        "PipelineActivities.settle_waiting_step",
        "PipelineActivities.stage_crew_input",
        "PipelineActivities.stage_loop_iteration",
        "PipelineActivities.stage_subflow_input",
        "PipelineActivities.test_step",
        "SystemActivities.probe_model_connection",
        "SystemActivities.resolve_extension",
    }
)
SYSTEM_ACTIVITIES: frozenset[str] = frozenset(
    {
        "AppBuildActivities.build_app_version",
        "AppBuildActivities.collect_app_images",
        "AppBuildActivities.reconcile_app_deployments",
        "AppBuildActivities.scan_app_builds",
        "CodePackageActivities.mark_resolve_failed",
        "CodePackageActivities.resolve_code_packages",
        "ComposerActivities.fail_composer_turn",
        "ComposerActivities.run_composer_turn",
        "CrewActivities.erase_threads",
        "DigestActivities.sweep_digests",
        "EvalActivities.finalize_eval_run",
        "EvalActivities.judge_online_sample",
        "EvalActivities.list_online_targets",
        "EvalActivities.load_eval_plan",
        "EvalActivities.rollup_quality",
        "EvalActivities.run_eval_case",
        "EvalActivities.sample_online_runs",
        "GuardrailActivities.detect_guardrail_drift",
        "GuardrailActivities.list_drift_targets",
        "KbIngestActivities.complete_ingest",
        "KbIngestActivities.fail_ingest",
        "KbIngestActivities.mark_kbs_synced",
        "KbIngestActivities.prepare_ingest",
        "KbIngestActivities.run_ingest",
        "ConversationQueueActivities.sweep_conversation_queues",
        "StrandedRunActivities.sweep_stranded_runs",
        "KbIngestActivities.scan_due_kbs",
        "PipelineActivities.ensure_partitions",
        "PipelineActivities.purge_asset_trash",
        "PipelineActivities.purge_expired_traces",
        "PipelineActivities.recheck_targets",
        "PipelineActivities.reconcile_search_index",
        "PipelineActivities.sweep_expired_assets",
        "PipelineActivities.sweep_orphan_binaries",
        "PipelineActivities.sweep_resume_tokens",
        "PromotionActivities.finalize_promotion",
        "SkillScanActivities.mark_scan_failed",
        "SkillScanActivities.run_skill_scan",
        "WorkspaceRuntimeActivities.reconcile_egress_gateway",
        "WorkspaceRuntimeActivities.reconcile_runtime",
        "WorkspaceRuntimeActivities.scan_runtimes",
    }
)


def workflows_for(namespace: str | None) -> list[type]:
    """The workflows a worker on `namespace` registers."""
    if namespace == NAMESPACE_RUNS:
        return RUNS_WORKFLOWS
    if namespace == NAMESPACE_SYSTEM:
        return SYSTEM_WORKFLOWS
    return WORKFLOWS


def _activities_for(namespace: str | None) -> frozenset[str] | None:
    if namespace == NAMESPACE_RUNS:
        return RUNS_ACTIVITIES
    if namespace == NAMESPACE_SYSTEM:
        return SYSTEM_ACTIVITIES
    return None


def activity_key(fn: Callable[..., Any]) -> str:
    """The `Class.method` name an activity has in the allow-lists above: the
    class the worker registers it from, as the workflows write it. Not the
    method's `__qualname__`: `PipelineActivities` inherits its activities from
    one class per group (`activities/pipeline/`), so `finalize_run` is defined
    on `FinalizeActivities` but reached as `PipelineActivities.finalize_run`."""
    owner = getattr(fn, "__self__", None)
    return f"{type(owner).__name__}.{fn.__name__}" if owner is not None else fn.__qualname__


async def connect(address: str, namespace: str) -> Client:
    """Client with the Pydantic payload converter — every payload through
    history is a Pydantic model."""
    return await Client.connect(
        address, namespace=namespace, data_converter=pydantic_data_converter
    )


def worker_activities(
    ctx: RuntimeContext,
    *,
    eval_runs_client: Client | None = None,
    namespace: str | None = None,
) -> list[Callable[..., Any]]:
    """Every activity this worker serves, bound to the boot-time context, or
    only those `namespace`'s workflows reach when it is a known one.

    Separate from `create_worker` so it can be read without a Temporal client
    — the reflection test walks exactly this list to prove no activity
    escaped the error boundary (an unwrapped one is the incident recurring).
    """

    async def _eval_runs_client() -> Client:
        assert eval_runs_client is not None
        return eval_runs_client

    async def _connect_runs() -> Client:
        return await connect(ctx.settings.temporal_address, NAMESPACE_RUNS)

    # Digest: `signal_with_start` on a key's `DigestWorkflow`, which lives in
    # the runs namespace whichever namespace this worker serves — the sweep
    # runs in tamtree-system. One signaller, so one lazily-made client.
    digest_signaller = DigestSignaller(
        _eval_runs_client if eval_runs_client is not None else _connect_runs
    )
    system = SystemActivities(ctx)
    pipeline = PipelineActivities(ctx, digest_signaller=digest_signaller)
    digest = DigestActivities(ctx, signaller=digest_signaller)
    crew = CrewActivities(ctx)
    conversations = ConversationQueueActivities(
        ctx, runs_client=_eval_runs_client if eval_runs_client is not None else _connect_runs
    )
    stranded = StrandedRunActivities(
        ctx, runs_client=_eval_runs_client if eval_runs_client is not None else _connect_runs
    )
    composer = ComposerActivities(ctx)
    kb_ingest = KbIngestActivities(ctx)
    guardrails = GuardrailActivities(ctx)
    evals = EvalActivities(
        ctx,
        runs_client_factory=_eval_runs_client if eval_runs_client is not None else None,
    )
    promotions = PromotionActivities(ctx)
    skillscan = SkillScanActivities(ctx)
    code_packages = CodePackageActivities(ctx)
    workspace_runtimes = WorkspaceRuntimeActivities(ctx)
    app_builds = AppBuildActivities(ctx)
    activities: list[Callable[..., Any]] = [
        system.resolve_extension,
        system.probe_model_connection,
        pipeline.load_execution_plan,
        pipeline.sweep_orphan_binaries,
        pipeline.purge_asset_trash,
        pipeline.sweep_expired_assets,
        pipeline.recheck_targets,
        pipeline.purge_expired_traces,
        pipeline.sweep_resume_tokens,
        pipeline.ensure_partitions,
        pipeline.reconcile_search_index,
        digest.digest_status,
        digest.release_digest,
        digest.sweep_digests,
        pipeline.run_node,
        pipeline.test_step,
        pipeline.create_scheduled_run,
        pipeline.execute_poll,
        pipeline.sample_poll,
        pipeline.record_poll_error,
        pipeline.run_agent_step,
        pipeline.finish_node,
        pipeline.poll_node,
        pipeline.settle_waiting_step,
        pipeline.prepare_wait_resume,
        pipeline.finish_wait,
        pipeline.persist_error_output,
        pipeline.persist_crew_node_output,
        pipeline.stage_crew_input,
        pipeline.stage_subflow_input,
        pipeline.persist_subflow_node_output,
        pipeline.stage_loop_iteration,
        pipeline.collect_loop_iteration,
        pipeline.evaluate_loop_condition,
        pipeline.finalize_loop_output,
        pipeline.park_for_approval,
        pipeline.resume_from_approval,
        pipeline.create_error_run,
        pipeline.emit_output,
        pipeline.release_record_claims,
        pipeline.finalize_run,
        crew.load_crew,
        crew.run_crew_segment,
        crew.record_segment_usage,
        crew.park_crew_for_human,
        crew.resume_crew_from_human,
        crew.finalize_conversation,
        crew.advance_conversation,
        crew.take_turn_input,
        crew.extract_user_memory,
        crew.erase_threads,
        crew.prepare_pipeline_call,
        crew.collect_pipeline_call,
        crew.run_code_tool,
        crew.run_tool,
        composer.run_composer_turn,
        composer.fail_composer_turn,
        kb_ingest.prepare_ingest,
        kb_ingest.run_ingest,
        kb_ingest.complete_ingest,
        kb_ingest.fail_ingest,
        kb_ingest.scan_due_kbs,
        conversations.sweep_conversation_queues,
        stranded.sweep_stranded_runs,
        kb_ingest.mark_kbs_synced,
        workspace_runtimes.scan_runtimes,
        workspace_runtimes.reconcile_egress_gateway,
        workspace_runtimes.reconcile_runtime,
        app_builds.scan_app_builds,
        app_builds.build_app_version,
        app_builds.collect_app_images,
        app_builds.reconcile_app_deployments,
        guardrails.run_async_guardrails,
        guardrails.list_drift_targets,
        guardrails.detect_guardrail_drift,
        evals.load_eval_plan,
        evals.run_eval_case,
        evals.finalize_eval_run,
        evals.list_online_targets,
        evals.sample_online_runs,
        evals.judge_online_sample,
        evals.rollup_quality,
        promotions.finalize_promotion,
        skillscan.run_skill_scan,
        skillscan.mark_scan_failed,
        code_packages.resolve_code_packages,
        code_packages.mark_resolve_failed,
    ]
    wanted = _activities_for(namespace)
    if wanted is None:
        return activities
    return [fn for fn in activities if activity_key(fn) in wanted]


#: Crew segment resilience: a crew segment's heartbeat carries its usage so
#: far, and Temporal keeps only what reached the server. The SDK's default
#: throttle (min(0.8 x heartbeat_timeout, 60 s)) held a 40 s-old dead attempt to
#: its first, empty beat in the kill test; 15 s bounds what a dead attempt can
#: leave unledgered, for one heartbeat RPC per 15 s per long activity.
_HEARTBEAT_THROTTLE = timedelta(seconds=15)


def create_worker(
    client: Client,
    ctx: RuntimeContext,
    task_queue: str,
    *,
    eval_runs_client: Client | None = None,
    namespace: str | None = None,
) -> Worker:
    """One worker per task queue; activities share the boot-time context.

    `eval_runs_client` overrides the runs-namespace client the
    `run_eval_case` activity starts child runs through (tests inject the
    time-skipping environment's client); by default the activity connects
    to `ctx.settings.temporal_address` / `tamtree-runs` on first use.

    `namespace` narrows registration to that namespace's work. `None`,
    the default, registers everything, which is what the tests' single
    namespace needs; `run_worker` passes the namespace it polls."""
    return Worker(
        client,
        task_queue=task_queue,
        workflows=[*workflows_for(namespace), *ctx.extra_workflows],
        activities=[
            *worker_activities(ctx, eval_runs_client=eval_runs_client, namespace=namespace),
            *ctx.extra_activities,
        ],
        workflow_runner=_WORKFLOW_RUNNER,
        max_heartbeat_throttle_interval=_HEARTBEAT_THROTTLE,
        max_concurrent_activities=ctx.settings.max_concurrent_activities,
    )


async def run_worker(ctx: RuntimeContext) -> None:
    """`tamtree worker` entry: serve every configured task queue until
    cancelled."""
    # One structured line per classified failure instead of temporalio's
    # full traceback per attempt, and run coordinates on every line an activity
    # emits. Installed here rather than in the CLI so an embedded worker (the
    # local runner, the tests) gets the same log shape.
    install_worker_log_hygiene()
    client = await connect(ctx.settings.temporal_address, ctx.settings.namespace)
    workers = [
        create_worker(client, ctx, queue, namespace=ctx.settings.namespace)
        for queue in ctx.settings.task_queues
    ]
    async with asyncio.TaskGroup() as group:
        for worker in workers:
            group.create_task(worker.run())
