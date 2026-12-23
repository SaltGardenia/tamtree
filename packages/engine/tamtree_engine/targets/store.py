"""The `targets` table: one place for its SQL.

Every function but the sweep takes a connection already scoped to one
workspace (`app.workspace_id` set), so row-level security keeps each
workspace to its own Targets. The sweep runs as the engine role, which may
read Targets and update only their check columns; it scopes itself to one
workspace at a time.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_engine.assets import AssetTxFactory
from tamtree_engine.targets.rules import (
    CheckOutcome,
    TargetKind,
    TargetMethod,
    TargetState,
    apply_check,
    covers,
)
from tamtree_engine.targets.verify import TargetVerifier, verify_target

__all__ = [
    "TargetRow",
    "delete_target",
    "find_covering_target",
    "get_target",
    "insert_target",
    "list_targets",
    "recheck_verified",
    "record_check",
    "set_options",
]

_TARGET_COLUMNS: Final = (
    "id::text AS id, workspace_id::text AS workspace_id, kind, value, include_subdomains,"
    " method, token, state, failures, last_error, verified_at, last_checked_at,"
    " intrusive, pacing, created_by::text AS created_by, created_at, updated_at"
)
_TARGET_SELECT: Final = "SELECT " + _TARGET_COLUMNS + " FROM targets"


@dataclass(frozen=True)
class TargetRow:
    id: str
    workspace_id: str
    kind: TargetKind
    value: str
    include_subdomains: bool
    method: TargetMethod
    token: str
    state: TargetState
    failures: int
    last_error: str | None
    verified_at: datetime | None
    last_checked_at: datetime | None
    intrusive: bool
    pacing: str
    created_by: str | None
    created_at: datetime
    updated_at: datetime


def _row(row: Any) -> TargetRow:
    return TargetRow(**dict(row._mapping))


async def list_targets(conn: AsyncConnection) -> list[TargetRow]:
    rows = await conn.execute(text(_TARGET_SELECT + " ORDER BY value, kind"))
    return [_row(row) for row in rows]


async def get_target(conn: AsyncConnection, target_id: str) -> TargetRow | None:
    row = (
        await conn.execute(
            text(_TARGET_SELECT + " WHERE id = CAST(:id AS uuid)"), {"id": target_id}
        )
    ).first()
    return _row(row) if row is not None else None


async def insert_target(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    kind: TargetKind,
    value: str,
    method: TargetMethod,
    include_subdomains: bool,
    token: str,
    created_by: str | None,
) -> TargetRow | None:
    """The new Target, or `None` when the workspace already has this one."""
    row = (
        await conn.execute(
            text(
                "INSERT INTO targets"
                " (workspace_id, kind, value, method, include_subdomains, token, created_by)"
                " VALUES (CAST(:ws AS uuid), :kind, :value, :method, :subs, :token,"
                " CAST(:by AS uuid))"
                " ON CONFLICT (workspace_id, kind, value) DO NOTHING"
                " RETURNING " + _TARGET_COLUMNS
            ),
            {
                "ws": workspace_id,
                "kind": kind,
                "value": value,
                "method": method,
                "subs": include_subdomains,
                "token": token,
                "by": created_by,
            },
        )
    ).first()
    return _row(row) if row is not None else None


async def record_check(
    conn: AsyncConnection, target_id: str, outcome: CheckOutcome, now: datetime
) -> TargetRow | None:
    row = (
        await conn.execute(
            text(
                "UPDATE targets SET state = :state, failures = :failures,"
                " verified_at = :verified_at, last_error = :error,"
                " last_checked_at = :now, updated_at = :now"
                " WHERE id = CAST(:id AS uuid) RETURNING " + _TARGET_COLUMNS
            ),
            {
                "id": target_id,
                "state": outcome.state,
                "failures": outcome.failures,
                "verified_at": outcome.verified_at,
                "error": outcome.last_error,
                "now": now,
            },
        )
    ).first()
    return _row(row) if row is not None else None


async def set_options(
    conn: AsyncConnection,
    target_id: str,
    *,
    intrusive: bool | None,
    pacing: str | None,
    now: datetime,
) -> TargetRow | None:
    row = (
        await conn.execute(
            text(
                "UPDATE targets SET intrusive = COALESCE(:intrusive, intrusive),"
                " pacing = COALESCE(:pacing, pacing), updated_at = :now"
                " WHERE id = CAST(:id AS uuid) RETURNING " + _TARGET_COLUMNS
            ),
            {"id": target_id, "intrusive": intrusive, "pacing": pacing, "now": now},
        )
    ).first()
    return _row(row) if row is not None else None


async def delete_target(conn: AsyncConnection, target_id: str) -> bool:
    deleted = await conn.execute(
        text("DELETE FROM targets WHERE id = CAST(:id AS uuid) RETURNING id"), {"id": target_id}
    )
    return deleted.first() is not None


async def find_covering_target(conn: AsyncConnection, address: str) -> TargetRow | None:
    """The workspace's verified Target that covers `address` (a URL or a bare
    host), or `None`. What a step that probes a host must consult first: a
    pending or lapsed Target covers nothing."""
    rows = await conn.execute(text(_TARGET_SELECT + " WHERE state = 'verified' ORDER BY id"))
    for row in rows:
        target = _row(row)
        if covers(target.kind, target.value, target.include_subdomains, address):
            return target
    return None


async def recheck_verified(
    connect: AssetTxFactory,
    verifiers: dict[TargetMethod, TargetVerifier],
    *,
    now: datetime,
    max_per_workspace: int = 200,
) -> tuple[int, int]:
    """The daily re-check: every verified Target is checked again, oldest
    check first. Returns `(checked, lapsed)`. One workspace at a time, each in
    its own transaction, and no transaction is held open across a check."""
    async with connect() as conn:
        # `workspaces` is the tenant root: no RLS, a deliberate cross-workspace read.
        workspaces: Sequence[Any] = (
            await conn.execute(text("SELECT id::text AS id FROM workspaces"))
        ).all()
    checked = lapsed = 0
    for workspace in workspaces:
        async with connect() as conn:
            await _scope(conn, workspace.id)
            due = [
                _row(row)
                for row in await conn.execute(
                    # The workspace filter as well as RLS: a role that
                    # bypasses RLS (a dev superuser) would otherwise see every
                    # workspace's Targets on each pass and check them again.
                    text(
                        _TARGET_SELECT + " WHERE workspace_id = CAST(:ws AS uuid)"
                        " AND state = 'verified'"
                        " ORDER BY last_checked_at NULLS FIRST LIMIT :limit"
                    ),
                    {"ws": workspace.id, "limit": max_per_workspace},
                )
            ]
        for target in due:
            result = await verify_target(
                verifiers,
                kind=target.kind,
                value=target.value,
                method=target.method,
                token=target.token,
            )
            outcome = apply_check(
                target.state,
                target.failures,
                target.verified_at,
                ok=result.ok,
                error=result.error,
                now=now,
            )
            async with connect() as conn:
                await _scope(conn, workspace.id)
                # Only if nobody changed it meanwhile (deleted, re-verified).
                await conn.execute(
                    text(
                        "UPDATE targets SET state = :state, failures = :failures,"
                        " verified_at = :verified_at, last_error = :error,"
                        " last_checked_at = :now, updated_at = :now"
                        " WHERE id = CAST(:id AS uuid) AND workspace_id = CAST(:ws AS uuid)"
                        " AND state = 'verified' AND failures = :before"
                    ),
                    {
                        "id": target.id,
                        "ws": workspace.id,
                        "state": outcome.state,
                        "failures": outcome.failures,
                        "verified_at": outcome.verified_at,
                        "error": outcome.last_error,
                        "now": now,
                        "before": target.failures,
                    },
                )
            checked += 1
            lapsed += outcome.state == "lapsed"
    return checked, lapsed


async def _scope(conn: AsyncConnection, workspace_id: str) -> None:
    await conn.execute(
        text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
    )
