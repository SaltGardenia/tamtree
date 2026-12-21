"""`PgAuditSink` — the `AuditSink` backed by `audit_log`.

The sdk's `LoggingAuditSink` default meant every entry recorded through the
hook (the engine's `budget.kill_switch` trips, most visibly) went to the
process log, never the table. This sink replaces that registration at API
boot (`app.create_app` lifespan) and worker boot (`cli.build_runtime_context`)
so hook-recorded events land in the same append-only trail as everything
else.

Two entry classes:
- **workspace-scoped** (`entry.workspace_id` set) — written under that
  workspace's RLS context, visible in `GET /api/audit`;
- **instance-level** (`workspace_id` None; migration 0036) — the boot
  plugin inventory. Invisible to tenant reads by construction (the RLS
  tenant policy never matches NULL); operators read them past RLS.

Fail-open like the audit sweep: entries arrive from paths that must not die
on a DB blip (a worker's finalize activity, boot). A failed write logs a
warning and is dropped — the guarantee is append-only-by-grant, not
guaranteed delivery.
"""

import hashlib
import json
import logging
import uuid

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.hooks import AuditEntry, AuditSink

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.telemetry import record_soft_failure
from tamtree_server.plugins.plugin_set import installed_plugin_set, plugin_set_hash

__all__ = ["PgAuditSink", "record_plugin_inventory"]

logger = logging.getLogger(__name__)

_INSERT = text(
    "INSERT INTO audit_log"
    " (workspace_id, actor_user_id, actor_role, action, target_type, target_id,"
    "  outcome, metadata)"
    " VALUES (:workspace_id, :actor_user_id, :actor_role, :action, :target_type,"
    "  :target_id, 'success', CAST(:metadata AS jsonb))"
)


def _actor(principal: str | None) -> tuple[str | None, str | None]:
    """`"user:{uuid}"` → (uuid, None); `"system:*"` → (None, 'system');
    anything else (api keys, webhooks, absent) → (None, None)."""
    if principal is None:
        return None, None
    kind, _, raw = principal.partition(":")
    if kind == "system":
        return None, "system"
    if kind != "user":
        return None, None
    try:
        return str(uuid.UUID(raw)), None
    except ValueError:
        return None, None


class PgAuditSink:
    """Hook → one `audit_log` row per entry, in its own short
    transaction (never inside a caller's — hook callers don't hold one)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def record(self, entry: AuditEntry) -> None:
        actor_user_id, actor_role = _actor(entry.principal)
        metadata = dict(entry.detail)
        if entry.principal is not None and actor_user_id is None:
            metadata.setdefault("principal", entry.principal)
        try:
            async with self._engine.begin() as conn:
                if entry.workspace_id is not None:
                    await set_tenant(conn, entry.workspace_id)
                await conn.execute(
                    _INSERT,
                    {
                        "workspace_id": entry.workspace_id,
                        "actor_user_id": actor_user_id,
                        "actor_role": actor_role,
                        "action": entry.action,
                        "target_type": entry.resource_type or "instance",
                        "target_id": entry.resource_id,
                        "metadata": json.dumps(metadata),
                    },
                )
        except Exception:
            logger.warning("audit sink write failed (entry dropped)", exc_info=True)
            record_soft_failure("audit.sink")


async def record_plugin_inventory(
    sink: AuditSink, registry: PluginRegistry, *, component: str
) -> None:
    """One instance-level `plugin.inventory` row per boot listing
    every loaded plugin's name, version, manifest hash and declared settings
    keys — the record of what code the instance was actually running, and what
    deployment config it was reading. `component` names the boot surface
    (`api` | `worker`).

    Settings are recorded by **name only, never value**: the point is an
    honest record of what a plugin is configured by, and writing the values into
    an audit row would turn the inventory itself into a config leak.

    Two more fields: `plugin_set` (this component's installed third-party
    distributions as pinned requirement lines) and `plugin_set_hash` over them.
    They are the convergence identity, recorded here so the *history* of what
    each component was running is in the append-only trail — the current-state
    view the rollout endpoint reads lives in `plugin_set_boot_reports`, which the
    app role can actually select from (instance audit rows cannot be read past
    RLS by design, migration 0036).
    """
    loaded_plugins = registry.plugins()
    plugins = [
        {
            "name": loaded.manifest.name,
            "version": loaded.manifest.version,
            "manifest_sha256": hashlib.sha256(
                loaded.manifest.model_dump_json().encode()
            ).hexdigest(),
            "settings": sorted(loaded.manifest.capabilities.settings),
        }
        for loaded in sorted(loaded_plugins.values(), key=lambda p: p.manifest.name)
    ]
    installed = installed_plugin_set(loaded_plugins)
    await sink.record(
        AuditEntry(
            workspace_id=None,
            principal="system:boot",
            action="plugin.inventory",
            resource_type="instance",
            detail={
                "component": component,
                "plugins": plugins,
                "plugin_set": installed,
                "plugin_set_hash": plugin_set_hash(installed),
            },
        )
    )
