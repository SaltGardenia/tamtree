"""Digest: collect items across runs and release them once.

Two ends joined by a name. *Add to Digest* writes the item to `digest_items`
and then signals a `DigestWorkflow` whose id is `(workspace, digest name,
key)`; the workflow restarts its timer on every signal and releases at
`min(last + quiet, first + max_wait)` or once `max_items` are waiting, by
starting a run of the flow that carries the *Digest Trigger* of that name.

This module holds what both ends share and what is not workflow code: the
limits, the pure release rule, the key hash, the node-facing handle
(`ctx.digests`) and the in-memory store the local runner and the tests use.
The Postgres store is the server's (`tamtree_server.runs.digests`).
"""

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import NodeConfigurationError

from tamtree_engine.models import (
    DigestAdded,
    DigestEntry,
    DigestKey,
    DigestSettings,
    DigestSignal,
    DigestStatus,
    DigestWorkflowInput,
    TriggeredRun,
)
from tamtree_engine.runtime import TQ_DEFAULT, TQ_IO
from tamtree_engine.stores import DigestStore

__all__ = [
    "DEFAULT_MAX_ITEMS",
    "DEFAULT_MAX_WAIT_SECONDS",
    "DEFAULT_QUIET_SECONDS",
    "DIGEST_ITEM_MAX_BYTES",
    "DIGEST_NAME_PATTERN",
    "DIGEST_SIGNAL",
    "DIGEST_WORKFLOW",
    "MAX_DIGEST_ITEMS",
    "MAX_DIGEST_TRIGGERS_PER_WORKSPACE",
    "DigestHandle",
    "DigestRunSpec",
    "DigestSignaller",
    "InMemoryDigestStore",
    "digest_key_hash",
    "digest_settings_from_config",
    "digest_workflow_id",
    "release_due_at",
    "release_payload",
]

logger = logging.getLogger(__name__)

# Limits. An item is one JSON value of at most 64 KB, a release takes at most
# 1,000 of them (so one release can never outgrow a run's input), and a
# workspace has at most 50 digests (which bounds its long-lived workflows).
DIGEST_ITEM_MAX_BYTES = 64 * 1024
MAX_DIGEST_ITEMS = 1000
MAX_DIGEST_TRIGGERS_PER_WORKSPACE = 50

# Owner decision 2 (2026-10-08): 15 minutes quiet, an hour at most, 100 items.
DEFAULT_QUIET_SECONDS = 900
DEFAULT_MAX_WAIT_SECONDS = 3600
DEFAULT_MAX_ITEMS = 100

# Letters, digits, `-` and `_`. The name is part of a Temporal workflow id and is
# shown in a picker, so nothing that needs escaping in either place.
DIGEST_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Referenced by name rather than by class from the activity side: the workflow
# module imports the activities, so the reverse import would be a cycle.
DIGEST_WORKFLOW = "DigestWorkflow"
DIGEST_SIGNAL = "item_added"


def digest_key_hash(key: str) -> str:
    """sha256 of the key, 32 hex characters. The key itself can be anything an
    expression produced — an email address, a URL — so it never goes into a
    workflow id; the hash does."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


def digest_workflow_id(key: DigestKey) -> str:
    return f"digest-{key.workspace_id}-{key.digest_name}-{key.key_hash}"


def release_due_at(*, first_at: datetime, last_at: datetime, settings: DigestSettings) -> datetime:
    """`min(last + quiet, first + max_wait)`. The count rule
    (`count >= max_items`) is the caller's, because it releases *now*."""
    return min(
        last_at + timedelta(seconds=settings.quiet_seconds),
        first_at + timedelta(seconds=settings.max_wait_seconds),
    )


def digest_settings_from_config(
    config: dict[str, Any], *, flow_id: str, trigger_id: str
) -> DigestSettings:
    """A Digest Trigger's `triggers.config` (its node params) as the release
    rule. Activation has already validated the numbers; the defaults only
    cover a row written before a param existed."""

    def number(name: str, default: float) -> float:
        try:
            return float(config.get(name, default))
        except (TypeError, ValueError):
            return default

    fire_mode = config.get("fire_mode")
    return DigestSettings(
        flow_id=flow_id,
        trigger_id=trigger_id,
        quiet_seconds=number("quiet_seconds", DEFAULT_QUIET_SECONDS),
        max_wait_seconds=number("max_wait_seconds", DEFAULT_MAX_WAIT_SECONDS),
        max_items=int(number("max_items", DEFAULT_MAX_ITEMS)),
        fire_mode="per_key_item" if fire_mode == "per_key_item" else "batch",
    )


def release_payload(key: str, entries: list[DigestEntry], *, truncated: bool) -> dict[str, Any]:
    """The one item a release starts its run with:
    `{key, items, count, firstAt, lastAt, truncated}`."""
    return {
        "key": key,
        "items": [entry.payload for entry in entries],
        "count": len(entries),
        "firstAt": entries[0].added_at.isoformat() if entries else None,
        "lastAt": entries[-1].added_at.isoformat() if entries else None,
        "truncated": truncated,
    }


@dataclass(frozen=True)
class DigestRunSpec:
    """One run a release will create. Like `PolledRunSpec`, the id is made
    before the admission transaction so the trigger item can be written at
    `input_ref` first; `item_ids` are the rows this run claims."""

    run_id: str
    idempotency_key: str
    input_ref: str
    item_ids: tuple[str, ...]


SignalFn = Callable[[DigestKey, datetime], Awaitable[None]]


class DigestSignaller:
    """`signal_with_start` on a key's `DigestWorkflow`, through a runs-namespace
    client connected on first use (the `EvalActivities._client` pattern; a test
    injects its environment's client through `client_factory`)."""

    def __init__(self, client_factory: Callable[[], Awaitable[Any]]) -> None:
        self._client_factory = client_factory
        self._client: Any | None = None

    async def __call__(self, key: DigestKey, added_at: datetime) -> None:
        if self._client is None:
            self._client = await self._client_factory()
        await self._client.start_workflow(
            DIGEST_WORKFLOW,
            DigestWorkflowInput(key=key),
            id=digest_workflow_id(key),
            task_queue=TQ_IO,
            start_signal=DIGEST_SIGNAL,
            start_signal_args=[DigestSignal(added_at=added_at)],
        )


class DigestHandle:
    """What `ctx.digests` is for one step: add an item, then signal its key.

    First-party only — deliberately not on the plugin-SDK `ExecutionContext`
    Protocol, which is a versioned contract third parties implement (DG0).

    The row is written **before** the signal: if the signal is lost, the
    row is still there and the hourly sweep re-signals its key. So a failed
    signal is logged, not raised — failing the step would have the retry add
    the item a second time for no gain."""

    def __init__(
        self,
        *,
        store: DigestStore,
        signal: SignalFn | None,
        workspace_id: str,
        source_prefix: str,
    ) -> None:
        self._store = store
        self._signal = signal
        self._workspace_id = workspace_id
        self._source_prefix = source_prefix

    async def add(self, digest: str, key: str, item: Any, *, index: int) -> dict[str, Any]:
        if not isinstance(digest, str) or not DIGEST_NAME_PATTERN.match(digest):
            raise NodeConfigurationError(
                "choose a digest — the name of a Digest Trigger in this workspace"
            )
        key = "" if key is None else str(key)
        try:
            size = len(json.dumps(item, default=str).encode("utf-8"))
        except (TypeError, ValueError) as error:
            raise NodeConfigurationError(f"the item is not JSON: {error}") from error
        if size > DIGEST_ITEM_MAX_BYTES:
            raise NodeConfigurationError(
                f"the item is {size:,} bytes; a digest item can be at most "
                f"{DIGEST_ITEM_MAX_BYTES // 1024} KB — keep only the fields you need"
            )
        key_hash = digest_key_hash(key)
        added = await self._store.add(
            self._workspace_id,
            digest,
            key=key,
            key_hash=key_hash,
            payload=item,
            source_ref=f"{self._source_prefix}{index}",
        )
        if added is None:
            raise NodeConfigurationError(
                f"there is no active Digest Trigger named {digest!r} — turn on the "
                "workflow that starts with it, or choose another digest"
            )
        now = datetime.now(UTC)
        digest_key = DigestKey(
            workspace_id=self._workspace_id, digest_name=digest, key_hash=key_hash
        )
        if self._signal is not None:
            try:
                await self._signal(digest_key, now)
            except Exception as error:  # The sweep re-signals a stranded key
                logger.warning("digest %s: signal failed, the sweep will retry: %s", digest, error)
        release_at = (
            now
            if added.position >= added.settings.max_items
            else release_due_at(first_at=added.first_at, last_at=now, settings=added.settings)
        )
        return {
            "digest": digest,
            "key": key,
            "position": added.position,
            "releaseAt": release_at.isoformat(),
        }


@dataclass
class _Row:
    id: str
    workspace_id: str
    digest_name: str
    key_hash: str
    key: str
    payload: Any
    added_at: datetime
    source_ref: str | None = None
    released_run_id: str | None = None
    released_at: datetime | None = None


@dataclass
class _Trigger:
    flow_id: str
    trigger_id: str
    config: dict[str, Any]
    active: bool = True
    flow_version: int = 1
    task_queue: str = TQ_DEFAULT


@dataclass
class InMemoryDigestStore:
    """`DigestStore` for the CLI local runner and the engine tests. Same rules
    as the Postgres store — claim only unreleased rows, refuse when admission
    says no, hand a replayed release its runs back — without a database."""

    rows: list[_Row] = field(default_factory=list)
    triggers: dict[tuple[str, str], _Trigger] = field(default_factory=dict)
    runs: dict[str, TriggeredRun] = field(default_factory=dict)  # idempotency key -> run
    admit: bool = True  # False = admission refuses (budget, quota)
    # Where `added_at` comes from. A time-skipping test points it at the test
    # environment's clock, so a row's age and the workflow's `now()` agree.
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(UTC))

    def register(
        self, workspace_id: str, digest_name: str, *, flow_id: str, config: dict[str, Any]
    ) -> None:
        self.triggers[(workspace_id, digest_name)] = _Trigger(
            flow_id=flow_id, trigger_id=str(uuid7()), config=config
        )

    def _settings(self, workspace_id: str, digest_name: str) -> DigestSettings | None:
        trigger = self.triggers.get((workspace_id, digest_name))
        if trigger is None or not trigger.active:
            return None
        return digest_settings_from_config(
            trigger.config, flow_id=trigger.flow_id, trigger_id=trigger.trigger_id
        )

    def _waiting(self, key: DigestKey) -> list[_Row]:
        return sorted(
            (
                row
                for row in self.rows
                if row.workspace_id == key.workspace_id
                and row.digest_name == key.digest_name
                and row.key_hash == key.key_hash
                and row.released_run_id is None
            ),
            key=lambda row: (row.added_at, row.id),
        )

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
        settings = self._settings(workspace_id, digest_name)
        if settings is None:
            return None
        digest_key = DigestKey(
            workspace_id=workspace_id, digest_name=digest_name, key_hash=key_hash
        )
        existing = next(
            (r for r in self.rows if source_ref and r.source_ref == source_ref),
            None,
        )
        if existing is None:
            self.rows.append(
                _Row(
                    id=str(uuid7()),
                    workspace_id=workspace_id,
                    digest_name=digest_name,
                    key_hash=key_hash,
                    key=key,
                    payload=payload,
                    added_at=self.clock(),
                    source_ref=source_ref,
                )
            )
        waiting = self._waiting(digest_key)
        if not waiting:  # a replayed add whose row was already released
            return DigestAdded(position=0, first_at=self.clock(), settings=settings)
        return DigestAdded(position=len(waiting), first_at=waiting[0].added_at, settings=settings)

    async def status(self, key: DigestKey) -> DigestStatus:
        waiting = self._waiting(key)
        return DigestStatus(
            settings=self._settings(key.workspace_id, key.digest_name),
            count=len(waiting),
            first_at=waiting[0].added_at if waiting else None,
            last_at=waiting[-1].added_at if waiting else None,
        )

    async def pending(self, key: DigestKey, *, limit: int) -> list[DigestEntry]:
        return [
            DigestEntry(id=row.id, key=row.key, payload=row.payload, added_at=row.added_at)
            for row in self._waiting(key)[:limit]
        ]

    async def create_release_runs(
        self, key: DigestKey, settings: DigestSettings, *, specs: list[DigestRunSpec]
    ) -> list[TriggeredRun] | None:
        trigger = self.triggers.get((key.workspace_id, key.digest_name))
        if not self.admit or trigger is None or not trigger.active:
            return None
        by_id = {row.id: row for row in self.rows}
        for spec in specs:
            if any(by_id[item_id].released_run_id is not None for item_id in spec.item_ids):
                raise RuntimeError("digest rows were claimed by another release")
        created: list[TriggeredRun] = []
        now = self.clock()
        for spec in specs:
            run = TriggeredRun(
                run_id=spec.run_id,
                flow_version=trigger.flow_version,
                task_queue=trigger.task_queue,
            )
            self.runs[spec.idempotency_key] = run
            for item_id in spec.item_ids:
                by_id[item_id].released_run_id = spec.run_id
                by_id[item_id].released_at = now
            created.append(run)
        return created

    async def release_runs(
        self, workspace_id: str, *, idempotency_prefix: str
    ) -> list[TriggeredRun]:
        return [
            run for idem, run in sorted(self.runs.items()) if idem.startswith(idempotency_prefix)
        ]

    async def stranded(self, *, grace_s: int, limit_per_workspace: int) -> list[DigestKey]:
        now = self.clock()
        keys: dict[tuple[str, str, str], DigestKey] = {}
        for row in self.rows:
            if row.released_run_id is not None:
                continue
            settings = self._settings(row.workspace_id, row.digest_name)
            if settings is None:
                continue
            cutoff = now - timedelta(seconds=settings.max_wait_seconds + grace_s)
            if row.added_at < cutoff:
                keys.setdefault(
                    (row.workspace_id, row.digest_name, row.key_hash),
                    DigestKey(
                        workspace_id=row.workspace_id,
                        digest_name=row.digest_name,
                        key_hash=row.key_hash,
                    ),
                )
        return list(keys.values())

    async def prune_released(self, *, before: datetime, limit_per_workspace: int) -> int:
        keep = [row for row in self.rows if row.released_at is None or row.released_at >= before]
        deleted = len(self.rows) - len(keep)
        self.rows = keep
        return deleted
