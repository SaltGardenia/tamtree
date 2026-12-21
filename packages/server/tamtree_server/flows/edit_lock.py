"""The edit lock.

One editor at a time, on the n8n 2.x model. The editor tab that opens a flow
for editing holds the lock under a per-tab **session id**
(`X-Tamtree-Edit-Session`) and renews it every 20 s while its author is
active. Everyone else sees the flow read-only until the lock is released or
goes **stale** — no renewal for `STALE_AFTER_S` — when they may take it over
(an admin may take over at any time).

`check_edit_lock` is the enforcement: a draft write that carries a session id
which doesn't hold a live lock is refused with 423 `locked`. A write with no
session id (push, import, `/v1`) is not checked here; the stale-save check
covers it.

Every function runs inside the caller's workspace-scoped transaction and
takes the flow row `FOR UPDATE` first — the same row lock the draft write's
`record_draft_revision` takes — so a lock change and a draft write never
interleave.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.v1.api import ApiError

__all__ = [
    "SESSION_HEADER",
    "STALE_AFTER_S",
    "EditLock",
    "acquire_edit_lock",
    "check_edit_lock",
    "read_edit_lock",
    "release_edit_lock",
    "take_over_edit_lock",
]

#: The header an editor tab sends its session id in, on every draft write.
SESSION_HEADER = "X-Tamtree-Edit-Session"
#: Two missed 20 s renewals (settled 2026-10-25).
STALE_AFTER_S = 45


@dataclass(frozen=True)
class EditLock:
    user_id: str
    user_name: str | None
    session_id: str
    acquired_at: datetime
    renewed_at: datetime
    stale: bool

    def detail(self) -> dict[str, Any]:
        """The holder, as a 423 names them."""
        return {
            "locked_by": {"user_id": self.user_id, "name": self.user_name},
            "renewed_at": self.renewed_at.isoformat(),
            "stale": self.stale,
        }


async def _lock_flow_row(conn: AsyncConnection, flow_id: str) -> None:
    # NO KEY UPDATE, not UPDATE: it still serialises lock changes against each
    # other and against draft writes (an UPDATE of `flows` takes the same
    # lock), but not against the KEY SHARE lock every `runs` insert takes on
    # its flow through the foreign key, so a lock renewal never stalls a run.
    await conn.execute(
        text("SELECT id FROM flows WHERE id = :id FOR NO KEY UPDATE"), {"id": flow_id}
    )


async def read_edit_lock(conn: AsyncConnection, flow_id: str) -> EditLock | None:
    """The flow's lock row, stale or not; `None` when nobody has taken one.
    Staleness is the database clock's call, so servers never disagree."""
    row = (
        await conn.execute(
            text(
                "SELECT l.user_id, u.display_name, l.session_id, l.acquired_at, l.renewed_at,"
                " l.renewed_at < now() - make_interval(secs => :stale) AS stale"
                " FROM flow_edit_locks l LEFT JOIN users u ON u.id = l.user_id"
                " WHERE l.flow_id = :fid"
            ),
            {"fid": flow_id, "stale": STALE_AFTER_S},
        )
    ).first()
    if row is None:
        return None
    return EditLock(
        user_id=str(row.user_id),
        user_name=row.display_name,
        session_id=str(row.session_id),
        acquired_at=row.acquired_at,
        renewed_at=row.renewed_at,
        stale=bool(row.stale),
    )


async def _write_lock(
    conn: AsyncConnection, workspace_id: str, flow_id: str, user_id: str, session_id: str
) -> None:
    """Take the lock for `session_id` — a new holder restarts `acquired_at`, the
    same session renewing keeps it."""
    await conn.execute(
        text(
            "INSERT INTO flow_edit_locks (flow_id, workspace_id, user_id, session_id)"
            " VALUES (:fid, :ws, :uid, :sid)"
            " ON CONFLICT (flow_id) DO UPDATE SET"
            "  acquired_at = CASE WHEN flow_edit_locks.session_id = EXCLUDED.session_id"
            "   THEN flow_edit_locks.acquired_at ELSE now() END,"
            "  user_id = EXCLUDED.user_id, session_id = EXCLUDED.session_id, renewed_at = now()"
        ),
        {"fid": flow_id, "ws": workspace_id, "uid": user_id, "sid": session_id},
    )


async def acquire_edit_lock(
    conn: AsyncConnection, *, workspace_id: str, flow_id: str, user_id: str, session_id: str
) -> tuple[bool, EditLock | None]:
    """Acquire or renew. Idempotent for the holder; a free or stale lock is
    taken; a live lock held by another session is left alone and returned, so
    the caller can show who holds it. Returns `(held, lock)`."""
    await _lock_flow_row(conn, flow_id)
    current = await read_edit_lock(conn, flow_id)
    mine = current is not None and current.session_id == session_id and current.user_id == user_id
    if current is not None and not mine and not current.stale:
        return False, current
    await _write_lock(conn, workspace_id, flow_id, user_id, session_id)
    return True, await read_edit_lock(conn, flow_id)


async def release_edit_lock(
    conn: AsyncConnection, *, flow_id: str, session_id: str, user_id: str
) -> None:
    """Let go — only the holding session can; anyone else's release is a no-op."""
    await _lock_flow_row(conn, flow_id)
    await conn.execute(
        text(
            "DELETE FROM flow_edit_locks"
            " WHERE flow_id = :fid AND session_id = :sid AND user_id = :uid"
        ),
        {"fid": flow_id, "sid": session_id, "uid": user_id},
    )


async def take_over_edit_lock(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    flow_id: str,
    user_id: str,
    session_id: str,
    is_admin: bool,
) -> tuple[EditLock | None, EditLock]:
    """Take a lock someone else holds: once it is stale, or at any time for an
    admin. 409 for a live lock otherwise. Returns `(previous, now)`."""
    await _lock_flow_row(conn, flow_id)
    previous = await read_edit_lock(conn, flow_id)
    mine = (
        previous is not None and previous.session_id == session_id and previous.user_id == user_id
    )
    if previous is not None and not mine and not previous.stale and not is_admin:
        raise ApiError(
            409,
            "conflict",
            "someone is editing this workflow; take over once they stop, or ask an admin",
            detail=previous.detail(),
        )
    await _write_lock(conn, workspace_id, flow_id, user_id, session_id)
    taken = await read_edit_lock(conn, flow_id)
    assert taken is not None
    return previous, taken


async def check_edit_lock(
    conn: AsyncConnection, flow_id: str, session_id: str | None, user_id: str | None
) -> None:
    """The draft-write guard: 423 when `session_id` names an editor tab that
    doesn't hold the flow's live lock. No session id: not this guard's write.
    The holder is a (user, session) pair, so a session id replayed by another
    account is refused too."""
    if session_id is None:
        return
    await _lock_flow_row(conn, flow_id)
    current = await read_edit_lock(conn, flow_id)
    if current is None or current.stale:
        return
    if current.session_id == session_id and current.user_id == user_id:
        return
    name = current.user_name or "Someone"
    raise ApiError(
        423,
        "locked",
        f"{name} is editing this workflow — it is read-only until they stop",
        detail=current.detail(),
    )
