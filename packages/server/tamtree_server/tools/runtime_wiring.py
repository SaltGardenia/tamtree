"""Shared `CompositeToolRuntime` composition.

Both the Temporal worker (`cli.build_runtime_context`) and the studio web tier
(the `/api/tools/{id}/test` Inspector) execute tools through the *same* runtime
wiring — code (this app's sandbox) + App (App Runtime) + curated CLI + MCP HTTP + managed
native tools (knowledge.search, memory.read/memory.write) with Postgres
idempotency — so the composition lives here once rather than being duplicated
per entry point.

**This is also the driver selection point** (driver model). Code
execution (the Code node, crew code tools, `code_run`) is built in: it runs in
the built-in code executor when `TAMTREE_CODE_EXECUTOR_URL` is set, otherwise
in this app's own sandbox, and outside dev only where that sandbox can isolate
it. Only an App step goes to the App Runtime. Deciding
it here and nowhere else keeps the studio's Run-Code test and a published run
on the same driver: a step must never behave differently because of where it
was run from.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.tools.mcp_client import AuthResolver
from tamtree_ai.tools.runtime import CompositeToolRuntime
from tamtree_kernel import PluginRegistry
from tamtree_kernel.workspace_runtime import GrpcWorkspaceRuntime, StaticEndpointResolver
from tamtree_plugin_sdk.tools import ToolRuntime, ToolSpec

from tamtree_server.agents.memory_tools import ENTRYPOINT_READ as MEMORY_READ
from tamtree_server.agents.memory_tools import ENTRYPOINT_WRITE as MEMORY_WRITE
from tamtree_server.agents.memory_tools import MemoryReadRuntime, MemoryWriteRuntime
from tamtree_server.apps.runtime import PostgresEndpointResolver, build_channel_credentials
from tamtree_server.apps.runtime_reconciler import build_workspace_runtime_waker
from tamtree_server.ask.tools import ENTRYPOINTS as ASK_ENTRYPOINTS
from tamtree_server.ask.tools import AskWorkspaceRuntime
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.code.executor import CodeExecutorRuntime
from tamtree_server.code.package_store import PgCodePackageStore
from tamtree_server.credentials.builtin_types import merged_credential_types
from tamtree_server.credentials.envelope import credential_auth_headers
from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge.search_tool import ENTRYPOINT as KNOWLEDGE_SEARCH
from tamtree_server.knowledge.search_tool import KnowledgeSearchRuntime
from tamtree_server.models.resolver import PostgresModelResolver
from tamtree_server.platform.idempotency import PostgresIdempotencyStore
from tamtree_server.platform.settings import Settings
from tamtree_server.tools.builtin import (
    CURRENT_DATETIME,
    HTTP_REQUEST,
    WEB_FETCH,
    WEB_SEARCH,
    CodeRunAvailability,
    CurrentDatetimeRuntime,
    HttpRequestRuntime,
    WebFetchRuntime,
    WebSearchRuntime,
)
from tamtree_server.tools.dev import (
    DEV_ACTION_ENTRYPOINT,
    DEV_FAIL_ENTRYPOINT,
    DEV_INBOX_ENTRYPOINT,
    DevActionRuntime,
    DevFailRuntime,
    DevInboxRuntime,
)

__all__ = [
    "bind_node_runtimes",
    "build_app_runtime",
    "build_tool_runtime",
    "configure_code_execution",
]

#: Which node runs on which driver. The Code node is built-in code execution
#: and always runs in this app's sandbox; the App node runs a hosted
#: application in the App Runtime. Named by string rather than imported:
#: `tamtree_nodes` is a plugin (microkernel). Missing from the registry (a
#: kernel boot with no node plugin) is an ordinary miss, not an error.
_CODE_NODE_TYPE = "tamtree.code"
_APP_NODE_TYPE = "tamtree.app"


def bind_node_runtimes(
    registry: PluginRegistry, *, code_runtime: ToolRuntime, app_runtime: ToolRuntime
) -> None:
    """Hand each driver to the node that executes on it.

    The nodes are registered as instances built at import, so without this the
    boot's choice never reaches them: a worker with an App Runtime would still
    run App steps on the instance's own sandbox, which refuses them, and a Code
    step's declared packages would be missing, because the package cache is
    attached to the registry's *tool* singleton, a different object.
    """
    for node_type, runtime in ((_CODE_NODE_TYPE, code_runtime), (_APP_NODE_TYPE, app_runtime)):
        bind = getattr(registry.nodes().get(node_type), "set_runtime", None)
        if bind is not None:
            bind(runtime)


def _build_mcp_auth_resolver(db_engine: AsyncEngine, registry: PluginRegistry) -> AuthResolver:
    """A resolver that turns an mcp_external tool into the auth headers of its
    server's stored credential — read fresh on each call (OAuth auto-refreshes),
    never held on the ToolSpec."""
    provider = registry.credential_providers().get("envelope")

    async def resolve(tool: ToolSpec, workspace_id: str) -> dict[str, str]:
        server_id = tool.mcp_server_id
        if not server_id or provider is None:
            return {}
        async with db_engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT s.credential_id, c.type::text AS auth_type"
                        " FROM mcp_servers s LEFT JOIN credentials c ON c.id = s.credential_id"
                        " WHERE s.id = :id AND s.workspace_id = :ws"
                    ),
                    {"id": server_id, "ws": workspace_id},
                )
            ).first()
        if row is None or row.credential_id is None:
            return {}
        data = await provider.get(workspace_id, str(row.credential_id))
        # Resolved against the merged vocabulary so a named or contributed type
        # authenticates like its `auth_kind` says, not like its name spells.
        spec = merged_credential_types(registry).get(str(row.auth_type))
        return credential_auth_headers(
            str(row.auth_type), data, auth_kind=spec.auth_kind if spec else None
        )

    return resolve


#: `code_run`'s entrypoint: never a native runtime, only checked.
CODE_RUN_ENTRYPOINT = "builtin.code_run"


def build_app_runtime(
    settings: Settings,
    subprocess_runtime: ToolRuntime,
    *,
    db_engine: AsyncEngine | None = None,
) -> ToolRuntime:
    """Which driver runs an App step on this deployment.

    Only App steps. Code steps and `code_run` are built-in code execution and
    always run in this app's own sandbox, whatever is configured here.

    1. **Hosted multi-tenant**: the App Runtime driver, resolving an endpoint
       *per workspace* from `workspace_runtimes`.
    2. **`TAMTREE_APP_RUNTIME_ENDPOINT` set**: the self-host shape, one agent
       container beside the app.
    3. **Neither**: the sandbox, which refuses an App by naming the missing
       App Runtime. An App is an image built for that runtime; there is
       nowhere else to run it.
    """
    endpoint = (settings.app_runtime_endpoint or "").strip()
    if settings.is_hosted_profile():
        if endpoint:
            # One address for every workspace is one pod for every tenant. On
            # hosted multi-tenant that is the failure this wiring exists to
            # prevent, so it is refused at boot rather than discovered later —
            # and refused rather than ignored, because a setting that silently
            # does nothing is how an operator comes to believe it did something.
            raise RuntimeError(
                "TAMTREE_APP_RUNTIME_ENDPOINT is a single-tenant setting and this "
                "deployment is hosted multi-tenant: per-workspace runtime resolution "
                "is required"
            )
        if db_engine is None:
            # The resolver *is* the control plane's database. A hosted process
            # that cannot reach it cannot answer "where does this workspace
            # execute", and answering it wrong is the only failure that matters.
            raise RuntimeError(
                "hosted multi-tenant requires a database engine to resolve each "
                "workspace's App Runtime"
            )
        # Edge ⑦ is mutually authenticated on hosted, or the boot fails: a
        # plaintext dial to a tenant's executor is not a degraded mode of this
        # design, it is a different one.
        credentials = build_channel_credentials(settings)
        return GrpcWorkspaceRuntime(
            PostgresEndpointResolver(
                db_engine,
                credentials=credentials,
                # A scaled-to-zero runtime is woken by the dispatch that
                # wants it, not by the next sweep — a minute of nothing happening
                # would be the cost saving made visible, which is the one thing
                # scale-to-zero must not be.
                waker=build_workspace_runtime_waker(settings=settings, credentials=credentials),
            )
        )
    if not endpoint:
        return subprocess_runtime
    # Self-host may still be configured with mTLS; `None` (nothing configured)
    # leaves the channel insecure, which on a private Compose network is what it
    # looks like rather than something quietly weakened.
    return GrpcWorkspaceRuntime(
        StaticEndpointResolver(endpoint, credentials=build_channel_credentials(settings))
    )


def configure_code_execution(
    subprocess_runtime: ToolRuntime, settings: Settings, *, packages: PgCodePackageStore | None
) -> None:
    """Where code runs, and under which rule.

    Set on the registry's singleton, the one object every code path reaches —
    the Code node (bound below), `code_run` and crew code tools (through the
    composite), Studio "Run code", and knowledge-ingest prep scripts — so no
    path can end up on a different driver or a weaker rule than another.
    """
    set_rule = getattr(subprocess_runtime, "set_isolation_required", None)
    if set_rule is not None:
        set_rule(settings.env != "dev")
    set_executor = getattr(subprocess_runtime, "set_code_executor", None)
    if set_executor is None:
        return
    url = (settings.code_executor_url or "").strip()
    set_executor(CodeExecutorRuntime(url, packages=packages) if url else None)


def build_tool_runtime(
    *,
    db_engine: AsyncEngine,
    registry: PluginRegistry,
    crypto: EnvelopeCrypto,
    models: PostgresModelResolver | None = None,
) -> CompositeToolRuntime:
    """Compose the v1 tool runtime. `models` may be shared with the crew runner
    to avoid a second resolver; when omitted it is built from `crypto`."""
    tools = registry.tools()
    subprocess_runtime = tools["subprocess"]
    if not isinstance(subprocess_runtime, ToolRuntime):
        raise RuntimeError("subprocess tool runtime plugin is missing or invalid")
    # The curated runtime is resolved the same way — out of the registry,
    # never imported — and then handed the backends discovery found. Core's
    # ffmpeg is itself an entry point now, so the in-tree tool and a contributed
    # one arrive by exactly the same route; `register_backends` refuses a clash
    # rather than picking a winner.
    curated_runtime = tools.get("curated")
    if curated_runtime is not None:
        attach_backends = getattr(curated_runtime, "register_backends", None)
        if attach_backends is not None:
            attach_backends(registry.curated_backends())
    # Attach the package cache to the registry's singleton, so the
    # worker and the studio Run Code path share one cache and one code path
    # — a step cannot behave differently depending on where it was run from.
    packages = PgCodePackageStore(db_engine)
    attach = getattr(subprocess_runtime, "set_package_provider", None)
    if attach is not None:
        attach(packages)
    configure_code_execution(subprocess_runtime, Settings(), packages=packages)
    app_runtime = build_app_runtime(Settings(), subprocess_runtime, db_engine=db_engine)
    bind_node_runtimes(registry, code_runtime=subprocess_runtime, app_runtime=app_runtime)
    resolver = models or PostgresModelResolver(db_engine, crypto)
    native_runtimes: dict[str, ToolRuntime] = {
        KNOWLEDGE_SEARCH: KnowledgeSearchRuntime(
            engine=db_engine, registry=registry, models=resolver
        ),
        MEMORY_READ: MemoryReadRuntime(engine=db_engine, registry=registry, models=resolver),
        MEMORY_WRITE: MemoryWriteRuntime(engine=db_engine, registry=registry, models=resolver),
        # The built-ins go out with the same private-range posture as MCP.
        WEB_FETCH: WebFetchRuntime(block_private=Settings().egress_block_private_effective()),
        HTTP_REQUEST: HttpRequestRuntime(block_private=Settings().egress_block_private_effective()),
        CURRENT_DATETIME: CurrentDatetimeRuntime(),
        WEB_SEARCH: WebSearchRuntime(
            engine=db_engine,
            registry=registry,
            block_private=Settings().egress_block_private_effective(),
        ),
    }
    # Ask's read-only workspace tools; each call is checked against its run.
    ask_runtime = AskWorkspaceRuntime(engine=db_engine, public_url=Settings().public_url)
    native_runtimes.update(dict.fromkeys(ASK_ENTRYPOINTS, ask_runtime))
    # Dev-only echo tool for the crew-HiL browser verify; never
    # registered in production, and only the dev seed ever attaches it.
    if Settings().env != "prod":
        native_runtimes[DEV_ACTION_ENTRYPOINT] = DevActionRuntime()
        native_runtimes[DEV_INBOX_ENTRYPOINT] = DevInboxRuntime()
        native_runtimes[DEV_FAIL_ENTRYPOINT] = DevFailRuntime()
    return CompositeToolRuntime(
        code_runtime=subprocess_runtime,
        app_runtime=app_runtime,
        curated_runtime=curated_runtime if isinstance(curated_runtime, ToolRuntime) else None,
        idempotency_factory=lambda workspace_id: PostgresIdempotencyStore(
            db_engine, workspace_id=workspace_id
        ),
        native_runtimes=native_runtimes,
        mcp_auth_resolver=_build_mcp_auth_resolver(db_engine, registry),
        mcp_block_private=Settings().egress_block_private_effective(),
        # `code_run` is left out of a crew where it cannot run.
        availability={
            CODE_RUN_ENTRYPOINT: CodeRunAvailability(
                engine=db_engine, runtime=Settings().code_run_available()
            )
        },
    )
