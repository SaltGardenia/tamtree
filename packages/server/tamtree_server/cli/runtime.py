"""The worker's runtime context: every service a Temporal worker runs with."""

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from tamtree_engine import RuntimeContext


def build_runtime_context(queues: list[str], namespace: str | None) -> "RuntimeContext":  # noqa: PLR0915
    """Boot-time composition: discover plugins once, snapshot settings,
    and hand the worker its run store + event stream."""
    import importlib

    from redis.asyncio import Redis
    from sqlalchemy.engine import make_url
    from tamtree_engine import ALL_TASK_QUEUES, EngineSettings, RuntimeContext

    from tamtree_server.agentresolver import PostgresAgentResolver
    from tamtree_server.crypto import EnvelopeCrypto, resolve_root_key
    from tamtree_server.db import create_engine
    from tamtree_server.declarative_extensions import PostgresDeclarativeNodeGate
    from tamtree_server.errorstore import PostgresErrorReporter
    from tamtree_server.events import RedisRunEventStream
    from tamtree_server.flowprovider import PostgresFlowProvider
    from tamtree_server.guardrail_gateway import PgGuardrailGateway
    from tamtree_server.modelresolver import PostgresModelResolver
    from tamtree_server.objectstore import build_object_store
    from tamtree_server.runstore import PostgresPluginGate, PostgresRunStore
    from tamtree_server.settings import Settings
    from tamtree_server.skillresolver import PostgresSkillResolver
    from tamtree_server.telemetry import configure_telemetry
    from tamtree_server.usage_ledger import NS_COMPOSER, node_id, record_usage

    settings = Settings()
    # The worker's run/flow/eval/knowledge stores and the crew
    # runner's handed stores all run on the non-owner `tamtree_engine` login so
    # RLS enforces. The crew thread-store pool still uses the admin URL until
    # Batch 3 gives it the dedicated `tamtree_threads` role (it must CREATE the
    # `threads` schema, which a non-owner role cannot).
    db_engine = create_engine(
        settings.worker_database_url(),
        **settings.db_pool(),
        server_settings=settings.db_session_settings(worker=True),
    )
    crypto = EnvelopeCrypto(resolve_root_key(settings))
    from tamtree_server.credentials import configure as configure_credentials

    configure_credentials(engine=db_engine, crypto=crypto)
    # pgvector backs agent memory only; knowledge lives in the KB's own store.
    from tamtree_server.pgvector_memory import configure as configure_pgvector_memory

    configure_pgvector_memory(engine=db_engine)
    from tamtree_server.plugin_boot import build_registry

    # Built before discovery so `registry.host` can carry it.
    object_store = build_object_store(
        settings.object_store_url,
        multi_node=settings.multi_node,
        s3_endpoint_url=settings.s3_endpoint_url,
        s3_region=settings.s3_region,
    )
    # Allowlisted discovery + TAMTREE_DEV_PLUGINS_DIR dev installs
    # (prod boot refuses the dev dir) — same secure boot path as the API.
    registry = build_registry(settings, engine=db_engine, object_store=object_store)
    # OTel (off by default). After the registry, because lets a
    # plugin supply the exporter `OTEL_TRACES_EXPORTER` names.
    configure_telemetry(settings, component="worker", registry=registry)
    # Hook-recorded audit entries (budget.kill_switch, …) land in audit_log
    # instead of the sdk logging default.
    from tamtree_server.audit_sink import PgAuditSink

    registry.register_hook("audit_sink", PgAuditSink(db_engine))
    for queue in queues:
        if queue not in ALL_TASK_QUEUES:
            raise SystemExit(f"unknown task queue {queue!r}; expected one of {ALL_TASK_QUEUES}")
    flows = PostgresFlowProvider(db_engine)
    models = PostgresModelResolver(db_engine, crypto)
    # The crew harness lives in packages/ai behind the SegmentRunner seam; a
    # static import here would drag langchain/langgraph into the server
    # (rule 3), so the boot factory resolves dynamically and the
    # runner lazy-loads the harness stack on the first crew segment.
    # The worker publishes nearly every lifecycle event, so this is the
    # composition point that turns the ephemeral stream into a persisted
    # trace. Redis first (the live surface never waits on Postgres), then a
    # buffered, fail-soft write to `run_events`.
    from tamtree_server.runevents import PersistentRunEventSink, PgTraceStore

    events = PersistentRunEventSink(
        RedisRunEventStream(Redis.from_url(settings.redis_url)),
        db_engine,
        object_store=object_store,
    )
    traces = PgTraceStore(db_engine, object_store)
    # The other end of the same lifecycle — retention deletes rows out
    # of the month partitions, this creates the months to come.
    from tamtree_server.partitions import PgPartitionMaintainer

    partitions = PgPartitionMaintainer(db_engine)
    # The nightly repair of the trigger-maintained search index.
    from tamtree_server.search_index import PgSearchIndexMaintainer

    search_index = PgSearchIndexMaintainer(db_engine)
    from tamtree_server.app_builds import build_app_build_reconciler
    from tamtree_server.app_deployments import build_app_deployment_reconciler
    from tamtree_server.app_runtime import build_channel_credentials
    from tamtree_server.app_runtime_reconciler import build_workspace_runtime_reconciler
    from tamtree_server.conversation_queue import PgConversationQueueSweeper
    from tamtree_server.kb_sync import PgKbSyncScanner
    from tamtree_server.knowledge_indexing import EngineIndexer, KnowledgeIndexService
    from tamtree_server.knowledge_ingest import PostgresKbStore, ServerIngestor
    from tamtree_server.knowledge_retrieval import EngineRetriever, KnowledgeRetrievalService
    from tamtree_server.provider_limits import PgProviderLimiter
    from tamtree_server.stranded_runs import PgStrandedRunScanner
    from tamtree_server.tool_runtime_wiring import build_tool_runtime

    tool_runtime = build_tool_runtime(
        db_engine=db_engine, registry=registry, crypto=crypto, models=models
    )
    # The object store is the seeding path's reader (the caught
    # run's input and the response it produced).
    guardrails = PgGuardrailGateway(db_engine, models=models, object_store=object_store)
    from tamtree_server.evalgateway import PgEvalGateway

    evals = PgEvalGateway(db_engine, registry=registry, object_store=object_store, models=models)
    from tamtree_engine import NAMESPACE_RUNS
    from tamtree_engine.temporal import connect as _temporal_connect
    from temporalio.client import Client

    from tamtree_server.promotiongateway import PgPromotionGateway

    async def _promotion_runs_client() -> Client:
        # Trigger re-registration on an active-flow publish lands schedules in
        # the runs namespace; connected lazily on first activation.
        return await _temporal_connect(settings.temporal_address, NAMESPACE_RUNS)

    promotions = PgPromotionGateway(
        db_engine, runs_client_factory=_promotion_runs_client, registry=registry
    )
    from tamtree_server.codepackage_gateway import PgCodePackageGateway
    from tamtree_server.skillscan_gateway import PgSkillScanGateway

    skill_scans = PgSkillScanGateway(db_engine, registry=registry)
    code_packages = PgCodePackageGateway(db_engine)
    # Shared by the crew harness and the pipeline worker's node context: the
    # Agent step reads the same published agents and pinned skills a crew lead
    # does, so both ends resolve through one pair of resolvers.
    agent_source = PostgresAgentResolver(db_engine)
    skill_source = PostgresSkillResolver(db_engine)
    crew = importlib.import_module("tamtree_ai.worker").build_crew_runner(
        registry=registry,
        flows=flows,
        models=models,
        object_store=object_store,
        # The thread-store pool connects as the dedicated
        # `tamtree_threads` role that owns the `threads` schema — the only
        # component that may reach conversation state.
        database_url=make_url(settings.thread_pool_url())
        .set(drivername="postgresql")
        .render_as_string(hide_password=False),
        events=events,
        skills=skill_source,
        agents=agent_source,
        tool_runtime=tool_runtime,
        guardrails=guardrails,
        # One rate limit per provider key, shared by every
        # worker, for step-mode crew calls.
        provider_limiter=PgProviderLimiter(db_engine),
        provider_rpm=settings.crew_provider_rpm,
    )
    # The composer keeps no state, so it needs no thread pool — just the
    # catalog it composes against, the profile source (credentials decrypt
    # worker-side only), the object store its turn document is parked in,
    # and the event sink its edits stream on.

    async def _ledger_composer(entry: dict[str, Any]) -> None:
        """The Composer's own spend. It lands with a NULL `run_id` — a turn
        is authoring, not a run — keyed by `turn_id` so an at-least-once
        activity retry ledgers it once. The callback exists because the AI
        layer may not import the server (rule 1) and a composer turn holds
        no database handle of its own; boot has both, so boot supplies
        the writer."""
        await record_usage(
            db_engine,
            workspace_id=str(entry["workspace_id"]),
            node_id=node_id(NS_COMPOSER, str(entry["turn_id"])),
            provider=str(entry["provider"]),
            model=str(entry["model"]),
            tokens_in=int(entry["tokens_in"]),
            tokens_out=int(entry["tokens_out"]),
        )

    composer = importlib.import_module("tamtree_ai.worker").build_composer_runner(
        registry=registry,
        models=models,
        object_store=object_store,
        events=events,
        # The same runtime crew tools execute through, so a body the
        # Composer writes is test-run in the sandbox its real step will use.
        tool_runtime=tool_runtime,
        ledger=_ledger_composer,
    )
    from tamtree_server.callback_delivery import HttpOutputDeliverer
    from tamtree_server.digests import PostgresDigestStore
    from tamtree_server.resume_tokens import DbResumeTokenStore

    callbacks = HttpOutputDeliverer(
        db_engine, crypto, block_private=settings.egress_block_private_effective()
    )
    runs = PostgresRunStore(db_engine)
    # An attachment that names an S3 object is read with the AWS
    # code in `tamtree_nodes`, which the engine may not import; boot has both.
    from tamtree_engine.external_binaries import (
        register_s3_source_reader,
        register_s3_source_signer,
    )
    from tamtree_nodes.connectors.launch import read_s3_source, sign_s3_source

    register_s3_source_reader(read_s3_source)
    register_s3_source_signer(sign_s3_source)
    return RuntimeContext(
        registry=registry,
        settings=EngineSettings(
            temporal_address=settings.temporal_address,
            namespace=namespace or settings.temporal_namespace_runs,
            task_queues=tuple(queues) or ALL_TASK_QUEUES,
            ws_max_concurrent_heavy=settings.ws_max_concurrent_heavy,
            egress_block_private=settings.egress_block_private_effective(),
            max_poll_response_bytes=settings.max_poll_response_bytes,
            max_step_timeout_s=settings.max_step_timeout_s,
            dev_mode=settings.env == "dev",  # Debugger-friendly node timeouts
            # The window `purge_expired_traces` expires `error_reports` on.
            error_report_retention_days=settings.error_report_retention_days,
            max_suspend_s=settings.max_suspend_s,
            public_url=settings.public_url,
            code_run_available=settings.code_run_available(),
            # From the pool size, so the two cannot drift apart.
            max_concurrent_activities=settings.worker_activity_concurrency(),
        ),
        object_store=object_store,
        flows=flows,
        runs=runs,
        # Digest: the waiting items and the release's runs, on the engine role.
        # Shares the run store so a release meets the same admission gates.
        digests=PostgresDigestStore(db_engine, runs),
        # Where the activity error boundary files its full capture, so
        # the `ERR-` ref on a tenant's banner resolves to a traceback.
        errors=PostgresErrorReporter(db_engine),
        plugins=PostgresPluginGate(db_engine),
        # The workspace's declarative nodes. The engine plans and dispatches
        # them like any other step; this is the seam that interprets the spec,
        # on the side of rule 4 where `tamtree_nodes` may be imported.
        declarative_nodes=PostgresDeclarativeNodeGate(db_engine, registry=registry),
        events=events,
        traces=traces,  # The daily `run_events` retention sweep
        partitions=partitions,  # The daily partition roll
        search_index=search_index,  # The nightly index reconcile
        # Same root key as the API: the worker decrypts model credentials
        # sealed by /api/models. With an ephemeral dev key both processes must
        # share TAMTREE_ROOT_KEY for stored keys to resolve.
        models=models,
        crew=crew,
        # `ctx.resolve_agent` / `ctx.skill_versions` for the Agent step.
        agents=agent_source,
        skills=skill_source,
        # …and `ctx.run_tool`: the very runtime handed to the crew harness
        # above, so a tool executes identically whichever end calls it.
        tool_runtime=tool_runtime,
        composer=composer,
        # It deletes a document's original once ingest is terminal.
        knowledge=PostgresKbStore(db_engine, object_store),
        # The 30-minute re-sync scan. Takes the registry as well
        # as the engine because re-syncability is asked of each document's
        # registered source rather than matched against a list of kinds.
        kb_sync=PgKbSyncScanner(db_engine, registry),
        # The conversation-queue recovery sweep.
        conversation_queue=PgConversationQueueSweeper(db_engine),
        # Runs whose workflow never started.
        stranded_runs=PgStrandedRunScanner(db_engine),
        # Batch 3: the App Runtime's actuator. It shares this process's
        # edge-⑦ client material with the dispatch path deliberately — a
        # reconciler that could certify a runtime the driver cannot speak to
        # would leave a workspace `ready` and unusable at the same time.
        workspace_runtimes=build_workspace_runtime_reconciler(
            db_engine,
            settings=settings,
            credentials=build_channel_credentials(settings),
        ),
        # Batch 6: Pipeline B. It takes the same object store the publish
        # route wrote the build context to — the bytes go control plane → object
        # store → builder, and the builder is never given a reason to hold the
        # store's credentials itself.
        app_builds=build_app_build_reconciler(
            db_engine, settings=settings, object_store=object_store
        ),
        # The other half of a publish becoming callable. Built is
        # not runnable — a pinned version needs a pod for the workspace runtime
        # to forward to — and this is what installs one.
        app_deployments=build_app_deployment_reconciler(db_engine, settings=settings),
        ingestor=ServerIngestor(
            engine=db_engine,
            registry=registry,
            object_store=object_store,
            models=models,
            block_private=settings.egress_block_private_effective(),
        ),
        guardrails=guardrails,
        evals=evals,
        promotions=promotions,
        skill_scans=skill_scans,
        # Package resolution: the one step that talks to a registry.
        code_packages=code_packages,
        # Asset Library seam: the worker's engine-role DB handle backs
        # `ctx.assets` (`DbAssetStore` sets RLS `app.workspace_id` per txn;
        # migration 0044 grants the engine role INSERT + SELECT on `assets`).
        asset_db=db_engine.begin,
        # A flow's callback, read and delivered on the engine
        # role. One object serves both seams: whether a flow has a callback
        # (asked at plan load) and the signed POST itself.
        deliverer=callbacks,
        callbacks=callbacks,
        # Step suspension: where `ctx.prepare_resume`
        # mints a token, on the engine role. The URL it hands out is the public
        # one, because the caller is outside this deployment.
        resume_tokens=DbResumeTokenStore(db_engine, crypto, public_url=settings.webhook_url()),
        # The retrieval seam behind both knowledge nodes — the
        # `knowledge_search` node through `ctx.knowledge()`, and the
        # `tamtree.retrieve` through `ctx.knowledge_search()`. The same service
        # the agent tool and the search endpoint go through, so a node and an
        # agent asking the same knowledge base the same question get the same
        # answer — which is the point of extracting it.
        retriever=EngineRetriever(
            KnowledgeRetrievalService(engine=db_engine, registry=registry, models=models)
        ),
        # The write half, behind `ctx.indexing()`. Shares
        # `ChunkWriter` with the `ingestor` above, so a document a pipeline
        # indexes and one an upload indexes are the same kind of document — same
        # chunks, same vectors, same drift guard. It is also the *only* vector
        # write a workflow can reach: there is no seam here for naming a
        # model or a store.
        indexer=EngineIndexer(
            KnowledgeIndexService(engine=db_engine, registry=registry, models=models)
        ),
    )
