"""Trigger registration (activation lifecycle): activation
converges the `triggers` table (and its per-kind registrations) to the
trigger nodes in the flow's *published* definition; deactivation removes
them.

The seam is the node-type → `trigger_kind` map. Webhook triggers also get a
`webhooks` path-registry row (the public `POST /webhook/{path}` routes on
it); schedule and polling triggers get a Temporal Schedule whose id
lands on `triggers.temporal_schedule_id` and whose overlap /
catch-up / jitter policy comes from the node's params (the
defaults are what the registration used to hard-code). Manual triggers are
never registered — they fire from the editor/API, not from activation.

Ordering: validation errors (missing path/cron, taken path) surface from
the DB pass *before* any Temporal Schedule is created, so a rolled-back
transaction leaves no orphan Schedules; a fire from a Schedule orphaned by
a later crash is still harmless — `create_triggered_run` skips inactive
flows.
"""

import contextlib
import json
import math
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import (
    TQ_DEFAULT,
    TQ_IO,
    PollFireInput,
    PollFireWorkflow,
    ScheduleFireInput,
    ScheduleFireWorkflow,
)
from tamtree_engine.digest import (
    DEFAULT_MAX_ITEMS,
    DEFAULT_MAX_WAIT_SECONDS,
    DEFAULT_QUIET_SECONDS,
    DIGEST_NAME_PATTERN,
    MAX_DIGEST_ITEMS,
    MAX_DIGEST_TRIGGERS_PER_WORKSPACE,
)
from tamtree_kernel import FlowDefinition, NodeInstance
from tamtree_kernel.declarative_node_spec import DeclarativeTriggerSpec
from tamtree_kernel.ids import uuid7
from temporalio.client import (
    Client as TemporalClient,
)
from temporalio.client import (
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleIntervalSpec,
    ScheduleOverlapPolicy,
    SchedulePolicy,
    ScheduleSpec,
    ScheduleState,
)
from temporalio.service import RPCError

from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.settings import Settings
from tamtree_server.plugins.declarative import declarative_trigger_specs_on

__all__ = [
    "deregister_flow_triggers",
    "preview_schedule_times",
    "rearm_published_triggers",
    "register_flow_triggers",
]

# NodeInstance.type -> triggers.type enum value. Only mapped node types
# register.
TRIGGER_NODE_KINDS: dict[str, str] = {
    "tamtree.webhook_trigger": "webhook",
    "tamtree.schedule_trigger": "schedule",
    "tamtree.poll_trigger": "polling",
    # A poll whose check reads a list of records — the
    # worker branches on the row's `records_trigger` mark.
    "tamtree.records_trigger": "polling",
    # Digest: no Schedule and no path — a release starts the run. The
    # row is how `add_to_digest` finds the active settings for a digest name.
    "tamtree.digest_trigger": "digest",
}

# Crew topology: a crew has no triggers — it runs its lead agent
# through a conversation, never from activation. `validate_flow` already refuses
# to save/publish a crew holding a trigger node, so this guard is only
# reachable via out-of-band data; it keeps a crew flow from ever registering a
# trigger regardless.
_CREW_HAS_TRIGGER = (
    "crew flows run through conversations, not triggers; remove the trigger before activating"
)

# The `overlap` param -> Temporal's policy. Plain-language labels
# live on the node manifest; these are the stored values.
OVERLAP_POLICIES: dict[str, ScheduleOverlapPolicy] = {
    "skip": ScheduleOverlapPolicy.SKIP,
    "buffer_one": ScheduleOverlapPolicy.BUFFER_ONE,
    "allow": ScheduleOverlapPolicy.ALLOW_ALL,
}

# Caps on the policy params. Catch-up beyond a day would replay a backlog
# so stale nobody asked for it (the missed work is usually better skipped than
# run against day-old state); jitter beyond 5 minutes stops meaning "the same
# schedule, spread politely" and starts meaning "a different schedule".
MAX_CATCHUP_MINUTES = 1440
MAX_JITTER_SECONDS = 300

# `catchup_minutes = 0` ("skip anything missed") maps to the shortest window
# that still tolerates ordinary clock/dispatch slop, NOT to leaving the policy
# unset: the Python SDK's `SchedulePolicy.catchup_window` default is **365
# days**, so an unset window means a year of backlog replay after an outage —
# the opposite of the default this param promises. One minute is Temporal's own
# documented server default.
NO_CATCHUP = timedelta(minutes=1)


def trigger_config_payload(
    node: NodeInstance, *, kind: str, spec: "DeclarativeTriggerSpec | None" = None
) -> dict[str, Any]:
    """The `triggers.config` a node registers with — and, for a polling
    trigger, what "Fetch sample now" fetches with, so a
    sample and a live fire cannot disagree about the address, the auth or the
    item selection."""
    # Persist the node's credential *references* (type -> credential_id, never
    # secrets) so the worker resolves auth from `triggers.config` without
    # reloading the flow definition. Only kinds that bind credentials (polling)
    # carry the key.
    config_payload: dict[str, Any] = {"node_id": node.id, **node.params}
    if kind == "digest":
        # Looked up by `config->>'digest_name'`, so store it trimmed.
        config_payload["digest_name"] = str(node.params["digest_name"]).strip()
    if node.credentials:
        config_payload["credentials"] = node.credentials
    if node.type == "tamtree.records_trigger":
        # The worker's poll reads this to hand the check
        # to the record trigger node instead of a URL fetch.
        config_payload["records_trigger"] = True
    if spec is not None:
        # The worker resolves the spec by type at fire time (so an edited
        # spec takes effect), but the *dedupe key* is snapshotted here with
        # the rest of the node's config — same discipline as a flow pinning
        # `type_version`: changing how a live trigger dedupes is a republish,
        # not a side effect of editing YAML.
        config_payload["declarative_type"] = node.type
        config_payload["dedupe_key"] = spec.dedupe_key
    return config_payload


async def register_flow_triggers(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    flow_id: str,
    definition: FlowDefinition,
    temporal: TemporalClient | None = None,
) -> int:
    """Converge registrations to the published definition (delete + recreate,
    idempotent — safe on re-activate and on republish while active). Returns
    how many triggers it registered."""
    if definition.flow_type == "crew" and any(
        node.type in TRIGGER_NODE_KINDS for node in definition.nodes
    ):
        raise ApiError(409, "conflict", _CREW_HAS_TRIGGER)
    await deregister_flow_triggers(
        conn, workspace_id=workspace_id, flow_id=flow_id, temporal=temporal
    )
    schedules: list[tuple[str, NodeInstance]] = []  # trigger row id -> node
    # trigger row id -> (node, declarative spec or None) — the interval a poll's
    # Temporal Schedule uses comes from the spec for a declarative trigger and
    # from the node's params for the shipped one.
    polls: list[tuple[str, NodeInstance, DeclarativeTriggerSpec | None]] = []
    settings: Settings | None = None  # built once per registration, only if needed
    registered = 0
    # A workspace's declarative triggers are rows, so which node types *are*
    # triggers is no longer a static map. Read on this connection, so a package
    # installing a trigger and a flow using it in one transaction registers.
    declarative = await declarative_trigger_specs_on(conn, workspace_id)
    for node in definition.nodes:
        spec = declarative.get(node.type)
        kind = "polling" if spec is not None else TRIGGER_NODE_KINDS.get(node.type)
        if kind is None:
            continue
        if kind == "polling":
            # Validate (incl. the per-workspace cap) *before* the INSERT so
            # the count reflects only already-registered polling triggers.
            settings = settings or Settings()
            await _require_poll(
                conn, workspace_id=workspace_id, node=node, settings=settings, spec=spec
            )
        elif kind == "digest":
            # Same discipline: unique name and the caps checked before the
            # INSERT, so the counts see only already-registered digests.
            await _require_digest(conn, workspace_id=workspace_id, node=node)
        trigger_id = str(uuid7())
        registered += 1
        config_payload = trigger_config_payload(node, kind=kind, spec=spec)
        await conn.execute(
            text(
                "INSERT INTO triggers (id, workspace_id, flow_id, type, config)"
                " VALUES (:id, :ws, :flow_id, :type, CAST(:config AS jsonb))"
            ),
            {
                "id": trigger_id,
                "ws": workspace_id,
                "flow_id": flow_id,
                "type": kind,
                "config": json.dumps(config_payload),
            },
        )
        # Seed the durable cursor/dedupe/health row in the same transaction as
        # the trigger row (defaults fill the rest); it dies with the trigger via
        # ON DELETE CASCADE. Every kind gets one (phase 1 seeded
        # polling only): the row is what makes a trigger's health reportable
        # before it has ever fired ("never fired" is itself a health answer).
        await conn.execute(
            text("INSERT INTO trigger_state (trigger_id, workspace_id) VALUES (:tid, :ws)"),
            {"tid": trigger_id, "ws": workspace_id},
        )
        if kind == "webhook":
            await _register_webhook_path(
                conn, workspace_id=workspace_id, flow_id=flow_id, node=node
            )
        elif kind == "schedule":
            _require_schedule(node)
            schedules.append((trigger_id, node))
        elif kind == "polling":
            polls.append((trigger_id, node, spec))

    # Temporal Schedules last: every DB-level validation has already passed.
    for trigger_id, node, spec in polls:
        if temporal is None:
            raise ApiError(500, "internal", "temporal is unavailable")
        schedule_id = f"tamtree-trigger-{trigger_id}"
        await temporal.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    PollFireWorkflow.run,
                    PollFireInput(
                        trigger_id=trigger_id, flow_id=flow_id, workspace_id=workspace_id
                    ),
                    id=f"fire-{trigger_id}",
                    # Fairness: poll fires run on tq-io, never tq-default —
                    # one tenant's chatty polls must not starve pipeline work.
                    task_queue=TQ_IO,
                ),
                spec=ScheduleSpec(
                    intervals=[
                        ScheduleIntervalSpec(every=_poll_interval(node, spec)),
                    ],
                    jitter=_schedule_jitter(node, kind="poll"),
                ),
                # A slow poll never stampedes: skip a fire while the prior one
                # runs (polling declares no `overlap` param — see the helper).
                policy=_schedule_policy(node, kind="poll"),
            ),
        )
        await conn.execute(
            text("UPDATE triggers SET temporal_schedule_id = :sid WHERE id = :id"),
            {"sid": schedule_id, "id": trigger_id},
        )
    for trigger_id, node in schedules:
        if temporal is None:
            raise ApiError(500, "internal", "temporal is unavailable")
        schedule_id = f"tamtree-trigger-{trigger_id}"
        await temporal.create_schedule(
            schedule_id,
            Schedule(
                action=ScheduleActionStartWorkflow(
                    ScheduleFireWorkflow.run,
                    ScheduleFireInput(
                        flow_id=flow_id, workspace_id=workspace_id, trigger_id=trigger_id
                    ),
                    id=f"fire-{trigger_id}",
                    task_queue=TQ_DEFAULT,
                ),
                spec=cron_schedule_spec(
                    str(node.params["cron"]),
                    node.params.get("timezone"),
                    jitter=_schedule_jitter(node, kind="schedule"),
                ),
                policy=_schedule_policy(node, kind="schedule"),
            ),
        )
        await conn.execute(
            text("UPDATE triggers SET temporal_schedule_id = :sid WHERE id = :id"),
            {"sid": schedule_id, "id": trigger_id},
        )
    return registered


async def rearm_published_triggers(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    flow_id: str,
    definition: FlowDefinition,
    temporal: TemporalClient | None = None,
) -> None:
    """An active flow's triggers follow the version just published. When that
    version has nothing that fires by itself (only a manual or sub-workflow
    trigger), `is_active` has nothing left to gate, so it is cleared: a flag
    that outlived its triggers would arm whatever trigger a later publish adds
    without anyone having switched it on."""
    registered = await register_flow_triggers(
        conn, workspace_id=workspace_id, flow_id=flow_id, definition=definition, temporal=temporal
    )
    if registered == 0:
        await conn.execute(
            text(
                "UPDATE flows SET is_active = false, updated_at = now()"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {"id": flow_id, "ws": workspace_id},
        )


def cron_schedule_spec(
    cron: str, timezone: object, *, jitter: timedelta | None = None
) -> ScheduleSpec:
    """The one place a schedule trigger's cron becomes a Temporal spec — shared
    by activation and the editor's "Next runs" preview, so the two can't
    disagree about when a schedule fires."""
    return ScheduleSpec(
        cron_expressions=[cron.strip()],
        time_zone_name=str(timezone or "UTC"),
        jitter=jitter,
    )


#: How many upcoming fire times the preview returns.
PREVIEW_COUNT = 5


async def preview_schedule_times(
    temporal: TemporalClient | None, *, cron: str, timezone: str | None
) -> list[datetime]:
    """When a schedule would fire, *asked of Temporal* —
    the engine that will fire it. A short-lived, paused schedule with the same
    spec (`cron_schedule_spec`) is created, its next action times read, and
    deleted. Paused, so it never starts anything. Nominal times: jitter, when
    the trigger sets one, moves each fire by up to that much."""
    if not cron.strip():
        raise ApiError(422, "validation_error", "set a cron expression to see when it runs")
    if temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    try:
        handle = await temporal.create_schedule(
            f"tamtree-preview-{uuid7()}",
            Schedule(
                # Never started (paused) — any action will do; this one is the
                # fire workflow so the schedule is the real shape.
                action=ScheduleActionStartWorkflow(
                    "ScheduleFireWorkflow", id=f"preview-{uuid7()}", task_queue=TQ_DEFAULT
                ),
                spec=cron_schedule_spec(cron, timezone),
                state=ScheduleState(paused=True, note="tamtree: Next runs preview"),
            ),
        )
    except RPCError as error:
        raise ApiError(422, "invalid_cron", error.message) from error
    try:
        described = await handle.describe()
        return list(described.info.next_action_times[:PREVIEW_COUNT])
    finally:
        await handle.delete()


def _require_cron(node: NodeInstance) -> None:
    cron = node.params.get("cron")
    if not isinstance(cron, str) or not cron.strip():
        raise ApiError(
            422,
            "validation_error",
            f"schedule trigger {node.id!r} has no 'cron' — set one before activating",
        )


def _number_param(node: NodeInstance, name: str, *, kind: str, default: float) -> float:
    """A numeric param as a finite float. Rejects NaN/inf too — NaN slips past
    any `<` floor comparison and both blow up `timedelta` after the trigger rows
    are already written (a 500 mid-activation instead of a 422)."""
    raw = node.params.get(name, default)
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = math.nan
    if not math.isfinite(value):
        raise ApiError(
            422,
            "validation_error",
            f"{kind} trigger {node.id!r} {name!r} must be a finite number",
        )
    return value


def _bounded_param(node: NodeInstance, name: str, *, kind: str, maximum: int, unit: str) -> float:
    """A policy param: finite, and within 0..maximum."""
    value = _number_param(node, name, kind=kind, default=0)
    if not 0 <= value <= maximum:
        raise ApiError(
            422,
            "validation_error",
            f"{kind} trigger {node.id!r} {name!r} must be between 0 and {maximum} {unit}",
        )
    return value


def _poll_interval_minutes(
    node: NodeInstance, spec: "DeclarativeTriggerSpec | None" = None
) -> float:
    """How often this trigger checks, in minutes.

    A declarative trigger's interval is the *package author's* (`interval_s`),
    not the installer's, so it is **clamped** to the instance floor rather than
    refused — an installer should not be blocked from activating because a
    package asked to poll faster than this deployment allows. The shipped poll
    node's interval is the installer's own, and there a refusal is right: they
    typed it and can fix it.
    """
    if spec is not None:
        floor = Settings().min_poll_interval_minutes
        return max(spec.interval_s / 60, floor)
    return _number_param(node, "interval_minutes", kind="poll", default=5)


def _poll_interval(node: NodeInstance, spec: "DeclarativeTriggerSpec | None" = None) -> timedelta:
    return timedelta(minutes=_poll_interval_minutes(node, spec))


def _schedule_policy(node: NodeInstance, *, kind: str) -> SchedulePolicy:
    """The node's schedule policy params → Temporal's `SchedulePolicy`.

    Shared by the cron and polling kinds — polling declares neither `overlap`
    nor `catchup_minutes`, so it reads the same defaults the registration used
    to hard-code (SKIP, no catch-up).

    `allow` runs fires in parallel *within* the concurrent-run quota, never
    around it: an over-cap fire is still skipped by `create_triggered_run`.
    """
    raw = node.params.get("overlap") or "skip"
    overlap = OVERLAP_POLICIES.get(raw) if isinstance(raw, str) else None
    if overlap is None:
        raise ApiError(
            422,
            "validation_error",
            f"{kind} trigger {node.id!r} 'overlap' must be one of "
            f"{', '.join(sorted(OVERLAP_POLICIES))}",
        )
    catchup = _bounded_param(
        node, "catchup_minutes", kind=kind, maximum=MAX_CATCHUP_MINUTES, unit="minutes"
    )
    return SchedulePolicy(
        overlap=overlap,
        catchup_window=timedelta(minutes=catchup) if catchup else NO_CATCHUP,
    )


def _schedule_jitter(node: NodeInstance, *, kind: str) -> timedelta | None:
    """`jitter_seconds` → `ScheduleSpec.jitter` (None = fire exactly on
    time). Shared by the cron and polling kinds."""
    seconds = _bounded_param(
        node, "jitter_seconds", kind=kind, maximum=MAX_JITTER_SECONDS, unit="seconds"
    )
    return timedelta(seconds=seconds) if seconds else None


def _require_schedule(node: NodeInstance) -> None:
    """Activation validation for the cron kind: a cron expression
    plus well-formed policy params. The policy is built and discarded — the
    helpers raise — so a bad param surfaces in the DB pass, where the rollback
    leaves no orphan Temporal Schedule behind."""
    _require_cron(node)
    _schedule_policy(node, kind="schedule")
    _schedule_jitter(node, kind="schedule")


async def _require_poll(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    node: NodeInstance,
    settings: Settings,
    spec: "DeclarativeTriggerSpec | None" = None,
) -> None:
    """Activation validation (caps): a non-empty address, an interval at
    or above the instance floor, and the workspace under its polling-trigger
    cap. Runs before the trigger INSERT so the cap count excludes this row.

    A declarative trigger carries its address in its spec's operation, not
    in a `url` param, and its interval clamps rather than refuses — see
    `_poll_interval_minutes`. The workspace cap applies identically to both:
    it is about this deployment's capacity, and a spec cannot buy more of it.
    """
    if spec is None and node.type == "tamtree.records_trigger":
        # Its check reads a list, not an address: the list is what must be set.
        if not node.params.get("location"):
            raise ApiError(
                422,
                "validation_error",
                f"record trigger {node.id!r} has no list — choose the sheet to check "
                "before activating",
            )
        if _poll_interval_minutes(node) < settings.min_poll_interval_minutes:
            raise ApiError(
                422,
                "validation_error",
                f"record trigger {node.id!r} checks too often — the minimum is every "
                f"{settings.min_poll_interval_minutes} minute(s)",
            )
    elif spec is None:
        url = node.params.get("url")
        if not isinstance(url, str) or not url.strip():
            raise ApiError(
                422,
                "validation_error",
                f"poll trigger {node.id!r} has no 'url' — set the address to check "
                "before activating",
            )
        if _poll_interval_minutes(node) < settings.min_poll_interval_minutes:
            raise ApiError(
                422,
                "validation_error",
                f"poll trigger {node.id!r} checks too often — the minimum is every "
                f"{settings.min_poll_interval_minutes} minute(s)",
            )
    _schedule_jitter(node, kind="poll")  # validated before the INSERT
    # Serialize concurrent activations of the same workspace for the rest of
    # this transaction, closing the count→INSERT race that could overshoot the
    # cap (an advisory xact lock needs no table grants and releases on commit).
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('poll-cap:' || :ws, 0))"),
        {"ws": workspace_id},
    )
    count = (
        await conn.execute(
            text("SELECT count(*) FROM triggers WHERE workspace_id = :ws AND type = 'polling'"),
            {"ws": workspace_id},
        )
    ).scalar_one()
    if int(count) >= settings.max_polling_triggers_per_workspace:
        raise ApiError(
            422,
            "validation_error",
            "this workspace already has the maximum "
            f"{settings.max_polling_triggers_per_workspace} polling triggers",
        )


async def _require_digest(conn: AsyncConnection, *, workspace_id: str, node: NodeInstance) -> None:
    """Digest activation validation: a well-formed name that no other active
    Digest Trigger in the workspace holds (the name is how Add to Digest
    finds it, so two would be ambiguous), the release rule within the
    limits, and the workspace under its 50-digest cap.

    Runs before the trigger INSERT; `deregister_flow_triggers` has already
    removed this flow's own rows, so a republish never conflicts with itself."""
    name = node.params.get("digest_name")
    name = name.strip() if isinstance(name, str) else ""
    if not DIGEST_NAME_PATTERN.match(name):
        raise ApiError(
            422,
            "validation_error",
            f"digest trigger {node.id!r} needs a name — letters, digits, '-' and '_', "
            "up to 64 characters",
        )
    quiet = _number_param(node, "quiet_seconds", kind="digest", default=DEFAULT_QUIET_SECONDS)
    max_wait = _number_param(
        node, "max_wait_seconds", kind="digest", default=DEFAULT_MAX_WAIT_SECONDS
    )
    max_items = _number_param(node, "max_items", kind="digest", default=DEFAULT_MAX_ITEMS)
    if quiet < 1:
        raise ApiError(
            422,
            "validation_error",
            f"digest trigger {node.id!r} quiet period must be at least 1 second",
        )
    if max_wait < quiet:
        raise ApiError(
            422,
            "validation_error",
            f"digest trigger {node.id!r} 'Wait at most' must be at least the quiet period",
        )
    if not 1 <= max_items <= MAX_DIGEST_ITEMS or max_items != int(max_items):
        raise ApiError(
            422,
            "validation_error",
            f"digest trigger {node.id!r} 'Release after' must be a whole number "
            f"from 1 to {MAX_DIGEST_ITEMS}",
        )
    # Serialize this workspace's activations for the rest of the transaction:
    # the uniqueness and cap counts below must not race another activation.
    await conn.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended('digest-cap:' || :ws, 0))"),
        {"ws": workspace_id},
    )
    taken = (
        await conn.execute(
            text(
                "SELECT count(*) FROM triggers WHERE workspace_id = :ws AND type = 'digest'"
                " AND config->>'digest_name' = :name"
            ),
            {"ws": workspace_id, "name": name},
        )
    ).scalar_one()
    if int(taken):
        raise ApiError(
            409,
            "conflict",
            f"another active workflow already has a digest named {name!r} — "
            "choose a different name",
        )
    count = (
        await conn.execute(
            text("SELECT count(*) FROM triggers WHERE workspace_id = :ws AND type = 'digest'"),
            {"ws": workspace_id},
        )
    ).scalar_one()
    if int(count) >= MAX_DIGEST_TRIGGERS_PER_WORKSPACE:
        raise ApiError(
            422,
            "validation_error",
            f"this workspace already has the maximum {MAX_DIGEST_TRIGGERS_PER_WORKSPACE} digests",
        )


async def _register_webhook_path(
    conn: AsyncConnection, *, workspace_id: str, flow_id: str, node: NodeInstance
) -> None:
    path = node.params.get("path")
    if not isinstance(path, str) or not path.strip():
        raise ApiError(
            422,
            "validation_error",
            f"webhook trigger {node.id!r} has no 'path' — set one before activating",
        )
    verify = node.params.get("verify") or "none"
    if verify != "none" and not node.credentials.get("webhook_secret"):
        raise ApiError(
            422,
            "validation_error",
            f"webhook trigger {node.id!r} verifies senders but has no signing secret — "
            "attach a Webhook signing secret credential before activating",
        )
    try:
        async with conn.begin_nested():  # keep the outer tx usable on conflict
            await conn.execute(
                text(
                    "INSERT INTO webhooks (id, workspace_id, flow_id, path)"
                    " VALUES (:id, :ws, :flow_id, :path)"
                ),
                {"id": str(uuid7()), "ws": workspace_id, "flow_id": flow_id, "path": path.strip()},
            )
    except IntegrityError as error:  # webhooks.path is UNIQUE, across workspaces
        # One answer whoever holds the path, and no echo of it. Paths share
        # one namespace, so a conflict cannot be hidden outright; the default
        # random suffix (`hook-<16 chars>`) is what makes probing pointless.
        raise ApiError(
            409, "conflict", "this webhook path isn't available — choose a different one"
        ) from error


async def deregister_flow_triggers(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    flow_id: str,
    temporal: TemporalClient | None = None,
) -> None:
    """Delete registrations; Temporal Schedules go first (their ids come
    from the rows about to be deleted). A Schedule already gone is fine."""
    rows = (
        await conn.execute(
            text(
                "SELECT temporal_schedule_id FROM triggers"
                " WHERE flow_id = :flow_id AND workspace_id = :ws"
                " AND temporal_schedule_id IS NOT NULL"
            ),
            {"flow_id": flow_id, "ws": workspace_id},
        )
    ).all()
    for row in rows:
        if temporal is None:
            raise ApiError(500, "internal", "temporal is unavailable")
        # Already-deleted is fine (crash between delete and commit).
        with contextlib.suppress(RPCError):
            await temporal.get_schedule_handle(str(row.temporal_schedule_id)).delete()
    await conn.execute(
        text("DELETE FROM triggers WHERE flow_id = :flow_id AND workspace_id = :ws"),
        {"flow_id": flow_id, "ws": workspace_id},
    )
    await conn.execute(
        text("DELETE FROM webhooks WHERE flow_id = :flow_id AND workspace_id = :ws"),
        {"flow_id": flow_id, "ws": workspace_id},
    )
