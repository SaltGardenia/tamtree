"""The `tamtree webhook` role as its own small app.

The trigger ingress alone (webhooks, test captures and a suspended step's
resume URL): no session auth, no studio, no `/v1`. It used to be built in
`app.py` and to share the api's lifespan, so serving one route loaded every
router, discovered every plugin and carried litellm (~250 MB on a production deployment).
What its routes read off `app.state.v1` is the runtime engine, the Temporal runs
client, the event stream, the object store and the credential crypto, and
`app.state.rate_limiter` for the resume route. The lifespan here builds those
and nothing else, behind the same boot guards as the api.

No plugin registry is discovered. `V1Deps.registry` is an empty one, since no
webhook path reads it (`test_import_budget` keeps it that way), with one
exception, settled as: when `OTEL_TRACES_EXPORTER` names an exporter that a
plugin supplies, only the telemetry-exporter family is discovered to build it.

`app.py` re-exports `create_webhook_app` and `webhook_app` for the tests and
callers that import them from there.
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from tamtree_kernel import PluginRegistry

from tamtree_server.audit.access_log import redact_access_log
from tamtree_server.platform.deps import V1Deps
from tamtree_server.platform.http_common import add_security_headers, install_error_envelope
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.resume_route import resume_router
from tamtree_server.webhooks.ingress import webhook_router

__all__ = ["create_webhook_app", "webhook_app", "webhook_lifespan"]

logger = logging.getLogger("tamtree.webhook")

#: Exporters core builds in-tree (`telemetry._build_exporter`); any other name
#: is a plugin's.
_BUILT_IN_EXPORTERS = frozenset({"", "none", "console", "otlp"})


def _telemetry_registry(settings: Settings) -> PluginRegistry | None:
    """A registry holding only the telemetry exporters, and only when the
    configured exporter is a plugin's. `None` otherwise, which is what
    `configure_telemetry` expects for the built-in ones."""
    kind = (settings.otel_traces_exporter or "").strip().lower()
    if kind in _BUILT_IN_EXPORTERS:
        return None
    from tamtree_plugin_sdk import GROUP_TELEMETRY_EXPORTERS

    from tamtree_server.plugins.boot import build_registry

    return build_registry(settings, groups=frozenset({GROUP_TELEMETRY_EXPORTERS}))


@asynccontextmanager
async def webhook_lifespan(app: FastAPI) -> AsyncIterator[None]:
    from redis.asyncio import Redis
    from temporalio.client import Client
    from temporalio.contrib.pydantic import pydantic_data_converter

    from tamtree_server.auth.crypto import EnvelopeCrypto, resolve_root_key
    from tamtree_server.db import (
        check_schema_revision,
        create_engine,
        require_non_superuser,
        resolve_default_workspace,
    )
    from tamtree_server.platform.objectstore import build_object_store
    from tamtree_server.platform.ratelimit import KeyRateLimiter
    from tamtree_server.platform.telemetry import configure_telemetry
    from tamtree_server.runs.events import RedisRunEventStream
    from tamtree_server.runs.run_events import PersistentRunEventSink

    settings = Settings()
    # as in the api: requests run on the non-owner runtime
    # login.: and this process, the most exposed one, holds no owner
    # connection at all.
    engine = create_engine(
        settings.runtime_database_url(),
        **settings.db_pool(),
        server_settings=settings.db_session_settings(),
    )
    try:
        await require_non_superuser(engine, component="webhook", env=settings.env)
        # warning-only like the api: refusing to accept a delivery during a
        # migration would turn a rolling deploy into lost events.
        await check_schema_revision(engine, component="webhook", fatal=False)
    except RuntimeError:
        raise
    except Exception as exc:  # runtime DB not up yet in dev — guard runs best-effort
        logger.warning("runtime-role boot guard skipped (database unavailable): %s", exc)
    crypto = EnvelopeCrypto(resolve_root_key(settings))
    object_store = build_object_store(
        settings.object_store_url,
        multi_node=settings.multi_node,
        s3_endpoint_url=settings.s3_endpoint_url,
        s3_region=settings.s3_region,
    )
    configure_telemetry(settings, component="webhook", registry=_telemetry_registry(settings))
    app.state.settings = settings
    try:
        workspace_id = await resolve_default_workspace(
            engine, owner_url=settings.database_url, may_create=settings.env != "prod"
        )
    except Exception as exc:  # DB may not be up yet in dev
        logger.warning("default-workspace bootstrap skipped (database unavailable): %s", exc)
        workspace_id = None

    if getattr(app.state, "v1", None) is None and workspace_id is not None:
        try:
            # `tamtree_engine.temporal.connect` with the same converter, called
            # directly: that module registers every activity, and this role
            # starts workflows by name without running any.
            temporal: Client | None = await Client.connect(
                settings.temporal_address,
                namespace=settings.temporal_namespace_runs,
                data_converter=pydantic_data_converter,
            )
        except Exception as exc:  # Temporal may not be up yet in dev
            logger.warning("temporal unavailable at boot; webhook runs will fail: %s", exc)
            temporal = None
        app.state.v1 = V1Deps(
            db=engine,
            registry=PluginRegistry(),
            workspace_id=str(workspace_id),
            temporal=temporal,
            # as in the api: Redis is the live transport and the sink
            # persists each lifecycle event, so a trace outlives the stream.
            events=PersistentRunEventSink(
                RedisRunEventStream(Redis.from_url(settings.redis_url)),
                engine,
                object_store=object_store,
            ),
            object_store=object_store,
            crypto=crypto,
        )
        # The resume route's per-token throttle (fail-open, like the api's).
        app.state.rate_limiter = KeyRateLimiter(Redis.from_url(settings.redis_url))
    yield
    await engine.dispose()


def create_webhook_app(deps: V1Deps | None = None) -> FastAPI:
    """The trigger ingress, with the error envelope and the headers the
    full app has. `deps` injected (tests) skips the lifespan's wiring."""
    app = FastAPI(title="Tamtree Webhook Ingress", lifespan=webhook_lifespan)
    app.state.v1 = deps
    app.state.auth = None
    if deps is not None:
        app.state.registry = deps.registry

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(webhook_router)
    # The one other public, unauthenticated ingress — a suspended
    # step's resume URL. The token is the credential.
    app.include_router(resume_router)
    add_security_headers(app)
    install_error_envelope(app)
    return app


# Capability URLs (resume, test capture) never reach the access log; the api
# does the same in `app.py`, which this role no longer imports.
redact_access_log()
webhook_app = create_webhook_app()
