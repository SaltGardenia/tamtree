"""Outbound callbacks. Tamtree POSTs a flow's run edges
(`run.completed`, `run.awaiting_human`) to a URL the app registered, and signs
each one so the app can tell the POST came from Tamtree.

Three pieces live here:

- **The recipe** (`sign`, `verify`): HMAC-SHA256 over `timestamp + "." + raw
  body`, a 300 s timestamp window, and a constant-time compare. This is the
  shape Tamtree uses for *inbound* webhook verification, so a customer who
  implements one implements both.
- **`HttpOutputDeliverer`**, the worker's `OutputDeliverer` and
  `CallbackDirectory`. It reads the run under RLS, builds the body `/v1` would
  show, and sends it through `SafeHttpClient`: a callback URL is a
  customer-supplied destination, the same SSRF surface as a connector URL.
- **`/v1/flows/{id}/callback`**, where an app sets, reads, rotates and removes
  a flow's callback (`write:flows`).
"""

from __future__ import annotations

import secrets
import uuid
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_plugin_sdk.http_client import (
    EgressPolicyError,
    check_egress_host,
)

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.db.tenant import tenant_tx
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.callback_delivery import (
    SIGNATURE_TOLERANCE_S,
    HttpOutputDeliverer,
    _aad,
    sign,
    verify,
)
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    V1AuthDep,
    V1Deps,
    _audit_ctx,
    scope,
)

__all__ = [
    "SIGNATURE_TOLERANCE_S",
    "HttpOutputDeliverer",
    "callbacks_v1_router",
    "sign",
    "verify",
]

callbacks_v1_router = APIRouter(prefix="/v1")

# -- /v1/flows/{id}/callback (app) ----------------------------------------------


class CallbackIn(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    enabled: bool = True


class CallbackOut(BaseModel):
    """A flow's callback. `secret` is filled in only by the call that made
    it (the first `PUT`, or `…/rotate`): it is shown once and is not
    readable afterwards."""

    flow_id: str
    url: str
    enabled: bool
    created_at: datetime
    updated_at: datetime
    secret: str | None = None


def _callback_out(row: Any, secret: str | None = None) -> CallbackOut:
    return CallbackOut(
        flow_id=str(row.flow_id),
        url=row.url,
        enabled=row.enabled,
        created_at=row.created_at,
        updated_at=row.updated_at,
        secret=secret,
    )


def _crypto(deps: V1Deps) -> EnvelopeCrypto:
    if deps.crypto is None:
        raise ApiError(500, "internal", "secret encryption is not configured")
    return deps.crypto


async def _flow_or_404(conn: AsyncConnection, deps: V1Deps, flow_id: str) -> None:
    try:
        uuid.UUID(flow_id)
    except ValueError:
        raise ApiError(404, "not_found", f"flow {flow_id} not found") from None
    row = (
        await conn.execute(
            text("SELECT 1 FROM flows WHERE id = :id AND workspace_id = :ws"),
            {"id": flow_id, "ws": deps.workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} not found")


async def _checked_url(request: Request, url: str) -> str:
    """Refuse a destination the worker would refuse anyway, now rather than
    at the first delivery. The worker checks again on every send, since DNS
    can change after this."""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ApiError(422, "validation_error", "url must be an absolute http(s) URL")
    settings = getattr(request.app.state, "settings", None) or Settings()
    try:
        await check_egress_host(
            parsed.hostname,
            parsed.port or (443 if parsed.scheme == "https" else 80),
            block_private=settings.egress_block_private_effective(),
        )
    except EgressPolicyError as error:
        raise ApiError(
            422, "validation_error", f"url is not an allowed destination: {error}"
        ) from None
    return url


def _new_secret() -> str:
    return f"whsec_{secrets.token_urlsafe(32)}"


_CALLBACK_COLUMNS = "flow_id, url, enabled, created_at, updated_at"


def _tx(deps: V1Deps) -> AbstractAsyncContextManager[AsyncConnection]:
    return tenant_tx(deps.db, deps.workspace_id)


@callbacks_v1_router.put("/flows/{flow_id}/callback", dependencies=[scope("write:flows")])
async def put_callback(
    flow_id: str, body: CallbackIn, request: Request, deps: DepsDep, context: V1AuthDep
) -> CallbackOut:
    """Set where this flow's runs report. The first call creates the callback
    and returns its signing `secret`, once. Later calls change `url` or
    `enabled` and keep the secret. Applies to runs started afterwards."""
    url = await _checked_url(request, body.url)
    crypto = _crypto(deps)
    ws = deps.workspace_id
    async with _tx(deps) as conn:
        await _flow_or_404(conn, deps, flow_id)
        secret = _new_secret()
        created = (
            await conn.execute(
                text(
                    "INSERT INTO flow_callbacks"
                    " (flow_id, workspace_id, url, secret_ciphertext, enabled)"
                    " VALUES (:flow, :ws, :url, :secret, :enabled)"
                    f" ON CONFLICT (flow_id) DO NOTHING RETURNING {_CALLBACK_COLUMNS}"
                ),
                {
                    "flow": flow_id,
                    "ws": ws,
                    "url": url,
                    "secret": await crypto.encrypt(conn, ws, secret, aad=_aad(ws, flow_id)),
                    "enabled": body.enabled,
                },
            )
        ).first()
        row = (
            created
            or (
                await conn.execute(
                    text(
                        "UPDATE flow_callbacks"
                        " SET url = :url, enabled = :enabled, updated_at = now()"
                        " WHERE flow_id = :flow AND workspace_id = :ws"
                        f" RETURNING {_CALLBACK_COLUMNS}"
                    ),
                    {"flow": flow_id, "ws": ws, "url": url, "enabled": body.enabled},
                )
            ).one()
        )
        # Where a flow's run data goes is a security decision.
        await record_audit(
            conn,
            _audit_ctx(deps, context),
            action="flow.callback_set",
            target_type="flow",
            target_id=flow_id,
            metadata={"url": url, "enabled": body.enabled, "created": created is not None},
        )
    return _callback_out(row, secret if created is not None else None)


@callbacks_v1_router.get("/flows/{flow_id}/callback", dependencies=[scope("write:flows")])
async def get_callback(flow_id: str, deps: DepsDep) -> CallbackOut:
    async with _tx(deps) as conn:
        await _flow_or_404(conn, deps, flow_id)
        row = (
            await conn.execute(
                text(
                    f"SELECT {_CALLBACK_COLUMNS} FROM flow_callbacks"
                    " WHERE flow_id = :flow AND workspace_id = :ws"
                ),
                {"flow": flow_id, "ws": deps.workspace_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no callback")
    return _callback_out(row)


@callbacks_v1_router.post("/flows/{flow_id}/callback/rotate", dependencies=[scope("write:flows")])
async def rotate_callback_secret(flow_id: str, deps: DepsDep, context: V1AuthDep) -> CallbackOut:
    """A new signing secret, returned once. The old one stops working at
    once, so deploy the new secret to the receiver straight after."""
    crypto = _crypto(deps)
    ws = deps.workspace_id
    async with _tx(deps) as conn:
        await _flow_or_404(conn, deps, flow_id)
        secret = _new_secret()
        row = (
            await conn.execute(
                text(
                    "UPDATE flow_callbacks SET secret_ciphertext = :secret, updated_at = now()"
                    f" WHERE flow_id = :flow AND workspace_id = :ws RETURNING {_CALLBACK_COLUMNS}"
                ),
                {
                    "flow": flow_id,
                    "ws": ws,
                    "secret": await crypto.encrypt(conn, ws, secret, aad=_aad(ws, flow_id)),
                },
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"flow {flow_id} has no callback")
        await record_audit(
            conn,
            _audit_ctx(deps, context),
            action="flow.callback_secret_rotated",
            target_type="flow",
            target_id=flow_id,
        )
    return _callback_out(row, secret)


@callbacks_v1_router.delete(
    "/flows/{flow_id}/callback", status_code=204, dependencies=[scope("write:flows")]
)
async def delete_callback(flow_id: str, deps: DepsDep, context: V1AuthDep) -> Response:
    async with _tx(deps) as conn:
        await _flow_or_404(conn, deps, flow_id)
        deleted = (
            await conn.execute(
                text(
                    "DELETE FROM flow_callbacks WHERE flow_id = :flow AND workspace_id = :ws"
                    " RETURNING flow_id"
                ),
                {"flow": flow_id, "ws": deps.workspace_id},
            )
        ).first()
        if deleted is None:
            raise ApiError(404, "not_found", f"flow {flow_id} has no callback")
        await record_audit(
            conn,
            _audit_ctx(deps, context),
            action="flow.callback_removed",
            target_type="flow",
            target_id=flow_id,
        )
    return Response(status_code=204)
