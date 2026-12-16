"""`tamtree` CLI: `tamtree api [--reload]`, `tamtree db upgrade`,
`tamtree worker [--queues ...] [--namespace ...]`,
`tamtree run <flow.json>`, `tamtree seed --dev [--ollama]`,
`tamtree webhook` (thin trigger ingress).

Orchestrator/batch service roles land with their features.
"""

import argparse
import base64
import io
import os
import re
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    import subprocess
    from datetime import datetime

    import httpx
    from tamtree_engine import RuntimeContext
    from tamtree_plugin_sdk.plugin_manifest import PluginManifest

    from tamtree_server.errorstore import StoredErrorReport
    from tamtree_server.template_io import PackageGrants

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def _db_upgrade() -> int:
    """Apply the packaged migrations, refusing to run against a forked history.

    Two branches that each add a migration from the same parent merge clean —
    the filenames differ — and only fail here, where alembic's own error names
    neither head nor the remedy. The boot preflight stays warn-only on multiple
    heads on purpose (a guard must not fail closed on its own uncertainty), so
    this is the place that says it out loud.
    """
    import sys

    from alembic import command
    from alembic.config import Config

    from tamtree_server.db.preflight import packaged_heads
    from tamtree_server.settings import Settings

    heads = packaged_heads(MIGRATIONS_DIR)
    if heads is not None and len(heads) > 1:
        # Two files claiming the *same* revision id land here too: alembic only
        # warns about that and reports the id once per file, so `heads` comes
        # back like ("0085", "0085"). Different fault, different remedy — say
        # which one it is rather than telling someone to re-point a
        # down_revision that is already correct.
        duplicated = sorted({head for head in heads if heads.count(head) > 1})
        if duplicated:
            print(
                f"duplicate migration revision id(s): {', '.join(duplicated)}\n"
                "Two migration files declare the same `revision`, so the chain is "
                "ambiguous.\n"
                "Fix: give YOUR branch's migration a fresh id — `make migration "
                'm="slug"`\n'
                "     mints a Unix-timestamp one — and rerun.",
                file=sys.stderr,
            )
            return 1
        print(
            f"{len(heads)} migration heads: {', '.join(sorted(heads))}\n"
            "Two branches added migrations from the same parent revision.\n"
            "Fix (one line, in YOUR branch's migration — never the one already on main):\n"
            '  set  down_revision = "<the other head above>"  and rerun.',
            file=sys.stderr,
        )
        return 1
    # heads is None → the scripts cannot be read at all (duplicate revision ids,
    # a syntax error). Fall through and let alembic fail loudly on its own, as
    # it does today: for that case its message is the more useful one.

    database_url = Settings().database_url

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")
    # The default workspace is created here, as
    # the owner, so the serving processes never need the owner's credentials.
    import asyncio

    asyncio.run(_bootstrap_default_workspace(database_url))
    return 0


async def _bootstrap_default_workspace(database_url: str) -> None:
    from tamtree_server.db import create_engine, ensure_default_workspace

    engine = create_engine(database_url)
    try:
        await ensure_default_workspace(engine)
    finally:
        await engine.dispose()


def _db_upgrade_extension() -> int:
    """Run the installed application extension's migrations, if it has any,
    after the core's. They are a separate Alembic environment with a separate
    version table, so the core chain is the same with or without one."""
    import sys

    from tamtree_kernel.application import ApplicationExtensionError

    from tamtree_server.application import application_extension
    from tamtree_server.db.extension_migrations import ExtensionMigrationError, upgrade_extension

    try:
        extension = application_extension()
        migrations = None if extension is None else extension.migrations()
        if extension is None or migrations is None:
            return 0
        from tamtree_server.settings import Settings

        upgrade_extension(Settings().database_url, extension.name, migrations)
    except (ApplicationExtensionError, ExtensionMigrationError) as exc:
        print(
            f"{exc}\nThe core migrations were applied. "
            "`tamtree db upgrade --core-only` skips the extension's.",
            file=sys.stderr,
        )
        return 1
    return 0


# The non-owner runtime roles the migrations create. `provision-roles`
# only ever touches this allowlist, so a mistyped runtime URL can never grant a
# login to the owner or an arbitrary role.
_RUNTIME_ROLES = frozenset({"tamtree_app", "tamtree_engine", "tamtree_ai", "tamtree_threads"})


def _provision_roles() -> None:
    """Give the non-owner runtime roles a LOGIN + password so the
    api/worker can connect as them. The passwords are read from the runtime URLs
    themselves (one source of truth) and applied by the owner connection — the
    migrations create the roles NOLOGIN, this flips them to LOGIN in deployment.
    Idempotent; a no-op when a runtime URL is unset or points at the owner."""
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from tamtree_server.db import create_engine
    from tamtree_server.db.scram import scram_sha_256_verifier
    from tamtree_server.settings import Settings

    settings = Settings()
    admin = make_url(settings.database_url)
    wanted: dict[str, str] = {}
    for url in (
        settings.database_url_runtime,
        settings.engine_database_url,
        settings.threads_database_url,
    ):
        if not url:
            continue
        parsed = make_url(url)
        role, password = parsed.username, parsed.password
        if not role or role == admin.username or role not in _RUNTIME_ROLES:
            continue  # owner / unknown role → never provisioned here
        if password is None:
            raise SystemExit(f"runtime URL for role {role!r} has no password to set")
        wanted[role] = password

    async def _run() -> None:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                for role, password in wanted.items():
                    # role is allowlisted (regex-safe). PASSWORD cannot be a
                    # bind parameter, so its literal is in the statement text,
                    # which Postgres may log: send a SCRAM verifier, never the
                    # password. A verifier is base64, `$` and `:`, no quote;
                    # its colons are escaped so text() does not read `:<key>`
                    # as a bind parameter.
                    verifier = scram_sha_256_verifier(password).replace(":", r"\:")
                    await conn.execute(text(f"ALTER ROLE {role} WITH LOGIN PASSWORD '{verifier}'"))
                    print(f"provisioned login for {role}")
        finally:
            await engine.dispose()

    if not wanted:
        print("no runtime roles to provision (runtime URLs unset or owner-only)")
        return
    asyncio.run(_run())


def _db_top_queries(limit: int, order_by: str) -> int:
    """`tamtree db top-queries`: the slowest statements, on the owner URL."""
    import asyncio
    import sys

    from tamtree_server.db import create_engine
    from tamtree_server.db.top_queries import OrderBy, TopQueriesUnavailable, top_queries
    from tamtree_server.settings import Settings

    settings = Settings()
    ranking: OrderBy = "mean" if order_by == "mean" else "calls" if order_by == "calls" else "total"

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            found = await top_queries(engine, limit=limit, order_by=ranking)
        except TopQueriesUnavailable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        finally:
            await engine.dispose()
        header = f"{'calls':>10} {'total ms':>12} {'mean ms':>10} {'rows':>10} {'blks read':>10}"
        print(f"{header}  query")
        for q in found:
            print(
                f"{q.calls:>10} {q.total_ms:>12.1f} {q.mean_ms:>10.2f} {q.rows:>10}"
                f" {q.shared_blks_read:>10}  {q.query[:200]}"
            )
        return 0

    return asyncio.run(_run())


def _run_api(host: str, port: int, reload: bool) -> None:
    _serve("tamtree_server.app:app", host, port, reload)


def _run_webhook(host: str, port: int, reload: bool) -> None:
    _serve("tamtree_server.webhook_app:webhook_app", host, port, reload)


#: Extra folders `--reload` watches, separated by `os.pathsep`. Development
#: only: an application extension checked out beside the core lives
#: outside the working directory, which is all uvicorn watches by default.
RELOAD_DIRS_ENV = "TAMTREE_RELOAD_DIRS"


def _reload_dirs(reload: bool, environ: dict[str, str] | None = None) -> list[str] | None:
    """The folders `--reload` watches: the working directory plus any named in
    `TAMTREE_RELOAD_DIRS`. `None` (uvicorn's default, the working directory)
    when reload is off or nothing extra is named."""
    env = os.environ if environ is None else environ
    extra = [d for d in env.get(RELOAD_DIRS_ENV, "").split(os.pathsep) if d.strip()]
    if not reload or not extra:
        return None
    return [os.getcwd(), *extra]


def _serve(app: str, host: str, port: int, reload: bool) -> None:
    """One HTTP role, believing `X-Forwarded-For` only from the configured
    proxies (`TAMTREE_FORWARDED_ALLOW_IPS`), so `request.client` is the caller
    rather than the proxy."""
    import uvicorn

    from tamtree_server.settings import Settings

    uvicorn.run(
        app,
        host=host,
        port=port,
        reload=reload,
        reload_dirs=_reload_dirs(reload),
        proxy_headers=True,
        forwarded_allow_ips=Settings().forwarded_allow_ips,
    )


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


def _start_debugpy(env: str, host: str = "127.0.0.1", port: int = 5678) -> None:
    """`tamtree worker --debug`: attach a debugpy listener so a node
    activity can be stepped in an IDE. Dev-only — prod boot refuses, the same
    discipline as `TAMTREE_DEV_PLUGINS_DIR` — so a debugger port is never
    opened on a production worker."""
    if env == "prod":
        raise SystemExit("--debug is dev-only and must not be used under TAMTREE_ENV=prod")
    try:
        import debugpy
    except ImportError as exc:
        raise SystemExit("--debug needs debugpy — install it in the dev env") from exc
    debugpy.listen((host, port))
    print(f"[tamtree worker] debugpy listening on {host}:{port} — attach your debugger")


def _run_code_executor(address: str | None) -> None:
    """`tamtree code-executor`. Deliberately
    boots nothing of the app's: no settings that need a database, no registry,
    no telemetry with credentials. Its container is given none of them."""
    import os

    from tamtree_server.code_executor import DEFAULT_ADDRESS, serve

    serve(address or os.environ.get("TAMTREE_CODE_EXECUTOR_ADDRESS") or DEFAULT_ADDRESS)


def _run_worker(queues: list[str], namespace: str | None, debug: bool = False) -> None:
    import asyncio

    from tamtree_engine import ALL_TASK_QUEUES
    from tamtree_engine.temporal import run_worker

    from tamtree_server.audit_sink import record_plugin_inventory
    from tamtree_server.plugin_set import record_plugin_set_boot
    from tamtree_server.settings import Settings

    settings = Settings()
    # Argument validation before any boot I/O: a typo in `--queues` should say
    # so, not surface as whatever the first network call happens to hit.
    for queue in queues:
        if queue not in ALL_TASK_QUEUES:
            raise SystemExit(f"unknown task queue {queue!r}; expected one of {ALL_TASK_QUEUES}")
    if debug:
        _start_debugpy(settings.env)
    if settings.metrics_port > 0:
        # The worker has no HTTP server of its own; expose its Prometheus
        # registry (run/step metrics land here for engine-driven runs) so it
        # can be scraped like the API's /metrics.
        from prometheus_client import start_http_server

        start_http_server(settings.metrics_port)

    async def _main() -> None:
        # Boot guard: refuse to serve activities as an RLS-bypassing role
        # in prod (mirrors the API lifespan guard). Best-effort if the DB is not
        # yet reachable — the worker will fail its first activity anyway.
        from tamtree_server.db import check_schema_revision, create_engine, require_non_superuser

        guard_engine = create_engine(settings.worker_database_url())
        try:
            await require_non_superuser(guard_engine, component="worker", env=settings.env)
            # A worker that starts is a worker whose queries can run.
            # Refuse the whole `platform.schema_drift` class up front rather
            # than discovering it one failed tenant run at a time.
            await check_schema_revision(guard_engine, component="worker", fatal=True)
            # The extension's own tables: warn-only, and a no-op without one.
            from tamtree_server.application import application_extension
            from tamtree_server.db.extension_migrations import check_extension_revision

            await check_extension_revision(
                guard_engine, application_extension(), component="worker"
            )
        except RuntimeError:
            raise
        except Exception as exc:
            print(f"[tamtree worker] runtime-role boot guard skipped: {exc}")
        finally:
            await guard_engine.dispose()
        context = build_runtime_context(queues, namespace)
        # The worker records its own boot inventory — its venv (and
        # therefore its plugin set) can drift from the API image's.
        await record_plugin_inventory(
            context.registry.audit_sink(), context.registry, component="worker"
        )
        # And reports that set where the rollout view can read it. Its
        # own short-lived engine, mirroring the boot-guard above — the worker's
        # long-lived pools belong to the runtime context, not to boot bookkeeping.
        report_engine = create_engine(settings.worker_database_url())
        try:
            await record_plugin_set_boot(report_engine, context.registry, component="worker")
        finally:
            await report_engine.dispose()
        # An installed application extension boots here and adds its workflows
        # and activities to the context. It gets an engine of its own, so its
        # pool is sized and exhausted apart from the worker's.
        from tamtree_server.application import application_extension, attach_to_worker

        if application_extension() is not None:
            extension_engine = create_engine(settings.worker_database_url())
            context = await attach_to_worker(context, extension_engine, settings)
        # After the extension's boot, which may have registered the router.
        from tamtree_server.telemetry import install_workspace_span_router

        install_workspace_span_router(context.registry.workspace_span_router())
        await run_worker(context)

    asyncio.run(_main())


def _run_flow_file(path: str, *, trigger_input: "dict[str, Any] | None" = None) -> int:
    """`tamtree run <flow.json>`: execute one flow definition on an
    ephemeral in-process worker against the configured Temporal server."""
    import asyncio
    import json

    from tamtree_engine.local import run_flow_locally
    from tamtree_engine.temporal import connect
    from tamtree_kernel import FlowDefinition

    from tamtree_server.settings import Settings

    definition = FlowDefinition.model_validate(json.loads(Path(path).read_text()))
    settings = Settings()

    async def _execute() -> int:
        client = await connect(settings.temporal_address, settings.temporal_namespace_runs)
        result = await run_flow_locally(client, definition, trigger_input=trigger_input)
        print(
            json.dumps(
                {
                    "run_id": result.output.run_id,
                    "status": result.output.status,
                    "outputs": result.node_outputs,
                },
                indent=2,
            )
        )
        return 0 if result.output.status == "succeeded" else 1

    return asyncio.run(_execute())


def _rotate_keys(keys_command: str, workspace_id: str | None) -> int:
    """`tamtree keys rotate-root` re-wraps every DEK under the
    current `TAMTREE_ROOT_KEY` (with `TAMTREE_ROOT_KEY_PREVIOUS` still set);
    `tamtree keys rotate-dek --workspace <id>` mints a fresh DEK and
    re-encrypts that workspace's credentials. Both are idempotent/resumable."""
    import asyncio

    from tamtree_server.crypto import (
        EnvelopeCrypto,
        resolve_previous_root_key,
        resolve_root_key,
    )
    from tamtree_server.db import create_engine
    from tamtree_server.settings import Settings

    settings = Settings()
    crypto = EnvelopeCrypto(
        resolve_root_key(settings), previous_root_key=resolve_previous_root_key(settings)
    )

    async def _run() -> None:
        engine = create_engine(settings.database_url)
        try:
            if keys_command == "rotate-root":
                count = await crypto.rotate_root(engine)
                print(f"re-wrapped {count} data-encryption key(s) under the current root key")
                # Account-wide secrets (the second factor) sit under the root key itself.
                resealed = await crypto.reseal_account_secrets(engine)
                print(f"re-sealed {resealed} second-factor secret(s) under the current root key")
            else:
                assert workspace_id is not None
                count = await crypto.rotate_dek(engine, workspace_id)
                print(
                    f"rotated the DEK for workspace {workspace_id};"
                    f" re-encrypted {count} credential(s)"
                )
        finally:
            await engine.dispose()

    asyncio.run(_run())
    return 0


def _normalise_runtime_endpoint(raw: str) -> str:
    """An operator's `--endpoint` as a gRPC target, or `SystemExit`.

    A gRPC target is not a URL, and the mistake this catches is the one every
    operator makes first: pasting `https://host:8443` because everything else
    they configure takes a URL. Left alone it dials a name literally spelled
    `https` and fails minutes later inside a resolver, so it is refused here
    with the shape it wanted.

    `dns:///` is added when no scheme is given, for the reason
    `runtime_endpoint()` uses it: gRPC re-resolves a `dns:` target on reconnect,
    and a pod that is rolled keeps its Service name but not its address.
    """
    target = raw.strip()
    if not target:
        raise SystemExit("--endpoint is empty")
    if target.startswith(("http://", "https://")):
        raise SystemExit(
            f"--endpoint {raw!r} is a URL; a gRPC target has no scheme "
            f"(try {target.split('://', 1)[1]!r})"
        )
    if "://" in target:
        # A scheme means the operator has already chosen a resolver — `dns:`,
        # `ipv4:`, `unix:` — and knows the address shape it wants. Nothing here
        # improves on that, so it is passed through.
        return target
    if ":" not in target.rsplit("]", 1)[-1]:
        raise SystemExit(f"--endpoint {raw!r} names no port; the agent listens on one")
    return f"dns:///{target}"


def _app_runtime_register(args: "argparse.Namespace") -> int:
    """`tamtree app-runtime register` — point a workspace's runtime row at a pod
    this control plane did not install (external-runtime).

    The gap it fills: with `TAMTREE_APP_RUNTIME_CHART` unset the reconciler
    provisions nothing and derives no address, so it parks the row at
    `provisioning` saying *"this deployment does not provision App Runtimes and
    none is registered"* — and until now nothing could register one. That is the
    documented self-host shape (`https://docs.tamtree.io/reference/env-vars/`), where Compose, an
    operator or another controller owns the pod's lifecycle.

    **Operator-side on purpose, not a tenant route.** Where a workspace's code
    executes is the deployment's answer, not the tenant's: a workspace able to
    write this field could point its own Code steps at a pod it controls, or at
    another tenant's. `TAMTREE_APP_RUNTIME_ENDPOINT` is the same fact for the
    single-tenant shape and is likewise an operator's setting.

    The status is reset to `requested` rather than left alone, because a new
    address is an unprobed one: admission reads `status`, and dispatching to an
    endpoint nobody has asked `Health` yet is exactly the trust this command
    exists to withhold. The next reconcile probes it and marks it `ready` or
    says why not — the ordinary path a requested runtime already takes.
    """
    import asyncio
    import sys

    from sqlalchemy import text
    from tamtree_kernel.hooks import WorkspaceContext

    from tamtree_server.app_runtime import STATUS_DEPROVISIONING, STATUS_REQUESTED, load_runtime
    from tamtree_server.audit import record_audit
    from tamtree_server.db import create_engine
    from tamtree_server.db.tenant import set_tenant
    from tamtree_server.settings import Settings

    settings = Settings()
    if settings.app_runtime_chart.strip():
        # Refused rather than allowed to win, because it *would* win:
        # `_converge` reads `runtime.endpoint or self._endpoint_for(...)`, so a
        # registered address silently shadows the Service of the pod this
        # deployment goes on installing and rolling. Two runtimes, one row, and
        # the chart's is the one nobody is watching.
        raise SystemExit(
            "TAMTREE_APP_RUNTIME_CHART is set: this deployment provisions App Runtimes and "
            "derives their addresses. A registered endpoint would shadow the pod it installs."
        )
    endpoint = _normalise_runtime_endpoint(args.endpoint)
    workspace_id = args.workspace.strip()

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await set_tenant(conn, workspace_id)
                existing = await load_runtime(conn, workspace_id)
                if existing is None:
                    # Not created here: the runtime row is a tenant's ask and
                    # the entitlement gate is on that route. An operator who
                    # wants one for a workspace that never asked is describing
                    # a plan change, not an address.
                    print(
                        f"workspace {workspace_id} has no App Runtime row; "
                        "ask for one first (POST /api/app-runtime)",
                        file=sys.stderr,
                    )
                    return 1
                if existing.status == STATUS_DEPROVISIONING:
                    print(
                        f"workspace {workspace_id} is giving its App Runtime back; "
                        "registering an address would resurrect it",
                        file=sys.stderr,
                    )
                    return 1
                await conn.execute(
                    text(
                        "UPDATE workspace_runtimes SET endpoint = :endpoint,"
                        " status = :status, status_reason = NULL,"
                        # The provisioning patience runs off `status_since`, and
                        # a row that sat unaddressed for an hour must not be
                        # declared failed the moment it finally has one.
                        " status_since = now(), updated_at = now()"
                        " WHERE workspace_id = :ws"
                    ),
                    {"ws": workspace_id, "endpoint": endpoint, "status": STATUS_REQUESTED},
                )
                await record_audit(
                    conn,
                    WorkspaceContext(
                        workspace_id=workspace_id,
                        principal="system:cli",
                        role=None,
                        scopes=[],
                    ),
                    action="app_runtime.endpoint_registered",
                    target_type="app_runtime",
                    target_id=workspace_id,
                    metadata={"from": existing.endpoint, "to": endpoint},
                )
        finally:
            await engine.dispose()
        print(
            f"workspace {workspace_id} now points at {endpoint};"
            " the next reconcile probes it and records what it finds"
        )
        return 0

    return asyncio.run(_run())


def _pricing_refresh(days: int) -> int:
    """`tamtree pricing refresh` — pull today's public catalog rates into
    `model_pricing` for the models this deployment actually uses.

    A command rather than a background loop on purpose. Workers pin litellm's
    cost map so a start is never a network call (`pin_catalog`), which trades a
    startup dependency for staleness; this is where an operator buys the
    freshness back, on a cron they own, at a moment they chose. Rates a person
    typed are never touched — see `pricing_refresh`.
    """
    import asyncio

    from tamtree_server.db import create_engine
    from tamtree_server.pricing_refresh import refresh_catalog_pricing
    from tamtree_server.settings import Settings

    settings = Settings()

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            result = await refresh_catalog_pricing(engine, days=days)
        finally:
            await engine.dispose()
        print(result.summary())
        return 0

    return asyncio.run(_run())


def _parse_since(value: str) -> "datetime":
    """`--since` as an operator types it: `2h`, `7d`, `90m`, a bare number of
    days, or an ISO timestamp. Relative wins the coin toss on ambiguity because
    triage is nearly always "since the incident started", not "since a date"."""
    from datetime import UTC, datetime, timedelta

    raw = value.strip()
    units = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}
    if raw and raw[-1].lower() in units and raw[:-1].replace(".", "", 1).isdigit():
        amount = float(raw[:-1])
        return datetime.now(UTC) - timedelta(**{units[raw[-1].lower()]: amount})
    if raw.replace(".", "", 1).isdigit():
        return datetime.now(UTC) - timedelta(days=float(raw))
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        raise SystemExit(
            f"--since {value!r} is neither a window (2h, 7d, 30) nor an ISO timestamp"
        ) from None
    # A bare date is a wall-clock instant to whoever typed it; UTC is the only
    # timezone this process can honestly assume for it.
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _format_report(report: "StoredErrorReport") -> str:
    """`tamtree errors show` — the whole capture, traceback last.

    Coordinates first: whoever is reading this arrived with a ref off a support
    ticket and needs to know *which run, in which workspace* before any of the
    Python means anything."""
    import json

    fields = [
        ("ref", report.ref),
        ("captured", report.created_at.isoformat()),
        ("code", report.code),
        ("category", report.category),
        ("workspace", report.workspace_id or "—"),
        ("run", report.run_id or "—"),
        ("activity", report.activity or "—"),
        ("attempt", str(report.attempt)),
        ("exception", report.exception_class),
    ]
    width = max(len(label) for label, _ in fields)
    lines = [f"{label.rjust(width)}  {value}" for label, value in fields]
    lines += ["", report.message]
    if report.context:
        lines += ["", "context:", json.dumps(report.context, indent=2, default=str)]
    lines += ["", report.traceback.rstrip()]
    return "\n".join(lines)


def _format_report_row(report: "StoredErrorReport") -> str:
    """One report per line for triage. The message is cut to its first line: a
    list is for spotting the shape of an incident, and `show` is one paste away
    for any row that looks like it."""
    when = report.created_at.strftime("%Y-%m-%d %H:%M:%S")
    head = report.message.strip().splitlines()[0] if report.message.strip() else ""
    if len(head) > 60:
        head = f"{head[:59]}…"
    run = (report.run_id or "—")[:8]
    return f"{when}  {report.ref}  {report.code:<28}  run={run}  {head}"


def _errors(args: "argparse.Namespace") -> int:
    """`tamtree errors show <ref>` / `tamtree errors list …` — the
    operator's side of a failure the tenant only ever saw sanitized.

    A CLI rather than an HTTP endpoint on purpose: these rows hold tracebacks,
    tracebacks hold tenant data, and no runtime role can read the table at all
    (migration 0083). Shell access to the owner connection *is* the
    authorization here, and that is exactly the audience an `ERR-` reference
    was minted for.
    """
    import asyncio
    import sys

    from tamtree_server.db import create_engine
    from tamtree_server.errorstore import PostgresErrorReportReader
    from tamtree_server.settings import Settings

    # Parsed before connecting: a typo'd window should be a usage error, not a
    # database round-trip that then rejects it.
    since = _parse_since(args.since) if getattr(args, "since", None) else None

    async def _run() -> int:
        engine = create_engine(Settings().database_url)
        try:
            reader = PostgresErrorReportReader(engine)
            if args.errors_command == "show":
                report = await reader.get(args.ref)
                if report is None:
                    # Not a crash of ours: a ref can legitimately be gone,
                    # swept by the retention pass.
                    print(
                        f"no report for {args.ref} — check the reference, or it may"
                        " have passed the retention window",
                        file=sys.stderr,
                    )
                    return 1
                print(_format_report(report))
                return 0
            reports = await reader.search(
                workspace_id=args.workspace,
                run_id=args.run,
                category=args.category,
                since=since,
                limit=args.limit,
            )
            if not reports:
                print("no reports matched")
                return 0
            for report in reports:
                print(_format_report_row(report))
            return 0
        finally:
            await engine.dispose()

    return asyncio.run(_run())


def _search_reindex(kind: str | None) -> int:
    """Rebuild the global search index from scratch, for every
    workspace (`tamtree search reindex [--kind flow]`). Triggers keep it
    current; this is for a restore, a botched hand edit, or a changed kind.
    Runs as the owner URL, like `db upgrade`."""
    import asyncio

    from tamtree_server.db import create_engine
    from tamtree_server.search_index import reindex_all
    from tamtree_server.settings import Settings

    settings = Settings()

    async def _run() -> dict[str, int]:
        engine = create_engine(settings.database_url)
        try:
            return await reindex_all(engine, kind)
        finally:
            await engine.dispose()

    written = asyncio.run(_run())
    total = sum(written.values())
    print(f"reindexed {total} search rows across {len(written)} workspace(s)")
    return 0


def _seed(ollama: bool) -> int:
    """Dev fixtures. The prod refusal runs before anything connects
    (boot-refusal pattern) — the acceptance is a non-zero exit."""
    import asyncio
    import sys

    from tamtree_server.settings import Settings

    settings = Settings()
    if settings.env == "prod":
        print(
            "tamtree seed is dev/test only — refusing under TAMTREE_ENV=prod",
            file=sys.stderr,
        )
        return 2

    from tamtree_kernel import PluginRegistry

    from tamtree_server.db import create_engine
    from tamtree_server.plugin_boot import install_dev_plugins
    from tamtree_server.seed import seed_dev

    # Same dev-plugin install the API and worker do before discovery. Without
    # it, a seed that races a running stack's reinstall (after `uv sync` has
    # stripped the out-of-lock dev plugins) sees a plugin's entry point but
    # cannot import its package, and the registry refuses it.
    install_dev_plugins(settings)
    registry = PluginRegistry()
    registry.discover()

    async def _run() -> None:
        engine = create_engine(settings.database_url)
        try:
            await seed_dev(engine, registry, ollama=ollama)
        finally:
            await engine.dispose()

    asyncio.run(_run())
    return 0


def _render_grants(grants: "PackageGrants") -> str:
    """The consent summary as something an operator reads in a terminal.

    Endpoints first, deliberately: where a package sends tenant data is the
    trust decision, and the credentials and additions are detail beside it.
    """
    lines = ["", "This package will be able to:"]
    for endpoint in grants.endpoints:
        suffix = "  (you supply this address)" if endpoint.user_supplied else ""
        lines.append(f"  • call {endpoint.host}{suffix}")
        lines.append(f"      for: {', '.join(endpoint.resources)}")
    for credential in grants.credentials:
        lines.append(f"  • use a {credential.type!r} credential")
        lines.append(f"      for: {', '.join(credential.resources)}")
    for addition in grants.adds:
        lines.append(f"  • add the {addition.kind} {addition.name!r} (v{addition.version})")
    return "\n".join([*lines, ""])


def _parse_trigger_input(raw: str | None) -> dict[str, Any] | None:
    """`--input` as inline JSON or `@path/to/file.json`.

    Must be a JSON *object*: it becomes one item's `json`, and a list or a bare
    scalar has no meaning there. Saying so beats letting the run start and fail
    three nodes in on a trigger item that is not the shape the flow expects.
    """
    import json

    if raw is None:
        return None
    text = raw
    if raw.startswith("@"):
        path = Path(raw[1:])
        if not path.is_file():
            raise SystemExit(f"--input: no such file {str(path)!r}")
        text = path.read_text()
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as error:
        source = f"{raw[1:]!r}" if raw.startswith("@") else "--input"
        raise SystemExit(f"--input: {source} is not valid JSON: {error}") from error
    if not isinstance(payload, dict):
        raise SystemExit(
            f"--input must be a JSON object, got {type(payload).__name__} —"
            ' it becomes the trigger item\'s fields, e.g. \'{"topic": "otters"}\''
        )
    return payload


def _parse_mappings(pairs: list[str], flag: str) -> dict[str, str]:
    mappings: dict[str, str] = {}
    for pair in pairs:
        slot, _, value = pair.partition("=")
        if not slot or not value:
            raise SystemExit(f"{flag} expects slot=id, got {pair!r}")
        mappings[slot] = value
    return mappings


def _validate_package(source: "Path", *, verbose: bool = True) -> list[str]:
    """Run every gate the import path runs over one package, offline.

    Returns the problems found, empty when the package is good. Deliberately
    does *not* stop at the first failure: an author paying one round trip per
    defect is the behaviour that made this work expensive, so every gate
    runs and the whole list comes back at once."""
    from tamtree_engine.graph import validate_flow
    from tamtree_kernel import FlowDefinition, PluginRegistry

    from tamtree_server.template_io import (
        TemplateError,
        check_plugin_requirements,
        derive_package_grants,
        lint_external_slot_refs,
        load_package_dir,
        package_to_zip,
        parse_package_zip,
        referenced_model_slots,
        scan_package_for_secrets,
    )

    problems: list[str] = []

    def say(line: str) -> None:
        if verbose:
            print(line)

    def check[T](label: str, fn: "Callable[[], T]") -> T | None:
        try:
            value = fn()
        except TemplateError as error:
            problems.append(f"{label}: ({error.code}) {error.message}")
            say(f"  FAIL  {label}: ({error.code}) {error.message}")
            # `detail` is where the scanner and the slot lint put the per-file
            # findings; the message alone says a package is bad, not where.
            for line in error.detail if isinstance(error.detail, list) else []:
                say(f"          {line}")
            return None
        except Exception as error:  # a plugin/registry fault is still the author's answer
            problems.append(f"{label}: {type(error).__name__}: {error}")
            say(f"  FAIL  {label}: {type(error).__name__}: {error}")
            return None
        say(f"  ok    {label}")
        return value

    package = check(
        "parse (manifest, resources, specs)",
        lambda: (
            load_package_dir(source) if source.is_dir() else parse_package_zip(source.read_bytes())
        ),
    )
    if package is None:
        return problems  # nothing downstream is meaningful without a parsed package

    meta = package.manifest.metadata
    say(f"  {meta.name} {meta.version} — {len(package.resources)} resource(s)")

    check("secret scan", lambda: scan_package_for_secrets(package))
    check("external slot refs", lambda: lint_external_slot_refs(package))

    registry = PluginRegistry()
    registry.discover()
    check("plugin requirements", lambda: check_plugin_requirements(package, registry))
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}

    for path, resource in package.resources:
        if resource.kind != "Flow":
            continue
        check(
            f"flow {resource.metadata.name!r} ({path})",
            lambda resource=resource: validate_flow(  # type: ignore[misc]
                FlowDefinition.model_validate(resource.spec), manifests
            ),
        )

    # The UI import goes through a zip, so validating a directory that never
    # survives being zipped and read back is validating the wrong artifact.
    def _round_trip() -> None:
        again = parse_package_zip(package_to_zip(package))
        scan_package_for_secrets(again)
        lint_external_slot_refs(again)

    check("zip round-trip", _round_trip)

    grants = check("grants", lambda: derive_package_grants(package))
    if verbose and grants is not None and not grants.is_empty():
        # Not a failure — the installer is asked to consent to these. Printing
        # them is the only way an author sees what they are asking for.
        print()
        print(_render_grants(grants))

    used = sorted(referenced_model_slots(package))
    if verbose and used:
        # A gallery import posts no model bindings, so a slot a resource
        # actually binds to makes one-click import impossible. Loud here rather
        # than a 422 the author only meets after publishing. A slot merely
        # *declared* in `requires.models` is fine — that is catalog metadata,
        # and install no longer demands a binding for it.
        print()
        print(
            f"  note  model slot(s) {used} are bound by a resource — this package"
            " needs `--model SLOT=PROFILE_ID` to install, and cannot be"
            " installed one-click from the gallery"
        )
    return problems


async def _cli_object_store(settings: Any, workspace_id: str) -> Any:
    """The workspace-bound object store a template export reads carried asset
    bytes from, and an install writes them to. Built
    the way `serve` builds it; `None` when the deployment configures none, in
    which case only a package that carries files is refused."""
    from tamtree_engine import WorkspaceObjectStore

    from tamtree_server.objectstore import build_object_store

    if not getattr(settings, "object_store_url", ""):
        return None
    store = build_object_store(
        settings.object_store_url,
        multi_node=settings.multi_node,
        s3_endpoint_url=settings.s3_endpoint_url,
        s3_region=settings.s3_region,
    )
    return WorkspaceObjectStore(store, workspace_id)


def _template_validate(args: "argparse.Namespace") -> int:
    """`tamtree template validate <dir|zip>` / `--gallery` — every check the
    import path runs, offline and before a database is involved.

    Every one of these functions already existed and was already covered by
    tests; what did not exist was a supported way to compose them. A template
    author's only options were to install against a live database and see what
    happened, or hand-assemble the internals into a throwaway script — which is
    how all five package defects behind this check were eventually found,
    one at a time, after they had shipped.

    `--gallery` is the operator surface: `list_gallery` and the catalog both
    skip a template that fails to parse (correctly — one broken example must
    not take the page down), and now log a warning when they do. This is where
    an operator gets the list back, rather than inferring it from an absence."""
    import sys
    from pathlib import Path

    from tamtree_server.templates_api import gallery_dir

    if getattr(args, "gallery", False):
        root = gallery_dir()
        if not root.is_dir():
            print(f"error: no gallery directory at {root}", file=sys.stderr)
            return 1
        directories = sorted(p for p in root.iterdir() if p.is_dir())
        print(f"validating {len(directories)} bundled template(s) in {root}")
        failed: list[str] = []
        for directory in directories:
            problems = _validate_package(directory, verbose=False)
            if problems:
                failed.append(directory.name)
                print(f"  INVALID  {directory.name}")
                for problem in problems:
                    print(f"             {problem}")
            else:
                print(f"  ok       {directory.name}")
        print()
        if failed:
            print(
                f"{len(failed)} of {len(directories)} template(s) could not be loaded:"
                f" {', '.join(failed)}",
                file=sys.stderr,
            )
            return 1
        print(f"ALL {len(directories)} BUNDLED TEMPLATES VALID")
        return 0

    if not args.package:
        print("error: give a package path, or --gallery", file=sys.stderr)
        return 1
    source = Path(args.package)
    if not source.exists():
        print(f"error: no such package {source}", file=sys.stderr)
        return 1

    print(f"validating {source}")
    problems = _validate_package(source)
    print()
    if problems:
        print(f"INVALID — {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("VALID")
    return 0


def _template(args: "argparse.Namespace") -> int:
    """`tamtree template package|install|validate` — the CLI ends of the
     pipeline. `package` and `install` run against the database directly
    (same access model as `tamtree seed`); `validate` needs no database and is
    dispatched before one is opened."""
    if args.template_command == "validate":
        return _template_validate(args)

    import asyncio
    import sys
    from pathlib import Path

    from tamtree_kernel import PluginRegistry

    from tamtree_server.db import create_engine
    from tamtree_server.db.tenant import set_tenant
    from tamtree_server.settings import Settings
    from tamtree_server.template_io import (
        TemplateError,
        derive_package_grants,
        export_flow_package,
        install_template_package,
        load_package_dir,
        package_to_zip,
        parse_package_zip,
    )

    registry = PluginRegistry()
    registry.discover()
    settings = Settings()

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                await set_tenant(conn, args.workspace)
                if args.template_command == "package":
                    raw_version = str(args.version)
                    version: str | int = int(raw_version) if raw_version.isdigit() else raw_version
                    if version not in ("published", "draft") and not isinstance(version, int):
                        print(
                            "--version must be 'published', 'draft' or a version number",
                            file=sys.stderr,
                        )
                        return 1
                    package = await export_flow_package(
                        conn,
                        registry,
                        args.flow,
                        version=version,
                        provenance=True,
                        instance=settings.public_url,
                        include_evals=args.include_evals,
                        store=await _cli_object_store(settings, args.workspace),
                    )
                    data = package_to_zip(package)
                    out = Path(args.output or f"{package.manifest.metadata.name}-template.zip")
                    out.write_bytes(data)
                    for warning in package.warnings:
                        print(f"warning: {warning}", file=sys.stderr)
                    stamped = package.manifest.metadata.source
                    exported = f"v{stamped.version}" if stamped and stamped.version else "draft"
                    print(f"packaged {package.manifest.metadata.name} ({exported}) -> {out}")
                else:  # install
                    source = Path(args.package)
                    package = (
                        load_package_dir(source)
                        if source.is_dir()
                        else parse_package_zip(source.read_bytes())
                    )
                    grants = derive_package_grants(package)
                    if not grants.is_empty():
                        # The same consent surface the API enforces, in the
                        # place a self-hoster actually installs from. Printed
                        # rather than summarized: the operator is the installer
                        # here, and there is no UI to show it to them.
                        print(_render_grants(grants))
                        if not args.accept_grants:
                            print(
                                "refusing to install without --accept-grants —"
                                " review the above first",
                                file=sys.stderr,
                            )
                            return 1
                    plan = None
                    if args.update:
                        # Promote mode — every collision that offers
                        # `update` takes it, exactly as the wizard's default.
                        from tamtree_server.template_collisions import resolve_dispositions

                        plan = await resolve_dispositions(
                            conn, args.workspace, package, {}, mode="promote"
                        )
                    result = await install_template_package(
                        conn,
                        args.workspace,
                        registry,
                        package,
                        credential_map=_parse_mappings(args.credential, "--credential"),
                        model_map=_parse_mappings(args.model, "--model"),
                        plan=plan,
                        store=await _cli_object_store(settings, args.workspace),
                    )
                    updated = sorted(slug for kind, slug in result.updated if kind == "Flow")
                    print(
                        f"installed {package.manifest.metadata.name}:"
                        f" {len(result.flows)} flow(s), {len(result.agents)} agent(s),"
                        f" {len(result.skills)} skill(s) — all as drafts"
                        + (f"; new draft on {', '.join(updated)}" if updated else "")
                    )
                    if result.package_sets:
                        print(
                            f"{len(result.package_sets)} Code package set(s) are waiting to"
                            " resolve — open each flow and save it, or run it from the app"
                        )
            return 0
        finally:
            await engine.dispose()

    try:
        return asyncio.run(_run())
    except TemplateError as error:
        print(f"error ({error.code}): {error.message}", file=sys.stderr)
        if error.detail:
            print(f"  {error.detail}", file=sys.stderr)
        return 1


_SYNC_DIRS = ("flows", "agents", "skills", "policies", "models", "personas", "knowledge")


def _sync_config_path() -> "Path":
    from pathlib import Path

    root = os.environ.get("TAMTREE_CONFIG_DIR")
    return (Path(root) if root else Path.home() / ".tamtree") / "config.json"


def _report_http_error(error: "httpx.HTTPStatusError") -> int:
    """Render an instance's structured error envelope (code/message/detail);
    fall back to the bare HTTP status when the body isn't JSON."""
    import sys

    try:
        body = error.response.json()
        if isinstance(body.get("error"), dict):
            body = body["error"]  # Envelope: {"error": {code, message, detail}}
        code = body.get("code", "error")
        message = body.get("message", error.response.text)
        print(f"error ({code}): {message}", file=sys.stderr)
        if body.get("detail"):
            print(f"  {body['detail']}", file=sys.stderr)
    except ValueError:
        print(f"error: HTTP {error.response.status_code}", file=sys.stderr)
    return 1


def _local_snapshot(source: "Path") -> dict[str, bytes]:
    """The push/diff local file walk: every file under the `_SYNC_DIRS` subtrees,
    keyed by its POSIX path relative to `source`."""
    snapshot: dict[str, bytes] = {}
    for directory in _SYNC_DIRS:
        base = source / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*")):
            if path.is_file():
                snapshot[path.relative_to(source).as_posix()] = path.read_bytes()
    return snapshot


# -- `tamtree app` -----------------------------------------------------


#: Files never worth uploading as App source. A publish is a build context, and
#: a `.venv` or a `.git` in it is megabytes the builder will not read.
_APP_SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "dist",
    "build",
    ".tamtree",
}


def _app_client(args: "argparse.Namespace") -> "httpx.Client":
    """An HTTP client bound to the current context, for the `/v1` App surface.

    `/v1` and not `/api`: a CLI holds a `ttk_…` key, never a browser session,
    which is the whole reason those routes exist.
    """
    import httpx

    from tamtree_server import contexts

    ctx = contexts.resolve(getattr(args, "context", None))
    return httpx.Client(
        base_url=ctx.url,
        headers={"Authorization": f"Bearer {ctx.api_key}"},
        timeout=httpx.Timeout(10.0, read=60.0),
    )


def _app_fail(response: "httpx.Response") -> int:
    """Print the server's own sentence rather than a status code.

    Every refusal on this surface is written for the publisher — "this
    workspace's plan does not include the App Runtime", "an app named 'abc'
    already exists" — and replacing that with `HTTP 402` would throw away the
    only part a caller can act on.
    """
    try:
        error = response.json()["error"]
        print(f"{error.get('code', 'error')}: {error.get('message', response.text)}")
    except Exception:  # a non-envelope body is still worth showing
        print(f"HTTP {response.status_code}: {response.text[:400]}")
    return 1


def _app_collect(root: "Path") -> dict[str, str]:
    """The App's tree as `{relative path: base64}`, which is what a publish takes.

    Walked from the folder the author names, so `main.py` at its root is
    `main.py` in the image — the layout the calling convention assumes. Skips
    the directories that are never source; refuses an empty tree here rather
    than letting the server explain it in a 422.

    **Symlinks are skipped, not followed**, the same rule `apps_git._collect`
    applies to a clone: a link is a path out of the tree the author meant to
    publish, and following one turns `tamtree app publish .` into a way to read
    a file off the publisher's laptop into an image.
    """
    import base64

    if not root.is_dir():
        raise SystemExit(f"{root} is not a directory")
    files: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        rel = path.relative_to(root)
        if set(rel.parts) & _APP_SKIP_DIRS or rel.name.startswith("."):
            continue
        files[str(rel)] = base64.b64encode(path.read_bytes()).decode()
    if not files:
        raise SystemExit(f"no files to publish under {root}")
    return files


#: What the manifest is called at the root of an App's tree, in the order they
#: are looked for. The same two names `apps_git.MANIFEST_NAMES` accepts on a
#: clone: an App published from a laptop and the same App published from its
#: repository must not need two different files to say the same thing.
_APP_MANIFEST_NAMES = ("tamtree.yaml", "tamtree.yml")


def _app_manifest(
    root: "Path", entrypoints: list[str] | None, *, require_entrypoints: bool = True
) -> dict[str, Any]:
    """The App's `tamtree.yaml`, with `--entrypoint` overriding its entrypoints.

    The manifest is where **packages** are declared, and they are the reason
    this reads a file rather than building a dict from flags: an App with
    dependencies cannot be published by flags alone, and the first version of
    this command could not publish one at all. `cpu_millis`, `memory_mb` and
    `timeout_s` ride along the same way; the server validates all of it and
    answers in the author's language, so nothing is checked twice here.

    `--entrypoint` stays because the common App is one file and no manifest, and
    making that case write YAML to say one word would be a poor trade.
    """
    import yaml

    manifest: dict[str, Any] = {}
    found: str | None = None
    for name in _APP_MANIFEST_NAMES:
        path = root / name
        if not path.is_file():
            continue
        try:
            loaded = yaml.safe_load(path.read_text())
        except (UnicodeDecodeError, yaml.YAMLError) as error:
            raise SystemExit(f"{name} is not valid YAML: {error}") from error
        if not isinstance(loaded, dict):
            raise SystemExit(f"{name} must be a mapping of manifest keys")
        manifest, found = dict(loaded), name
        break
    if entrypoints:
        manifest["entrypoints"] = list(entrypoints)
    if not require_entrypoints:
        # `tamtree app run` selects one of the declared entrypoints rather than
        # declaring one, so it reads the manifest as written and decides for
        # itself: an App with no manifest is run by `--entrypoint` alone, and an
        # App with one refuses a name it does not declare — the pod's own
        # refusal, arriving before the code runs instead of after.
        return manifest
    if not manifest.get("entrypoints"):
        raise SystemExit(
            f"no entrypoints — pass --entrypoint NAME, or declare them in a "
            f"{_APP_MANIFEST_NAMES[0]} at the root of {root}"
            + (f" ({found} declares none)" if found else "")
        )
    return manifest


def _app_ls(args: "argparse.Namespace") -> int:
    """`tamtree app ls` — the workspace's Apps and their latest version."""
    with _app_client(args) as client:
        response = client.get("/v1/apps")
    if response.status_code != 200:
        return _app_fail(response)
    apps = response.json()
    if not apps:
        print("no apps — create one with `tamtree app create <slug>`")
        return 0
    width = max(len(a["slug"]) for a in apps)
    for app in apps:
        latest = app["latest_version"]
        print(
            f"{app['slug']:<{width}}  {app['language']:<10}  "
            f"{'v' + str(latest) if latest else '(no versions)':<14}  {app['id']}"
        )
    return 0


def _app_create(args: "argparse.Namespace") -> int:
    """`tamtree app create <slug>` — register a deployable unit (admin scope)."""
    body = {
        "slug": args.slug,
        "name": args.name or args.slug,
        "language": args.language,
        "source_kind": "cli",
    }
    if args.description:
        body["description"] = args.description
    with _app_client(args) as client:
        response = client.post("/v1/apps", json=body)
    if response.status_code != 201:
        return _app_fail(response)
    app = response.json()
    print(f"created app {app['slug']!r} ({app['language']}) — {app['id']}")
    return 0


def _app_versions(args: "argparse.Namespace") -> int:
    """`tamtree app versions <app-id>` — published versions, newest first."""
    with _app_client(args) as client:
        response = client.get(f"/v1/apps/{args.app}/versions")
    if response.status_code != 200:
        return _app_fail(response)
    versions = response.json()
    if not versions:
        print("no versions published yet")
        return 0
    for version in versions:
        digest = (version.get("image_digest") or "")[:19]
        reason = version.get("status_reason") or ""
        print(
            f"v{version['version']:<4} {version['status']:<9} {digest:<20} "
            f"{version.get('label') or ''} {reason}".rstrip()
        )
    return 0


def _app_publish(args: "argparse.Namespace") -> int:
    """`tamtree app publish <app-id> <dir> [--entrypoint NAME]`."""
    from pathlib import Path

    with _app_client(args) as client:
        return _app_publish_core(
            client,
            args.app,
            Path(args.directory).expanduser(),
            entrypoints=args.entrypoint,
            label=args.label,
            wait=args.wait,
            timeout_s=args.timeout,
        )


def _app_publish_core(
    client: "httpx.Client",
    app_id: str,
    root: "Path",
    *,
    entrypoints: list[str] | None,
    label: str | None = None,
    wait: bool = False,
    timeout_s: float = 300.0,
    sleep: "Callable[[float], None]" = time.sleep,
) -> int:
    """Collect a tree, publish it, and optionally poll the build out.

    Publishing returns as soon as the version is recorded — the build is a
    sweep, so a version lands `pending` and becomes `ready` when Pipeline B has
    an image for it. `--wait` polls that out rather than making the caller do
    it, because "published" and "runnable" are the two states people confuse.

    Factored from `_app_publish` so tests drive it over a MockTransport with an
    injected `sleep`, the way `_eval_run_core` is driven.
    """
    files = _app_collect(root)
    manifest = _app_manifest(root, entrypoints)
    # The calling convention has exactly one entry module, and finding out at
    # build time costs a round trip through a queue. Which one it is follows the
    # manifest's `language` where it declares one; where it does not, the App
    # record holds the language and this client does not, so either name passes
    # and the server has the last word.
    wanted = {"python": ["main.py"], "javascript": ["main.js"]}.get(
        str(manifest.get("language") or ""), ["main.py", "main.js"]
    )
    if not any(name in files for name in wanted):
        raise SystemExit(
            f"{root} has no {' or '.join(wanted)} at its root — "
            "entrypoints are top-level functions in that file"
        )
    body: dict[str, object] = {"manifest": manifest, "files": files}
    if label:
        body["label"] = label
    response = client.post(f"/v1/apps/{app_id}/versions", json=body)
    if response.status_code != 201:
        return _app_fail(response)
    version = response.json()
    if not version["created"]:
        # Identical bytes were already published. Said plainly because this is
        # the normal outcome of wiring publish to every push.
        print(f"v{version['version']} already carries these bytes ({version['status']})")
        return 0
    print(
        f"published v{version['version']} — {version['status']} "
        f"({len(files)} file{'s' if len(files) != 1 else ''})"
    )
    if not wait:
        return 0
    return _app_wait(client, app_id, version["version"], timeout_s=timeout_s, sleep=sleep)


def _app_wait(
    client: "httpx.Client",
    app_id: str,
    version: int,
    *,
    timeout_s: float,
    sleep: "Callable[[float], None]" = time.sleep,
) -> int:
    """Poll one version until it leaves `pending`/`building`, or time out.

    A timeout is *not* a failure of the publish: the row is real and the sweep
    will get to it. Exit 0 with a sentence saying so, rather than a non-zero
    that would fail a CI step for a queue being busy.
    """
    deadline = time.monotonic() + timeout_s
    last = ""
    while time.monotonic() < deadline:
        response = client.get(f"/v1/apps/{app_id}/versions")
        if response.status_code != 200:
            return _app_fail(response)
        rows = [v for v in response.json() if v["version"] == version]
        if not rows:
            print(f"v{version} is no longer listed")
            return 1
        row = rows[0]
        status = row["status"]
        if status != last:
            print(f"  {status}")
            last = status
        if status == "ready":
            print(f"v{version} ready — {row['image_digest']}")
            return 0
        if status == "failed":
            print(f"v{version} failed — {row.get('status_reason') or 'no reason recorded'}")
            return 1
        sleep(2.0)
    print(
        f"v{version} still {last or 'pending'} after {timeout_s:.0f}s — "
        f"check with `tamtree app versions {app_id}`"
    )
    return 0


def _app_json_arg(raw: str, flag: str) -> "Any":
    """A JSON argument, inline or `@path` — the shape `--input` already uses."""
    import json
    from pathlib import Path

    text = raw
    if raw.startswith("@"):
        path = Path(raw[1:]).expanduser()
        if not path.is_file():
            raise SystemExit(f"{flag}: no such file {str(path)!r}")
        text = path.read_text()
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        source = f"{raw[1:]!r}" if raw.startswith("@") else flag
        raise SystemExit(f"{flag}: {source} is not valid JSON: {error}") from error


def _app_run_items(args: "argparse.Namespace") -> list["Any"]:
    """The fixture items, as the step would receive them.

    Two flags because there are two things an author means. `--items` is the
    wire shape — a JSON array of `{"json": …}` envelopes, passed through
    untouched, which is what a saved fixture from a real run looks like.
    `--item` is one payload, wrapped, because writing `{"json": {…}}` by hand to
    try a function twice is the kind of ceremony that stops people trying.

    The default is one empty item rather than none: an App that ignores its
    items should still run when someone types the shortest possible command,
    and a step is never handed an empty list by the engine.
    """
    if args.items is not None:
        payload = _app_json_arg(args.items, "--items")
        if not isinstance(payload, list):
            raise SystemExit(
                '--items must be a JSON array of {"json": {...}} envelopes — '
                "for one bare payload use --item"
            )
        return payload
    if not args.item:
        return [{"json": {}}]
    items = []
    for one in args.item:
        payload = _app_json_arg(one, "--item")
        if not isinstance(payload, dict):
            raise SystemExit(f"--item must be a JSON object, got {type(payload).__name__}")
        items.append({"json": payload})
    return items


def _app_run_language(files: dict[str, str], manifest: dict[str, "Any"]) -> str:
    """Which language this tree is, on a laptop where nothing has told us.

    In production the App *record* holds the language — it is fixed at creation
    and a publish that disagreed with it is refused. A local run has no record,
    so the manifest has the first word and the tree the second. A tree holding
    both entry modules is ambiguous rather than "probably Python": it is one
    line in `tamtree.yaml` to say which, and guessing wrong would run the other
    file under a sandbox that cannot import it.
    """
    declared = str(manifest.get("language") or "")
    if declared in ("python", "javascript"):
        return declared
    if declared:
        raise SystemExit(f"{declared!r} is not a language an App can be written in")
    found = [name for name in ("main.py", "main.js") if name in files]
    if len(found) == 1:
        return "python" if found[0] == "main.py" else "javascript"
    if not found:
        raise SystemExit(
            "no main.py or main.js at the root of this tree — entrypoints are "
            "top-level functions in that file"
        )
    raise SystemExit(
        "this tree has both main.py and main.js — say which in tamtree.yaml "
        "(`language: python`), because the App record that would normally "
        "answer this does not exist locally"
    )


def _app_run_entrypoint(args: "argparse.Namespace", manifest: dict[str, "Any"]) -> str:
    """Which function to call — and it has to be one the manifest declares.

    The App pod checks the same thing before it `getattr`s a name off the
    author's module, and it is checked here for the same reason rather than
    because a local run is dangerous: a name that runs locally and is refused
    on publish is the exact surprise this command exists to prevent.
    """
    declared = [str(name) for name in manifest.get("entrypoints") or ()]
    wanted = args.entrypoint or (declared[0] if len(declared) == 1 else "")
    if not wanted:
        raise SystemExit(
            "which entrypoint? this App declares " + ", ".join(declared) + " — pass --entrypoint"
            if declared
            else "no entrypoints — pass --entrypoint NAME, or declare them in tamtree.yaml"
        )
    if declared and wanted not in declared:
        raise SystemExit(
            f"this App does not expose {wanted!r} — declared entrypoints are "
            + (", ".join(declared) or "none")
        )
    return wanted


def _app_run(args: "argparse.Namespace") -> int:
    """`tamtree app run <dir> [--entrypoint NAME]` — this App, on this machine.

    The point of the command is parity, so almost nothing here is its own
    behaviour: the tree is collected by the collector a publish uses, laid out
    the way an App image lays it out, called through the shim
    `tamtree_exec.app_calling` generates for the App pod, and run by the same
    `run_code` under the same confinement. What comes back is wrapped
    into items by the rule the Code node applies (`code.py`), so what this
    prints is what the step downstream would receive.

    The three honest differences from a hosted run, none of them silent:

    * **Packages are not installed.** A published App gets the closure the
      control plane locked, from an image; a laptop has no resolver and no
      lockfile, so an App that declares packages is refused unless
      `--site-packages` names a directory that already has them.
    * **Egress is not the workspace's.** A hosted step leaves through the
      allowlist its policy renders; here it is this machine's network, or none
      with `--no-network`.
    * **The sandbox is this host's.** The sandbox policy downgrades where the platform has
      no namespaces — a Mac, notably — exactly as the self-hosted subprocess
      driver does, and for the same reason.
    """
    import asyncio
    import base64
    import json
    import sys
    import tempfile
    from pathlib import Path

    from tamtree_exec.app_calling import SOURCE_DIR, app_paths, render_call
    from tamtree_exec.code_execution import ExecLimits, run_code
    from tamtree_plugin_sdk import Item

    root = Path(args.directory).expanduser()
    files = _app_collect(root)
    manifest = _app_manifest(root, None, require_entrypoints=False)
    language = _app_run_language(files, manifest)
    entrypoint = _app_run_entrypoint(args, manifest)
    module = "main.py" if language == "python" else "main.js"
    if module not in files:
        raise SystemExit(
            f"{root} has no {module} at its root — entrypoints are top-level functions in that file"
        )
    if args.site_packages and language != "python":
        # It maps onto `PYTHONPATH` and nothing else. Accepting it here would
        # satisfy the packages check below while granting the App nothing, and
        # the App would then fail on its first import with Deno's error rather
        # than ours.
        raise SystemExit("--site-packages is Python's; this App is JavaScript")
    packages = manifest.get("packages") or []
    if packages:
        named = ", ".join(
            str(entry.get("name", entry)) if isinstance(entry, dict) else str(entry)
            for entry in packages
        )
        if language != "python":
            raise SystemExit(
                f"this App declares packages ({named}) and a local run has no module cache "
                "to put them in — publish the App and let the build lock them"
            )
        if not args.site_packages:
            raise SystemExit(
                f"this App declares packages ({named}) and a local run installs none — "
                "point --site-packages at a directory that already has them (a virtualenv's "
                "site-packages will do), or publish the App and let the build lock them"
            )
    items = _app_run_items(args)
    inputs = _app_json_arg(args.inputs, "--inputs") if args.inputs else {}
    variables = _app_json_arg(args.variables, "--variables") if args.variables else {}
    for name, value in (("--inputs", inputs), ("--variables", variables)):
        if not isinstance(value, dict):
            raise SystemExit(f"{name} must be a JSON object")

    with tempfile.TemporaryDirectory(prefix="tamtree-app-run-") as tmp:
        # The image's layout, on a laptop: the App's tree under `src/`, which is
        # where the shim looks. Written from the *collected* files rather than
        # read in place, so what runs is what a publish would have sent — the
        # dotfiles, symlinks and skip-directories are already gone.
        source = Path(tmp) / SOURCE_DIR
        for relative, encoded in files.items():
            target = source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(base64.b64decode(encoded))
        site_packages = (
            str(Path(args.site_packages).expanduser().resolve()) if args.site_packages else None
        )
        execution = asyncio.run(
            run_code(
                code=render_call(root=tmp, language=language, entrypoint=entrypoint),
                language=language,
                items=items,
                inputs=inputs,
                variables=variables,
                limits=ExecLimits(
                    timeout_s=int(args.timeout or manifest.get("timeout_s") or 60),
                    memory_mb=int(manifest.get("memory_mb") or 512),
                    network="off" if args.no_network else "full",
                ),
                paths=app_paths(root=tmp, language=language, site_packages=site_packages),
            )
        )

    # Logs on stderr, items on stdout: `tamtree app run … | jq` is the shape
    # people will reach for, and a print() in the App must not end up inside
    # the JSON they piped.
    for line in execution.logs:
        print(line, file=sys.stderr)
    if not execution.ok:
        print(execution.error or "the step failed", file=sys.stderr)
        return 1
    outputs = []
    for raw in execution.items:
        if not isinstance(raw, dict):
            print("this App returned something that is not a list of objects", file=sys.stderr)
            return 1
        # `code.py`'s line, verbatim and through the same model, so what is
        # printed is the document the hosted step stores rather than something
        # that merely agrees with it: bare dicts are wrapped, an envelope the
        # author built themselves is left alone, and `Item` supplies the rest of
        # the shape (`binary: null`) that a saved fixture round-trips through.
        outputs.append(Item.model_validate(raw if "json" in raw else {"json": raw}))
    # `by_alias` because the model's field is `json_` and the wire name is
    # `json` — the alias is what a stored step document holds and what an author
    # would feed back in as a fixture.
    printable = [item.model_dump(mode="json", by_alias=True) for item in outputs]
    print(json.dumps(printable, indent=2, default=str))
    return 0


def _app(args: "argparse.Namespace") -> int:
    """`tamtree app <ls|create|publish|run|versions>` dispatch."""
    return {
        "ls": _app_ls,
        "create": _app_create,
        "publish": _app_publish,
        "run": _app_run,
        "versions": _app_versions,
    }[args.app_command](args)


def _login(args: "argparse.Namespace") -> int:
    """`tamtree login <url> [--context NAME]` — store an instance URL +
    API key as a named context (default: `default`) and switch to it. The key goes
    to the OS keyring when one is available, else a 0600 config file — never echoed,
    never written to the project directory."""
    from tamtree_server import contexts

    key = args.key or os.environ.get("TAMTREE_API_KEY") or input("API key (ttk_...): ").strip()
    if not key:
        raise SystemExit("an API key is required")
    name = args.context or "default"
    used_keyring = contexts.set_login(name, args.url, key, workspace=args.workspace)
    where = "the OS keyring" if used_keyring else f"{contexts.config_dir()}/config.yaml (0600)"
    print(f"logged in to {args.url.rstrip('/')} as context {name!r} — key stored in {where}")
    return 0


def _use(args: "argparse.Namespace") -> int:
    """`tamtree use <name>` — set the current context (like `kubectl config use-context`)."""
    from tamtree_server import contexts

    contexts.use(args.name)
    print(f"switched to context {args.name!r}")
    return 0


def _context_ls(args: "argparse.Namespace") -> int:
    """`tamtree context ls` — list contexts; the current one is marked with `*`."""
    from tamtree_server import contexts

    current, ctxs = contexts.list_contexts()
    if not ctxs:
        print("no contexts — run `tamtree login <url> --context <name>`")
        return 0
    for name, entry in ctxs.items():
        marker = "*" if name == current else " "
        ws = f"  workspace={entry['workspace']}" if entry.get("workspace") else ""
        print(f"{marker} {name}\t{entry.get('url', '')}{ws}")
    return 0


def _sync(args: "argparse.Namespace") -> int:
    """`tamtree login|pull|push` — Git sync over HTTP against a running
    instance with a scoped API key (the dev→staging→prod promotion path). The
    endpoints (`/v1/sync/export|import`) require the key's `admin` scope."""
    import sys
    import zipfile
    from pathlib import Path

    import httpx

    from tamtree_server import contexts

    ctx = contexts.resolve(getattr(args, "context", None))
    base_url, api_key = ctx.url, ctx.api_key
    headers = {"Authorization": f"Bearer {api_key}"}

    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=60.0) as client:
            if args.sync_command == "pull":
                target = Path(args.dir)
                response = client.get("/v1/sync/export")
                response.raise_for_status()
                target.mkdir(parents=True, exist_ok=True)
                count = 0
                with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                    for name in archive.namelist():
                        # the server already rejects unsafe paths on export;
                        # normalize defensively before writing to disk
                        safe = os.path.normpath(name)
                        if safe.startswith(("..", "/")) or os.path.isabs(safe):
                            raise SystemExit(f"refusing unsafe path in archive: {name!r}")
                        out = target / safe
                        out.parent.mkdir(parents=True, exist_ok=True)
                        out.write_bytes(archive.read(name))
                        count += 1
                print(f"pulled {count} file(s) into {target}/")
                return 0

            if args.sync_command == "diff":
                from tamtree_server.git_sync import compute_sync_diff, parse_snapshot_zip

                source = Path(args.dir)
                local = _local_snapshot(source)
                if not local:
                    raise SystemExit(
                        f"no resource files found under {source}/ (expected {_SYNC_DIRS})"
                    )
                response = client.get("/v1/sync/export")
                response.raise_for_status()
                diff = compute_sync_diff(parse_snapshot_zip(response.content), local)
                for path in diff.added:
                    print(f"+ {path} — new, a push will create it")
                for path in diff.changed:
                    print(f"~ {path} — changed, a push will update it")
                for path in diff.remote_only:
                    print(f"! {path} — only on the instance (a push never deletes)")
                if not diff.added and not diff.changed:
                    print(
                        "up to date — a push would change nothing"
                        f" ({len(diff.unchanged)} file(s) unchanged)"
                    )
                    return 0
                print(
                    f"a push would create {len(diff.added)} and update"
                    f" {len(diff.changed)} resource file(s)"
                )
                return 1

            # push
            source = Path(args.dir)
            snapshot = _local_snapshot(source)
            if not snapshot:
                raise SystemExit(f"no resource files found under {source}/ (expected {_SYNC_DIRS})")
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
                for name in sorted(snapshot):
                    archive.writestr(name, snapshot[name])
            body = {"data_base64": base64.b64encode(buffer.getvalue()).decode("ascii")}
            response = client.post("/v1/sync/import", json=body)
            response.raise_for_status()
            report = response.json()
            created = sum(len(names) for names in report.get("created", {}).values())
            updated = sum(len(names) for names in report.get("updated", {}).values())
            print(
                f"pushed {len(snapshot)} file(s): {created} created, {updated} updated — as drafts"
            )
            return 0
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {base_url}: {error}", file=sys.stderr)
        return 1


_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE
)
# Terminal run statuses: everything else is still in flight.
_TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


def _resolve_flow_id(client: "httpx.Client", flow_ref: str) -> str:
    """A UUID ref passes through; a name is resolved by paging `/v1/flows`. A key
    without `write:flows` scope gets a 403 on the listing — a `run:flow` key can
    still trigger by id, so tell the user to pass the id instead."""
    if _UUID_RE.match(flow_ref):
        return flow_ref
    names: list[str] = []
    matches: list[str] = []
    cursor: str | None = None
    while True:
        params: dict[str, str | int] = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        response = client.get("/v1/flows", params=params)
        if response.status_code == 403:
            raise SystemExit(
                f"this key can't list flows by name — pass the flow id instead of {flow_ref!r}"
            )
        response.raise_for_status()
        body = response.json()
        for item in body.get("items", []):
            names.append(item["name"])
            if item["name"] == flow_ref:
                matches.append(item["id"])
        cursor = body.get("next_cursor")
        if not cursor:
            break
    if not matches:
        known = ", ".join(sorted(names)[:20]) or "none"
        raise SystemExit(f"no flow named {flow_ref!r} on the instance — known flows: {known}")
    if len(matches) > 1:
        raise SystemExit(
            f"{flow_ref!r} matches several flows: {', '.join(matches)} — pass one flow id"
        )
    return matches[0]


def _error_message(error: object) -> str | None:
    """A run's `error` field is a dict or null — surface its message, falling
    back to the whole dict rather than dumping raw JSON blindly."""
    if not error:
        return None
    if isinstance(error, dict):
        message = error.get("message")
        return str(message) if message else str(error)
    return str(error)


def _run_duration(run: dict[str, Any], wall_start: float) -> float:
    from datetime import datetime

    created, completed = run.get("created_at"), run.get("completed_at")
    if created and completed:
        try:
            return (
                datetime.fromisoformat(completed) - datetime.fromisoformat(created)
            ).total_seconds()
        except ValueError:
            pass
    return time.monotonic() - wall_start


def _report_terminal_run(run: dict[str, Any], wall_start: float) -> int:
    import sys

    status = run["status"]
    print(f"run {run['id']} {status} in {_run_duration(run, wall_start):.1f}s")
    if status != "succeeded":
        message = _error_message(run.get("error"))
        if message:
            print(f"  {message}", file=sys.stderr)
    return 0 if status == "succeeded" else 1


def _render_event(name: str, data: "dict[str, Any]") -> str | None:
    """Render one SSE run event as a terminal line for `run --watch`
    (think/act/observe + per-step token/cost). Returns None for events not shown
    on the CLI (live token deltas, cumulative usage rollups)."""
    if name == "step_start":
        node = data.get("node_id") or data.get("node_type") or "?"
        return f"→ step {node} [{data.get('node_type', '?')}]"
    if name == "think":
        # The lead's own text (its reply included), which the CLI otherwise
        # never shows: it drops the token deltas that carry it live.
        verb = "said" if data.get("said") else "think"
        return f"  {verb}: {data.get('summary', '')}"
    if name == "act":
        verb = "delegate" if data.get("act_type") == "delegate" else "tool"
        return f"  act: {verb} → {data.get('target', '')}"
    if name == "observe":
        return f"  observe: {data.get('summary', '')}"
    if name == "step_complete":
        step = str(data.get("step_id", "?"))[:8]
        return (
            f"  done {step} {data.get('status', '')} — "
            f"{data.get('tokens_in', 0)}+{data.get('tokens_out', 0)} tok, "
            f"${float(data.get('cost_usd', 0)):.4f}, {data.get('duration_ms', 0)}ms"
        )
    if name == "awaiting_human":
        return f"⏸ awaiting {data.get('kind', '')}: {data.get('prompt', '')}"
    if name == "guardrail":
        return f"! guardrail {data.get('rule', '')}: {data.get('action', '')}"
    if name == "run_complete":
        return (
            f"● run {data.get('status', '')} — "
            f"${float(data.get('total_cost_usd', 0)):.4f}, {data.get('duration_ms', 0)}ms"
        )
    if name == "run_failed":
        return f"● run failed [{data.get('error_code', '')}]: {data.get('message', '')}"
    return None


def _iter_sse_events(lines: "Iterable[str]") -> "Iterator[tuple[str, str]]":
    """Parse an SSE byte/line stream into (event-name, data) pairs. `event:`
    defaults to `message`; a blank line dispatches; `data:` lines join on `\\n`."""
    event = "message"
    data_parts: list[str] = []
    for raw in lines:
        line = raw.rstrip("\n").rstrip("\r")
        if line == "":
            if data_parts:
                yield event, "\n".join(data_parts)
            event, data_parts = "message", []
            continue
        if line.startswith(":"):
            continue  # SSE comment / heartbeat
        field, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if field == "event":
            event = value.strip()
        elif field == "data":
            data_parts.append(value)
    if data_parts:
        yield event, "\n".join(data_parts)


def _watch_run(client: "httpx.Client", run_id: str) -> int:
    """Stream a run's lifecycle events (`/v1/runs/{id}/stream`, token deltas
    off) and render them until the terminal frame. Exit 0 iff the run succeeded."""
    import json

    with client.stream("GET", f"/v1/runs/{run_id}/stream", params={"tokens": "false"}) as response:
        response.raise_for_status()
        for name, payload in _iter_sse_events(response.iter_lines()):
            if name in ("message", "token"):
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            line = _render_event(name, data)
            if line:
                print(line)
            if name == "run_complete":
                return 0 if data.get("status") == "succeeded" else 1
            if name == "run_failed":
                return 1
    return 0


def _run_remote_flow(
    client: "httpx.Client",
    flow_ref: str,
    *,
    timeout_s: float,
    no_wait: bool,
    watch: bool = False,
    trigger_input: "dict[str, Any] | None" = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Trigger a flow on the logged-in instance and (unless `no_wait`) poll it to
    a terminal status. HTTP 200 = the server already waited its sync window and
    the run is terminal; HTTP 202 = still running, so we poll `/v1/runs/{id}`."""
    wall_start = time.monotonic()
    flow_id = _resolve_flow_id(client, flow_ref)
    # No body at all when there is no payload: the endpoint's body is optional,
    # and posting `{"input": null}` would differ from the historical call shape
    # for no gain.
    body = {"input": trigger_input} if trigger_input is not None else None
    response = client.post(f"/v1/flows/{flow_id}/run", json=body)
    response.raise_for_status()
    run = response.json()["run"]
    run_id = run["id"]
    print(f"run {run_id} started")
    if watch:
        # stream the event feed instead of polling; the stream replays from
        # the start, so a run already terminal (HTTP 200) still renders in full.
        return _watch_run(client, run_id)
    if no_wait:
        print(f"run {run_id} {run['status']} — triggered, not waiting")
        return 0
    if response.status_code == 200:
        return _report_terminal_run(run, wall_start)
    deadline = time.monotonic() + timeout_s
    while run["status"] not in _TERMINAL_STATUSES:
        if time.monotonic() >= deadline:
            print(
                f"run {run_id} {run['status']} — still running on the instance"
                f" after {timeout_s:.0f}s (check it later with the run id)"
            )
            return 1
        sleep(2)
        poll = client.get(f"/v1/runs/{run_id}")
        poll.raise_for_status()
        run = poll.json()
    return _report_terminal_run(run, wall_start)


def _run(args: "argparse.Namespace") -> int:
    """`tamtree run <flow>`: a local flow-definition JSON file runs on an
    ephemeral in-process worker; anything else is treated as a flow
    id/name on the logged-in instance and triggered over `/v1`."""
    import sys

    import httpx

    from tamtree_server import contexts

    trigger_input = _parse_trigger_input(getattr(args, "input", None))
    if Path(args.flow).is_file():
        return _run_flow_file(args.flow, trigger_input=trigger_input)

    ctx = contexts.resolve(getattr(args, "context", None))
    base_url, api_key = ctx.url, ctx.api_key
    headers = {"Authorization": f"Bearer {api_key}"}
    # The POST can legitimately block while the server waits its sync window.
    timeout = httpx.Timeout(10.0, read=120.0)
    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=timeout) as client:
            return _run_remote_flow(
                client,
                args.flow,
                timeout_s=args.timeout,
                no_wait=args.no_wait,
                watch=args.watch,
                trigger_input=trigger_input,
            )
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {base_url}: {error}", file=sys.stderr)
        return 1


def _chat_default_ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def _chat_hil_reply(event: "dict[str, Any]", ask: "Callable[[str], str]") -> "dict[str, Any]":
    """Turn an `awaiting_human` event into the `POST …/message` body: an approval
    gate maps `approve` / `reject <reason>` / `respond <text>` to a decision;
    an input request just carries the user's text."""
    prompt = event.get("prompt", "")
    if event.get("kind") == "approval":
        reply = ask(f"[approval] {prompt}\n  approve / reject <reason> / respond <text>: ").strip()
        verb, _, rest = reply.partition(" ")
        verb = verb.lower()
        if verb in ("approve", "reject", "respond"):
            return {"decision": verb, "content": rest.strip()}
        return {"decision": "respond", "content": reply}  # anything else → a plain reply
    return {"content": ask(f"{prompt}: ")}


def _chat_stream_turn(
    client: "httpx.Client", conversation_id: str, run_id: str, ask: "Callable[[str], str]"
) -> int:
    """Stream one assistant turn: accumulate token deltas into the reply, and when
    the run parks on `awaiting_human`, prompt inline and POST the decision to the
    same conversation (the parked run resumes on this same stream). Returns the
    turn's exit code once the run reaches a terminal frame."""
    import json
    import sys

    buffer: list[str] = []

    def _flush() -> None:
        if buffer:
            print(f"assistant: {''.join(buffer)}")
            buffer.clear()

    with client.stream("GET", f"/v1/runs/{run_id}/stream") as response:
        response.raise_for_status()
        for name, payload in _iter_sse_events(response.iter_lines()):
            if name == "message":
                continue
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue
            if name == "token":
                buffer.append(str(data.get("delta", "")))
            elif name == "awaiting_human":
                _flush()
                reply = _chat_hil_reply(data, ask)
                resp = client.post(f"/v1/conversations/{conversation_id}/message", json=reply)
                resp.raise_for_status()
            elif name == "run_complete":
                _flush()
                return 0 if data.get("status") == "succeeded" else 1
            elif name == "run_failed":
                _flush()
                print(f"run failed: {data.get('message', '')}", file=sys.stderr)
                return 1
    _flush()
    return 0


def _chat_loop(client: "httpx.Client", flow_ref: str, ask: "Callable[[str], str]") -> int:
    """The `tamtree chat` REPL core (client + input injected for tests): open a
    conversation on a crew flow, then for each user line post a message and stream
    the assistant's turn until a blank line / EOF ends the session."""
    import httpx

    flow_id = _resolve_flow_id(client, flow_ref)
    try:
        created = client.post("/v1/conversations", json={"flow_id": flow_id})
        created.raise_for_status()
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    conversation_id = created.json()["id"]
    print(
        f"chatting with {flow_ref} (conversation {conversation_id}); blank line or Ctrl-D to exit"
    )
    while True:
        try:
            user = ask("you: ")
        except KeyboardInterrupt:
            break
        if not user.strip():
            break
        try:
            accepted = client.post(
                f"/v1/conversations/{conversation_id}/message", json={"content": user}
            )
            accepted.raise_for_status()
        except httpx.HTTPStatusError as error:
            _report_http_error(error)
            continue
        _chat_stream_turn(client, conversation_id, accepted.json()["run_id"], ask)
    print("chat ended")
    return 0


def _chat(args: "argparse.Namespace") -> int:
    """`tamtree chat <flow>`: a terminal conversational harness for a
    crew flow in a context workspace — SSE in, messages out, with approval
    gates answered inline. The cheap precursor to the Playground."""
    import sys

    import httpx

    from tamtree_server import contexts

    ctx = contexts.resolve(args.context)
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    timeout = httpx.Timeout(10.0, read=300.0)
    try:
        with httpx.Client(base_url=ctx.url, headers=headers, timeout=timeout) as client:
            return _chat_loop(client, args.flow, _chat_default_ask)
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
        return 1


# -- eval run --------------------------------------------------------

_EVAL_TERMINAL = frozenset({"succeeded", "failed"})


def _resolve_suite_id(client: "httpx.Client", suite_ref: str) -> str:
    """A UUID passes through; a name is resolved by listing `/v1/eval-suites`.
    A key without `read:runs` gets a 403 — tell the user to pass the id."""
    if _UUID_RE.match(suite_ref):
        return suite_ref
    response = client.get("/v1/eval-suites")
    if response.status_code == 403:
        raise SystemExit(
            f"this key can't list eval suites by name — pass the suite id instead of {suite_ref!r}"
        )
    response.raise_for_status()
    items = response.json().get("items", [])
    matches = [item["id"] for item in items if item["name"] == suite_ref]
    if not matches:
        known = ", ".join(sorted(item["name"] for item in items)[:20]) or "none"
        raise SystemExit(f"no eval suite named {suite_ref!r} — known suites: {known}")
    if len(matches) > 1:
        raise SystemExit(f"{suite_ref!r} matches several suites: {', '.join(matches)} — pass an id")
    return str(matches[0])


def _eval_gate_report(
    eval_run: "dict[str, Any]",
    *,
    suite_id: str,
    flow_id: str,
    min_score: float,
    as_json: bool,
) -> int:
    """Render an eval run's verdict and return the process exit code: 0 iff the
    run succeeded and its weighted score met `min_score` (the CI gate). With
    `--json`, emit a stable machine-readable envelope instead of prose."""
    import json
    import sys

    status = eval_run.get("status")
    score = eval_run.get("score")
    passed = status == "succeeded" and score is not None and float(score) >= min_score
    if as_json:
        print(
            json.dumps(
                {
                    "suite_id": suite_id,
                    "flow_id": flow_id,
                    "eval_run_id": eval_run.get("id"),
                    "status": status,
                    "score": score,
                    "min_score": min_score,
                    "passed": passed,
                    "error": eval_run.get("error"),
                    "results": eval_run.get("results", []),
                },
                indent=2,
            )
        )
        return 0 if passed else 1
    if status == "succeeded":
        verdict = "PASS" if passed else "FAIL"
        shown = float(score) if score is not None else 0.0
        print(f"eval {eval_run.get('id')} {verdict} — score {shown:.3f} (gate {min_score:.3f})")
        results = eval_run.get("results") or []
        failed = [r for r in results if isinstance(r, dict) and not r.get("passed", True)]
        for r in failed:
            print(f"  ✗ case {r.get('case_id', r.get('name', '?'))}", file=sys.stderr)
    else:
        print(f"eval {eval_run.get('id')} {status}", file=sys.stderr)
        if eval_run.get("error"):
            print(f"  {eval_run['error']}", file=sys.stderr)
    return 0 if passed else 1


def _eval_run_core(
    client: "httpx.Client",
    suite_ref: str,
    flow_ref: str,
    *,
    min_score: float,
    as_json: bool,
    timeout_s: float,
    sleep: "Callable[[float], None]" = time.sleep,
) -> int:
    """Trigger a suite against a flow, poll to a terminal verdict, apply the
    `min_score` gate. Factored from `_eval_run` so tests drive it over a
    MockTransport with an injected `sleep`."""
    suite_id = _resolve_suite_id(client, suite_ref)
    flow_id = _resolve_flow_id(client, flow_ref)
    response = client.post(f"/v1/eval-suites/{suite_id}/run", json={"flow_id": flow_id})
    response.raise_for_status()
    eval_run = response.json()
    eval_run_id = eval_run["id"]
    if not as_json:
        print(f"eval run {eval_run_id} started")
    deadline = time.monotonic() + timeout_s
    while eval_run.get("status") not in _EVAL_TERMINAL:
        if time.monotonic() >= deadline:
            print(
                f"eval run {eval_run_id} {eval_run.get('status')} — still running after"
                f" {timeout_s:.0f}s",
                file=__import__("sys").stderr,
            )
            return 1
        sleep(2)
        poll = client.get(f"/v1/eval-suites/{suite_id}/runs/{eval_run_id}")
        poll.raise_for_status()
        eval_run = poll.json()
    return _eval_gate_report(
        eval_run, suite_id=suite_id, flow_id=flow_id, min_score=min_score, as_json=as_json
    )


def _eval_run(args: "argparse.Namespace") -> int:
    """`tamtree eval run <suite> --flow <flow>`: run an eval suite
    headless against a context and gate on the weighted score (`--min-score`,
    default 1.0). `--json` prints a machine-readable verdict; the exit code is
    the CI primitive — nonzero when the gate fails."""
    import sys

    import httpx

    from tamtree_server import contexts

    ctx = contexts.resolve(args.context)
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    timeout = httpx.Timeout(10.0, read=120.0)
    try:
        with httpx.Client(base_url=ctx.url, headers=headers, timeout=timeout) as client:
            return _eval_run_core(
                client,
                args.suite,
                args.flow,
                min_score=args.min_score,
                as_json=args.json,
                timeout_s=args.timeout,
            )
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
        return 1


# -- replay ----------------------------------------------------------


def _replay(args: "argparse.Namespace") -> int:
    """`tamtree replay <run> --from <step>`: re-run an existing run
    from one node, feeding the original run's recorded upstream outputs as pinned
    inputs so the downstream re-executes without redoing the work before it — the
    fast fix-and-rerun loop for a failed node. `--watch` streams the feed."""
    import sys

    import httpx

    from tamtree_server import contexts

    ctx = contexts.resolve(args.context)
    headers = {"Authorization": f"Bearer {ctx.api_key}"}
    timeout = httpx.Timeout(10.0, read=120.0)
    try:
        with httpx.Client(base_url=ctx.url, headers=headers, timeout=timeout) as client:
            wall_start = time.monotonic()
            response = client.post(
                f"/v1/runs/{args.run}/replay", json={"from_step": args.from_step}
            )
            response.raise_for_status()
            run = response.json()["run"]
            run_id = run["id"]
            print(f"replay run {run_id} started from step {args.from_step!r}")
            if args.watch:
                return _watch_run(client, run_id)
            deadline = time.monotonic() + args.timeout
            while run["status"] not in _TERMINAL_STATUSES:
                if time.monotonic() >= deadline:
                    print(f"replay run {run_id} {run['status']} — still running", file=sys.stderr)
                    return 1
                time.sleep(2)
                poll = client.get(f"/v1/runs/{run_id}")
                poll.raise_for_status()
                run = poll.json()
            return _report_terminal_run(run, wall_start)
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
        return 1


_MANIFEST_SKIP_SEGMENTS = frozenset({".venv", "site-packages", "build", "dist", "__pycache__"})


def _find_and_validate_manifest(path: Path) -> "PluginManifest":
    """Locate the plugin's `tamtree-plugin.toml` under `path` (shallowest match,
    skipping venv/build trees) and validate it against the schema."""
    from tamtree_plugin_sdk.plugin_manifest import PluginManifest

    candidates = [
        candidate
        for candidate in sorted(path.rglob("tamtree-plugin.toml"))
        if not _MANIFEST_SKIP_SEGMENTS & set(candidate.parts)
    ]
    if not candidates:
        raise FileNotFoundError(f"no tamtree-plugin.toml found under {path}")
    manifest_path = min(candidates, key=lambda candidate: len(candidate.parts))
    text = manifest_path.read_text(encoding="utf-8")
    return PluginManifest.from_toml(text, source=str(manifest_path))


def _run_pytest(tests_dir: Path, cwd: Path, env: dict[str, str]) -> int:
    """Run pytest as a subprocess so the plugin's own pytest config (rootdir,
    asyncio_mode) applies and the run is isolated from the tamtree process."""
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(tests_dir), "-q"], cwd=str(cwd), env=env
    )
    return result.returncode


def _new(args: "argparse.Namespace") -> int:
    """`tamtree new tool --mcp <name>` / `new crew --python <name>`
    / `new plugin|extension --family <family>`: scaffold a
    project. Refuses to overwrite an existing non-empty directory. Exit 2 = bad
    name, unsupported kind flag, wrong tier for the family, or occupied
    target."""
    import functools
    import sys

    from tamtree_server.scaffold import (
        ScaffoldError,
        render_mcp_tool_scaffold,
        render_python_crew_scaffold,
    )
    from tamtree_server.scaffold_extension import (
        render_declarative_extension_scaffold,
        render_plugin_scaffold,
    )

    render: Callable[[str], dict[str, str]]
    if args.new_command == "tool":
        if not args.mcp:
            print("tamtree new tool: pass --mcp (the only tool kind today)", file=sys.stderr)
            return 2
        render, kind, hint = render_mcp_tool_scaffold, "MCP tool", "uv sync && uv run pytest"
    elif args.new_command == "crew":
        if not args.python:
            print("tamtree new crew: pass --python (the only crew kind today)", file=sys.stderr)
            return 2
        render, kind, hint = render_python_crew_scaffold, "crew", "uv sync && tamtree compile"
    elif args.new_command == "plugin":
        render = functools.partial(render_plugin_scaffold, family=args.family)
        kind, hint = f"{args.family} plugin", "uv sync && tamtree plugin test ."
    else:  # extension
        if not args.declarative:
            print(
                "tamtree new extension: pass --declarative (the code tier is `tamtree new plugin`)",
                file=sys.stderr,
            )
            return 2
        render = functools.partial(render_declarative_extension_scaffold, family=args.family)
        kind, hint = f"declarative {args.family} extension", "tamtree template validate ."

    try:
        files = render(args.name)
    except ScaffoldError as exc:
        print(f"cannot scaffold: {exc}", file=sys.stderr)
        return 2

    root = Path(args.dir or args.name).resolve()
    if root.exists() and any(root.iterdir()):
        print(f"cannot scaffold: {root} exists and is not empty", file=sys.stderr)
        return 2
    for rel, content in sorted(files.items()):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
    print(f"scaffolded {kind} {args.name!r} in {root}")
    print(f"next: cd {root.name} && {hint}")
    return 0


def _compile(args: "argparse.Namespace") -> int:
    """`tamtree compile [path]`: compile a code project's flows to
    `dist/`. Runs the authoring compiler in a **subprocess** — `tamtree_server`
    must not import `tamtree_authoring` (import-linter Rule 6: no service depends
    on author code), so compilation crosses a process boundary. The only artifact
    that outlives the subprocess is the static YAML it writes under `dist/`."""
    import subprocess
    import sys

    root = Path(args.path).resolve()
    result = subprocess.run(
        [sys.executable, "-m", "tamtree_authoring", "compile", str(root)],
        check=False,
    )
    return result.returncode


def _collect_flow_files(root: "Path") -> list["Path"]:
    """Resolve the validate target to the compiled flow YAML files to check:
    a single file passes through; a code project validates its committed
    `dist/flows/*.yaml`; a plain Git-sync tree validates `flows/*.yaml`."""
    if root.is_file():
        return [root]
    for candidate in (root / "dist" / "flows", root / "flows"):
        if candidate.is_dir():
            return sorted(candidate.glob("*.yaml"))
    return []


def _resolve_target_key(base_url: str) -> str:
    """The API key for `validate --against <url>` (stub — to be replaced with
    named contexts): `$TAMTREE_API_KEY`, else the `tamtree login` key stored for
    exactly that URL. A key for a *different* instance is never reused silently."""
    import json

    env = os.environ.get("TAMTREE_API_KEY")
    if env:
        return env
    config_path = _sync_config_path()
    if config_path.exists():
        config = json.loads(config_path.read_text())
        if str(config.get("base_url", "")).rstrip("/") == base_url:
            return str(config["api_key"])
    raise SystemExit(
        f"no API key for {base_url} — run `tamtree login {base_url}` first or set $TAMTREE_API_KEY"
    )


def _diagnose_flow(
    name: str, doc: object, target_api_version: str, target_versions: dict[str, int]
) -> list[str]:
    """Per-flow validate diagnostics: the envelope's `apiVersion` must be one the
    target speaks, and every node's `type` must exist on the target at a manifest
    version >= its pin (manifests are append-only within a major, so a newer target
    still runs an older pin — but never the reverse)."""
    if not isinstance(doc, dict):
        return [f"{name}: not a resource document (expected apiVersion/kind/metadata/spec)"]
    issues: list[str] = []
    api_version = doc.get("apiVersion")
    if api_version != target_api_version:
        issues.append(
            f"{name}: apiVersion {api_version!r} — the target speaks {target_api_version!r}"
        )
    spec = doc.get("spec")
    nodes = spec.get("nodes", []) if isinstance(spec, dict) else []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_type = node.get("type")
        node_id = node.get("id", "?")
        pin = node.get("type_version", 1)
        if node_type not in target_versions:
            issues.append(
                f"{name}: node {node_id!r} type {node_type!r} is not installed on the target"
            )
        elif target_versions[node_type] < pin:
            issues.append(
                f"{name}: node {node_id!r} ({node_type}) pinned at v{pin} "
                f"but the target has only v{target_versions[node_type]}"
            )
    return issues


def _validate(args: "argparse.Namespace") -> int:
    """`tamtree validate --against <url>`: check a compiled flow's node
    `type_version` pins and `apiVersion` against a target instance's registry
    before a push, reporting per-node diagnostics. Reads only the static compiled
    YAML — never the author's Python — so it needs no `tamtree_authoring` import."""
    import sys

    import httpx
    import yaml

    root = Path(args.path)
    files = _collect_flow_files(root)
    if not files:
        raise SystemExit(f"nothing to validate at {root} — compile first with `tamtree compile`?")

    if getattr(args, "context", None):
        from tamtree_server import contexts

        ctx = contexts.resolve(args.context)
        base_url, target_key = ctx.url, ctx.api_key
    elif args.against:
        base_url = args.against.rstrip("/")
        target_key = _resolve_target_key(base_url)
    else:
        raise SystemExit("provide a target: --context <name> or --against <url>")
    headers = {"Authorization": f"Bearer {target_key}"}
    try:
        with httpx.Client(base_url=base_url, headers=headers, timeout=30.0) as client:
            response = client.get("/v1/node-types")
            response.raise_for_status()
            catalog = response.json()
    except httpx.HTTPStatusError as error:
        return _report_http_error(error)
    except httpx.HTTPError as error:
        print(f"error: could not reach {base_url}: {error}", file=sys.stderr)
        return 1

    target_api_version = str(catalog["api_version"])
    target_versions = {str(item["type"]): int(item["version"]) for item in catalog["items"]}

    diagnostics: list[str] = []
    for path in files:
        doc = yaml.safe_load(path.read_text())
        diagnostics.extend(_diagnose_flow(path.name, doc, target_api_version, target_versions))

    if not diagnostics:
        print(
            f"validated {len(files)} flow(s) against {base_url} — "
            "every node pin resolves and apiVersion matches"
        )
        return 0
    for issue in diagnostics:
        print(issue, file=sys.stderr)
    print(
        f"\n{len(diagnostics)} problem(s) — as pinned these flow(s) will not run on {base_url}",
        file=sys.stderr,
    )
    return 1


def _fetch_catalog(client: "httpx.Client") -> "tuple[str, dict[str, int]]":
    """The target's node registry as (apiVersion grammar, {type: version}) — the
    same `/v1/node-types` view `tamtree validate` uses, factored for `tamtree dev`."""
    response = client.get("/v1/node-types")
    response.raise_for_status()
    catalog = response.json()
    versions = {str(item["type"]): int(item["version"]) for item in catalog["items"]}
    return str(catalog["api_version"]), versions


def _dev_watch_root(source: "Path") -> "Path":
    """What `tamtree dev` watches and pushes: a code project's compiled `dist/`
    (where its flows land), else the Git-sync tree at its own root."""
    dist = source / "dist"
    return dist if (dist / "flows").is_dir() else source


def _dev_fingerprint(root: "Path") -> "dict[str, float]":
    """(relative path -> mtime) over the pushable resource files — the change
    signal the poll loop debounces on."""
    return {name: (root / name).stat().st_mtime for name in _local_snapshot(root)}


def _dev_sync_once(client: "httpx.Client", root: "Path") -> "tuple[int, list[str]]":
    """One dev pass: validate the tree's flows against the target, and push the
    whole tree as drafts only if they are clean. Returns (files pushed, errors);
    a non-empty error list means nothing was pushed."""
    import zipfile

    import yaml

    snapshot = _local_snapshot(root)
    if not snapshot:
        return 0, [f"no resource files under {root}/ (expected {_SYNC_DIRS})"]
    api_version, versions = _fetch_catalog(client)
    errors: list[str] = []
    for name, data in snapshot.items():
        if not (name.startswith("flows/") and name.endswith((".yaml", ".yml"))):
            continue
        try:
            doc = yaml.safe_load(data)
        except yaml.YAMLError as exc:
            errors.append(f"{name}: invalid YAML — {exc}")
            continue
        errors.extend(_diagnose_flow(name, doc, api_version, versions))
    if errors:
        return 0, errors
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(snapshot):
            archive.writestr(name, snapshot[name])
    body = {"data_base64": base64.b64encode(buffer.getvalue()).decode("ascii")}
    response = client.post("/v1/sync/import", json=body)
    response.raise_for_status()
    return len(snapshot), []


def _dev(args: "argparse.Namespace") -> int:
    """`tamtree dev [dir]`: the inner loop against a live workspace —
    watch a Git-sync tree (or a code project's `dist/`), and on every change
    validate the flows against the context and live-push them as drafts. Debounced
    by the poll interval; validation failures print the plain-language errors and
    keep watching (never a partial push). `--once` runs a single pass for CI."""
    import sys
    import time

    import httpx

    from tamtree_server import contexts

    ctx = contexts.resolve(args.context)
    root = _dev_watch_root(Path(args.dir))
    headers = {"Authorization": f"Bearer {ctx.api_key}"}

    def _sync(client: httpx.Client) -> bool:
        try:
            pushed, errors = _dev_sync_once(client, root)
        except httpx.HTTPStatusError as error:
            _report_http_error(error)
            return False
        except httpx.HTTPError as error:
            print(f"error: could not reach {ctx.url}: {error}", file=sys.stderr)
            return False
        if errors:
            for issue in errors:
                print(f"  ✗ {issue}", file=sys.stderr)
            print(f"{len(errors)} problem(s) — not pushed; still watching", file=sys.stderr)
            return False
        print(f"pushed {pushed} file(s) to context {ctx.name!r} as drafts")
        return True

    with httpx.Client(base_url=ctx.url, headers=headers, timeout=60.0) as client:
        if args.once:
            return 0 if _sync(client) else 1
        print(f"watching {root}/ → context {ctx.name!r} ({ctx.url}); Ctrl-C to stop")
        _sync(client)
        prev = _dev_fingerprint(root)
        try:
            while True:
                time.sleep(args.interval)
                current = _dev_fingerprint(root)
                if current != prev:
                    prev = current
                    _sync(client)
        except KeyboardInterrupt:
            print("\nstopped watching")
    return 0


def _extension_eject(args: "argparse.Namespace") -> int:
    """`tamtree extension eject`: a declarative extension, converted
    into the code-tier package `tamtree new` scaffolds — pre-filled, and one-way.

    Two sources for the spec, because a declarative extension legitimately lives
    in two places: `--file` reads the resource YAML a git-sync'd or packaged
    extension *is* on disk, and `--workspace` reads the row an installed one is
    in the database. Same renderer either way, so the two cannot produce
    different packages from the same spec.
    """
    import sys

    from tamtree_server.eject_extension import render_eject, spec_from_resource_file
    from tamtree_server.scaffold import ScaffoldError

    if bool(args.file) == bool(args.workspace):
        print(
            "tamtree extension eject: pass exactly one of --file <spec.yaml> or --workspace <id>",
            file=sys.stderr,
        )
        return 2

    try:
        if args.file:
            path = Path(args.file)
            if not path.is_file():
                print(f"cannot eject: no such file {path}", file=sys.stderr)
                return 2
            spec = spec_from_resource_file(path.read_text())
        else:
            spec = _installed_declarative_spec(args.workspace, args.family, args.name)
        files = render_eject(spec, family=args.family, name=args.name)
    except ScaffoldError as exc:
        print(f"cannot eject: {exc}", file=sys.stderr)
        return 2

    root = Path(args.out or args.name).resolve()
    if root.exists() and any(root.iterdir()):
        print(f"cannot eject: {root} exists and is not empty", file=sys.stderr)
        return 2
    for rel, content in sorted(files.items()):
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
    print(f"ejected {args.family} extension {args.name!r} to {root}")
    print("this conversion is one-way — see README.md before retiring the resource")
    print(f"next: cd {root.name} && uv sync && tamtree plugin test .")
    return 0


def _installed_declarative_spec(workspace_id: str, family: str, name: str) -> dict[str, Any]:
    """The stored spec for one installed declarative extension.

    Read through `declarative_extension_rows`, the same workspace-scoped query
    the inventory and the engine use — so `eject` cannot see a row a user could
    not, even running on the server's own host."""
    import asyncio

    from sqlalchemy.ext.asyncio import create_async_engine

    from tamtree_server.declarative_extensions import declarative_extension_rows
    from tamtree_server.scaffold import ScaffoldError
    from tamtree_server.scaffold_extension import family_group
    from tamtree_server.settings import Settings

    group = family_group(family)

    async def read() -> dict[str, Any]:
        engine = create_async_engine(Settings().runtime_database_url())
        try:
            rows = await declarative_extension_rows(engine, workspace_id, group)
        finally:
            await engine.dispose()
        spec = rows.get(name)
        if spec is None:
            raise ScaffoldError(
                f"no declarative {family} extension named {name!r} in workspace "
                f"{workspace_id} (installed: {sorted(rows) or 'none'})"
            )
        return spec

    return asyncio.run(read())


def _plugin(args: "argparse.Namespace") -> int:
    """`tamtree plugin test [path]`: validate the manifest, then
    run the plugin's contract tests with the plugin dir on PYTHONPATH so the
    package imports without an install. Exit 2 = invalid/missing manifest;
    otherwise pytest's exit code."""
    import sys

    from tamtree_plugin_sdk.plugin_manifest import PluginManifestError

    path = Path(args.path).resolve()
    try:
        manifest = _find_and_validate_manifest(path)
    except (PluginManifestError, FileNotFoundError) as exc:
        print(f"plugin manifest invalid: {exc}", file=sys.stderr)
        return 2
    print(
        f"manifest OK: {manifest.name} {manifest.version} (contracts sdk {manifest.contracts.sdk})"
    )
    tests_dir = path / "tests" if (path / "tests").is_dir() else path
    env = {**os.environ}
    env["PYTHONPATH"] = str(path) + os.pathsep + env.get("PYTHONPATH", "")
    print(f"running contract tests in {tests_dir} ...")
    return _run_pytest(tests_dir, path, env)


def _plugin_export_requirements(args: "argparse.Namespace") -> int:
    """`tamtree plugin export-requirements`: render the declared plugin
    set as the file the image build installs.

    The one source of truth is the `plugin_set` table; this file is its rendering
    and is never hand-edited. `--check` is the drift gate: it renders and
    compares without writing, so CI (or an operator about to build) finds out
    that the committed file disagrees with the declaration *before* shipping an
    image whose contents nobody declared.
    """
    import asyncio
    import sys

    from tamtree_server.db import create_engine
    from tamtree_server.plugin_set import read_declared_plugin_set, render_requirements_file
    from tamtree_server.settings import Settings

    settings = Settings()

    async def _render() -> str:
        # The owner URL: this is an operator command run beside the deployment,
        # like `db upgrade` and `keys rotate-root`, not a request-path read.
        engine = create_engine(settings.database_url)
        try:
            return render_requirements_file(await read_declared_plugin_set(engine))
        finally:
            await engine.dispose()

    rendered = asyncio.run(_render())
    if args.out is None:
        if args.check:
            print("tamtree plugin export-requirements: --check needs --out", file=sys.stderr)
            return 2
        sys.stdout.write(rendered)
        return 0

    target = Path(args.out)
    if args.check:
        current = target.read_text(encoding="utf-8") if target.is_file() else ""
        if current == rendered:
            print(f"{target}: matches the declared plugin set")
            return 0
        print(
            f"{target}: does not match the declared plugin set — it is generated,"
            " not hand-edited. Re-run without --check to regenerate it, then rebuild"
            " the image.",
            file=sys.stderr,
        )
        return 1
    target.write_text(rendered, encoding="utf-8")
    print(f"wrote {target}")
    return 0


def _plugin_rollout(args: "argparse.Namespace") -> int:
    """`tamtree plugin rollout`: has the declared plugin set actually
    reached the running processes?

    Reads the same two tables the admin API's rollout view does, over the
    database rather than over HTTP: this is the command a `make` target and a CD
    step call, and neither has a studio session to authenticate with. Exit 1
    while divergent, so `--wait` composes into a script that must not proceed.
    """
    import asyncio
    import time

    from tamtree_server.db import create_engine
    from tamtree_server.plugin_set import read_boot_reports, read_declared_plugin_set
    from tamtree_server.settings import Settings

    settings = Settings()

    async def _poll() -> bool:
        engine = create_engine(settings.database_url)
        deadline = time.monotonic() + (args.timeout if args.wait else 0.0)
        try:
            while True:
                declared = await read_declared_plugin_set(engine)
                reports = await read_boot_reports(engine)
                revision = "none" if declared.revision is None else str(declared.revision)
                print(f"declared: revision {revision}  hash {declared.set_hash[:12]}")
                if declared.requirements:
                    for line in declared.requirements:
                        print(f"  {line}")
                if not reports:
                    print("components: none have reported a boot yet")
                for report in reports:
                    converged = report.set_hash == declared.set_hash
                    mark = "converged" if converged else "DIVERGED"
                    print(
                        f"  {report.component:<10} {mark:<10} hash {report.set_hash[:12]}"
                        f"  booted {report.booted_at.isoformat(timespec='seconds')}"
                    )
                    if not converged and report.requirements != declared.requirements:
                        print(f"    running: {', '.join(report.requirements) or '(none)'}")
                # No reports is *not* converged: nothing has confirmed anything.
                done = bool(reports) and all(r.set_hash == declared.set_hash for r in reports)
                if done or time.monotonic() >= deadline:
                    return done
                await asyncio.sleep(args.interval)
        finally:
            await engine.dispose()

    converged = asyncio.run(_poll())
    print("rollout: converged" if converged else "rollout: NOT converged")
    return 0 if converged else 1


@dataclass
class _Service:
    """One supervised child in `tamtree all` — a label for logs and the
    `tamtree` sub-command argv the child runs."""

    label: str
    args: list[str]


class _Proc(Protocol):
    """The subset of `subprocess.Popen` the supervisor drives, so tests can
    substitute a fake handle without spawning real processes."""

    def poll(self) -> int | None: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...
    def wait(self, timeout: float | None = None) -> int: ...


def _all_services() -> list[_Service]:
    """The six services mapped onto the roles this CLI implements. The
    three worker services (orchestrator, engine-workers, ai-workers) run as one
    runs-namespace worker — the current worker registers workflows and
    activities together per queue — and batch-workers run as the
    tamtree-system worker (KB ingest, eval fan-out, scans, the online-eval
    schedule). `api` + `webhook` are the two ingress services. Splitting into
    the finer six-way decomposition is the `scale` profile / Helm shape."""
    from tamtree_engine import ALL_TASK_QUEUES, NAMESPACE_SYSTEM

    queues = ",".join(ALL_TASK_QUEUES)
    return [
        _Service("api", ["api", "--host", "0.0.0.0", "--port", "8000"]),
        _Service("webhook", ["webhook", "--host", "0.0.0.0", "--port", "8001"]),
        _Service("worker-runs", ["worker", "--queues", queues]),
        _Service("worker-system", ["worker", "--queues", queues, "--namespace", NAMESPACE_SYSTEM]),
    ]


def _spawn_service(service: _Service) -> "subprocess.Popen[bytes]":
    """Spawn one service as `python -m tamtree_server.cli <args>` on the same
    interpreter — role-via-command, interpreter-consistent in the image."""
    import subprocess
    import sys

    return subprocess.Popen([sys.executable, "-m", "tamtree_server.cli", *service.args])


class _Supervisor:
    """`tamtree all`: run the service set as child processes, restart a
    crashed child with capped exponential backoff, and exit non-zero if any
    child *flaps* (more than `max_restarts` restarts inside `flap_window`).
    SIGTERM/SIGINT tears every child down and exits 0."""

    def __init__(
        self,
        services: list[_Service],
        *,
        spawn: "Callable[[_Service], _Proc]" = _spawn_service,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        install_signals: bool = True,
        poll_interval: float = 0.5,
        flap_window: float = 60.0,
        max_restarts: int = 5,
        backoff_cap: float = 30.0,
        stop_grace: float = 10.0,
    ) -> None:
        self._services = services
        self._spawn = spawn
        self._monotonic = monotonic
        self._sleep = sleep
        self._install_signals = install_signals
        self._poll_interval = poll_interval
        self._flap_window = flap_window
        self._max_restarts = max_restarts
        self._backoff_cap = backoff_cap
        self._stop_grace = stop_grace
        self._procs: dict[str, _Proc | None] = {}
        self._restarts: dict[str, deque[float]] = {s.label: deque() for s in services}
        self._backoff: dict[str, float] = {s.label: 0.0 for s in services}
        self._next_restart: dict[str, float] = {s.label: 0.0 for s in services}
        self._stop = False

    def _request_stop(self, *_: object) -> None:
        self._stop = True

    def run(self) -> int:
        import sys

        if self._install_signals:
            import signal

            signal.signal(signal.SIGTERM, self._request_stop)
            signal.signal(signal.SIGINT, self._request_stop)
        for service in self._services:
            self._procs[service.label] = self._spawn(service)
            print(f"[tamtree all] started {service.label}", flush=True)
        while not self._stop:
            for service in self._services:
                if self._stop:
                    break
                if self._supervise(service):
                    print(
                        f"[tamtree all] {service.label} flapped"
                        f" (>{self._max_restarts} restarts in {self._flap_window:.0f}s) — exiting",
                        file=sys.stderr,
                        flush=True,
                    )
                    return self._shutdown(1)
            self._sleep(self._poll_interval)
        return self._shutdown(0)

    def _supervise(self, service: _Service) -> bool:
        """Poll one child; respawn it once its backoff elapses if it exited.
        Returns True when the child has flapped past the threshold."""
        now = self._monotonic()
        proc = self._procs.get(service.label)
        if proc is None:  # exited earlier, waiting out its backoff
            if now >= self._next_restart[service.label]:
                self._procs[service.label] = self._spawn(service)
                print(f"[tamtree all] restarted {service.label}", flush=True)
            return False
        code = proc.poll()
        if code is None:  # still running
            return False
        self._procs[service.label] = None
        restarts = self._restarts[service.label]
        restarts.append(now)
        while restarts and restarts[0] < now - self._flap_window:
            restarts.popleft()
        if len(restarts) > self._max_restarts:
            return True
        self._backoff[service.label] = min(
            self._backoff_cap, max(1.0, self._backoff[service.label] * 2)
        )
        self._next_restart[service.label] = now + self._backoff[service.label]
        print(
            f"[tamtree all] {service.label} exited (code {code});"
            f" restart in {self._backoff[service.label]:.0f}s",
            flush=True,
        )
        return False

    def _shutdown(self, code: int) -> int:
        import contextlib
        import subprocess

        for service in self._services:  # signal every live child first
            proc = self._procs.get(service.label)
            if proc is not None:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
        for service in self._services:  # then reap, force-killing stragglers
            proc = self._procs.get(service.label)
            if proc is None:
                continue
            try:
                proc.wait(timeout=self._stop_grace)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
        return code


def _run_all() -> int:
    return _Supervisor(_all_services()).run()


def build_parser() -> argparse.ArgumentParser:  # noqa: PLR0915
    """The whole `tamtree` argparse tree.

    Separate from `main` so it can be *inspected* rather than only executed:
    `scripts/gen_docs_reference.py` walks it to generate
    `https://docs.tamtree.io/reference/cli/`, which is what keeps the published CLI reference
    from drifting away from the parser. Tests can also parse argv without
    running a command."""
    parser = argparse.ArgumentParser(prog="tamtree")
    subparsers = parser.add_subparsers(dest="command", required=True)

    api = subparsers.add_parser("api", help="run the REST + SSE API")
    api.add_argument("--host", default="127.0.0.1")
    api.add_argument("--port", type=int, default=8000)
    api.add_argument("--reload", action="store_true")

    webhook = subparsers.add_parser("webhook", help="run the thin webhook trigger ingress")
    webhook.add_argument("--host", default="127.0.0.1")
    webhook.add_argument("--port", type=int, default=8001)
    webhook.add_argument("--reload", action="store_true")

    db = subparsers.add_parser("db", help="database operations")
    db_sub = db.add_subparsers(dest="db_command", required=True)
    db_upgrade = db_sub.add_parser("upgrade", help="apply Alembic migrations to head")
    db_upgrade.add_argument(
        "--core-only",
        action="store_true",
        help="skip the installed application extension's own migrations",
    )
    db_sub.add_parser(
        "provision-roles",
        help="give the non-owner runtime roles a LOGIN + password from the runtime URLs",
    )
    db_top = db_sub.add_parser(
        "top-queries",
        help="print the most expensive statements recorded by pg_stat_statements",
    )
    db_top.add_argument("--limit", type=int, default=20, help="how many statements to print")
    db_top.add_argument(
        "--order-by",
        choices=("total", "mean", "calls"),
        default="total",
        help="rank by total time, mean time or call count",
    )

    subparsers.add_parser(
        "all",
        help="supervisor: run api + webhook + runs/system workers as child processes",
    )

    code_executor = subparsers.add_parser(
        "code-executor",
        help="run the built-in code executor: the isolated service every code step runs in",
    )
    code_executor.add_argument(
        "--address",
        default=None,
        help="host:port to serve on (default: TAMTREE_CODE_EXECUTOR_ADDRESS or 0.0.0.0:50061)",
    )

    worker = subparsers.add_parser("worker", help="run a Temporal worker")
    worker.add_argument(
        "--queues",
        # Mirrors tamtree_engine.runtime.ALL_TASK_QUEUES — tq-crew must be
        # included or `CrewWorkflow` runs (chat, crew-as-node) never get a
        # poller and sit `queued` forever (browser-verify finding). The
        # same goes for tq-tool, where a step-mode crew's tools run.
        default="tq-default,tq-crew,tq-heavy,tq-io,tq-tool",
        help="comma-separated task queues to serve",
    )
    worker.add_argument("--namespace", default=None, help="Temporal namespace override")
    worker.add_argument(
        "--debug",
        action="store_true",
        help="attach a debugpy listener (dev-only; refused under TAMTREE_ENV=prod)",
    )

    run = subparsers.add_parser(
        "run", help="run a flow — a local definition file or on the instance"
    )
    run.add_argument(
        "flow",
        help="path to a flow definition JSON file, or a flow id/name on the logged-in instance",
    )
    run.add_argument(
        "--input",
        default=None,
        metavar="JSON",
        help=(
            "trigger payload as a JSON object, or @file.json — the fields the"
            ' flow\'s trigger node receives, e.g. \'{"topic": "sea otters"}\''
        ),
    )
    run.add_argument(
        "--timeout", type=float, default=600, help="seconds to wait for a remote run (default 600)"
    )
    run.add_argument("--no-wait", action="store_true", help="trigger and return without waiting")
    run.add_argument(
        "--watch",
        action="store_true",
        help="stream the run's think/act/observe events with per-step token/cost",
    )
    run.add_argument("--context", default=None, help="CLI context to target (else current)")

    seed = subparsers.add_parser("seed", help="install idempotent dev fixtures")
    seed.add_argument("--dev", action="store_true", required=True, help="confirm dev seeding")
    seed.add_argument("--ollama", action="store_true", help="also add a local Ollama profile")

    search = subparsers.add_parser("search", help="the global search index (search-box)")
    search_sub = search.add_subparsers(dest="search_command", required=True)
    search_reindex = search_sub.add_parser(
        "reindex", help="rebuild the search index from scratch for every workspace"
    )
    from tamtree_server.search_index import SEARCH_KINDS

    search_reindex.add_argument(
        "--kind", default=None, choices=sorted(SEARCH_KINDS), help="rebuild one kind only"
    )

    keys = subparsers.add_parser("keys", help="credential key rotation")
    keys_sub = keys.add_subparsers(dest="keys_command", required=True)
    keys_sub.add_parser("rotate-root", help="re-wrap all DEKs under the current root key")
    rotate_dek = keys_sub.add_parser("rotate-dek", help="rotate one workspace's DEK")
    rotate_dek.add_argument("--workspace", required=True, help="workspace id to rotate")

    app_runtime = subparsers.add_parser(
        "app-runtime",
        help="operator control of a workspace's App Runtime",
    )
    app_runtime_sub = app_runtime.add_subparsers(dest="app_runtime_command", required=True)
    ar_register = app_runtime_sub.add_parser(
        "register",
        help="point a workspace's runtime at a pod this control plane did not install",
    )
    ar_register.add_argument("--workspace", required=True, help="workspace id")
    ar_register.add_argument(
        "--endpoint",
        required=True,
        help="the agent's gRPC target, e.g. runtime.internal:8443 (no scheme)",
    )

    pricing = subparsers.add_parser("pricing", help="the model price book")
    pricing_sub = pricing.add_subparsers(dest="pricing_command", required=True)
    pricing_refresh = pricing_sub.add_parser(
        "refresh", help="write today's public catalog rates into model_pricing"
    )
    pricing_refresh.add_argument(
        "--days",
        type=int,
        default=90,
        help="how far back to look for models this deployment has called (default 90)",
    )

    errors = subparsers.add_parser("errors", help="operator lookup for captured run failures")
    errors_sub = errors.add_subparsers(dest="errors_command", required=True)
    errors_show = errors_sub.add_parser(
        "show", help="print the full capture an ERR- reference resolves to"
    )
    errors_show.add_argument("ref", help="the ERR- reference off the run banner or support ticket")
    errors_list = errors_sub.add_parser("list", help="triage: recent captures, newest first")
    errors_list.add_argument("--workspace", default=None, help="workspace id to scope to")
    errors_list.add_argument("--run", default=None, help="run id — one run's whole retry history")
    errors_list.add_argument(
        "--category",
        default=None,
        choices=["workflow", "resource", "platform", "transient"],
        help="taxonomy category (platform = ours to fix)",
    )
    errors_list.add_argument(
        "--since", default=None, help="window (2h, 7d, 30 = days) or an ISO timestamp"
    )
    errors_list.add_argument("--limit", type=int, default=20, help="rows to print (default 20)")

    template = subparsers.add_parser("template", help="template packages")
    template_sub = template.add_subparsers(dest="template_command", required=True)
    package = template_sub.add_parser("package", help="export a flow + closure as a template zip")
    package.add_argument("flow", help="flow id to export")
    package.add_argument("--workspace", required=True, help="workspace id the flow lives in")
    package.add_argument("-o", "--output", default=None, help="output zip path")
    package.add_argument(
        "--version",
        default="published",
        help="which version to export: published (default; falls back to the draft"
        " with a warning when never published), draft, or a version number",
    )
    package.add_argument(
        "--include-evals",
        action="store_true",
        help="carry the evaluation suites that gate the flow, with their cases"
        " (they can hold real data — secret-scanned like the rest)",
    )
    template_validate = template_sub.add_parser(
        "validate",
        help="check a package offline — every gate import runs, without a database",
    )
    template_validate.add_argument(
        "package",
        nargs="?",
        default=None,
        help="path to a template zip or unpacked directory",
    )
    template_validate.add_argument(
        "--gallery",
        action="store_true",
        help="validate every bundled example instead — which templates the"
        " gallery is silently skipping, and why",
    )
    install = template_sub.add_parser("install", help="install a template package as drafts")
    install.add_argument("package", help="path to a template zip or unpacked directory")
    install.add_argument("--workspace", required=True, help="workspace id to install into")
    install.add_argument(
        "--credential",
        action="append",
        default=[],
        metavar="SLOT=CREDENTIAL_ID",
        help="bind a credential slot (repeatable)",
    )
    install.add_argument(
        "--model",
        action="append",
        default=[],
        metavar="SLOT=MODEL_PROFILE_ID",
        help="bind a model slot (repeatable)",
    )
    install.add_argument(
        "--update",
        action="store_true",
        help="promote: write a new draft onto the flow an earlier install of this"
        " workflow created (matched by provenance, then name) instead of adding a copy",
    )
    install.add_argument(
        "--accept-grants",
        action="store_true",
        help=(
            "confirm what the package will be able to do (external endpoints, "
            "credentials, extensions it adds). Required only when there is "
            "something to confirm"
        ),
    )

    app_p = subparsers.add_parser("app", help="deployable Apps: publish code the App node runs")
    app_sub = app_p.add_subparsers(dest="app_command", required=True)

    app_ls = app_sub.add_parser("ls", help="list this workspace's Apps")
    app_ls.add_argument("--context", help="CLI context to use (default: current)")

    app_create = app_sub.add_parser("create", help="register a deployable unit (admin)")
    app_create.add_argument("slug", help="url-safe name, unique in the workspace")
    app_create.add_argument("--name", help="display name (default: the slug)")
    app_create.add_argument("--language", default="python", choices=("python", "javascript"))
    app_create.add_argument("--description")
    app_create.add_argument("--context", help="CLI context to use (default: current)")

    app_publish = app_sub.add_parser("publish", help="publish a directory as an immutable version")
    app_publish.add_argument("app", help="app id")
    app_publish.add_argument("directory", help="the App's source tree (main.py at its root)")
    app_publish.add_argument(
        "--entrypoint",
        action="append",
        help=(
            "a top-level function in main.py an App node may call; repeatable. "
            "Overrides tamtree.yaml, which is also where packages are declared"
        ),
    )
    app_publish.add_argument("--label", help="a human note on this version")
    app_publish.add_argument(
        "--wait", action="store_true", help="poll until the build is ready or failed"
    )
    app_publish.add_argument(
        "--timeout", type=float, default=300.0, help="seconds to wait with --wait (default 300)"
    )
    app_publish.add_argument("--context", help="CLI context to use (default: current)")

    app_run = app_sub.add_parser(
        "run", help="run this App on this machine, the way the App pod would"
    )
    app_run.add_argument("directory", help="the App's source tree (main.py at its root)")
    app_run.add_argument(
        "--entrypoint",
        help=(
            "the function to call. Optional when tamtree.yaml declares exactly one; "
            "a name it does not declare is refused here as it would be on the pod"
        ),
    )
    app_run.add_argument(
        "--items",
        help=(
            'the step\'s items as a JSON array of {"json": ...} envelopes, '
            "inline or @file (default: one empty item)"
        ),
    )
    app_run.add_argument(
        "--item",
        action="append",
        help="one item's payload as a JSON object, wrapped in an envelope for you; repeatable",
    )
    app_run.add_argument("--inputs", help="the step's inputs as a JSON object, inline or @file")
    app_run.add_argument(
        "--variables", help="the run's variables as a JSON object, inline or @file"
    )
    app_run.add_argument(
        "--site-packages",
        help=(
            "a directory holding this App's dependencies. A local run installs none — "
            "point this at a virtualenv's site-packages, or publish and let the build lock them"
        ),
    )
    app_run.add_argument(
        "--no-network",
        action="store_true",
        help="run with egress off. A local run is not bounded by the workspace's allowlist",
    )
    app_run.add_argument(
        "--timeout", type=float, help="seconds before the step is killed (default: the manifest's)"
    )

    app_versions = app_sub.add_parser("versions", help="list an App's published versions")
    app_versions.add_argument("app", help="app id")
    app_versions.add_argument("--context", help="CLI context to use (default: current)")

    login = subparsers.add_parser("login", help="store an instance URL + API key as a context")
    login.add_argument("url", help="base URL of the Tamtree instance, e.g. https://tamtree.example")
    login.add_argument("--key", default=None, help="API key (else $TAMTREE_API_KEY or prompt)")
    login.add_argument(
        "--context", default=None, help="context name to store under (default: 'default')"
    )
    login.add_argument("--workspace", default=None, help="default workspace for this context")
    use_p = subparsers.add_parser("use", help="switch the current CLI context")
    use_p.add_argument("name", help="context name to make current")
    context_p = subparsers.add_parser("context", help="manage CLI contexts")
    context_sub = context_p.add_subparsers(dest="context_command", required=True)
    context_sub.add_parser("ls", help="list contexts (current marked with *)")
    pull = subparsers.add_parser("pull", help="fetch the workspace's config as YAML")
    pull.add_argument("--dir", default="tamtree-workspace", help="target directory")
    pull.add_argument("--context", default=None, help="CLI context to target (else current)")
    push = subparsers.add_parser("push", help="upsert local YAML into the workspace as drafts")
    push.add_argument("--dir", default="tamtree-workspace", help="source directory")
    push.add_argument("--context", default=None, help="CLI context to target (else current)")
    diff = subparsers.add_parser("diff", help="show what a push would change on the instance")
    diff.add_argument("--dir", default="tamtree-workspace", help="source directory")
    diff.add_argument("--context", default=None, help="CLI context to target (else current)")

    new = subparsers.add_parser("new", help="scaffold a project")
    new_sub = new.add_subparsers(dest="new_command", required=True)
    new_tool = new_sub.add_parser("tool", help="scaffold a custom-tool project")
    new_tool.add_argument("name", help="project/distribution name, e.g. 'orders-mcp'")
    new_tool.add_argument(
        "--mcp", action="store_true", help="render an MCP-server project (the Cloud tool path)"
    )
    new_tool.add_argument("--dir", default=None, help="target directory (default: ./<name>)")
    new_crew = new_sub.add_parser("crew", help="scaffold a code-first crew project")
    new_crew.add_argument("name", help="project/distribution name, e.g. 'support-crew'")
    new_crew.add_argument(
        "--python", action="store_true", help="render a Python authoring project (the only kind)"
    )
    new_crew.add_argument("--dir", default=None, help="target directory (default: ./<name>)")
    # The two extension tiers. Which families accept which tier comes from
    # the capability matrix, so the choices are not enumerated here — asking
    # for a family/tier pair the matrix forbids is refused with its reason.
    new_plugin = new_sub.add_parser("plugin", help="scaffold a code-tier extension")
    new_plugin.add_argument("name", help="distribution name, e.g. 'acme-tickets'")
    new_plugin.add_argument(
        "--family", required=True, help="extension family, e.g. 'knowledge_sources'"
    )
    new_plugin.add_argument("--dir", default=None, help="target directory (default: ./<name>)")
    new_extension = new_sub.add_parser("extension", help="scaffold a declarative-tier extension")
    new_extension.add_argument("name", help="extension name, e.g. 'acme-tickets'")
    new_extension.add_argument(
        "--declarative", action="store_true", help="render YAML (the only extension tier here)"
    )
    new_extension.add_argument(
        "--family", required=True, help="extension family, e.g. 'knowledge_sources'"
    )
    new_extension.add_argument("--dir", default=None, help="target directory (default: ./<name>)")

    compile_cmd = subparsers.add_parser("compile", help="compile a code project's flows to dist/")
    compile_cmd.add_argument("path", nargs="?", default=".", help="project root (default: cwd)")

    validate = subparsers.add_parser(
        "validate", help="check a compiled flow's node pins + apiVersion against a target"
    )
    validate.add_argument(
        "path",
        nargs="?",
        default=".",
        help="project root (validates dist/flows/), a flows/ dir, or a single flow YAML file",
    )
    validate.add_argument(
        "--against",
        default=None,
        metavar="URL",
        help="target instance URL — uses your `tamtree login` key for it, or $TAMTREE_API_KEY",
    )
    validate.add_argument(
        "--context",
        default=None,
        help="CLI context to validate against (alternative to --against)",
    )

    chat = subparsers.add_parser("chat", help="terminal chat harness for a crew flow in a context")
    chat.add_argument("flow", help="crew flow id or name on the instance")
    chat.add_argument("--context", default=None, help="CLI context to chat against (else current)")

    dev = subparsers.add_parser("dev", help="watch a workspace tree; validate + live-push drafts")
    dev.add_argument(
        "dir", nargs="?", default=".", help="Git-sync tree or code project root (default: cwd)"
    )
    dev.add_argument("--context", default=None, help="CLI context to push to (else current)")
    dev.add_argument(
        "--interval", type=float, default=1.0, help="poll seconds / debounce (default 1.0)"
    )
    dev.add_argument("--once", action="store_true", help="one validate+push pass, then exit (CI)")

    eval_p = subparsers.add_parser("eval", help="run eval suites headless")
    eval_sub = eval_p.add_subparsers(dest="eval_command", required=True)
    eval_run = eval_sub.add_parser("run", help="run a suite against a flow and gate on its score")
    eval_run.add_argument("suite", help="eval suite id or name in the context workspace")
    eval_run.add_argument("--flow", required=True, help="flow id or name to evaluate (published)")
    eval_run.add_argument(
        "--min-score",
        type=float,
        default=1.0,
        help="gate: fail (nonzero exit) below this weighted score (default 1.0)",
    )
    eval_run.add_argument("--json", action="store_true", help="machine-readable verdict on stdout")
    eval_run.add_argument("--context", default=None, help="CLI context to target (else current)")
    eval_run.add_argument(
        "--timeout", type=float, default=300.0, help="max seconds to poll (default 300)"
    )

    replay = subparsers.add_parser("replay", help="re-run a run from one node")
    replay.add_argument("run", help="the run id to replay")
    replay.add_argument(
        "--from", dest="from_step", required=True, help="node id to re-execute from"
    )
    replay.add_argument("--watch", action="store_true", help="stream the run's event feed")
    replay.add_argument("--context", default=None, help="CLI context to target (else current)")
    replay.add_argument(
        "--timeout", type=float, default=120.0, help="max seconds to poll (default 120)"
    )

    extension = subparsers.add_parser("extension", help="declarative-extension tools")
    extension_sub = extension.add_subparsers(dest="extension_command", required=True)
    eject = extension_sub.add_parser(
        "eject", help="convert a declarative extension into a code-tier plugin (one-way)"
    )
    eject.add_argument(
        "--family", required=True, help="extension family, e.g. 'knowledge_sources' or 'nodes'"
    )
    eject.add_argument(
        "--name", required=True, help="the extension's name (its `kind`), e.g. 'acme-tickets'"
    )
    eject.add_argument(
        "--file", default=None, help="read the spec from a resource YAML instead of the workspace"
    )
    eject.add_argument(
        "--workspace", default=None, help="workspace id whose installed extension to eject"
    )
    eject.add_argument("--out", default=None, help="target directory (default: ./<name>)")

    plugin = subparsers.add_parser("plugin", help="plugin authoring tools and rollout ops")
    plugin_sub = plugin.add_subparsers(dest="plugin_command", required=True)
    plugin_test = plugin_sub.add_parser(
        "test", help="validate the manifest and run the SDK contract tests"
    )
    plugin_test.add_argument(
        "path", nargs="?", default=".", help="plugin directory (default: current dir)"
    )
    plugin_export = plugin_sub.add_parser(
        "export-requirements",
        help="render the declared plugin set as the image build's requirements file",
    )
    plugin_export.add_argument(
        "--out", default=None, help="write to this path (default: print to stdout)"
    )
    plugin_export.add_argument(
        "--check",
        action="store_true",
        help="exit 1 if --out disagrees with the declared set (drift gate; writes nothing)",
    )
    plugin_rollout = plugin_sub.add_parser(
        "rollout", help="report which components are running the declared plugin set"
    )
    plugin_rollout.add_argument(
        "--wait", action="store_true", help="poll until every component has converged"
    )
    plugin_rollout.add_argument(
        "--timeout", type=float, default=180.0, help="max seconds to wait (default 180)"
    )
    plugin_rollout.add_argument(
        "--interval", type=float, default=3.0, help="seconds between polls (default 3)"
    )

    return parser


def main(argv: list[str] | None = None) -> int:  # noqa: C901, PLR0912
    args = build_parser().parse_args(argv)
    if args.command == "api":
        _run_api(args.host, args.port, args.reload)
    elif args.command == "webhook":
        _run_webhook(args.host, args.port, args.reload)
    elif args.command == "db" and args.db_command == "upgrade":
        code = _db_upgrade()
        if code != 0 or args.core_only:
            return code
        return _db_upgrade_extension()
    elif args.command == "db" and args.db_command == "provision-roles":
        _provision_roles()
    elif args.command == "db" and args.db_command == "top-queries":
        return _db_top_queries(args.limit, args.order_by)
    elif args.command == "all":
        return _run_all()
    elif args.command == "code-executor":
        _run_code_executor(args.address)
    elif args.command == "worker":
        _run_worker(
            [q.strip() for q in args.queues.split(",") if q.strip()],
            args.namespace,
            debug=args.debug,
        )
    elif args.command == "run":
        return _run(args)
    elif args.command == "seed":
        return _seed(args.ollama)
    elif args.command == "search" and args.search_command == "reindex":
        return _search_reindex(args.kind)
    elif args.command == "keys":
        return _rotate_keys(args.keys_command, getattr(args, "workspace", None))
    elif args.command == "app-runtime":
        return _app_runtime_register(args)
    elif args.command == "pricing" and args.pricing_command == "refresh":
        return _pricing_refresh(args.days)
    elif args.command == "errors":
        return _errors(args)
    elif args.command == "template":
        return _template(args)
    elif args.command == "app":
        return _app(args)
    elif args.command == "login":
        return _login(args)
    elif args.command == "use":
        return _use(args)
    elif args.command == "context":
        return _context_ls(args)
    elif args.command in ("pull", "push", "diff"):
        args.sync_command = args.command
        return _sync(args)
    elif args.command == "new":
        return _new(args)
    elif args.command == "compile":
        return _compile(args)
    elif args.command == "validate":
        return _validate(args)
    elif args.command == "dev":
        return _dev(args)
    elif args.command == "chat":
        return _chat(args)
    elif args.command == "eval":
        return _eval_run(args)
    elif args.command == "replay":
        return _replay(args)
    elif args.command == "extension":
        return _extension_eject(args)
    elif args.command == "plugin" and args.plugin_command == "export-requirements":
        return _plugin_export_requirements(args)
    elif args.command == "plugin" and args.plugin_command == "rollout":
        return _plugin_rollout(args)
    elif args.command == "plugin":
        return _plugin(args)
    return 0


ENV_FILE = ".env"


def _load_env_file(path: str = ENV_FILE) -> bool:
    """Load a working-directory `.env` into the environment, filling in only
    what the environment left unset (`override=False`).

    `.env.example` and `https://docs.tamtree.io/get-started/try-it/` both tell an operator
    to create this
    file, and until this existed nothing read it: `Settings` declares no
    `env_file`, the `Makefile` never sourced one, and `uv run` does not load one
    by default. A bare-metal `TAMTREE_ROOT_KEY` therefore went unseen and
    `resolve_root_key` fell through to its ephemeral dev branch — so every
    restart (including every `--reload`) silently orphaned every stored
    credential, and the api and worker ran on *different* keys at the same time.

    `override=False` is what keeps this invisible to a real deployment: Compose's
    `environment:`, a Helm Secret and `TAMTREE_ROOT_KEY_FILE` are all real
    environment, so they still win. The runtime image copies named paths into
    `/app` and never the repo root, so no `.env` exists there to read.
    """
    from dotenv import load_dotenv

    return load_dotenv(path, override=False)


def run(argv: list[str] | None = None) -> int:
    """Console-script entry point (`tamtree`), and the only caller of
    `_load_env_file`.

    Deliberately a wrapper rather than the top of `main`: the test suite calls
    `main` directly in ~55 places, and a developer's `.env` steering tests that
    pass in CI is exactly the class of failure this whole change exists to
    remove.
    """
    _load_env_file()
    return main(argv)


if __name__ == "__main__":
    raise SystemExit(run())
