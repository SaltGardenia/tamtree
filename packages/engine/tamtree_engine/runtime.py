"""`RuntimeContext` — dependency injection at the activity boundary.

Constructed once at worker boot and handed to class-based activities in
their constructor. Activities resolve every extension-family implementation
exclusively through `RuntimeContext.registry` (rule 4: the kernel
never imports a concrete extension class — import-linter enforced).
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel
from tamtree_kernel import PluginRegistry
from tamtree_kernel.toolbox import ToolboxAgent
from tamtree_plugin_sdk.assets import AssetStore
from tamtree_plugin_sdk.tools import ToolRuntime

from tamtree_engine.assets import AssetTxFactory
from tamtree_engine.stores import (
    AgentSource,
    AppBuilder,
    AppDeployments,
    CallbackDirectory,
    CodePackageGateway,
    ComposerRunner,
    ConversationQueueSweeper,
    DeclarativeNodeGate,
    DigestStore,
    ErrorReporter,
    EvalGateway,
    EventPublisher,
    FlowProvider,
    GuardrailGateway,
    Indexer,
    Ingestor,
    KbStore,
    KbSyncScanner,
    ModelResolver,
    ObjectStore,
    OutputDeliverer,
    PartitionMaintainer,
    PluginGate,
    PromotionGateway,
    ResumeTokenStore,
    Retriever,
    RunStore,
    SearchIndexMaintainer,
    SegmentRunner,
    SkillScanGateway,
    SkillSource,
    StrandedRunScanner,
    TraceStore,
    WorkspaceRuntimeReconciler,
)

NAMESPACE_RUNS = "tamtree-runs"
NAMESPACE_SYSTEM = "tamtree-system"

TQ_DEFAULT = "tq-default"
TQ_CREW = "tq-crew"  # crew segments — the default crew routing
TQ_HEAVY = "tq-heavy"
TQ_IO = "tq-io"
# Crew step mode S3: one tool call per `run_tool` activity, on its own
# queue so its workers scale on their own backlog and a slow plugin tool never
# holds up a lead's model call on `tq-crew`.
TQ_TOOL = "tq-tool"
ALL_TASK_QUEUES = (TQ_DEFAULT, TQ_CREW, TQ_HEAVY, TQ_IO, TQ_TOOL)

#: The default ceiling on a step's `timeout_s` (TAMTREE_MAX_STEP_TIMEOUT_S).
MAX_STEP_TIMEOUT_S = 900


class EngineSettings(BaseModel):
    """Worker-boot configuration. Values come from the caller (the server's
    `Settings` is the only module that reads the environment)."""

    temporal_address: str = "localhost:7233"
    namespace: str = NAMESPACE_RUNS
    task_queues: tuple[str, ...] = ALL_TASK_QUEUES
    ws_max_concurrent_heavy: int = 4  # enforced when heavy activities land
    egress_block_private: bool = False  # true in prod
    max_poll_response_bytes: int = 10 * 1024 * 1024  # Poll fetch cap (mirror)
    # The longest a single step may run, whatever its `timeout_s` says. A
    # multi-day timeout with retries on would hold a worker slot that long.
    max_step_timeout_s: int = MAX_STEP_TIMEOUT_S
    # TAMTREE_ENV=dev. Set by the server from its Settings (the
    # engine never reads the environment). When true, node-step activities get a
    # stretched start-to-close timeout, no heartbeat timeout, and retries pinned
    # to 1 — so a breakpoint-paused activity is not timed out or retried out from
    # under the debugger. Never true in prod.
    dev_mode: bool = False
    # Retention for `error_reports` (daily sweep). Tracebacks can
    # carry tenant data, so they expire rather than accumulate.
    error_report_retention_days: int = 90
    # Step suspension: the longest a step may wait for a callback or a
    # poll to finish (`TAMTREE_MAX_SUSPEND_S`). Enforced at save and again at
    # `prepare_resume`, which caps a longer ask rather than trusting the node.
    max_suspend_s: float = 7 * 24 * 3600
    # sheet-records: where the app is served (`TAMTREE_PUBLIC_URL`), so a node
    # can leave a link to its run (`ctx.run_url()`). Empty ⇒ no link.
    public_url: str = ""
    # Whether this deployment can run the `code_run` built-in. The
    # server sets it from `Settings.code_run_available()`, true everywhere:
    # `code_run` is built in and never depends on the App Runtime. Left False
    # (a context built without settings), a call fails closed.
    code_run_available: bool = False
    # Activities each worker runs at once, per task
    # queue. None keeps Temporal's default (100); the server derives it from its
    # database pool (`Settings.worker_activity_concurrency`).
    max_concurrent_activities: int | None = None


@dataclass(frozen=True)
class RuntimeContext:
    """Registry lookups, settings, and the refs-not-payloads seams:
    object store for node outputs, flow provider for plan loading, deliverer
    for `emit_output`. Shared by every activity on this worker."""

    registry: PluginRegistry
    settings: EngineSettings
    object_store: ObjectStore | None = None
    flows: FlowProvider | None = None
    deliverer: OutputDeliverer | None = None
    # Which flows have a callback. None ⇒ no run delivers.
    callbacks: CallbackDirectory | None = None
    # Step suspension: where `ctx.prepare_resume`
    # mints a resume token. None ⇒ a node that asks fails the step as
    # `platform.worker_misconfigured`, and every other node is unaffected.
    resume_tokens: ResumeTokenStore | None = None
    # Digest: the waiting items and the runs a release starts. None ⇒ an
    # Add to Digest step fails as `platform.worker_misconfigured`, and the
    # digest workflow and sweep have nothing to read.
    digests: DigestStore | None = None
    runs: RunStore | None = None  # Lifecycle writer (worker = single writer)
    events: EventPublisher | None = None  # Lifecycle stream + token channel
    #  operator-only capture for the activity fault barrier. None ⇒ the
    # boundary logs the identical payload instead, so a captured error is never
    # lost — only harder to look up.
    errors: ErrorReporter | None = None
    traces: TraceStore | None = None  # Persisted-trace retention sweep
    partitions: PartitionMaintainer | None = None  # Monthly partition roll
    search_index: SearchIndexMaintainer | None = None  # Nightly reconcile
    models: ModelResolver | None = None  # model-profile source for AI nodes
    crew: SegmentRunner | None = None  # deepagents harness seam
    # The Agent step's two reads (`ctx.resolve_agent` / `ctx.skill_versions`):
    # the same published-agent and pinned-skill sources the crew harness runs
    # on, now also on the pipeline worker's node context. None ⇒ the node fails
    # loudly at run time (in-memory/dev boots have no DB behind them).
    agents: AgentSource | None = None
    skills: SkillSource | None = None
    # Tool execution for a node (`ctx.run_tool`) — the same runtime the
    # crew harness's tool shim runs on, so a tool behaves identically under a
    # crew and under a pipeline Agent step. None ⇒ `ctx.run_tool` fails loudly.
    tool_runtime: ToolRuntime | None = None
    # Capability packs B1: the Toolbox agent (`ctx.run_toolbox`). None ⇒ this
    # deployment runs no Toolbox images, and a Run tool step says so.
    toolbox: ToolboxAgent | None = None
    composer: ComposerRunner | None = None  # Workflow-composer agent seam
    plugins: PluginGate | None = None  # Per-workspace plugin enablement
    #  the workspace's declarative nodes. None ⇒ registry-only dispatch,
    # which is what the kernel smoke test and the CLI local runner boot with.
    declarative_nodes: DeclarativeNodeGate | None = None
    knowledge: KbStore | None = None  # KB ingest lifecycle writer
    ingestor: Ingestor | None = None  # KB ingest pipeline seam
    #  scheduled re-sync scan. Separate from `knowledge` because it
    # reads across workspaces for the tamtree-system sweep rather than acting on
    # one document. None ⇒ the sweep reports zero, exactly like the partition and
    # retention ticks on a worker booted without their seams.
    kb_sync: KbSyncScanner | None = None
    # Chat midturn message: the conversation-queue recovery sweep, read
    # across workspaces in `tamtree-system`. None ⇒ the sweep reports zero.
    conversation_queue: ConversationQueueSweeper | None = None
    # The stranded-run sweep's cross-workspace read.
    stranded_runs: StrandedRunScanner | None = None
    # Batch 3: the App Runtime's actuator, swept in `tamtree-system`. Like
    # `kb_sync` it reads across workspaces rather than acting on one. None ⇒ this
    # deployment has no App Runtime fleet to reconcile (self-host, the CLI local
    # runner, the kernel smoke), and the sweep reports an empty tick rather than
    # failing its schedule.
    workspace_runtimes: WorkspaceRuntimeReconciler | None = None
    # Batch 6: Pipeline B, swept in `tamtree-system`. None ⇒ this deployment
    # builds no App images (self-host without a BuildKit, the CLI local runner,
    # the kernel smoke), and published versions stay `pending` rather than
    # failing — nothing dispatches to a version that is not `ready`, so the
    # honest outcome of "no builder here" is a queue, not a refusal.
    app_builds: AppBuilder | None = None
    # What makes a built image run. None ⇒ this deployment installs
    # no App pods, and an App step fails at the workspace runtime's forwarding
    # hop with "this App's runtime is not running yet" — which is exactly what
    # is true of a deployment that never installed one.
    app_deployments: AppDeployments | None = None
    guardrails: GuardrailGateway | None = None  # Rules/judge/event log
    evals: EvalGateway | None = None  # Eval plan/case-run/score seam
    promotions: PromotionGateway | None = None  # Promotion-gate finalize seam
    skill_scans: SkillScanGateway | None = None  # Async skill-scan seam
    code_packages: CodePackageGateway | None = None  # Package-resolution seam
    asset_db: AssetTxFactory | None = None  # Asset Library seam (`ctx.assets` DB txns)
    # DB-less fallback for the CLI local runner / goldens: a pre-bound in-memory
    # `AssetStore`. Used only when `asset_db` is None, so the real worker (which
    # always sets `asset_db`) is unaffected and a misconfigured prod worker still
    # fails loudly rather than silently dropping writes.
    asset_store: AssetStore | None = None
    # The one knowledge-retrieval seam, reached two ways — as the
    # `Retriever` itself through `ctx.knowledge()` (the `knowledge_search` node),
    # and flattened to plain dicts through `ctx.knowledge_search()` (the
    # `tamtree.retrieve`). Injected by server boot as an adapter over
    # `KnowledgeRetrievalService`, the same service the agent tool and the search
    # endpoint go through, so no two callers can see one knowledge base
    # differently. None on a worker booted without one (the CLI local runner,
    # goldens), where both raise rather than pretending the base was empty —:
    # the kernel must still boot with zero extensions wired.
    retriever: Retriever | None = None
    # The write half, behind `ctx.indexing()` — the
    # `knowledge_upsert` node's only route into a knowledge base. Injected by
    # server boot as an adapter over `KnowledgeIndexService`, which shares the
    # chunk→embed→store tail with the built-in ingest, so a document a pipeline
    # wrote is indistinguishable from one an upload produced. None on a worker
    # booted without one, where the node raises rather than reporting a
    # successful upsert that stored nothing.
    indexer: Indexer | None = None
    # Workflows and activities an application extension adds to this worker
    # (`tamtree_kernel.application`). The server fills them at boot; the engine
    # registers them beside its own and knows nothing else about where they
    # came from. Empty on every worker without an extension.
    extra_workflows: tuple[type, ...] = ()
    extra_activities: tuple[Callable[..., Any], ...] = ()
