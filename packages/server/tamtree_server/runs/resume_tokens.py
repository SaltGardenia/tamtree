"""Step suspension: resume tokens, server side.

A suspended step is resumed by a POST to `/webhook/resume/{token}`. This module
owns the token itself — how one is minted, hashed, sealed and turned into a
URL — and `DbResumeTokenStore`, the worker's `ResumeTokenStore` over the
`resume_tokens` table (migration 1790560000).

The token is `rt_` + 32 random bytes, base64url: 256 bits, and a **bearer
capability** — whoever holds the URL can resume the step once. So:

- only `sha256(token)` is a lookup key, and a database read cannot be turned
  into a resume;
- a Wait node's token (`wait_webhook`) is also stored sealed under the
  workspace DEK (`token_enc`), bound to its row by AAD, solely so
  `$execution.resume_url` can show the same URL twice in one run. No other
  token is kept recoverably — and sealing none also spares the worker from
  minting a workspace's first DEK, which the engine role may not do;
- after `prepare` returns the handle, the worker names a row by its id and
  never touches the token again.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import ResumeTokenRecord, ResumeTokenRequest
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.suspension import ResumeHandle

from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.db.tenant import tenant_tx as _tenant

TOKEN_PREFIX = "rt_"
RESUME_PATH = "/webhook/resume/"


def new_token() -> str:
    return TOKEN_PREFIX + base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()


def token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def resume_url(public_url: str, token: str) -> str:
    return f"{public_url.rstrip('/')}{RESUME_PATH}{token}"


def _aad(workspace_id: str, token_id: str) -> bytes:
    """Binds a sealed token to its row, so a ciphertext copied onto another
    row will not open (the `credential_aad` idea)."""
    return f"resume_token:{workspace_id}:{token_id}".encode()


_RESUME_TOKEN_COLUMNS = (
    "id, workspace_id, run_id, workflow_id, node_id, step_prefix, attempt, purpose,"
    " status, state, expires_at, connection_id, event_ref"
)


def _record(row: Any) -> ResumeTokenRecord:
    return ResumeTokenRecord(
        token_id=str(row.id),
        workspace_id=str(row.workspace_id),
        run_id=str(row.run_id),
        workflow_id=row.workflow_id,
        node_id=row.node_id,
        step_prefix=row.step_prefix,
        attempt=row.attempt,
        purpose=row.purpose,
        status=row.status,
        state=row.state,
        expires_at=row.expires_at,
        connection_id=None if row.connection_id is None else str(row.connection_id),
        event_ref=row.event_ref,
    )


class DbResumeTokenStore:
    """`ResumeTokenStore` on the worker's engine-role connection, under RLS
    (`app.workspace_id` per transaction). Migration 1790560000 grants that
    role INSERT and a column-scoped UPDATE of `status`/`state`/`workflow_id`,
    which is everything here: the worker mints, suspends and revokes, and only
    the resume route marks a token spent."""

    def __init__(self, db: AsyncEngine, crypto: EnvelopeCrypto, *, public_url: str) -> None:
        self._db = db
        self._crypto = crypto
        self._public_url = public_url

    async def prepare(self, request: ResumeTokenRequest) -> ResumeHandle:
        token_id = str(uuid7())
        token = new_token()
        async with _tenant(self._db, request.workspace_id) as conn:
            sealed = (
                await self._crypto.encrypt(
                    conn, request.workspace_id, token, aad=_aad(request.workspace_id, token_id)
                )
                if request.purpose == "wait_webhook"
                else None
            )
            await conn.execute(
                text(
                    "INSERT INTO resume_tokens (id, workspace_id, run_id, workflow_id, node_id,"
                    " step_prefix, attempt, purpose, token_hash, token_enc, connection_id,"
                    " status, expires_at)"
                    " VALUES (:id, :ws, :run, :wf, :node, :prefix, :attempt, :purpose, :hash,"
                    " :enc, :conn, 'prepared', :expires)"
                ),
                {
                    "id": token_id,
                    "ws": request.workspace_id,
                    "run": request.run_id,
                    "wf": request.workflow_id,
                    "node": request.node_id,
                    "prefix": request.step_prefix,
                    "attempt": request.attempt,
                    "purpose": request.purpose,
                    "hash": token_hash(token),
                    "enc": sealed,
                    "conn": request.connection_id,
                    "expires": request.expires_at,
                },
            )
        return ResumeHandle(
            token_id=token_id,
            url=resume_url(self._public_url, token),
            expires_at=request.expires_at,
        )

    async def prepare_wait(self, request: ResumeTokenRequest) -> ResumeHandle:
        """Idempotent per `(run_id, step_prefix, node_id)` (migration
        1790570000's partial unique index): the existing live-or-spent row's
        URL when there is one, a fresh sealed token otherwise. A race between
        two first callers collapses onto the row that won."""
        existing = await self._find_wait(request)
        if existing is not None:
            return existing
        try:
            return await self.prepare(request)
        except IntegrityError:
            found = await self._find_wait(request)
            if found is None:
                raise
            return found

    async def _find_wait(self, request: ResumeTokenRequest) -> ResumeHandle | None:
        ws = request.workspace_id
        async with _tenant(self._db, ws) as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT id, token_enc, expires_at FROM resume_tokens"
                        " WHERE workspace_id = :ws AND run_id = :run AND step_prefix = :prefix"
                        " AND node_id = :node AND purpose = 'wait_webhook'"
                        " AND status IN ('prepared', 'suspended', 'spent')"
                    ),
                    {
                        "ws": ws,
                        "run": request.run_id,
                        "prefix": request.step_prefix,
                        "node": request.node_id,
                    },
                )
            ).first()
            if row is None:
                return None
            token = await self._crypto.decrypt(
                conn, ws, bytes(row.token_enc), aad=_aad(ws, str(row.id))
            )
        return ResumeHandle(
            token_id=str(row.id), url=resume_url(self._public_url, token), expires_at=row.expires_at
        )

    async def mark_suspended(
        self, workspace_id: str, token_id: str, state: dict[str, Any]
    ) -> str | None:
        async with _tenant(self._db, workspace_id) as conn:
            row = (
                await conn.execute(
                    text(
                        "UPDATE resume_tokens SET state = CAST(:state AS jsonb),"
                        " status = CASE WHEN status = 'prepared' THEN 'suspended' ELSE status END"
                        " WHERE id = :id AND workspace_id = :ws"
                        " AND status IN ('prepared', 'spent')"
                        " RETURNING status"
                    ),
                    {"state": json.dumps(state), "id": token_id, "ws": workspace_id},
                )
            ).first()
        return None if row is None else str(row.status)

    async def revoke(self, workspace_id: str, token_id: str) -> None:
        async with _tenant(self._db, workspace_id) as conn:
            await conn.execute(
                text(
                    "UPDATE resume_tokens SET status = 'revoked'"
                    " WHERE id = :id AND workspace_id = :ws"
                    " AND status IN ('prepared', 'suspended')"
                ),
                {"id": token_id, "ws": workspace_id},
            )

    async def load(self, workspace_id: str, token_id: str) -> ResumeTokenRecord | None:
        async with _tenant(self._db, workspace_id) as conn:
            row = (
                await conn.execute(
                    text(
                        f"SELECT {_RESUME_TOKEN_COLUMNS} FROM resume_tokens"
                        " WHERE id = :id AND workspace_id = :ws"
                    ),
                    {"id": token_id, "ws": workspace_id},
                )
            ).first()
        return None if row is None else _record(row)

    async def sweep(
        self, *, prepared_before: datetime, expired_before: datetime, limit_per_workspace: int
    ) -> tuple[int, int, list[str]]:
        """The tamtree-system sweep (`ResumeTokenStore.sweep`). The engine role
        is NOBYPASSRLS, so this walks `workspaces` — the tenant root, which
        carries no RLS, the same read `PgTraceStore` makes — and does each
        workspace in its own transaction under `app.workspace_id`. Both
        statements are index-backed (`resume_tokens_prepared_idx`,
        `resume_tokens_expires_idx`), so an idle workspace costs two probes."""
        async with self._db.begin() as conn:
            workspaces = [
                str(ws) for ws in (await conn.execute(text("SELECT id FROM workspaces"))).scalars()
            ]
        revoked = deleted = 0
        refs: list[str] = []
        params = {
            "prepared_before": prepared_before,
            "expired_before": expired_before,
            "limit": limit_per_workspace,
        }
        for ws in workspaces:
            async with _tenant(self._db, ws) as conn:
                result = await conn.execute(
                    text(
                        "UPDATE resume_tokens SET status = 'revoked' WHERE id IN ("
                        " SELECT id FROM resume_tokens WHERE workspace_id = :ws"
                        " AND status = 'prepared' AND purpose <> 'wait_webhook'"
                        " AND created_at < :prepared_before LIMIT :limit)"
                    ),
                    {"ws": ws, **params},
                )
                revoked += result.rowcount or 0
                rows = (
                    await conn.execute(
                        text(
                            "DELETE FROM resume_tokens WHERE id IN ("
                            " SELECT id FROM resume_tokens WHERE workspace_id = :ws"
                            " AND expires_at < :expired_before LIMIT :limit)"
                            " RETURNING event_ref"
                        ),
                        {"ws": ws, **params},
                    )
                ).all()
            deleted += len(rows)
            refs.extend(str(row.event_ref) for row in rows if row.event_ref is not None)
        return revoked, deleted, refs
