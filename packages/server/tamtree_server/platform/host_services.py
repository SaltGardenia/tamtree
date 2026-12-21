"""`ServerHostServices` — the real `HostServices` behind `registry.host`.

Built once in `plugin_boot.build_registry` and handed to `PluginRegistry(host=…)`,
so the API and the worker both get it from the one secure boot path that already
exists. Everything here composes pieces the server already owns; nothing
new is invented except the settings allowlist and the `database` gate.
"""

import logging
import os
import sys
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRefusedError, PluginRegistry
from tamtree_kernel.breaker import BreakerBoard, BreakerPolicy
from tamtree_plugin_sdk.host import ObjectStoreHandle, UsageEntry
from tamtree_plugin_sdk.http_client import SafeHttpClient

from tamtree_server.db.tenant import set_tenant
from tamtree_server.knowledge.retrieval_budget import RetrievalBudget
from tamtree_server.platform.settings import Settings
from tamtree_server.platform.telemetry import record_soft_failure

logger = logging.getLogger(__name__)

__all__ = ["SETTING_ALLOWLIST", "ServerHostServices"]

# The core settings any plugin may read. Deliberately a short list rather
# than a filter, because `Settings` also holds the root key, the JWT secret and
# every database URL: an open reader would be a secret reader. The two Qdrant
# keys are here because the Qdrant adapter already reads exactly them, and they
# are what lets that adapter live outside `packages/server`. Anything not listed
# returns `None` — never an error, so a plugin can probe for optional config.
#
# Empty since. Its two entries were `TAMTREE_QDRANT_URL` /
# `TAMTREE_QDRANT_API_KEY`, the instance-wide Qdrant that every knowledge base
# now replaces with a connection of its own. Kept as the mechanism, not
# as a template: a new vendor key does not belong here — it belongs in that
# vendor's manifest as a declared setting.
SETTING_ALLOWLIST: frozenset[str] = frozenset()

# Modules whose frames are transparent when resolving "who called `db()`" — this
# module is the only one between the plugin and the gate.
_TRANSPARENT_MODULES = frozenset({__name__})


class ServerHostServices:
    """`HostServices` over the server's existing credential provider, HTTP
    client, object store, usage ledger, settings and engine."""

    def __init__(
        self,
        *,
        settings: Settings,
        engine: AsyncEngine,
        object_store: ObjectStoreHandle | None = None,
    ) -> None:
        self._settings = settings
        self._engine = engine
        self._object_store = object_store
        # This process's view of each knowledge store,
        # and the budget retrieval calls run inside. Not on the SDK's
        # `HostServices` Protocol: core reads them, plugins have no use for them.
        self.breakers = BreakerBoard(
            policy=BreakerPolicy(
                failure_threshold=settings.kb_breaker_failures,
                window_s=settings.kb_breaker_window_s,
                cooldown_s=settings.kb_breaker_cooldown_s,
            )
        )
        self.retrieval_budget = RetrievalBudget(
            timeout_s=settings.retrieval_timeout_s,
            retries=settings.retrieval_retries,
            backoff_s=settings.retrieval_backoff_s,
        )
        self._registry: PluginRegistry | None = None
        self._setting_fields = {
            str(field.validation_alias): name
            for name, field in Settings.model_fields.items()
            if isinstance(field.validation_alias, str)
        }

    def bind(self, registry: PluginRegistry) -> None:
        """Attach the registry the host belongs to.

        Deferred rather than passed to `__init__` because the two are mutually
        referential: the registry holds the host, and the host resolves the
        credential provider and the caller's manifest *through* the registry.
        Called by `build_registry` before `discover()`, so a plugin can use the
        host from its `register()`."""
        self._registry = registry

    # -- credentials -------------------------------------------------------

    async def credential(self, workspace_id: str, credential_id: str) -> dict[str, str]:
        provider = self._credential_provider()
        data: dict[str, str] = await provider.get(workspace_id, credential_id)
        return data

    def _credential_provider(self) -> Any:
        if self._registry is None:
            raise RuntimeError("host is not bound to a registry — no credential provider")
        providers = self._registry.credential_providers()
        if not providers:
            raise RuntimeError("no credential provider is registered")
        # Last registration wins — the same ordering every other
        # family resolution uses, so a Vault provider replacing the envelope
        # default is picked up here too.
        return list(providers.values())[-1]

    # -- http / object store -----------------------------------------------

    def http(self) -> SafeHttpClient:
        return SafeHttpClient()

    def object_store(self) -> ObjectStoreHandle:
        if self._object_store is None:
            raise RuntimeError("this host has no object store configured")
        return self._object_store

    # -- usage ledger ------------------------------------------------------

    async def ledger(self, entry: UsageEntry) -> None:
        """Append one `usage_ledger` row, scoped so FORCE RLS applies.

        Best-effort by contract: a failed ledger write is logged, never raised,
        because losing a cost row must not fail the step that incurred it. The
        `NOT EXISTS` guard mirrors `runstore`'s so an at-least-once activity
        retry cannot double-count.
        """
        try:
            async with self._engine.begin() as conn:
                await set_tenant(conn, entry.workspace_id)
                await conn.execute(
                    text(
                        "INSERT INTO usage_ledger (workspace_id, run_id, node_id,"
                        " provider, model, tokens_in, tokens_out, cost_usd)"
                        " SELECT :workspace_id, :run_id, :node_id, :provider,"
                        " :model, :tokens_in, :tokens_out, :cost_usd"
                        " WHERE NOT EXISTS (SELECT 1 FROM usage_ledger"
                        # `IS NOT DISTINCT FROM`, not `=`. Ingest spend
                        # carries a NULL run_id (0075), and `NULL = NULL` is
                        # NULL — so `=` would make this guard always pass and
                        # silently stop deduplicating for exactly those rows.
                        " WHERE run_id IS NOT DISTINCT FROM :run_id"
                        " AND node_id = :node_id)"
                    ),
                    entry.model_dump(),
                )
        except Exception as exc:  # never fail a caller over a ledger row
            logger.warning("host.ledger() write failed for run %s: %s", entry.run_id, exc)
            record_soft_failure("money.host_ledger")

    # -- settings ----------------------------------------------------------

    def setting(self, key: str) -> str | None:
        """A core-allowlisted key, or one this instance's plugins declared.

        Declared keys resolve from the **process environment**, not from
        `Settings`. That is the point of the whole task: a third party's
        deployment config must not require a field in core's settings model, or
        the pattern reappears one vendor at a time. A test asserts no declared
        key is a `Settings` field, so nobody later "helpfully" promotes one.
        """
        if key in SETTING_ALLOWLIST:
            field = self._setting_fields.get(key)
            if field is None:
                return None
            value = getattr(self._settings, field, None)
            return str(value) if value not in (None, "") else None
        if self._registry is not None and key in self._registry.plugin_settings():
            declared = os.environ.get(key)
            return declared if declared else None
        return None

    # -- gated database handle --------------------------------------

    def db(self) -> Any:
        """The `AsyncEngine`, if the calling plugin declared `database`."""
        self.check_database_permission(_caller_module())
        return self._engine

    def check_database_permission(self, module: str) -> None:
        """Refuse `db()` unless `module`'s plugin declared the permission.

        Fail-closed on an unattributable caller: `db()` is the one handle that
        can bypass FORCE RLS, so "we cannot tell who is asking" is not a reason
        to hand it over. Core server code is refused too — it is registered as
        the `tamtree-server` plugin and does not declare `database`, and it has
        no need for this path because it holds the engine directly.

        As honest as: this is a declaration check, not a sandbox. An
        in-process plugin that wanted an engine could construct one. What the
        permission buys is that the boot inventory and the marketplace listing
        name every plugin that asked.
        """
        plugin = self._registry.plugin_for_module(module) if self._registry else None
        if plugin is None:
            raise PluginRefusedError(
                f"host.db() called from {module!r}, which is not a discovered plugin — "
                "the raw database handle is only handed to a plugin whose manifest "
                "declares the 'database' permission"
            )
        if "database" not in plugin.manifest.capabilities.permissions:
            raise PluginRefusedError(
                f"plugin {plugin.manifest.name!r} called host.db() without declaring the "
                "'database' permission in its tamtree-plugin.toml — undeclared capability, "
                "refused. `database` is a self-host / verified-image mechanism"
            )


def _caller_module(depth: int = 2) -> str:
    """The `__name__` of the first frame outside this module.

    `depth` starts past `_caller_module` and its caller (`db`); the loop then
    skips any further frames belonging to this module, so an internal
    refactor cannot silently start attributing the call to the wrong package.
    """
    frame = sys._getframe(depth)
    while frame is not None and frame.f_globals.get("__name__") in _TRANSPARENT_MODULES:
        frame = frame.f_back  # type: ignore[assignment]
    return str(frame.f_globals.get("__name__", "")) if frame is not None else ""
