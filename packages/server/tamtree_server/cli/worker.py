"""`tamtree worker` and `tamtree code-executor`."""

import argparse
from typing import TYPE_CHECKING

from tamtree_server.cli.runtime import build_runtime_context

if TYPE_CHECKING:
    pass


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

    from tamtree_server.code.executor import DEFAULT_ADDRESS, serve

    serve(address or os.environ.get("TAMTREE_CODE_EXECUTOR_ADDRESS") or DEFAULT_ADDRESS)


def _run_toolbox_agent(address: str | None) -> None:
    """`tamtree toolbox-agent`: the one process given a container substrate
    (capability packs B1). Like the code executor it boots nothing of the
    app's: no database, no settings beyond its own environment variables."""
    from tamtree_runner.toolbox.agent import main

    main(address)


def _run_toolbox_proxy() -> None:
    """`tamtree toolbox-proxy`: a Toolbox step's egress proxy, started by the
    agent inside the step's proxy container. Not for running by hand."""
    from tamtree_runner.toolbox.proxy import main

    main()


def _run_worker(queues: list[str], namespace: str | None, debug: bool = False) -> None:
    import asyncio

    from tamtree_engine import ALL_TASK_QUEUES
    from tamtree_engine.temporal import run_worker

    from tamtree_server.audit.sink import record_plugin_inventory
    from tamtree_server.platform.settings import Settings
    from tamtree_server.plugins.plugin_set import record_plugin_set_boot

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
            from tamtree_server.db.extension_migrations import check_extension_revision
            from tamtree_server.workspaces.application import application_extension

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
        from tamtree_server.workspaces.application import application_extension, attach_to_worker

        if application_extension() is not None:
            extension_engine = create_engine(settings.worker_database_url())
            context = await attach_to_worker(context, extension_engine, settings)
        # After the extension's boot, which may have registered the router.
        from tamtree_server.platform.telemetry import install_workspace_span_router

        install_workspace_span_router(context.registry.workspace_span_router())
        await run_worker(context)

    asyncio.run(_main())


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree code-executor` and `tamtree worker`."""
    code_executor = subparsers.add_parser(
        "code-executor",
        help="run the built-in code executor: the isolated service every code step runs in",
    )
    code_executor.add_argument(
        "--address",
        default=None,
        help="host:port to serve on (default: TAMTREE_CODE_EXECUTOR_ADDRESS or 0.0.0.0:50061)",
    )

    toolbox_agent = subparsers.add_parser(
        "toolbox-agent",
        help="run the Toolbox agent: runs vetted tool images for Run tool steps",
    )
    toolbox_agent.add_argument(
        "--address",
        default=None,
        help="host:port to serve on (default: TAMTREE_TOOLBOX_ADDRESS or 0.0.0.0:50071)",
    )
    subparsers.add_parser(
        "toolbox-proxy",
        help="a Toolbox step's egress proxy (started by the Toolbox agent, not by hand)",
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
