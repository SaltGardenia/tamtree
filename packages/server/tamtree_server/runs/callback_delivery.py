"""the half the worker runs: signing and delivering callbacks.

The recipe (`sign`, `verify`) and **`HttpOutputDeliverer`**, the worker's
`OutputDeliverer` and `CallbackDirectory`, split out of `callbacks`. That
module is also the `/v1/flows/{id}/callback` router, and importing it brought
`/v1`, the MCP server and uvicorn into every worker and into the webhook, which
needs only `verify`. `callbacks` re-exports every name here; see its
docstring for the design.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from collections.abc import Callable
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import DeliveryRequest
from tamtree_plugin_sdk.http_client import (
    EgressPolicyError,
    ResponseTooLargeError,
    SafeHttpClient,
)
from temporalio.exceptions import ApplicationError

from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.db.tenant import tenant_tx as _tenant
from tamtree_server.runs.views import _RUN_SELECT, APPROVAL_SELECT, _approval_out, _run_out

__all__ = [
    "SIGNATURE_TOLERANCE_S",
    "HttpOutputDeliverer",
    "sign",
    "verify",
]

#: How far a receiver should let `X-Tamtree-Timestamp` drift from its own
#: clock, the same window inbound webhooks get.
SIGNATURE_TOLERANCE_S = 300

# A receiver answering in 30 s leaves the 60 s activity room to record it.
_SEND_TIMEOUT_S = 30.0
# A receiver's reply is read only for its status; there is no reason to
# buffer a large one.
_MAX_REPLY_BYTES = 64 * 1024


# -- the recipe ---------------------------------------------------------------


def sign(secret: str, timestamp: int, body: bytes) -> str:
    """`X-Tamtree-Signature` for `body` sent at `timestamp` (unix seconds)."""
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    return f"sha256={mac.hexdigest()}"


def verify(
    secret: str,
    *,
    timestamp: str,
    signature: str,
    body: bytes,
    now: float | None = None,
    tolerance_s: int = SIGNATURE_TOLERANCE_S,
) -> bool:
    """What a receiver runs: the headers as received, the raw body before
    any JSON parsing. False on a stale or malformed timestamp, so a captured
    request cannot be replayed later, and on any mismatch."""
    try:
        sent_at = int(timestamp)
    except ValueError:
        return False
    if abs((time.time() if now is None else now) - sent_at) > tolerance_s:
        return False
    return hmac.compare_digest(sign(secret, sent_at, body), signature)


def _aad(workspace_id: str, flow_id: str) -> bytes:
    """Binds a sealed secret to its row, so a ciphertext copied onto another
    flow will not open (the `credential_aad` idea)."""
    return f"flow_callback:{workspace_id}:{flow_id}".encode()


# -- the deliverer (worker) ---------------------------------------------------


class HttpOutputDeliverer:
    """`OutputDeliverer` + `CallbackDirectory` over `flow_callbacks`.

    Runs on the worker's engine-role connection: it reads callbacks, runs,
    steps, parks and flows, and writes only `callback_deliveries`. It raises
    typed `ApplicationError`s, which the activity boundary passes through as
    they are. A refused destination is final; a receiver that did not answer
    2xx is retried by the delivery workflow."""

    def __init__(
        self,
        db: AsyncEngine,
        crypto: EnvelopeCrypto,
        *,
        block_private: bool,
        client_factory: Callable[[], SafeHttpClient] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._db = db
        self._crypto = crypto
        self._client_factory = client_factory or (
            lambda: SafeHttpClient(
                block_private=block_private,
                timeout=_SEND_TIMEOUT_S,
                max_response_bytes=_MAX_REPLY_BYTES,
            )
        )
        self._clock = clock

    async def has_callback(self, workspace_id: str, flow_id: str) -> bool:
        async with _tenant(self._db, workspace_id) as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM flow_callbacks"
                        " WHERE flow_id = :flow AND workspace_id = :ws AND enabled"
                    ),
                    {"flow": flow_id, "ws": workspace_id},
                )
            ).first()
        return row is not None

    async def deliver(self, run_id: str, idempotency_key: str, payload: Any) -> None:
        request = DeliveryRequest.model_validate(payload)
        ws = request.workspace_id
        async with _tenant(self._db, ws) as conn:
            sent = (
                await conn.execute(
                    text("SELECT 1 FROM callback_deliveries WHERE delivery_id = :id"),
                    {"id": idempotency_key},
                )
            ).first()
            if sent is not None:
                return  # a retry after the receiver already said yes
            config = (
                await conn.execute(
                    text(
                        "SELECT url, secret_ciphertext FROM flow_callbacks"
                        " WHERE flow_id = :flow AND workspace_id = :ws AND enabled"
                    ),
                    {"flow": request.flow_id, "ws": ws},
                )
            ).first()
            if config is None:
                return  # removed or disabled since the run started
            secret = await self._crypto.decrypt(
                conn, ws, bytes(config.secret_ciphertext), aad=_aad(ws, request.flow_id)
            )
            run = (
                await conn.execute(
                    text(f"{_RUN_SELECT} WHERE runs.id = :id AND runs.workspace_id = :ws"),
                    {"id": run_id, "ws": ws},
                )
            ).first()
            if run is None:
                return  # erased before we got to it
            if request.event == "run.awaiting_human" and run.status != "awaiting_human":
                # A park answered before its delivery got through is not news,
                # and sending it now could land after the run's final callback.
                return
            approval = None
            if request.event == "run.awaiting_human":
                parked = (
                    await conn.execute(
                        text(f"{APPROVAL_SELECT} WHERE runs.id = :id AND runs.workspace_id = :ws"),
                        {"id": run_id, "ws": ws},
                    )
                ).first()
                approval = _approval_out(parked).model_dump(mode="json") if parked else None

        body = json.dumps(
            {
                "event": request.event,
                "run": _run_out(run).model_dump(mode="json"),
                "approval": approval,
            },
            separators=(",", ":"),
        ).encode()
        timestamp = int(self._clock())
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Tamtree-Callbacks/1",
            "X-Tamtree-Event": request.event,
            "X-Tamtree-Delivery": idempotency_key,
            "X-Tamtree-Timestamp": str(timestamp),
            "X-Tamtree-Signature": sign(secret, timestamp, body),
        }
        try:
            async with self._client_factory() as client:
                reply = await client.post(str(config.url), content=body, headers=headers)
        except EgressPolicyError as error:
            raise ApplicationError(
                f"callback destination refused: {error}",
                type="callback.egress_refused",
                non_retryable=True,
            ) from None
        except (httpx.HTTPError, ResponseTooLargeError) as error:
            raise ApplicationError(
                f"callback not delivered: {type(error).__name__}", type="callback.delivery_failed"
            ) from None
        if not 200 <= reply.status_code < 300:
            raise ApplicationError(
                f"callback receiver answered {reply.status_code}", type="callback.delivery_failed"
            )
        async with _tenant(self._db, ws) as conn:
            await conn.execute(
                text(
                    "INSERT INTO callback_deliveries"
                    " (delivery_id, workspace_id, run_id, event, status_code)"
                    " VALUES (:id, :ws, :run, :event, :status) ON CONFLICT DO NOTHING"
                ),
                {
                    "id": idempotency_key,
                    "ws": ws,
                    "run": run_id,
                    "event": request.event,
                    "status": reply.status_code,
                },
            )
