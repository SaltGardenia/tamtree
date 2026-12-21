"""Digest: the Postgres
`DigestStore` the worker runs on, and the API-side helpers activation, the
trigger panel and the picker use.

The store is the engine's seam (`tamtree_engine.stores.DigestStore`); its
release core mirrors `PostgresRunStore.create_polled_run` — same admission
gates in the same order, run rows and the claim in one transaction — because
a release *is* a trigger fire whose items come from a table instead of a feed.

Everything is workspace-scoped (RLS). The two sweep reads walk
`workspaces` one transaction at a time, as `DbResumeTokenStore.sweep` does,
because the engine role is NOBYPASSRLS.
"""

import contextlib
import json
import logging
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import (
    PER_ITEM_RUN_CAP,
    TQ_IO,
    DigestKey,
    DigestWorkflow,
    DigestWorkflowInput,
    TriggeredRun,
)
from tamtree_engine.digest import (
    DIGEST_SIGNAL,
    DigestRunSpec,
    digest_settings_from_config,
    digest_workflow_id,
)
from tamtree_engine.models import (
    DigestAdded,
    DigestEntry,
    DigestSettings,
    DigestSignal,
    DigestStatus,
)
from tamtree_kernel.ids import uuid7
from temporalio.client import Client as TemporalClient
from temporalio.service import RPCError

from tamtree_server.db.tenant import tenant_tx as _tenant
from tamtree_server.runs.concurrency import concurrency_exceeded
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run
from tamtree_server.runs.store import CREW_TRIGGER_REFUSED, PostgresRunStore, write_trigger_state

__all__ = [
    "PostgresDigestStore",
    "active_digests",
    "cancel_digest_workflows",
    "delete_digest_items",
    "digest_names_in",
    "release_digest_now",
    "resume_digest_workflows",
    "waiting_digest_keys",
]

logger = logging.getLogger(__name__)

DIGEST_TRIGGER_TYPE = "tamtree.digest_trigger"

# The active Digest Trigger of a name: registered (so its flow is active) and
# enabled. Activation keeps names unique among registered triggers, so at most
# one row matches; `LIMIT 1` is belt and braces.
_ACTIVE_TRIGGER = text(
    "SELECT t.id, t.flow_id, t.config FROM triggers t"
    " JOIN flows f ON f.id = t.flow_id"
    " WHERE t.type = 'digest' AND t.enabled AND f.is_active"
    " AND t.config->>'digest_name' = :name"
    " ORDER BY t.id LIMIT 1"
)


async def _settings(conn: AsyncConnection, digest_name: str) -> DigestSettings | None:
    row = (await conn.execute(_ACTIVE_TRIGGER, {"name": digest_name})).first()
    if row is None:
        return None
    return digest_settings_from_config(
        dict(row.config or {}), flow_id=str(row.flow_id), trigger_id=str(row.id)
    )


class PostgresDigestStore:
    """`tamtree_engine.stores.DigestStore` on the engine role."""

    def __init__(self, engine: AsyncEngine, runs: PostgresRunStore) -> None:
        self._engine = engine
        self._runs = runs

    async def add(
        self,
        workspace_id: str,
        digest_name: str,
        *,
        key: str,
        key_hash: str,
        payload: Any,
        source_ref: str | None = None,
    ) -> DigestAdded | None:
        async with _tenant(self._engine, workspace_id) as conn:
            settings = await _settings(conn, digest_name)
            if settings is None:
                return None
            await conn.execute(
                text(
                    "INSERT INTO digest_items"
                    " (id, workspace_id, digest_name, key_hash, key, payload, source_ref)"
                    " VALUES (:id, :ws, :name, :hash, :key, CAST(:payload AS jsonb), :ref)"
                    " ON CONFLICT (workspace_id, source_ref) WHERE source_ref IS NOT NULL"
                    " DO NOTHING"
                ),
                {
                    "id": str(uuid7()),
                    "ws": workspace_id,
                    "name": digest_name,
                    "hash": key_hash,
                    "key": key,
                    "payload": json.dumps(payload, default=str),
                    "ref": source_ref,
                },
            )
            row = (
                await conn.execute(
                    text(
                        "SELECT count(*) AS n, min(added_at) AS first_at FROM digest_items"
                        " WHERE digest_name = :name AND key_hash = :hash"
                        " AND released_run_id IS NULL"
                    ),
                    {"name": digest_name, "hash": key_hash},
                )
            ).one()
        return DigestAdded(
            position=int(row.n),
            first_at=row.first_at or datetime.now(UTC),
            settings=settings,
        )

    async def status(self, key: DigestKey) -> DigestStatus:
        async with _tenant(self._engine, key.workspace_id) as conn:
            settings = await _settings(conn, key.digest_name)
            row = (
                await conn.execute(
                    text(
                        "SELECT count(*) AS n, min(added_at) AS first_at,"
                        " max(added_at) AS last_at FROM digest_items"
                        " WHERE digest_name = :name AND key_hash = :hash"
                        " AND released_run_id IS NULL"
                    ),
                    {"name": key.digest_name, "hash": key.key_hash},
                )
            ).one()
        return DigestStatus(
            settings=settings, count=int(row.n), first_at=row.first_at, last_at=row.last_at
        )

    async def pending(self, key: DigestKey, *, limit: int) -> list[DigestEntry]:
        async with _tenant(self._engine, key.workspace_id) as conn:
            rows = (
                await conn.execute(
                    text(
                        "SELECT id, key, payload, added_at FROM digest_items"
                        " WHERE digest_name = :name AND key_hash = :hash"
                        " AND released_run_id IS NULL"
                        " ORDER BY added_at, id LIMIT :limit"
                    ),
                    {"name": key.digest_name, "hash": key.key_hash, "limit": limit},
                )
            ).all()
        return [
            DigestEntry(id=str(row.id), key=row.key, payload=row.payload, added_at=row.added_at)
            for row in rows
        ]

    async def create_release_runs(
        self, key: DigestKey, settings: DigestSettings, *, specs: list[DigestRunSpec]
    ) -> list[TriggeredRun] | None:
        """See `DigestStore.create_release_runs`. Gate order is
        `create_polled_run`'s: budget, flow active, not a crew, the quota."""
        if not specs:
            return None
        ws = key.workspace_id
        flow_id = settings.flow_id
        if await self._runs.budget_exceeded(ws):
            await self._runs._audit_fire_skip(
                ws, flow_id, trigger="digest", action="budget.kill_switch"
            )
            await self._runs.record_trigger_state(ws, settings.trigger_id, status="skipped")
            return None
        async with _tenant(self._engine, ws) as conn:
            flow = (
                await conn.execute(
                    text(
                        "SELECT f.task_queue, f.is_active, f.flow_type, v.version"
                        " FROM flows f JOIN flow_versions v ON v.id = f.active_version_id"
                        " WHERE f.id = :id"
                    ),
                    {"id": flow_id},
                )
            ).first()
            if flow is None or not flow.is_active:
                await write_trigger_state(conn, settings.trigger_id, status="skipped")
                return None
            if str(flow.flow_type) == "crew":
                await write_trigger_state(
                    conn, settings.trigger_id, status="refused", error=CREW_TRIGGER_REFUSED
                )
                return None
            if not await concurrency_exceeded(conn, ws):
                try:
                    async with conn.begin_nested():
                        results = [
                            await self._insert_release_run(conn, key, flow_id, flow, spec)
                            for spec in specs
                        ]
                        await write_trigger_state(
                            conn, settings.trigger_id, status="ok", fired_delta=len(specs)
                        )
                    return results
                except IntegrityError:  # replayed release: hand back what committed
                    replay = await self._release_runs_in_tx(
                        conn, [s.idempotency_key for s in specs]
                    )
                    if len(replay) != len(specs):
                        raise
                    return replay
        await self._runs._audit_fire_skip(
            ws, flow_id, trigger="digest", action="run.concurrency_skip"
        )
        await self._runs.record_trigger_state(ws, settings.trigger_id, status="skipped")
        return None

    async def _insert_release_run(
        self, conn: AsyncConnection, key: DigestKey, flow_id: str, flow: Any, spec: DigestRunSpec
    ) -> TriggeredRun:
        # The run and its row first; the claim below raises if another
        # release took an item, which rolls both back.
        await admit_run(
            conn,
            NewRun(
                id=spec.run_id,
                workspace_id=key.workspace_id,
                flow_id=flow_id,
                flow_version=int(flow.version),
                trigger_type="digest",
                idempotency_key=spec.idempotency_key,
                input_ref=spec.input_ref,
            ),
            audit=RunAudit(metadata={"digest": key.digest_name, "items": len(spec.item_ids)}),
        )
        # The claim. `released_run_id IS NULL` is the guard: a row another
        # release already took makes the count short, and raising rolls the run
        # row back with it — an item is released once or not at all.
        claimed = await conn.execute(
            text(
                "UPDATE digest_items SET released_run_id = :run, released_at = now()"
                " WHERE id = ANY(CAST(:ids AS uuid[])) AND released_run_id IS NULL"
            ),
            {"run": spec.run_id, "ids": list(spec.item_ids)},
        )
        if (claimed.rowcount or 0) != len(spec.item_ids):
            raise RuntimeError("digest items were claimed by another release")
        return TriggeredRun(
            run_id=spec.run_id, flow_version=int(flow.version), task_queue=str(flow.task_queue)
        )

    async def _release_runs_in_tx(
        self, conn: AsyncConnection, keys: list[str]
    ) -> list[TriggeredRun]:
        rows = (
            await conn.execute(
                text(
                    "SELECT r.id, r.flow_version, f.task_queue"
                    " FROM runs r JOIN flows f ON f.id = r.flow_id"
                    " WHERE r.idempotency_key = ANY(:keys)"
                    " ORDER BY r.idempotency_key"
                ),
                {"keys": keys},
            )
        ).all()
        return [
            TriggeredRun(
                run_id=str(row.id),
                flow_version=int(row.flow_version),
                task_queue=str(row.task_queue),
            )
            for row in rows
        ]

    async def release_runs(
        self, workspace_id: str, *, idempotency_prefix: str
    ) -> list[TriggeredRun]:
        """The exact candidate keys, never a `LIKE` — see `poll_fire_runs`."""
        keys = [f"{idempotency_prefix}{index}" for index in range(PER_ITEM_RUN_CAP)]
        async with _tenant(self._engine, workspace_id) as conn:
            return await self._release_runs_in_tx(conn, keys)

    async def _workspaces(self) -> list[str]:
        async with self._engine.begin() as conn:
            return [
                str(ws) for ws in (await conn.execute(text("SELECT id FROM workspaces"))).scalars()
            ]

    async def stranded(self, *, grace_s: int, limit_per_workspace: int) -> list[DigestKey]:
        now = datetime.now(UTC)
        keys: list[DigestKey] = []
        for ws in await self._workspaces():
            async with _tenant(self._engine, ws) as conn:
                groups = (
                    await conn.execute(
                        text(
                            "SELECT digest_name, key_hash, min(added_at) AS first_at"
                            " FROM digest_items WHERE released_run_id IS NULL"
                            " GROUP BY digest_name, key_hash"
                            " ORDER BY min(added_at) LIMIT :limit"
                        ),
                        {"limit": limit_per_workspace},
                    )
                ).all()
                settings_by_name: dict[str, DigestSettings | None] = {}
                for group in groups:
                    name = str(group.digest_name)
                    if name not in settings_by_name:
                        settings_by_name[name] = await _settings(conn, name)
                    settings = settings_by_name[name]
                    if settings is None:
                        continue  # inactive: waiting for activation, not stranded
                    cutoff = now - timedelta(seconds=settings.max_wait_seconds + grace_s)
                    if group.first_at < cutoff:
                        keys.append(
                            DigestKey(workspace_id=ws, digest_name=name, key_hash=group.key_hash)
                        )
        return keys

    async def prune_released(self, *, before: datetime, limit_per_workspace: int) -> int:
        deleted = 0
        for ws in await self._workspaces():
            async with _tenant(self._engine, ws) as conn:
                result = await conn.execute(
                    text(
                        "DELETE FROM digest_items WHERE id IN ("
                        " SELECT id FROM digest_items WHERE released_at < :before"
                        " LIMIT :limit)"
                    ),
                    {"before": before, "limit": limit_per_workspace},
                )
                deleted += result.rowcount or 0
        return deleted


# -- API side ------------------------------------------------------------------


def digest_names_in(nodes: Iterable[Any]) -> list[str]:
    """The digest names a definition's Digest Triggers carry."""
    names: list[str] = []
    for node in nodes:
        if node.type != DIGEST_TRIGGER_TYPE:
            continue
        name = node.params.get("digest_name")
        if isinstance(name, str) and name.strip() and name.strip() not in names:
            names.append(name.strip())
    return names


async def active_digests(conn: AsyncConnection) -> list[Any]:
    """Every active digest in the workspace, for the Add to Digest picker."""
    return list(
        (
            await conn.execute(
                text(
                    "SELECT t.id, t.config->>'digest_name' AS digest_name, t.flow_id,"
                    " f.name AS flow_name FROM triggers t JOIN flows f ON f.id = t.flow_id"
                    " WHERE t.type = 'digest' AND t.enabled AND f.is_active"
                    " ORDER BY t.config->>'digest_name'"
                )
            )
        ).all()
    )


async def waiting_digest_keys(conn: AsyncConnection, digest_names: list[str]) -> list[Any]:
    """Waiting keys per digest: count, first and last time. Oldest first."""
    if not digest_names:
        return []
    return list(
        (
            await conn.execute(
                text(
                    "SELECT digest_name, key_hash, min(key) AS key, count(*) AS count,"
                    " min(added_at) AS first_at, max(added_at) AS last_at"
                    " FROM digest_items WHERE released_run_id IS NULL"
                    " AND digest_name = ANY(:names)"
                    " GROUP BY digest_name, key_hash ORDER BY min(added_at)"
                ),
                {"names": digest_names},
            )
        ).all()
    )


async def _signal(temporal: TemporalClient, key: DigestKey, signal: str, args: list[Any]) -> None:
    await temporal.start_workflow(
        DigestWorkflow.run,
        DigestWorkflowInput(key=key),
        id=digest_workflow_id(key),
        task_queue=TQ_IO,
        start_signal=signal,
        start_signal_args=args,
    )


async def resume_digest_workflows(
    temporal: TemporalClient | None, workspace_id: str, keys: list[Any]
) -> None:
    """On activation, start (or nudge) a workflow for every key with waiting
    rows, so items held while the flow was off are released by the usual rule.
    Called **after** the activation commits — a workflow that read the trigger
    before then would find no active digest and end. Best-effort: a key this
    misses is the hourly sweep's."""
    if temporal is None:
        return
    for row in keys:
        key = DigestKey(
            workspace_id=workspace_id, digest_name=str(row.digest_name), key_hash=str(row.key_hash)
        )
        try:
            await _signal(temporal, key, DIGEST_SIGNAL, [DigestSignal(added_at=row.last_at)])
        except RPCError as error:
            logger.warning("digest %s: could not resume a key: %s", key.digest_name, error)


async def cancel_digest_workflows(
    temporal: TemporalClient | None, workspace_id: str, keys: list[Any]
) -> None:
    """On deactivation, stop the keys' workflows. Their rows stay waiting
    for the next activation. Best-effort and after commit: a workflow that is
    missed finds no active digest at its next read and ends by itself."""
    if temporal is None:
        return
    for row in keys:
        key = DigestKey(
            workspace_id=workspace_id, digest_name=str(row.digest_name), key_hash=str(row.key_hash)
        )
        with contextlib.suppress(RPCError):
            await temporal.get_workflow_handle(digest_workflow_id(key)).cancel()


async def release_digest_now(
    temporal: TemporalClient, workspace_id: str, digest_name: str, key_hashes: list[str]
) -> None:
    """*Release now*: the key's workflow skips the rest of its wait. A
    key whose workflow is not running (its signal was lost) is started too."""
    for key_hash in key_hashes:
        key = DigestKey(workspace_id=workspace_id, digest_name=digest_name, key_hash=key_hash)
        await _signal(temporal, key, "release_now", [])


async def delete_digest_items(conn: AsyncConnection, digest_names: list[str]) -> None:
    """Deleting a flow deletes its digests' waiting items — unless another
    flow's active Digest Trigger now holds the name, in which case they are
    that digest's items."""
    if not digest_names:
        return
    await conn.execute(
        text(
            "DELETE FROM digest_items d WHERE d.released_run_id IS NULL"
            " AND d.digest_name = ANY(:names) AND NOT EXISTS ("
            " SELECT 1 FROM triggers t WHERE t.type = 'digest'"
            " AND t.config->>'digest_name' = d.digest_name)"
        ),
        {"names": digest_names},
    )
