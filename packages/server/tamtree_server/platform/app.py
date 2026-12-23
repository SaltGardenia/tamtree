"""FastAPI application: /api/health, the /v1 surface, and
the session-authenticated /api studio surface (…).

Boot: plugin discovery fails fast (a refused plugin must stop the boot);
the session auth hooks replace the core defaults (last registration
wins); the default-workspace bootstrap and the Temporal connection
are best-effort in dev so the API can start before `make infra`. Tests
inject `V1Deps` / `AuthDeps` directly and skip the lifespan wiring.

State-changing `/api/*` requests must carry `X-Tamtree-Client:
studio` (presence forces a CORS preflight; SameSite=Lax + the locked CORS
origin do the rest); CORS allows only the `TAMTREE_PUBLIC_URL` origin.
`/v1` is header-auth-only and never reads cookies.
"""

import asyncio
import html
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.cors import CORSMiddleware

from tamtree_server.agents.api import agents_router
from tamtree_server.agents.composer_api import composer_router
from tamtree_server.agents.memories_api import memories_router
from tamtree_server.agents.personas_api import personas_router
from tamtree_server.agents.turn_try_api import turn_try_router
from tamtree_server.apps.api import apps_router, apps_v1_router
from tamtree_server.apps.runtime_api import app_runtime_router
from tamtree_server.ask.api import assistant_router
from tamtree_server.audit.access_log import redact_access_log
from tamtree_server.audit.sink import PgAuditSink, record_plugin_inventory
from tamtree_server.audit.sweep import audit_sweep_middleware
from tamtree_server.auth.account_api import account_router
from tamtree_server.auth.authz import RoleTablePolicy, enforce_studio_authz
from tamtree_server.auth.authz_api import authz_router
from tamtree_server.auth.crypto import (
    CredentialDecryptionError,
    EnvelopeCrypto,
    resolve_previous_root_key,
    resolve_root_key,
)
from tamtree_server.auth.identities import identities_router
from tamtree_server.auth.keys_api import keys_router
from tamtree_server.auth.login_providers import login_providers_router
from tamtree_server.auth.mfa import mfa_router
from tamtree_server.auth.oauth_api import oauth_router
from tamtree_server.auth.permissions import freeze as freeze_permissions
from tamtree_server.auth.session import (
    AuthDeps,
    SessionAuthProvider,
    SessionWorkspaceResolver,
    auth_router,
    resolve_jwt_secret,
    studio_router,
)
from tamtree_server.code.egress_api import code_egress_router
from tamtree_server.credentials.api import credentials_router
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.credentials.functions_api import aws_setup_router, functions_router
from tamtree_server.db import (
    check_schema_revision,
    create_engine,
    require_non_superuser,
    resolve_default_workspace,
)
from tamtree_server.db.extension_migrations import check_extension_revision
from tamtree_server.flows.change_proposals_api import change_proposals_router
from tamtree_server.flows.draft_test_api import draft_test_router
from tamtree_server.flows.drafts_api import drafts_router
from tamtree_server.flows.step_code_api import step_code_router
from tamtree_server.flows.studio import publish_flow, studio_flows_router
from tamtree_server.flows.triggers_api import triggers_router
from tamtree_server.flows.versions_api import versions_router
from tamtree_server.guardrails.api import guardrail_events_router, guardrails_router
from tamtree_server.guardrails.policies_api import policies_router
from tamtree_server.knowledge.api import knowledge_router
from tamtree_server.knowledge.search_api import search_router
from tamtree_server.knowledge.vector_store_connections import vector_store_connections_router
from tamtree_server.models.budgets_api import budgets_router, usage_v1_router
from tamtree_server.models.collections_api import model_collections_router
from tamtree_server.models.insights_api import insights_router
from tamtree_server.models.observability_api import observability_router
from tamtree_server.platform.callbacks import callbacks_v1_router
from tamtree_server.platform.http_common import STATUS_CODES as _STATUS_CODES
from tamtree_server.platform.http_common import _malformed_value_handler
from tamtree_server.platform.http_common import add_security_headers as _add_security_headers
from tamtree_server.platform.settings import Settings
from tamtree_server.platform.telemetry import configure_telemetry, install_workspace_span_router
from tamtree_server.plugins.api import plugins_router
from tamtree_server.plugins.boot import build_registry
from tamtree_server.plugins.extensions_api import extensions_router
from tamtree_server.plugins.plugin_set import record_plugin_set_boot
from tamtree_server.plugins.plugin_set_api import plugin_set_router
from tamtree_server.records.api import records_router
from tamtree_server.runs.api import runs_router
from tamtree_server.runs.conversations_api import conversations_router
from tamtree_server.runs.resume_route import resume_router
from tamtree_server.targets.api import targets_router
from tamtree_server.v1.api import ApiError, V1Deps, extension_openapi, rate_limit_headers
from tamtree_server.v1.api import router as v1_router
from tamtree_server.v1.authoring import authoring_v1_router

# The webhook role is its own app now; both names stay importable from here.
from tamtree_server.webhooks.app import create_webhook_app as create_webhook_app
from tamtree_server.webhooks.app import webhook_app as webhook_app
from tamtree_server.webhooks.ingress import webhook_router
from tamtree_server.webhooks.widget_runtime import widget_runtime_router
from tamtree_server.webhooks.widgets_api import widgets_router
from tamtree_server.workspace_assets.api import assets_router, assets_v1_router
from tamtree_server.workspaces.api import workspace_router
from tamtree_server.workspaces.application import (
    application_extension,
    boot_api_extension,
    ensure_extension_schedules,
    extension_api_routers,
    extension_mcp_tools,
    extension_routers,
    install_extension_authorization,
)
from tamtree_server.workspaces.edition_api import edition_router
from tamtree_server.workspaces.email_settings_api import email_settings_router
from tamtree_server.workspaces.endusers_api import endusers_router
from tamtree_server.workspaces.organization_api import organization_router
from tamtree_server.workspaces.privacy_api import privacy_router

_McpLifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]
_mcp_lifespan_impl: _McpLifespan | None = None
try:
    from tamtree_server.mcp.server import mcp_lifespan as _loaded_mcp_lifespan

    _mcp_lifespan_impl = _loaded_mcp_lifespan
except ModuleNotFoundError:  # kernel-only boot
    pass

try:
    # These surfaces are backed by the AI plugin (`tamtree_ai`); the
    # kernel environment boots without it, so they mount only when present.
    from tamtree_server.models.api import models_router
    from tamtree_server.skills.api import skills_router
    from tamtree_server.tools.api import tools_router
except ModuleNotFoundError:  # kernel-only boot (tamtree-kernel-smoke)
    models_router = None  # type: ignore[assignment]
    skills_router = None  # type: ignore[assignment]
    tools_router = None  # type: ignore[assignment]

try:
    # The eval/feedback surfaces parse assertions via
    # `tamtree_evals`; the kernel environment boots without that plugin, so
    # they mount only when present (restores the minimal-kernel-boot claim).
    from tamtree_server.evals.api import evals_router
    from tamtree_server.evals.feedback_api import (
        feedback_router,
        feedback_runs_router,
        feedback_v1_router,
    )
    from tamtree_server.evals.flow_tests_api import flow_tests_router
    from tamtree_server.v1.evals import evals_v1_router
except ModuleNotFoundError:  # kernel-only boot (tamtree-kernel-smoke)
    evals_router = None  # type: ignore[assignment]
    flow_tests_router = None  # type: ignore[assignment]
    feedback_router = None  # type: ignore[assignment]
    feedback_runs_router = None  # type: ignore[assignment]
    feedback_v1_router = None  # type: ignore[assignment]
    evals_v1_router = None  # type: ignore[assignment]

try:
    # Git-sync and template packages parse/scan skill
    # markdown via `tamtree_ai` (skillmd/skillscan); the kernel environment
    # boots without that plugin, so these surfaces mount only when present.
    from tamtree_server.flows.sync_api import sync_router
    from tamtree_server.templates.api import templates_router
except ModuleNotFoundError:  # kernel-only boot (tamtree-kernel-smoke)
    sync_router = None  # type: ignore[assignment]
    templates_router = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from tamtree_engine import ObjectStore
    from tamtree_kernel import PluginRegistry

logger = logging.getLogger("tamtree.server")

_MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
CSRF_HEADER = "X-Tamtree-Client"
CSRF_VALUE = "studio"

# API/ops path roots the SPA catch-all must never swallow: an unknown path
# under these still 404s instead of falling through to index.html. Matched on
# the first path segment (not a raw string prefix) so a client route like
# `/apiary` or `/v1-beta` is served the SPA, not 404'd.
_SPA_EXCLUDED_PREFIXES = frozenset({"api", "v1", "webhook", "metrics", "openapi", "docs", "redoc"})


def _mount_spa(app: FastAPI) -> None:
    """Serve the built studio SPA (the `api` service is server +
    frontend static). No-op unless `TAMTREE_STATIC_DIR` names an existing
    directory, so dev (Vite serves the SPA) and tests are unaffected. Called
    after every API router so real routes always win; the catch-all is
    GET-only public reads and sits outside the studio-authz dependency."""
    static_dir = Settings().static_dir
    if not static_dir:
        return
    root = Path(static_dir)
    index_file = root / "index.html"
    if not root.is_dir():
        return
    assets_dir = root / "assets"
    if assets_dir.is_dir():
        # Vite emits content-hashed bundles under /assets — safe to serve as-is.
        app.mount("/assets", StaticFiles(directory=assets_dir), name="spa_assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa(full_path: str) -> FileResponse:
        if full_path.split("/", 1)[0] in _SPA_EXCLUDED_PREFIXES:
            raise ApiError(404, "not_found", "Not Found")
        candidate = root / full_path
        if full_path and "/" not in full_path and candidate.is_file():
            return FileResponse(candidate)  # top-level files: favicon.ico, vite.svg, …
        return FileResponse(index_file)  # client-side routing → index.html


def _mount_widget(app: FastAPI) -> None:
    """Serve the embeddable widget bundle + a hosted iframe page.

    - `GET /widget.js` streams the built `@tamtree/widget` IIFE (path from
      `TAMTREE_WIDGET_BUNDLE`) so a customer's `<script src=".../widget.js">`
      embed has a real, cacheable source. 404 when the bundle isn't configured
      (dev/tests: build it and point the setting at it). The bundle is the
      public, secret-free runtime — safe to serve to any origin.
    - `GET /widget/{id}/embed` returns a minimal first-party page that boots the
      widget, so a host that can't run arbitrary scripts can `<iframe>` it. The
      widget then talks to this same origin, so the widget's allowlist must
      include this Tamtree host (or `*`).

    Both are registered before `_mount_spa` so they win over the SPA catch-all."""

    @app.get("/widget.js", include_in_schema=False)
    async def widget_bundle() -> FileResponse:
        bundle = Settings().widget_bundle_path
        if not bundle or not Path(bundle).is_file():
            raise ApiError(404, "not_found", "widget bundle not available")
        return FileResponse(
            bundle,
            media_type="text/javascript",
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/widget/{widget_id}/embed", include_in_schema=False)
    async def widget_embed_page(widget_id: str) -> HTMLResponse:
        # widget_id lands in an HTML attribute — escape it (invalid ids simply
        # fail the runtime's own config fetch, which degrades to nothing).
        safe_id = html.escape(widget_id, quote=True)
        api_base = html.escape(Settings().public_url.rstrip("/"), quote=True)
        page = (
            "<!doctype html><html lang=en><head><meta charset=utf-8>"
            '<meta name=viewport content="width=device-width,initial-scale=1">'
            "<title>Tamtree</title>"
            "<style>html,body{margin:0;height:100%;background:transparent}</style>"
            "</head><body>"
            f'<script src="/widget.js" data-widget-id="{safe_id}"'
            f' data-api-base="{api_base}" defer></script>'
            "</body></html>"
        )
        return HTMLResponse(page, headers={"Cache-Control": "public, max-age=300"})


@asynccontextmanager
async def _kernel_mcp_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """No-op when the MCP SDK is absent (kernel-smoke)."""
    yield


def _start_notification_sweep(
    app: FastAPI, engine: Any, registry: Any, settings: Settings
) -> asyncio.Task[None] | None:
    """user-profile follow-up: the approval / failed-run mail sweep. Off when
    `TAMTREE_NOTIFICATION_SWEEP_SECONDS` is 0 or `/v1` has no deps."""
    deps = getattr(app.state, "v1", None)
    if settings.notification_sweep_seconds <= 0 or deps is None:
        return None
    from tamtree_server.platform.notifications import start_notification_sweep
    from tamtree_server.workspaces.email_settings_api import smtp_provider

    try:
        provider = smtp_provider(deps)
    except Exception as exc:
        logger.warning("notification mail is off: %s", exc)
        return None
    return start_notification_sweep(
        engine,
        deps=deps,
        provider=provider,
        registry=registry,
        public_url=settings.public_url,
        every_s=settings.notification_sweep_seconds,
    )


def _create_engines(settings: Settings) -> tuple[AsyncEngine, AsyncEngine | None]:
    """The runtime engine, and the owner engine only when error details are on.

    Two engines. `admin_engine` owns the schema and creates the default
    workspace on first boot; `engine` (the runtime engine) is the non-owner
    `tamtree_app` login every request path runs on, so RLS enforces. The
    request path's pool is a setting; the owner engine only boots."""
    engine = create_engine(
        settings.runtime_database_url(),
        **settings.db_pool(),
        server_settings=settings.db_session_settings(),
    )
    # No long-lived owner connection in a process
    # that takes traffic from the internet. The one reader that needs it is the
    #  error-detail view, and only when the operator turned that on.
    owner_engine = create_engine(settings.database_url) if settings.show_error_details else None
    return engine, owner_engine


async def _check_runtime_database(engine: AsyncEngine, settings: Settings) -> None:
    try:
        await require_non_superuser(engine, component="api", env=settings.env)
        # warning-only here: the worker exits on schema drift because a
        # run executed against the wrong schema corrupts state, while an API
        # that keeps serving reads through a migration is the difference
        # between a rolling deploy and an outage.
        await check_schema_revision(engine, component="api", fatal=False)
        await check_extension_revision(engine, application_extension(), component="api")
    except RuntimeError:
        raise
    except Exception as exc:  # runtime DB not up yet in dev — guard runs best-effort
        logger.warning("runtime-role boot guard skipped (database unavailable): %s", exc)


def _configure_services(
    settings: Settings, engine: AsyncEngine
) -> tuple[EnvelopeCrypto, "ObjectStore"]:
    """Credentials, instance mail, memory and the object store: the process-wide
    services the registry and `/v1` are built on."""
    crypto = EnvelopeCrypto(resolve_root_key(settings))
    configure_credentials(engine=engine, crypto=crypto)
    # user-profile follow-up: the operator's fallback mail server, if any.
    from tamtree_server.platform.mailer import configure_instance_mail

    configure_instance_mail(settings)
    # pgvector backs agent memory only; knowledge lives in the KB's own store.
    from tamtree_server.agents.pgvector_memory import configure as configure_pgvector_memory

    configure_pgvector_memory(engine=engine)
    # Built here rather than at V1Deps so `registry.host` can carry it;
    # the same instance is handed to /v1 below.
    from tamtree_server.platform.objectstore import build_object_store

    object_store = build_object_store(
        settings.object_store_url,
        multi_node=settings.multi_node,
        s3_endpoint_url=settings.s3_endpoint_url,
        s3_region=settings.s3_region,
    )
    return crypto, object_store


async def _boot_registry(
    settings: Settings, engine: AsyncEngine, object_store: "ObjectStore"
) -> "PluginRegistry":
    """Plugins, then the server's own hooks over the core defaults, then an
    installed application extension, which boots last so a hook it registers
    is the one that wins."""
    registry = build_registry(settings, engine=engine, object_store=object_store)
    # OTel exporter (off by default). After the registry, because
    #  lets a plugin supply the exporter `OTEL_TRACES_EXPORTER` names.
    configure_telemetry(settings, component="api", registry=registry)
    # Session auth replaces the core default hooks.
    registry.register_hook("auth_provider", SessionAuthProvider())
    registry.register_hook("workspace_resolver", SessionWorkspaceResolver())
    # The fixed-role table, unless an extension's boot
    # entry point already registered a policy (that one must not be replaced).
    if registry.authorization_policy() is None:
        registry.register_hook("authorization_policy", RoleTablePolicy())
    # The audit_log-table sink replaces the sdk logging default,
    # then records the boot plugin inventory through it.
    audit_sink = PgAuditSink(engine)
    registry.register_hook("audit_sink", audit_sink)
    await record_plugin_inventory(audit_sink, registry, component="api")
    # The same installed set, in the current-state table the rollout
    # view reads (instance audit rows are unreadable past RLS by design).
    await record_plugin_set_boot(engine, registry, component="api")
    await boot_api_extension(registry, engine, settings, audit_sink)
    # After the extension's boot, which may have registered the router.
    install_workspace_span_router(registry.workspace_span_router())
    return registry


def _auth_deps(settings: Settings, engine: AsyncEngine, object_store: "ObjectStore") -> AuthDeps:
    return AuthDeps(
        db=engine,
        jwt_secret=resolve_jwt_secret(settings),
        secure_cookies=settings.env == "prod",
        object_store=object_store,
        # The second factor's secret sits under the root key itself, so a
        # sign-in mid-`rotate-root` needs the previous key to open it.
        crypto=EnvelopeCrypto(
            resolve_root_key(settings),
            previous_root_key=resolve_previous_root_key(settings),
        ),
    )


async def _default_workspace(engine: AsyncEngine, settings: Settings) -> Any:
    try:
        # `tamtree db upgrade` creates the default workspace as the owner;
        # here it is only read (created once outside prod, for dev and tests).
        return await resolve_default_workspace(
            engine, owner_url=settings.database_url, may_create=settings.env != "prod"
        )
    except Exception as exc:  # DB may not be up yet in dev
        logger.warning("default-workspace bootstrap skipped (database unavailable): %s", exc)
        return None


async def _connect_temporal(settings: Settings) -> tuple[Any, Any]:
    """The runs and system namespace clients; either is `None` when Temporal
    is not up yet (dev), with a warning naming what will not work."""
    from tamtree_engine.temporal import connect

    try:
        temporal = await connect(
            settings.temporal_address,
            settings.temporal_namespace_runs,
        )
    except Exception as exc:  # Temporal may not be up yet in dev
        logger.warning("temporal unavailable at boot; /v1 runs will fail: %s", exc)
        temporal = None
    try:
        temporal_system = await connect(
            settings.temporal_address,
            settings.temporal_namespace_system,
        )
    except Exception as exc:  # system ns backs KB ingest
        logger.warning("temporal system ns unavailable; KB ingest will not fire: %s", exc)
        temporal_system = None
    return temporal, temporal_system


async def _ensure_system_schedules(
    temporal_system: Any, settings: Settings, engine: AsyncEngine
) -> None:
    """Every system schedule, each best-effort like the connect: one that fails
    logs its name and the rest still run."""
    from tamtree_server.runs.system_schedules import (
        ensure_app_image_gc_schedule,
        ensure_asset_expiry_schedule,
        ensure_asset_trash_purge_schedule,
        ensure_binary_gc_schedule,
        ensure_conversation_queue_sweep_schedule,
        ensure_digest_sweep_schedule,
        ensure_guardrail_drift_schedule,
        ensure_kb_sync_schedule,
        ensure_online_eval_schedule,
        ensure_partition_maintenance_schedule,
        ensure_resume_token_sweep_schedule,
        ensure_search_reconcile_schedule,
        ensure_stranded_run_sweep_schedule,
        ensure_target_recheck_schedule,
        ensure_trace_retention_schedule,
        sync_app_build_schedule,
        sync_app_runtime_schedule,
    )

    async def app_runtime() -> None:
        from tamtree_server.apps.runtime import any_workspace_runtime

        await sync_app_runtime_schedule(
            temporal_system,
            settings,
            has_runtimes=lambda: any_workspace_runtime(engine),
        )

    schedules: list[tuple[str, Callable[[], Awaitable[object]]]] = [
        ("online-eval", lambda: ensure_online_eval_schedule(temporal_system)),
        (
            "binary-gc",
            lambda: ensure_binary_gc_schedule(
                temporal_system, ttl_days=settings.binary_gc_ttl_days
            ),
        ),
        ("asset-trash-purge", lambda: ensure_asset_trash_purge_schedule(temporal_system)),
        ("asset-expiry", lambda: ensure_asset_expiry_schedule(temporal_system)),
        ("trace-retention", lambda: ensure_trace_retention_schedule(temporal_system)),
        ("target-recheck", lambda: ensure_target_recheck_schedule(temporal_system)),
        ("resume-token-sweep", lambda: ensure_resume_token_sweep_schedule(temporal_system)),
        ("digest-sweep", lambda: ensure_digest_sweep_schedule(temporal_system)),
        ("partition-maintenance", lambda: ensure_partition_maintenance_schedule(temporal_system)),
        ("search-reconcile", lambda: ensure_search_reconcile_schedule(temporal_system)),
        ("guardrail-drift", lambda: ensure_guardrail_drift_schedule(temporal_system)),
        ("kb-sync", lambda: ensure_kb_sync_schedule(temporal_system)),
        (
            "conversation-queue-sweep",
            lambda: ensure_conversation_queue_sweep_schedule(temporal_system),
        ),
        ("stranded-run-sweep", lambda: ensure_stranded_run_sweep_schedule(temporal_system)),
        # Batch 3. Where runtimes can exist (hosted, an endpoint,
        # a chart) or a runtime row does, and removed otherwise.
        # Like the build sweep, every tick is a whole
        # workflow execution, so a box with no runtimes was paying
        # ~1,440 a day for nothing. `POST /app-runtime` ensures it
        # too, so a runtime asked for after boot is reconciled.
        ("app-runtime", app_runtime),
        # Batch 6 Pipeline B. Only where a builder is configured,
        # and removed where one is not: each tick is a whole
        # workflow execution, not one query, and a box with no
        # builder can never act on what it finds. The drift this
        # once avoided is answered by one predicate shared with the
        # worker's builder, and a test for each branch.
        ("app-build", lambda: sync_app_build_schedule(temporal_system, settings)),
        (
            "app-image-gc",
            lambda: ensure_app_image_gc_schedule(
                temporal_system, interval_s=settings.app_image_gc_interval_s
            ),
        ),
    ]
    for name, ensure in schedules:
        try:
            await ensure()
        except Exception as exc:  # best-effort like the connect
            logger.warning("%s schedule bootstrap failed: %s", name, exc)
    # An application extension keeps its schedules beside these.
    await ensure_extension_schedules(temporal_system)


async def _start_v1(
    app: FastAPI,
    settings: Settings,
    *,
    engine: AsyncEngine,
    owner_engine: AsyncEngine | None,
    registry: "PluginRegistry",
    object_store: "ObjectStore",
    crypto: EnvelopeCrypto,
    workspace_id: Any,
) -> None:
    """`/v1`'s dependencies: Temporal, the system schedules, the run event
    stream on Redis, and the Redis-backed rate limits."""
    from redis.asyncio import BlockingConnectionPool, Redis

    from tamtree_server.runs.events import RedisRunEventStream
    from tamtree_server.runs.run_events import PersistentRunEventSink

    temporal, temporal_system = await _connect_temporal(settings)
    if temporal_system is not None:
        await _ensure_system_schedules(temporal_system, settings, engine)

    app.state.v1 = V1Deps(
        db=engine,
        registry=registry,
        workspace_id=str(workspace_id),
        temporal=temporal,
        temporal_system=temporal_system,
        # Redis stays the live transport; the sink also persists
        # each lifecycle event to `run_events`, so a finished run's
        # trace outlives the stream's 24 h TTL. The API's own publish is
        # the `human_message` reply, which belongs in that trace too.
        events=PersistentRunEventSink(
            RedisRunEventStream(
                Redis(
                    connection_pool=BlockingConnectionPool.from_url(
                        settings.redis_url,
                        max_connections=settings.redis_max_connections,
                        timeout=settings.redis_pool_timeout_s,
                    )
                )
            ),
            engine,
            object_store=object_store,
        ),
        object_store=object_store,
        crypto=crypto,
        # Only when the operator asked for it. The owner engine is
        # the one connection that can read `error_reports` at all, so
        # passing it here is the entire decision — with the flag off no
        # route has anything to read a traceback with.
        error_details_db=owner_engine,
    )
    if settings.show_error_details:
        logger.warning(
            "TAMTREE_SHOW_ERROR_DETAILS is on: failed runs expose their"
            " traceback to anyone who can open the run page"
        )
    # Per-key limit enforcement for the `/v1` gate (fail-open —
    # the limiter logs and admits if Redis is unreachable).
    from tamtree_server.platform.ratelimit import KeyRateLimiter

    app.state.rate_limiter = KeyRateLimiter(Redis.from_url(settings.redis_url))
    # The login throttle and the register limit share one window
    # across replicas.
    auth_deps = getattr(app.state, "auth", None)
    if isinstance(auth_deps, AuthDeps):
        auth_deps.throttle.attach(Redis.from_url(settings.redis_url))


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Boot in dependency order, one function per subsystem, so a startup
    failure's traceback names the subsystem that failed."""
    settings = Settings()
    engine, owner_engine = _create_engines(settings)
    await _check_runtime_database(engine, settings)
    crypto, object_store = _configure_services(settings, engine)
    registry = await _boot_registry(settings, engine, object_store)
    app.state.registry = registry
    app.state.settings = settings
    if getattr(app.state, "auth", None) is None:
        app.state.auth = _auth_deps(settings, engine, object_store)
    workspace_id = await _default_workspace(engine, settings)
    app.state.default_workspace_id = workspace_id

    mcp_lifespan = _mcp_lifespan_impl if _mcp_lifespan_impl is not None else _kernel_mcp_lifespan
    async with mcp_lifespan(app):
        if getattr(app.state, "v1", None) is None and workspace_id is not None:
            await _start_v1(
                app,
                settings,
                engine=engine,
                owner_engine=owner_engine,
                registry=registry,
                object_store=object_store,
                crypto=crypto,
                workspace_id=workspace_id,
            )
        notification_sweep = _start_notification_sweep(app, engine, registry, settings)
        try:
            yield
        finally:
            if notification_sweep is not None:
                notification_sweep.cancel()
    await engine.dispose()
    if owner_engine is not None:
        await owner_engine.dispose()


async def _assistant_message_poster(
    conversation_id: str,
    *,
    content: str,
    decision: Any,
    edited_args: Any,
    client_message_id: str | None,
    deps: Any,
    ctx: Any,
) -> Any:
    """`ask.api.MessagePoster`: `/api/conversations/{id}/message`'s handler."""
    from tamtree_server.v1.api import MessageIn, post_conversation_message

    return await post_conversation_message(
        conversation_id,
        MessageIn(
            content=content,
            decision=decision,
            edited_args=edited_args,
            client_message_id=client_message_id,
        ),
        deps,
        ctx,
    )


def _add_ops_routes(app: FastAPI, deps: V1Deps | None) -> None:
    @app.get("/api/health")
    async def health() -> dict[str, str | int]:
        # Quarantined plugins, so monitoring can alert on a boot
        # that went on without one. Still `ok` — the process is serving.
        registry = deps.registry if deps is not None else None
        failed = len(registry.failed()) if registry is not None else 0
        return {"status": "ok", "plugins_failed": failed}

    @app.get("/metrics")
    async def metrics() -> Response:
        # Prometheus scrape: process counters/histograms. Pull-based
        # and unauthenticated by convention (guard at the network layer); it is
        # not an /api route, so the studio authz matrix never applies.
        from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


def _include_unmatrixed_routers(app: FastAPI) -> None:
    """The routers outside the studio authz matrix: `/v1` (API keys), sign-in,
    and the public ingress routes."""
    app.include_router(v1_router)
    app.include_router(usage_v1_router)  # month-to-date spend for API keys
    app.include_router(assets_v1_router)  # a run's saved assets for API keys
    app.include_router(authoring_v1_router)  # Tamtree MCP: the MCP tools' REST twins
    app.include_router(callbacks_v1_router)  # per-flow outbound callbacks
    if sync_router is not None:
        app.include_router(sync_router)  # git sync export/import (admin scope)
    app.include_router(auth_router)
    app.include_router(account_router)  # the caller's own profile (user-profile)
    app.include_router(mfa_router)  # the authenticator-app second factor
    app.include_router(login_providers_router)  # sign-in through identity providers
    app.include_router(identities_router)  # the caller's linked sign-in identities
    if feedback_v1_router is not None:
        app.include_router(feedback_v1_router)  # run feedback + eval-case auto-seed
    if evals_v1_router is not None:
        app.include_router(evals_v1_router)  # Headless eval trigger + poll (API key)
    # The Apps surface for keyed clients (`tamtree app`, `tamtree/publish-action`).
    # Mounted here and *not* with the studio routers below: those carry the
    # session authz matrix, which answers 'Sign in required' to a Bearer key.
    app.include_router(apps_v1_router)  # Scopes, not a session
    app.include_router(webhook_router)  # public trigger ingress
    app.include_router(resume_router)  # Suspended-step callbacks
    app.include_router(widget_runtime_router)  # public embeddable widget runtime


def _include_studio_routers(app: FastAPI) -> None:
    """Every studio router mounts behind the role x endpoint authz matrix
    (`authz.py`) — a session below the route's minimum role gets a 403, and
    an /api route missing from the matrix is denied outright (default deny)."""
    studio_routers = [
        studio_router,
        studio_flows_router,
        # split out of studio_flows_router (L9), in the order they were declared there
        triggers_router,
        versions_router,
        drafts_router,
        draft_test_router,
        step_code_router,
        runs_router,
        conversations_router,
        personas_router,  # personas CRUD
        policies_router,  # policies CRUD
        code_egress_router,  # workspace Code-node egress policy
        email_settings_router,  # workspace mail server (user-profile)
        app_runtime_router,  # per-workspace App Runtime status + provisioning
        apps_router,  # the deployable unit: Apps and their immutable versions (batch 6)
        composer_router,  # workflow-composer chat turns
        assistant_router,  # Ask: the member's own main agent and its topics
        budgets_router,  # budgets + usage summary
        credentials_router,  # credentials store
        targets_router,  # verified targets
        functions_router,  # Cloud Function step: function picker + AWS setup
        aws_setup_router,  # an AWS role connection's setup, per purpose (functions, bedrock)
        records_router,  # Records steps: tabs, columns and a preview of what matches
        oauth_router,  # OAuth2 authorize/callback
        plugins_router,  # community node plugins
        knowledge_router,  # knowledge bases CRUD
        vector_store_connections_router,  # bring-your-own vector stores
        assets_router,  # workspace asset library CRUD + bytes
        endusers_router,  # end-user identity + merge
        memories_router,  # long-term memory inspect/edit/delete
        privacy_router,  # GDPR subject erase
        keys_router,  # /v1 API-key mint/list/revoke
        workspace_router,  # workspace settings, members, invites, audit
        organization_router,  # projects/folders/tags CRUD
        authz_router,  # POST /api/authz/check, GET /api/authz/roles
        model_collections_router,  # ordered model-profile collections
        guardrails_router,  # guardrail rule overrides + judge profile
        guardrail_events_router,  # guardrail decision log feed
        insights_router,  # spend/quality/activity dashboard rollup
        observability_router,  # trace export status + capture/retention config
        change_proposals_router,  # trace-to-fix instruction edits
        extensions_router,  # generic extension inventory + probe
        agents_router,  # agents CRUD (P-AGENTS)
        widgets_router,  # embeddable widget builder CRUD
        plugin_set_router,  # declared plugin set + rollout convergence
        search_router,  # global search over search_documents
    ]
    if models_router is not None:
        studio_routers.append(models_router)  # model profiles + price book
    if skills_router is not None:
        studio_routers.append(skills_router)  # skills CRUD
    if tools_router is not None:
        studio_routers.append(tools_router)  # tools + MCP servers
    if evals_router is not None:
        studio_routers.append(evals_router)  # eval suites + cases CRUD
    if flow_tests_router is not None:
        studio_routers.append(flow_tests_router)  # a flow's own tests
    if feedback_router is not None:
        studio_routers.append(feedback_router)  # feedback list surface
    if feedback_runs_router is not None:
        studio_routers.append(feedback_runs_router)  # a builder's thumb on a turn
    studio_routers.append(turn_try_router)  # try a crew turn on the draft
    if templates_router is not None:
        from tamtree_server.templates.updates import template_updates_router

        studio_routers.append(templates_router)  # template export/import + gallery
        studio_routers.append(template_updates_router)  # managed-template updates
    # Ask hands its messages to the conversation routing every chat uses;
    # wired here, the composition root, so `ask.api` imports no route module.
    app.state.assistant_message_poster = _assistant_message_poster
    app.state.flow_publisher = publish_flow  # `templates.updates.FlowPublisher`
    for router in studio_routers:
        app.include_router(router, dependencies=[Depends(enforce_studio_authz)])
    # Which edition is running: any signed-in member may ask, so it sits outside
    # the role matrix beside `/api/auth/me`.
    app.include_router(edition_router)


def _include_extension_routes(app: FastAPI) -> None:
    # Routes an application extension contributes mount under `/api/x/{name}`,
    # behind the same gate: each needs a row in the extension's
    # `authorization()`, or it is refused. None when no extension is installed.
    for router, prefix, dependencies in extension_routers(enforce_studio_authz):
        app.include_router(router, prefix=prefix, dependencies=dependencies)
    # Its API routes mount under `/v1/x/{name}`, where the `/v1` key gate
    # applies through each route's one `scope()` declaration (checked here, so
    # a route without one is refused rather than mounted open).
    extension_api = extension_api_routers()
    for router, prefix in extension_api:
        app.include_router(router, prefix=prefix)
    # MP4: its MCP tools describe those routes; a tool that does not match one,
    # with the same scope, stops the app here rather than at the first call.
    extension_mcp_tools()
    if extension_api:
        # Its own API document, beside the core's `/v1/openapi.json` and public
        # like it: its paths and the schemas they reach, nothing of the core's.
        api_prefix = extension_api[0][1]

        async def extension_openapi_document(request: Request) -> JSONResponse:
            return JSONResponse(extension_openapi(request.app.openapi(), api_prefix))

        app.add_api_route(
            f"{api_prefix}/openapi.json", extension_openapi_document, include_in_schema=False
        )


def _add_middleware(app: FastAPI, cors_origin: str | None) -> None:
    """In the order they must wrap: each one added later sits outside the
    ones before it."""
    # Audit sweep: one audit_log row per mutating /api request (+);
    # registered before csrf_guard so the CSRF 403 (no session
    # context resolved yet) never reaches it.
    app.middleware("http")(audit_sweep_middleware)

    @app.middleware("http")
    async def csrf_guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Mutations on /api require the studio client header."""
        if (
            request.url.path.startswith("/api")
            and request.method in _MUTATING_METHODS
            and request.headers.get(CSRF_HEADER) != CSRF_VALUE
        ):
            return ApiError(
                403, "forbidden", f"missing {CSRF_HEADER}: {CSRF_VALUE} header"
            ).response()
        return await call_next(request)

    @app.middleware("http")
    async def v1_rate_limit_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Stamp every `/v1` response — a 429 and an SSE stream
        included, which a dependency-injected `Response` would miss — with the
        window `_v1_auth` counted it against."""
        response = await call_next(request)
        if request.url.path.startswith("/v1"):
            response.headers.update(rate_limit_headers(request))
        return response

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[cors_origin or Settings().public_url],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Widget runtime is embedded on arbitrary customer origins, so the
    # locked studio CORS above cannot cover it. Reflect the request Origin for
    # `/v1/widgets/*` **without credentials** (the widget uses a bearer/query
    # `vt_` token, never cookies) — the real authorization is the per-widget
    # origin allowlist + token re-check in `widget_runtime.py`, so reflecting
    # here only lets the browser make the request the server still gates.
    # Added after CORSMiddleware so it is the outermost layer and answers the
    # cross-origin preflight before the locked policy would reject it.
    @app.middleware("http")
    async def widget_cors(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if not request.url.path.startswith("/v1/widgets"):
            return await call_next(request)
        origin = request.headers.get("origin")
        response = (
            Response(status_code=204) if request.method == "OPTIONS" else await call_next(request)
        )
        if origin is not None:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "authorization, content-type"
            response.headers["Access-Control-Max-Age"] = "600"
        return response

    _add_security_headers(app)  # outermost: every response, errors included


def _add_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return exc.response()

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        return ApiError(422, "validation_error", "invalid request", detail=exc.errors()).response()

    @app.exception_handler(CredentialDecryptionError)
    async def credential_decryption_handler(
        request: Request, exc: CredentialDecryptionError
    ) -> JSONResponse:
        # Handled once here rather than at each of the ~5 call sites that reach
        # the credential store. 409: the request is well-formed, it conflicts
        # with the state of the stored secret. The message names the operator
        # action; it carries no plaintext, so prod hygiene is unaffected.
        return ApiError(409, "credential_undecryptable", str(exc)).response()

    @app.exception_handler(StarletteHTTPException)
    async def http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = _STATUS_CODES.get(exc.status_code, "internal")
        return ApiError(exc.status_code, code, str(exc.detail)).response()

    app.add_exception_handler(DBAPIError, _malformed_value_handler)


def create_app(
    deps: V1Deps | None = None,
    auth: AuthDeps | None = None,
    *,
    cors_origin: str | None = None,
) -> FastAPI:
    # The permission catalogue closes before any plugin
    # loads (plugins load in `lifespan`, after this). The application
    # extension's permissions, route rows and path parameters go in first.
    install_extension_authorization()
    freeze_permissions()
    app = FastAPI(title="Tamtree", lifespan=lifespan)
    app.state.v1 = deps
    app.state.auth = auth
    if deps is not None:
        app.state.registry = deps.registry

    _add_ops_routes(app, deps)
    _include_unmatrixed_routers(app)
    _include_studio_routers(app)
    _include_extension_routes(app)
    _add_middleware(app, cors_origin)
    _add_exception_handlers(app)
    _mount_widget(app)  # widget bundle + iframe page, before the SPA catch-all
    _mount_spa(app)  # last: the SPA catch-all must lose to every route above
    return app


# Capability URLs (resume, test capture) never reach the access log.
redact_access_log()
app = create_app()
