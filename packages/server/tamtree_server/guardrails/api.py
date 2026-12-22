"""Guardrails surface (`/api/guardrails`) — workspace rule config.

Detectors are ON by default (the runner enrolls every registered detector);
a `guardrails` row is an *override* — disable one, change its applied
action / error policy / tier, or set per-detector config. The list endpoint
returns the effective view: every registered detector with its override (or
defaults) so the UI can render the full table. The judge model for async
detectors is the `guardrail_model_profile` workspace setting, managed here
too (`GET/PUT /api/guardrails/judge-profile`).

The decision log written by the runtime (`guardrail_events`, 0022) is read
back here as well: `GET /api/guardrail-events` (the feed) and
`GET /api/guardrails/stats` (windowed aggregates). Both are read-only and
carry a `created_at >=` window bound so the month-partitioned table prunes.
"""

import json
import logging
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import PluginRegistry
from tamtree_kernel.guardrails import detector_tier

from tamtree_server.ask.readiness import moderation_readiness
from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.guardrails.gateway import (
    DEFAULT_DRIFT_FACTOR,
    DEFAULT_DRIFT_MIN_EVENTS,
    DEFAULT_DRIFT_WINDOW_DAYS,
    DRIFT_FACTOR_SETTING,
    DRIFT_MIN_EVENTS_SETTING,
    DRIFT_WINDOW_SETTING,
    MAX_DRIFT_WINDOW_DAYS,
)
from tamtree_server.guardrails.seeding import SUITE_NAME, seed_guardrail_case
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.keyset import decode_cursor, encode_cursor
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

logger = logging.getLogger(__name__)

__all__ = ["guardrail_events_router", "guardrails_router"]

guardrails_router = APIRouter(prefix="/api/guardrails", dependencies=[Depends(require_workspace)])
# The feed is a sibling resource, not a sub-path of the rule config, so it
# needs its own prefix (the rule router's `/{detector}` would swallow it).
guardrail_events_router = APIRouter(
    prefix="/api/guardrail-events", dependencies=[Depends(require_workspace)]
)

_ACTIONS = (
    "allow",
    "redact",
    "block",
    "regenerate",
    "escalate_to_human",
    "flag",
    "retract_and_regenerate",
)
_JUDGE_SETTING = "guardrail_model_profile"

# One regenerate per workspace per cooldown window — writing a summary
# costs a model call, and there is nothing a second click 10s later would
# see differently.
_SUMMARY_COOLDOWN_S = 60

# Past-tense outcome labels for the summary's DATA block — mirrors
# `packages/frontend/src/lib/api/guardrails.ts`'s `ACTION_OUTCOME` (duplicated,
# not imported, same reasoning as `DETECTOR_DISPLAY_NAMES`).
_ACTION_OUTCOME = {
    "redact": "redacted",
    "block": "blocked",
    "regenerate": "regenerated",
    "escalate_to_human": "sent to a person",
    "flag": "flagged",
    "retract_and_regenerate": "retracted",
}


def _registry(request: Request) -> PluginRegistry:
    """The registry boot built, with its plugin allowlist and strict mode.
    Never a fresh `PluginRegistry().discover()` in its place: that one would
    load every installed plugin, allowlisted or not."""
    registry = getattr(request.app.state, "registry", None)
    if not isinstance(registry, PluginRegistry):
        raise ApiError(500, "internal", "the plugin registry is not available")
    return registry


class GuardrailRuleOut(BaseModel):
    detector: str
    tier: str  # effective tier (override or the detector's declared tier)
    passes: list[str]
    enabled: bool = True
    action: str | None = None
    fail_closed: bool = False
    # Every catch by this detector seeds an eval case. Off by
    # default — a check a workspace has not vetted would fill the suite with
    # the same catch over and over.
    auto_seed: bool = False
    tier_override: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    overridden: bool = False  # a guardrails row exists for this detector


class GuardrailRulePage(BaseModel):
    items: list[GuardrailRuleOut]


class GuardrailRuleUpsert(BaseModel):
    enabled: bool = True
    action: str | None = None
    fail_closed: bool = False
    auto_seed: bool = False
    tier_override: Literal["inline", "async"] | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class JudgeProfileOut(BaseModel):
    profile_name: str | None


class JudgeProfileStatusOut(JudgeProfileOut):
    """The judge setting, and whether it can run. A judge that is set but
    cannot run (its profile deleted, or no key) is skipped on every check
    that needs it, so the Trust page warns instead of staying quiet."""

    #: `ok` | `off` | `missing_profile` | `missing_credential`.
    status: str = "off"
    message: str | None = None


class GuardrailEventOut(BaseModel):
    id: str
    run_id: str | None = None
    step_id: str | None = None
    # Null on rows written before attribution existed, and on any
    # verdict that fired outside a flow — "unattributed", never "no flow".
    flow_id: str | None = None
    flow_version: int | None = None
    detector: str
    direction: str
    tier: str
    action: str
    detail: str | None = None  # detector-authored; may quote user text
    confidence: float
    detector_error: bool
    created_at: datetime


class GuardrailDriftConfig(BaseModel):
    """Drift-alert thresholds, per workspace (the online-config shape).

    `window_days` is both the comparison window and the baseline window: the
    rate over the last N days against the N days before those. `factor` is how
    much higher the current rate must be, and `min_events` is the floor below
    which a rate is arithmetic rather than a signal."""

    window_days: int = Field(default=DEFAULT_DRIFT_WINDOW_DAYS, ge=1, le=MAX_DRIFT_WINDOW_DAYS)
    factor: float = Field(default=DEFAULT_DRIFT_FACTOR, gt=1.0, le=100.0)
    min_events: int = Field(default=DEFAULT_DRIFT_MIN_EVENTS, ge=1, le=10_000)


class GuardrailDriftAlertOut(BaseModel):
    """One firing rate that has moved, as the Trust page reads it."""

    detector: str
    flow_id: str
    flow_version: int
    flow_name: str | None = None
    rate: float
    baseline_rate: float
    events: int
    runs: int
    first_alerted_at: datetime


class GuardrailDriftAlerts(BaseModel):
    items: list[GuardrailDriftAlertOut] = Field(default_factory=list)


class GuardrailEventPage(BaseModel):
    items: list[GuardrailEventOut]
    next_cursor: str | None = None


class GuardrailBucketOut(BaseModel):
    """One point on the Trust Centre timeline: a fixed-width slice
    of the window, gap-filled to zero so the chart never has holes."""

    start: datetime  # bucket start, UTC
    stepped_in: int  # action <> 'allow'  — the total the bars sum to
    redacted: int  # redact                               (stacked bar)
    blocked: int  # block | retract_and_regenerate      ●
    to_human: int  # flag | escalate_to_human            ○
    errored: int  # detector_error                       ◇


class GuardrailStatsOut(BaseModel):
    """Windowed aggregates over `guardrail_events`.

    There is deliberately no "checks run" denominator: the runner drops a
    clean pass without recording it (`GuardrailRunner.check` — "clean allows
    are not recorded"), so the table holds only decisions worth keeping.
    `by_action["allow"]` is therefore *noted* allows (a verdict that carried
    a detail, or a fail-open detector error), never checks performed.
    """

    days: int
    actions_taken: int  # decisions whose applied action was not "allow"
    by_action: dict[str, int]  # every recorded action, including noted allows
    by_detector: dict[str, int]  # non-allow decisions per detector
    detector_errors: int
    by_detector_errors: dict[str, int] = Field(default_factory=dict)  # detector_errors per detector
    by_bucket: list[GuardrailBucketOut] = Field(default_factory=list)


class GuardrailSummaryOut(BaseModel):
    """The Trust page's cached AI summary. All fields are `None` when no
    summary has ever been generated — GET never generates one (that costs a
    model call), so an empty response is a valid, expected state, not an
    error. `fingerprint` is opaque to the client beyond the staleness
    comparison; `model_profile` rides alongside it so a reviewer change is a
    plain string comparison rather than a fingerprint decode."""

    summary: str | None = None
    fingerprint: dict[str, Any] | None = None
    model_profile: str | None = None
    days: int | None = None
    created_at: datetime | None = None


_GUARDRAIL_SELECT = (
    "SELECT detector, enabled, action, fail_closed, tier_override, config, auto_seed"
    " FROM guardrails"
)

# Every `guardrail_events` read carries this bound so the month-partitioned
# table prunes to the window's partitions.
_EVENT_WINDOW = "created_at >= now() - make_interval(days => :days)"
_EVENT_COLUMNS = (
    "id, run_id, step_id, flow_id, flow_version, detector, direction, tier, action, detail,"
    " confidence, detector_error, created_at"
)
# The feed's default is "something happened" — an action was applied,
# or the detector itself errored (fail-open leaves action = 'allow').
_SIGNIFICANT = "(action <> 'allow' OR detector_error)"


#: Keyset over `(created_at, id)`: `created_at` alone is not unique within one
#: step's decisions.
_encode_cursor = encode_cursor
_decode_cursor = decode_cursor


_BUCKET_STEP = {"hour": timedelta(hours=1), "day": timedelta(days=1)}


def _bucket_floor(ts: datetime, bucket: str) -> datetime:
    ts = ts.astimezone(UTC)
    if bucket == "hour":
        return ts.replace(minute=0, second=0, microsecond=0)
    return ts.replace(hour=0, minute=0, second=0, microsecond=0)


def _bucket_range(now: datetime, days: int, bucket: str) -> list[datetime]:
    """Every bucket start in `[now - days, now]`, inclusive — the gap-fill
    scaffold so a quiet window still plots a real zero line."""
    step = _BUCKET_STEP[bucket]
    start = _bucket_floor(now - timedelta(days=days), bucket)
    end = _bucket_floor(now, bucket)
    buckets = []
    cursor = start
    while cursor <= end:
        buckets.append(cursor)
        cursor += step
    return buckets


def _as_json(value: Any) -> dict[str, Any]:
    if isinstance(value, str):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def _row_config(row: Any) -> dict[str, Any]:
    return _as_json(row.config)


async def _action_totals(
    conn: AsyncConnection, days: int
) -> tuple[dict[str, int], dict[str, int], dict[str, int], int, int]:
    """Workspace-wide `(by_action, by_detector, by_detector_errors,
    actions_taken, detector_errors)` over the window — the aggregate
    `guardrail_stats` builds its non-bucketed fields from, and the summary
    endpoint's DATA block reuses verbatim rather than re-deriving."""
    rows = (
        await conn.execute(
            text(
                "SELECT action, detector, detector_error, count(*) AS total"
                f" FROM guardrail_events WHERE {_EVENT_WINDOW}"
                " GROUP BY action, detector, detector_error"
            ),
            {"days": days},
        )
    ).all()
    by_action: dict[str, int] = {}
    by_detector: dict[str, int] = {}
    by_detector_errors: dict[str, int] = {}
    actions_taken = 0
    detector_errors = 0
    for row in rows:
        action, detector, total = str(row.action), str(row.detector), int(row.total)
        by_action[action] = by_action.get(action, 0) + total
        if row.detector_error:
            detector_errors += total
            by_detector_errors[detector] = by_detector_errors.get(detector, 0) + total
        if action != "allow":
            actions_taken += total
            by_detector[detector] = by_detector.get(detector, 0) + total
    return by_action, by_detector, by_detector_errors, actions_taken, detector_errors


@guardrails_router.get("")
async def list_guardrails(request: Request, ctx: WorkspaceDep, deps: DepsDep) -> GuardrailRulePage:
    """Every registered detector with its workspace override (or defaults)."""
    detectors = _registry(request).guardrails()
    async with _tx(deps, ctx.workspace_id) as conn:
        overrides = {
            str(row.detector): row for row in (await conn.execute(text(_GUARDRAIL_SELECT))).all()
        }
    items: list[GuardrailRuleOut] = []
    for name in sorted(detectors):
        detector = detectors[name]
        row = overrides.get(name)
        tier_override = str(row.tier_override) if row is not None and row.tier_override else None
        items.append(
            GuardrailRuleOut(
                detector=name,
                tier=tier_override or detector_tier(detector),
                passes=sorted(detector.passes),
                enabled=bool(row.enabled) if row is not None else True,
                action=str(row.action) if row is not None and row.action else None,
                fail_closed=bool(row.fail_closed) if row is not None else False,
                auto_seed=bool(row.auto_seed) if row is not None else False,
                tier_override=tier_override,
                config=_row_config(row) if row is not None else {},
                overridden=row is not None,
            )
        )
    # Orphan overrides (their detector's plugin was removed) still show, so
    # they can be deleted from the UI.
    for name, row in sorted(overrides.items()):
        if name in detectors:
            continue
        items.append(
            GuardrailRuleOut(
                detector=name,
                tier=str(row.tier_override) if row.tier_override else "inline",
                passes=[],
                enabled=bool(row.enabled),
                action=str(row.action) if row.action else None,
                fail_closed=bool(row.fail_closed),
                auto_seed=bool(row.auto_seed),
                tier_override=str(row.tier_override) if row.tier_override else None,
                config=_row_config(row),
                overridden=True,
            )
        )
    return GuardrailRulePage(items=items)


# Declared before the parameterized /{detector} routes so "judge-profile"
# never matches the path parameter.
@guardrails_router.get("/judge-profile")
async def get_judge_profile(ctx: WorkspaceDep, deps: DepsDep) -> JudgeProfileStatusOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _judge_status(conn, ctx.workspace_id)


async def _judge_status(conn: AsyncConnection, workspace_id: str) -> JudgeProfileStatusOut:
    judge = await moderation_readiness(conn, workspace_id)
    return JudgeProfileStatusOut(
        profile_name=judge.profile, status=judge.status, message=judge.message
    )


@guardrails_router.put("/judge-profile")
async def put_judge_profile(
    body: JudgeProfileOut, ctx: WorkspaceDep, deps: DepsDep
) -> JudgeProfileStatusOut:
    """Set (or clear, with null) the workspace's guardrail judge profile."""
    async with _tx(deps, ctx.workspace_id) as conn:
        if body.profile_name:
            exists = (
                await conn.execute(
                    text("SELECT 1 FROM model_profiles WHERE name = :name"),
                    {"name": body.profile_name},
                )
            ).first()
            if exists is None:
                raise ApiError(
                    422, "unknown_profile", f"no such model profile: {body.profile_name}"
                )
            await conn.execute(
                text(
                    "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                    " to_jsonb(CAST(:value AS text)), true), updated_at = now()"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                # asyncpg binds the text[] path parameter from a Python list —
                # a "{key}" literal string raises DataError at execute time.
                {"path": [_JUDGE_SETTING], "value": body.profile_name},
            )
        else:
            await conn.execute(
                text(
                    "UPDATE workspaces SET settings = settings - :key, updated_at = now()"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"key": _JUDGE_SETTING},
            )
        return await _judge_status(conn, ctx.workspace_id)


# Declared before the `/{detector}` route for the same path-precedence reason
# as `/judge-profile`.
@guardrails_router.get("/drift-config")
async def get_drift_config(ctx: WorkspaceDep, deps: DepsDep) -> GuardrailDriftConfig:
    """The workspace's drift thresholds, defaults filled in for anything unset."""
    defaults = GuardrailDriftConfig()
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT settings->>:window_key AS window_days,"
                    " settings->>:factor_key AS factor,"
                    " settings->>:events_key AS min_events FROM workspaces"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {
                    "window_key": DRIFT_WINDOW_SETTING,
                    "factor_key": DRIFT_FACTOR_SETTING,
                    "events_key": DRIFT_MIN_EVENTS_SETTING,
                },
            )
        ).first()
    if row is None:
        return defaults
    return GuardrailDriftConfig(
        window_days=int(row.window_days) if row.window_days is not None else defaults.window_days,
        factor=float(row.factor) if row.factor is not None else defaults.factor,
        min_events=int(row.min_events) if row.min_events is not None else defaults.min_events,
    )


@guardrails_router.put("/drift-config")
async def put_drift_config(
    body: GuardrailDriftConfig, ctx: WorkspaceDep, deps: DepsDep
) -> GuardrailDriftConfig:
    """Persist the drift thresholds. Numeric values go through
    `to_jsonb(CAST(... AS double precision))` for the reason the online-eval
    endpoint documents: asyncpg would otherwise store the number as a JSON
    string, and the tick's `::int`/`::float` casts would fail on read."""
    async with _tx(deps, ctx.workspace_id) as conn:
        for setting, value in (
            (DRIFT_WINDOW_SETTING, float(body.window_days)),
            (DRIFT_FACTOR_SETTING, body.factor),
            (DRIFT_MIN_EVENTS_SETTING, float(body.min_events)),
        ):
            await conn.execute(
                text(
                    "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                    " to_jsonb(CAST(:value AS double precision)), true), updated_at = now()"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"path": [setting], "value": value},
            )
    return body


@guardrails_router.get("/drift-alerts")
async def list_drift_alerts(ctx: WorkspaceDep, deps: DepsDep) -> GuardrailDriftAlerts:
    """The checks whose firing rate is currently elevated, worst first.

    Active alerts only: a resolved row is history, and the page's question is
    "what should I look at now?". The flow name is joined in because an alert
    that names a uuid asks the reader to go and look it up."""
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT a.detector, a.flow_id, a.flow_version, a.rate, a.baseline_rate,"
                    " a.events, a.runs, a.first_alerted_at, f.name AS flow_name"
                    " FROM guardrail_drift_alerts a"
                    " LEFT JOIN flows f ON f.id = a.flow_id"
                    " WHERE a.active"
                    " ORDER BY a.rate DESC, a.first_alerted_at DESC LIMIT 50"
                )
            )
        ).all()
    return GuardrailDriftAlerts(
        items=[
            GuardrailDriftAlertOut(
                detector=str(row.detector),
                flow_id=str(row.flow_id),
                flow_version=int(row.flow_version),
                flow_name=str(row.flow_name) if row.flow_name else None,
                rate=float(row.rate),
                baseline_rate=float(row.baseline_rate),
                events=int(row.events),
                runs=int(row.runs),
                first_alerted_at=row.first_alerted_at,
            )
            for row in rows
        ]
    )


@guardrails_router.get("/stats")
async def guardrail_stats(
    ctx: WorkspaceDep,
    deps: DepsDep,
    days: int = Query(14, ge=1, le=90),
    bucket: Literal["hour", "day"] | None = Query(None),
) -> GuardrailStatsOut:
    """What the guardrails actually did over the window (reports only
    what `guardrail_events` records — see `GuardrailStatsOut`).

    `bucket` is additive: omitted, the response is unchanged
    for any existing caller. Given, it adds a gap-filled `by_bucket` series
    for the Trust Centre timeline — `bucket="hour"` is capped at `days<=2`
    (48 points) since nothing needs an hourly view further back."""
    if bucket == "hour" and days > 2:
        raise ApiError(422, "validation_error", "bucket=hour is only available for days<=2")
    async with _tx(deps, ctx.workspace_id) as conn:
        (
            by_action,
            by_detector,
            by_detector_errors,
            actions_taken,
            detector_errors,
        ) = await _action_totals(conn, days)
        by_bucket: list[GuardrailBucketOut] = []
        if bucket is not None:
            now = (await conn.execute(text("SELECT now()"))).scalar_one()
            bucket_rows = (
                await conn.execute(
                    text(
                        "SELECT date_trunc(:bucket, created_at AT TIME ZONE 'UTC')"
                        "  AT TIME ZONE 'UTC' AS bucket_start,"
                        " action, detector_error, count(*) AS total"
                        f" FROM guardrail_events WHERE {_EVENT_WINDOW}"
                        " GROUP BY bucket_start, action, detector_error"
                    ),
                    {"days": days, "bucket": bucket},
                )
            ).all()
            totals: dict[datetime, dict[str, int]] = {
                start: {"stepped_in": 0, "redacted": 0, "blocked": 0, "to_human": 0, "errored": 0}
                for start in _bucket_range(now, days, bucket)
            }
            for row in bucket_rows:
                entry = totals.get(row.bucket_start)
                if entry is None:  # window-edge rounding — outside the gap-fill range
                    continue
                action, total = str(row.action), int(row.total)
                if row.detector_error:
                    entry["errored"] += total
                if action != "allow":
                    entry["stepped_in"] += total
                if action == "redact":
                    entry["redacted"] += total
                elif action in ("block", "retract_and_regenerate"):
                    entry["blocked"] += total
                elif action in ("flag", "escalate_to_human"):
                    entry["to_human"] += total
            by_bucket = [
                GuardrailBucketOut(start=start, **totals[start]) for start in sorted(totals)
            ]
    return GuardrailStatsOut(
        days=days,
        actions_taken=actions_taken,
        by_action=by_action,
        by_detector=by_detector,
        detector_errors=detector_errors,
        by_detector_errors=by_detector_errors,
        by_bucket=by_bucket,
    )


@guardrails_router.put("/{detector}")
async def upsert_guardrail(
    detector: str, body: GuardrailRuleUpsert, request: Request, ctx: WorkspaceDep, deps: DepsDep
) -> GuardrailRuleOut:
    """Create or replace the workspace override for one detector."""
    detectors = _registry(request).guardrails()
    if detector not in detectors:
        raise ApiError(422, "unknown_detector", f"no registered guardrail detector {detector!r}")
    if body.action is not None and body.action not in _ACTIONS:
        raise ApiError(422, "invalid_action", f"action must be one of {', '.join(_ACTIONS)}")
    # Carve-out: `policy_compliance` cannot be disabled (any role) while
    # the workspace has a mandatory policy — the escape hatch is downgrading
    # the policy to advisory first. The denied attempt is audited.
    if detector == "policy_compliance" and not body.enabled:
        has_mandatory = False
        async with _tx(deps, ctx.workspace_id) as conn:
            has_mandatory = bool(
                (
                    await conn.execute(
                        text(
                            "SELECT EXISTS (SELECT 1 FROM policies"
                            " WHERE enforcement = 'mandatory' AND enabled)"
                        )
                    )
                ).scalar_one()
            )
            if has_mandatory:
                await record_audit(
                    conn,
                    ctx,
                    action="guardrail.disable",
                    target_type="guardrail",
                    target_id="policy_compliance",
                    outcome="denied",
                    metadata={"reason": "mandatory_policy_exists"},
                )
        if has_mandatory:
            raise ApiError(
                409,
                "conflict",
                "policy_compliance can't be turned off while a mandatory policy exists —"
                " downgrade the policy to advisory first",
            )
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO guardrails"
                    " (workspace_id, detector, enabled, action, fail_closed, tier_override,"
                    "  config, auto_seed)"
                    " VALUES (NULLIF(current_setting('app.workspace_id', true), '')::uuid,"
                    "  :detector, :enabled, :action, :fail_closed, :tier_override,"
                    "  CAST(:config AS jsonb), :auto_seed)"
                    " ON CONFLICT (workspace_id, detector) DO UPDATE SET"
                    "  enabled = EXCLUDED.enabled, action = EXCLUDED.action,"
                    "  fail_closed = EXCLUDED.fail_closed,"
                    "  tier_override = EXCLUDED.tier_override,"
                    "  config = EXCLUDED.config, auto_seed = EXCLUDED.auto_seed,"
                    "  updated_at = now()"
                    " RETURNING detector, enabled, action, fail_closed, tier_override, config,"
                    "  auto_seed"
                ),
                {
                    "detector": detector,
                    "enabled": body.enabled,
                    "action": body.action,
                    "fail_closed": body.fail_closed,
                    "tier_override": body.tier_override,
                    "config": json.dumps(body.config),
                    "auto_seed": body.auto_seed,
                },
            )
        ).first()
    assert row is not None
    impl = detectors[detector]
    tier_override = str(row.tier_override) if row.tier_override else None
    return GuardrailRuleOut(
        detector=detector,
        tier=tier_override or detector_tier(impl),
        passes=sorted(impl.passes),
        enabled=bool(row.enabled),
        action=str(row.action) if row.action else None,
        fail_closed=bool(row.fail_closed),
        auto_seed=bool(row.auto_seed),
        tier_override=tier_override,
        config=_row_config(row),
        overridden=True,
    )


@guardrails_router.delete("/{detector}", status_code=204, response_class=Response)
async def delete_guardrail(detector: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """Drop the override — the detector reverts to its defaults (still on)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        result = await conn.execute(
            text("DELETE FROM guardrails WHERE detector = :detector RETURNING detector"),
            {"detector": detector},
        )
        if result.first() is None:
            raise ApiError(404, "not_found", f"no guardrail override for {detector!r}")
    return Response(status_code=204)


class SeededCaseOut(BaseModel):
    """What the feed's "add to eval suite" action gives back: the case, and
    the suite it landed in (lazily created on the first catch)."""

    case_id: str
    suite_id: str
    suite_name: str


@guardrail_events_router.post("/{event_id}/eval-case", status_code=201)
async def seed_case_from_event(
    event_id: str, ctx: WorkspaceDep, deps: DepsDep, days: int = Query(90, ge=1, le=365)
) -> SeededCaseOut:
    """Turn one catch in the feed into an eval case.

    The manual half of the loop — the automatic half is the per-detector
    `auto_seed` flag, which the worker's gateway acts on. A person choosing a
    row *is* the decision, so there is no flag to check here; what there is
    instead is an honest error when the run cannot furnish a case, because a
    button that silently does nothing is worse than one that says why.

    `days` bounds the partitioned read — the feed's own default window
    is narrower, so a row a reader can see is a row this can find.
    """
    try:
        uuid.UUID(event_id)
    except ValueError as error:
        raise ApiError(422, "validation_error", "invalid event id") from error
    async with _tx(deps, ctx.workspace_id) as conn:
        event = (
            await conn.execute(
                text(
                    "SELECT run_id, step_id, detector, action, detector_error"
                    " FROM guardrail_events WHERE id = CAST(:id AS uuid)"
                    f" AND {_EVENT_WINDOW}"
                ),
                {"id": event_id, "days": days},
            )
        ).first()
        if event is None:
            raise ApiError(404, "not_found", f"guardrail event {event_id} not found")
        if not event.run_id:
            raise ApiError(
                422,
                "no_run",
                "this check fired outside a run, so there is no input to build a case from",
            )
        case_id = await seed_guardrail_case(
            conn,
            deps.object_store,
            workspace_id=ctx.workspace_id,
            run_id=str(event.run_id),
            step_id=str(event.step_id) if event.step_id else None,
            detector=str(event.detector),
            action=str(event.action),
        )
        if case_id is None:
            # The two reasons a person can act on, told apart: one is "already
            # done" and the other is "this run kept nothing to build from".
            already = (
                await conn.execute(
                    text(
                        "SELECT id FROM eval_cases WHERE source = 'guardrail'"
                        " AND source_run_id = CAST(:run_id AS uuid)"
                    ),
                    {"run_id": str(event.run_id)},
                )
            ).first()
            if already is not None:
                raise ApiError(
                    409, "already_seeded", "this run is already an eval case in that suite"
                )
            raise ApiError(
                422,
                "run_has_no_payloads",
                "that run's payloads are gone (retention), so there is nothing to build a case"
                " from",
            )
        suite = (
            await conn.execute(
                text("SELECT id, name FROM eval_suites WHERE name = :name"),
                {"name": SUITE_NAME},
            )
        ).first()
        assert suite is not None
        await record_audit(
            conn,
            ctx,
            action="guardrail.seed_eval_case",
            target_type="eval_case",
            target_id=case_id,
            outcome="success",
            metadata={"detector": str(event.detector), "run_id": str(event.run_id)},
        )
    return SeededCaseOut(case_id=case_id, suite_id=str(suite.id), suite_name=str(suite.name))


@guardrail_events_router.get("")
async def list_guardrail_events(
    ctx: WorkspaceDep,
    deps: DepsDep,
    days: int = Query(14, ge=1, le=90),
    detector: str | None = None,
    action: str | None = None,
    flow_id: str | None = None,
    flow_version: int | None = None,
    significant: bool = True,
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
    from_at: Annotated[datetime | None, Query(alias="from")] = None,
    to_at: Annotated[datetime | None, Query(alias="to")] = None,
) -> GuardrailEventPage:
    """The workspace's guardrail decision log, newest first.

    Keyset-paginated over `(created_at DESC, id DESC)`; `significant` (the
    default) hides decisions that neither acted nor errored. `from`/`to`
    are additive and ANDed into the existing `days` window — they are
    what makes a Trust Centre timeline bucket clickable to its own slice of
    the feed. `flow_id`/`flow_version` narrow to one flow, or to one
    version of it — the comparison "did the new version start tripping this?"
    """
    clauses = [_EVENT_WINDOW]
    params: dict[str, Any] = {"days": days, "limit": limit}
    if significant:
        clauses.append(_SIGNIFICANT)
    if detector is not None:
        clauses.append("detector = :detector")
        params["detector"] = detector
    if action is not None:
        clauses.append("action = :action")
        params["action"] = action
    if flow_id is not None:
        # Cast on the parameter, not the column — an uncast comparison
        # would keep `guardrail_events_flow_idx` out of the plan.
        clauses.append("flow_id = CAST(:flow_id AS uuid)")
        params["flow_id"] = flow_id
    if flow_version is not None:
        clauses.append("flow_version = :flow_version")
        params["flow_version"] = flow_version
    if from_at is not None:
        clauses.append("created_at >= :from_at")
        params["from_at"] = from_at
    if to_at is not None:
        clauses.append("created_at <= :to_at")
        params["to_at"] = to_at
    if cursor is not None:
        cursor_at, cursor_id = _decode_cursor(cursor)
        clauses.append(
            "(created_at, id) < (CAST(:cursor_at AS timestamptz), CAST(:cursor_id AS uuid))"
        )
        params["cursor_at"] = cursor_at
        params["cursor_id"] = cursor_id
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_EVENT_COLUMNS} FROM guardrail_events"
                    f" WHERE {' AND '.join(clauses)}"
                    " ORDER BY created_at DESC, id DESC LIMIT :limit"
                ),
                params,
            )
        ).all()
    items = [
        GuardrailEventOut(
            id=str(row.id),
            run_id=str(row.run_id) if row.run_id else None,
            step_id=str(row.step_id) if row.step_id else None,
            flow_id=str(row.flow_id) if row.flow_id else None,
            flow_version=int(row.flow_version) if row.flow_version is not None else None,
            detector=str(row.detector),
            direction=str(row.direction),
            tier=str(row.tier),
            action=str(row.action),
            detail=str(row.detail) if row.detail is not None else None,
            confidence=float(row.confidence),
            detector_error=bool(row.detector_error),
            created_at=row.created_at,
        )
        for row in rows
    ]
    next_cursor = (
        _encode_cursor(items[-1].created_at, items[-1].id) if len(items) == limit else None
    )
    return GuardrailEventPage(items=items, next_cursor=next_cursor)


def _summary_out(row: Any) -> GuardrailSummaryOut:
    if row is None:
        return GuardrailSummaryOut()
    return GuardrailSummaryOut(
        summary=str(row.summary),
        fingerprint=_as_json(row.fingerprint),
        model_profile=str(row.model_profile),
        days=int(row.days),
        created_at=row.created_at,
    )


_CHANGE_TARGET_TYPES = ["policy", "guardrail"]


def _change_summary(action: str, metadata: dict[str, Any]) -> str:
    """A short, factual clause for one `recent_changes` row (the DATA
    block) — built only from what `record_audit`'s own callers actually
    stored (`policies_api.py`'s `metadata={"name": ..., ...}`), never
    invented. Unrecognised actions fall back to the dotted verb itself,
    de-punctuated, rather than silently dropping the row."""
    name = metadata.get("name")
    if action == "policy.create":
        return f"created the policy “{name}”" if name else "created a policy"
    if action == "policy.downgrade":
        return f"downgraded “{name}” to advisory" if name else "downgraded a policy to advisory"
    if action == "policy.update":
        return f"updated “{name}”" if name else "updated a policy"
    if action == "policy.delete":
        return f"deleted “{name}”" if name else "deleted a policy"
    if action == "guardrail.disable":
        return "tried to switch off a mandatory check (blocked)"
    return action.replace(".", " ").replace("_", " ")


def _config_snapshot(
    detector_names: Iterable[str], overrides: dict[str, Any], policy_rows: list[Any]
) -> dict[str, Any]:
    """/the fingerprint ingredient covering rule/check config: a plain,
    directly-comparable snapshot of the workspace's *effective* guardrail
    config — every registered detector merged with its override row (or
    defaults, same merge `list_guardrails` does) — and its `policies` rows.
    Not a hash. The frontend recomputes the same shape from data it already
    has loaded (`listGuardrails`/`listPolicies`) and compares field-by-field;
    a hash would force it to reimplement this exact hash function in
    TypeScript, and `jsonb` gives no guarantee that a dict's key order
    survives the round trip, which a hash (or a naive `JSON.stringify`
    comparison) is silently sensitive to and a field comparison is not.

    Must mirror `list_guardrails`'s merge exactly (including orphan override
    rows for a detector whose plugin was removed) — that endpoint is what
    `listGuardrails()` on the frontend reads, and comparing this snapshot
    against a differently-shaped list would make every summary look
    'material'-stale the instant it's written, even with zero real changes.
    """

    def _snapshot_row(detector: str, row: Any | None) -> dict[str, Any]:
        return {
            "detector": detector,
            "enabled": bool(row.enabled) if row is not None else True,
            "action": str(row.action) if row is not None and row.action else None,
            "fail_closed": bool(row.fail_closed) if row is not None else False,
            "tier_override": (
                str(row.tier_override) if row is not None and row.tier_override else None
            ),
            "config": _row_config(row) if row is not None else {},
        }

    names = set(detector_names)
    guardrail_rows = [_snapshot_row(name, overrides.get(name)) for name in names]
    guardrail_rows += [
        _snapshot_row(name, row) for name, row in overrides.items() if name not in names
    ]

    return {
        "guardrails": sorted(guardrail_rows, key=lambda row: row["detector"]),
        "policies": sorted(
            (
                {
                    "id": str(row.id),
                    "name": str(row.name),
                    "enforcement": str(row.enforcement),
                    # Pydantic serializes a UTC `datetime` field with a
                    # trailing `Z`, not `+00:00` — matching that exactly
                    # here (rather than a bare `.isoformat()`) is what lets
                    # this string-compare cleanly against the `updated_at`
                    # the `/api/policies` response actually sends the
                    # frontend, instead of false-mismatching on every row.
                    "updated_at": row.updated_at.isoformat().replace("+00:00", "Z"),
                }
                for row in policy_rows
            ),
            key=lambda row: row["id"],
        ),
    }


async def _build_summary_data(
    request: Request, deps: V1Deps, workspace_id: str, days: int, profile_name: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Assembles the summary's DATA block (rendered by
    `tamtree_ai.guardrails.summary_prompt.render_data_block`) and its
    staleness fingerprint from one consistent read of the
    workspace's current rules, checks and recent activity."""
    # Deferred, like every other server → ai import: `packages/ai` is not in
    # the minimal kernel environment, and the kernel requires the API to boot
    # without it. A module-scope import here fails `make kernel-smoke`.
    from tamtree_ai.guardrails.summary_prompt import SUMMARY_PROMPT_VERSION, detector_display_name

    detectors = _registry(request).guardrails()
    async with _tx(deps, workspace_id) as conn:
        (
            by_action,
            by_detector,
            by_detector_errors,
            actions_taken,
            detector_errors,
        ) = await _action_totals(conn, days)
        overrides = {
            str(row.detector): row for row in (await conn.execute(text(_GUARDRAIL_SELECT))).all()
        }
        policy_rows = (
            await conn.execute(
                text(
                    "SELECT id, name, enforcement, enabled, updated_at FROM policies ORDER BY name"
                )
            )
        ).all()
        # Not window-bound by `days` — "has the log moved at all" (the summary's
        # staleness tiers) is a different question from "what happened in
        # the window", so this uses the file's own 90-day pruning bound
        # instead (partition pruning), independent of the requested
        # summary window.
        newest_event = (
            await conn.execute(
                text(
                    "SELECT id FROM guardrail_events WHERE created_at >= now() - interval '90 days'"
                    " ORDER BY created_at DESC, id DESC LIMIT 1"
                )
            )
        ).first()
        newest_audit = (
            await conn.execute(
                text(
                    "SELECT id FROM audit_log WHERE workspace_id ="
                    " NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                    " ORDER BY created_at DESC, id DESC LIMIT 1"
                )
            )
        ).first()
        event_rows = (
            await conn.execute(
                text(
                    f"SELECT {_EVENT_COLUMNS} FROM guardrail_events"
                    f" WHERE {_EVENT_WINDOW} AND {_SIGNIFICANT}"
                    " ORDER BY created_at DESC, id DESC LIMIT 5"
                ),
                {"days": days},
            )
        ).all()
        change_rows = (
            await conn.execute(
                text(
                    "SELECT a.action, a.metadata, a.created_at, u.display_name AS actor_name"
                    " FROM audit_log a LEFT JOIN users u ON u.id = a.actor_user_id"
                    " WHERE a.workspace_id ="
                    "  NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                    "  AND a.target_type = ANY(CAST(:target_types AS text[]))"
                    "  AND a.created_at >= now() - interval '14 days'"
                    " ORDER BY a.created_at DESC LIMIT 30"
                ),
                {"target_types": _CHANGE_TARGET_TYPES},
            )
        ).all()

    now = datetime.now(UTC)
    window_from = now - timedelta(days=days)

    automatic_checks: list[dict[str, Any]] = []
    for name in sorted(detectors):
        detector = detectors[name]
        row = overrides.get(name)
        tier_override = str(row.tier_override) if row is not None and row.tier_override else None
        automatic_checks.append(
            {
                "name": detector_display_name(name),
                "enabled": bool(row.enabled) if row is not None else True,
                "timing": tier_override or detector_tier(detector),
                "fired_count": by_detector.get(name, 0),
                "error_count": by_detector_errors.get(name, 0),
            }
        )

    written_rules = [
        {
            "name": str(row.name),
            "mandatory": row.enforcement == "mandatory",
            # Off (0073) — still a written rule the owner can see, but nothing
            # is being checked against it, and the summary must say so.
            "enabled": bool(row.enabled),
        }
        for row in policy_rows
    ]

    breakdown = {
        _ACTION_OUTCOME.get(action, action): count
        for action, count in by_action.items()
        if action != "allow"
    }

    recent_events = []
    for row in event_rows:
        name = detector_display_name(str(row.detector))
        recent_events.append(
            {
                "headline": f"{name} couldn't run" if row.detector_error else name,
                "outcome": "errored"
                if row.detector_error
                else _ACTION_OUTCOME.get(str(row.action), str(row.action)),
                "when": row.created_at.isoformat(),
            }
        )

    recent_changes = [
        {
            "who": str(row.actor_name) if row.actor_name else "Someone",
            "what": _change_summary(str(row.action), _as_json(row.metadata)),
            "when": row.created_at.isoformat(),
        }
        for row in change_rows
    ]

    data: dict[str, Any] = {
        "window": {
            "label": f"the last {days} {'day' if days == 1 else 'days'}",
            "from": window_from.date().isoformat(),
            "to": now.date().isoformat(),
        },
        "stepped_in": {"total": actions_taken, "breakdown": breakdown},
        "sent_to_a_person": by_action.get("flag", 0) + by_action.get("escalate_to_human", 0),
        "could_not_run": detector_errors,
        "ai_reviewer": profile_name,
        "written_rules": written_rules,
        "written_rules_fired_total": by_detector.get("policy_compliance", 0),
        "automatic_checks": automatic_checks,
        "recent_events": recent_events,
        "recent_changes": recent_changes,
    }
    fingerprint: dict[str, Any] = {
        "prompt_version": SUMMARY_PROMPT_VERSION,
        "days": days,
        "actions_taken": actions_taken,
        "detector_errors": detector_errors,
        "by_detector": dict(sorted(by_detector.items())),
        "newest_event_id": str(newest_event.id) if newest_event is not None else None,
        "newest_audit_id": str(newest_audit.id) if newest_audit is not None else None,
        **_config_snapshot(detectors, overrides, list(policy_rows)),
    }
    return data, fingerprint


@guardrails_router.get("/summary")
async def get_guardrail_summary(ctx: WorkspaceDep, deps: DepsDep) -> GuardrailSummaryOut:
    """The cached AI summary, or an empty body when none has ever been
    generated. **Never generates one** — that costs a model call, so
    generation is explicit via `POST` only. The frontend's mechanical
    summary is the always-present baseline this sits behind."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT summary, fingerprint, model_profile, days, created_at"
                    " FROM guardrail_summaries WHERE workspace_id ="
                    " NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                )
            )
        ).first()
    return _summary_out(row)


@guardrails_router.post("/summary")
async def generate_guardrail_summary(
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
    days: int = Query(14, ge=1, le=90),
    force: bool = Query(
        False,
        description="Skip the cooldown gate — the caller has already been"
        " warned this costs a model call and confirmed anyway.",
    ),
) -> GuardrailSummaryOut:
    """Writes a fresh AI summary — the one route on this page that
    costs a model call. Reuses the workspace's judge profile exactly as the
    policy-preview judge call and the async detectors do (decision 0d: no
    separate model for the summary) — a workspace with no judge configured
    gets no AI summary at all; the mechanical summary already covers that
    case, so this 409s rather than silently falling back to it.
    """
    from tamtree_ai.guardrails.summary_prompt import SUMMARY_SYSTEM_PROMPT, render_data_block

    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI checks aren't configured on this deployment.")
    async with _tx(deps, ctx.workspace_id) as conn:
        cooldown_row = (
            await conn.execute(
                text(
                    "SELECT created_at FROM guardrail_summaries WHERE workspace_id ="
                    " NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                )
            )
        ).first()
        profile_row = (
            await conn.execute(
                text(
                    "SELECT settings->>:key AS profile_name FROM workspaces"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"key": _JUDGE_SETTING},
            )
        ).first()
    if cooldown_row is not None and not force:
        elapsed = (datetime.now(UTC) - cooldown_row.created_at).total_seconds()
        if elapsed < _SUMMARY_COOLDOWN_S:
            raise ApiError(
                429,
                "rate_limited",
                "Give it a moment before writing another summary.",
                detail={"retry_after_s": int(_SUMMARY_COOLDOWN_S - elapsed) + 1},
            )
    profile_name = profile_row.profile_name if profile_row is not None else None
    if not profile_name:
        raise ApiError(409, "judge_not_configured", "Set up a judge model to write an AI summary.")

    from tamtree_server.guardrails.gateway import PgGuardrailGateway
    from tamtree_server.models.resolver import PostgresModelResolver

    gateway = PgGuardrailGateway(deps.db, models=PostgresModelResolver(deps.db, deps.crypto))
    judge = await gateway.judge(ctx.workspace_id)
    if judge is None:
        raise ApiError(409, "judge_not_configured", "Set up a judge model to write an AI summary.")

    data, fingerprint = await _build_summary_data(
        request, deps, ctx.workspace_id, days, str(profile_name)
    )
    try:
        summary_text = await judge(SUMMARY_SYSTEM_PROMPT, render_data_block(data))
    except Exception as error:  # A provider error must not carry its payload
        logger.warning("guardrail summary judge call failed", exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error
    summary_text = summary_text.strip()

    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO guardrail_summaries"
                    " (workspace_id, summary, fingerprint, model_profile, days)"
                    " VALUES (NULLIF(current_setting('app.workspace_id', true), '')::uuid,"
                    "  :summary, CAST(:fingerprint AS jsonb), :model_profile, :days)"
                    " ON CONFLICT (workspace_id) DO UPDATE SET"
                    "  summary = EXCLUDED.summary, fingerprint = EXCLUDED.fingerprint,"
                    "  model_profile = EXCLUDED.model_profile, days = EXCLUDED.days,"
                    "  created_at = now()"
                    " RETURNING summary, fingerprint, model_profile, days, created_at"
                ),
                {
                    "summary": summary_text,
                    "fingerprint": json.dumps(fingerprint),
                    "model_profile": profile_name,
                    "days": days,
                },
            )
        ).first()
        await record_audit(
            conn,
            ctx,
            action="guardrail_summary.generate",
            target_type="guardrail_summary",
            metadata={"days": days, "model_profile": profile_name},
        )
    assert row is not None
    return _summary_out(row)
