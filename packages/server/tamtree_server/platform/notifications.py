"""Notification mail (user-profile follow-up): tell a member, by email, when a
run is waiting for their approval and when a flow's run fails.

A sweep, not a hook in the engine: every `TAMTREE_NOTIFICATION_SWEEP_SECONDS`
the API looks, per workspace, for runs that parked for a person or failed in
the last `LOOKBACK`, and mails each member who

* can answer runs of that flow (`run:flow`, the permission `POST
  /api/runs/{id}/human` needs, checked against the flow's project the way a
  request would be), and
* has the master switch and that kind's switch on (`wants_notification`).

Each (member, notification) is claimed in `notification_deliveries` before
the mail goes out, so several API replicas sweeping at once send it once. A
failed send is recorded and not retried. Events older than `LOOKBACK` are
never mailed, so an API that was down for a while does not send a backlog,
and turning the feature on does not mail last month's failures.

Draft test runs (`flow_version = 0`) and eval runs are skipped: their author
is watching them. A nested child runs inside its parent's run row, so it is
covered by the parent's mail.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tamtree_server.auth.authz import policy_of, resolve_grants
from tamtree_server.auth.profile import parse_preferences, valid_timezone
from tamtree_server.db.tenant import tenant_tx
from tamtree_server.platform.mailer import (
    MailError,
    NotificationKind,
    email_configured,
    load_smtp,
    send_with,
    wants_notification,
)

__all__ = [
    "LOOKBACK",
    "Notification",
    "compose",
    "start_notification_sweep",
    "sweep_once",
    "sweep_workspace",
]

logger = logging.getLogger(__name__)

LOOKBACK = timedelta(hours=1)
# The permission that lets a member act on a waiting or failed run.
_PERMISSION = "run:flow"
_MAX_PER_WORKSPACE = 200


@dataclass(frozen=True)
class Notification:
    kind: NotificationKind
    subject_key: str
    run_id: str
    flow_id: str
    flow_name: str
    project_id: str | None
    at: datetime
    #: The approval's question, or the failure's message.
    detail: str


_APPROVALS = text(
    "SELECT r.id AS run_id, r.flow_id, f.name AS flow_name, d.project_id,"
    " park.id AS event_id, park.created_at AS at, park.payload"
    " FROM runs r JOIN flows f ON f.id = r.flow_id"
    " LEFT JOIN folders d ON d.id = f.folder_id"
    " JOIN LATERAL (SELECT e.id, e.created_at, e.payload FROM run_events e"
    "  WHERE e.run_id = r.id AND e.event = 'awaiting_human'"
    "  ORDER BY e.seq DESC LIMIT 1) park ON true"
    " WHERE r.workspace_id = :ws AND r.status = 'awaiting_human'"
    " AND park.created_at > :since"
    " AND r.trigger_type <> 'eval' AND r.flow_version > 0"
    " ORDER BY park.created_at LIMIT :limit"
)

_FAILURES = text(
    "SELECT r.id AS run_id, r.flow_id, f.name AS flow_name, d.project_id,"
    " r.completed_at AS at, r.error"
    " FROM runs r JOIN flows f ON f.id = r.flow_id"
    " LEFT JOIN folders d ON d.id = f.folder_id"
    " WHERE r.workspace_id = :ws AND r.status = 'failed'"
    " AND r.completed_at > :since"
    " AND r.trigger_type <> 'eval' AND r.flow_version > 0"
    " ORDER BY r.completed_at LIMIT :limit"
)

_MEMBERS = text(
    "SELECT m.user_id, m.role::text AS role, u.email, u.display_name,"
    " u.timezone, u.preferences"
    " FROM workspace_memberships m JOIN users u ON u.id = m.user_id"
    " WHERE m.workspace_id = :ws"
)

_CLAIM = text(
    "INSERT INTO notification_deliveries (workspace_id, user_id, kind, subject_key, run_id)"
    " VALUES (:ws, :user, :kind, :key, :run)"
    " ON CONFLICT DO NOTHING RETURNING user_id"
)

_MARK = text(
    "UPDATE notification_deliveries SET status = :status, error = :error"
    " WHERE workspace_id = :ws AND user_id = :user AND kind = :kind AND subject_key = :key"
)


def _park_prompt(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("payload")
    for source in (detail if isinstance(detail, dict) else {}, payload):
        prompt = source.get("prompt")
        if isinstance(prompt, str) and prompt.strip():
            return prompt.strip()
    return ""


def _error_message(error: Any) -> str:
    if isinstance(error, dict):
        message = error.get("message") or error.get("code")
        if isinstance(message, str):
            return message.strip()
    return ""


async def pending(engine: AsyncEngine, workspace_id: str, now: datetime) -> list[Notification]:
    """What happened in this workspace in the last `LOOKBACK` that may need mail."""
    params = {"ws": workspace_id, "since": now - LOOKBACK, "limit": _MAX_PER_WORKSPACE}
    found: list[Notification] = []
    async with tenant_tx(engine, workspace_id) as conn:
        for row in (await conn.execute(_APPROVALS, params)).mappings():
            found.append(
                Notification(
                    kind="approval",
                    subject_key=str(row["event_id"]),
                    run_id=str(row["run_id"]),
                    flow_id=str(row["flow_id"]),
                    flow_name=row["flow_name"],
                    project_id=str(row["project_id"]) if row["project_id"] else None,
                    at=row["at"],
                    detail=_park_prompt(row["payload"]),
                )
            )
        for row in (await conn.execute(_FAILURES, params)).mappings():
            at: datetime = row["at"]
            hour = at.astimezone(UTC).strftime("%Y-%m-%dT%H")
            found.append(
                Notification(
                    kind="run_failed",
                    subject_key=f"{row['flow_id']}:{hour}",
                    run_id=str(row["run_id"]),
                    flow_id=str(row["flow_id"]),
                    flow_name=row["flow_name"],
                    project_id=str(row["project_id"]) if row["project_id"] else None,
                    at=at,
                    detail=_error_message(row["error"]),
                )
            )
    return found


def _local_time(at: datetime, timezone: str | None) -> str:
    zone = ZoneInfo(timezone) if timezone and valid_timezone(timezone) else UTC
    local = at.astimezone(zone)
    label = timezone if zone is not UTC else "UTC"
    return f"{local.strftime('%-d %b %Y, %H:%M')} ({label})"


def compose(
    note: Notification,
    *,
    public_url: str,
    workspace_name: str,
    recipient_name: str | None,
    timezone: str | None,
) -> tuple[str, str]:
    """Subject and plain-text body for one notification."""
    base = public_url.rstrip("/")
    link = f"{base}/runs/{note.run_id}"
    when = _local_time(note.at, timezone)
    greeting = f"Hi {recipient_name}," if recipient_name else "Hi,"
    if note.kind == "approval":
        subject = f"Approval needed: {note.flow_name}"
        lines = [
            greeting,
            "",
            f"A run of {note.flow_name} in {workspace_name} is waiting for a person"
            f" to review it (since {when}).",
        ]
        if note.detail:
            lines += ["", f"It asks: {note.detail}"]
        lines += ["", f"Review it: {link}"]
    else:
        subject = f"Run failed: {note.flow_name}"
        lines = [
            greeting,
            "",
            f"A run of {note.flow_name} in {workspace_name} failed at {when}.",
        ]
        if note.detail:
            lines += ["", f"Error: {note.detail}"]
        lines += [
            "",
            f"Open the run: {link}",
            "",
            "You get at most one of these per flow each hour.",
        ]
    lines += [
        "",
        "--",
        f"Choose which emails you get on your account page: {base}/account",
    ]
    return subject, "\n".join(lines)


async def _holds(
    policy: Any, workspace_id: str, user_id: str, role: str, project_id: str | None
) -> bool:
    try:
        grants = await resolve_grants(policy, workspace_id, user_id, role)
    except Exception:
        return False
    if _PERMISSION in grants.workspace:
        return True
    return project_id is not None and _PERMISSION in grants.by_project.get(project_id, frozenset())


async def sweep_workspace(
    engine: AsyncEngine,
    workspace_id: str,
    *,
    deps: Any,
    provider: Any,
    registry: Any,
    public_url: str,
    now: datetime | None = None,
) -> int:
    """Send this workspace's due notifications. Returns how many were sent."""
    now = now or datetime.now(UTC)
    async with engine.begin() as conn:
        if not await email_configured(conn, workspace_id):
            return 0
    notes = await pending(engine, workspace_id, now)
    if not notes:
        return 0
    config = await load_smtp(deps, provider, workspace_id)
    if config is None:
        return 0
    async with tenant_tx(engine, workspace_id) as conn:
        members = list((await conn.execute(_MEMBERS, {"ws": workspace_id})).mappings())
        workspace_name = (
            await conn.execute(
                text("SELECT name FROM workspaces WHERE id = :ws"), {"ws": workspace_id}
            )
        ).scalar_one_or_none() or "your workspace"
    policy = policy_of(registry)
    sent = 0
    for note in notes:
        for member in members:
            user_id = str(member["user_id"])
            if not wants_notification(parse_preferences(member["preferences"]), note.kind):
                continue
            if not await _holds(policy, workspace_id, user_id, member["role"], note.project_id):
                continue
            key = {"ws": workspace_id, "user": user_id, "kind": note.kind, "key": note.subject_key}
            async with tenant_tx(engine, workspace_id) as conn:
                claimed = (await conn.execute(_CLAIM, key | {"run": note.run_id})).first()
            if claimed is None:
                continue
            subject, body = compose(
                note,
                public_url=public_url,
                workspace_name=str(workspace_name),
                recipient_name=member["display_name"],
                timezone=member["timezone"],
            )
            status, error = "sent", None
            try:
                await send_with(config, to=str(member["email"]), subject=subject, body=body)
                sent += 1
            except MailError as exc:
                status, error = "failed", str(exc)[:500]
                logger.warning(
                    "notification %s for workspace %s not sent: %s", note.kind, workspace_id, exc
                )
            async with tenant_tx(engine, workspace_id) as conn:
                await conn.execute(_MARK, key | {"status": status, "error": error})
    return sent


async def sweep_once(
    engine: AsyncEngine, *, deps: Any, provider: Any, registry: Any, public_url: str
) -> int:
    async with engine.begin() as conn:
        workspaces = [
            str(ws) for ws in (await conn.execute(text("SELECT id FROM workspaces"))).scalars()
        ]
    sent = 0
    for workspace_id in workspaces:
        try:
            sent += await sweep_workspace(
                engine,
                workspace_id,
                deps=deps,
                provider=provider,
                registry=registry,
                public_url=public_url,
            )
        except Exception:
            logger.exception("notification sweep failed for workspace %s", workspace_id)
    return sent


def start_notification_sweep(
    engine: AsyncEngine,
    *,
    deps: Any,
    provider: Any,
    registry: Any,
    public_url: str,
    every_s: float,
) -> asyncio.Task[None]:
    """Run `sweep_once` every `every_s` seconds until cancelled."""

    async def _loop() -> None:
        while True:
            await asyncio.sleep(every_s)
            with contextlib.suppress(Exception):
                await sweep_once(
                    engine, deps=deps, provider=provider, registry=registry, public_url=public_url
                )

    return asyncio.get_running_loop().create_task(_loop(), name="notification-sweep")
