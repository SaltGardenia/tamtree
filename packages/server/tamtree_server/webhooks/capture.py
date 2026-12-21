""" "listen for a test event": arm a disposable URL, catch one delivery.

Zapier's catch-hook moment is the benchmark for schema capture — copy a URL,
send one real request, and every field of that payload becomes mappable. It is
the single highest-value thing a webhook trigger can offer, and Tamtree could
not offer it: a webhook path exists only once a flow is published and active,
and the moment this feature is *for* happens while the flow is still a draft.

So the capture URL is a **separate, disposable path** rather than a temporary
registration of the real one — `migrations/versions/0090_webhook_captures.py`
records the three reasons, the important one being that borrowing a live path
would either start a real run from a test delivery or swallow a real delivery
as a test.

Two product calls, made here because the plan left them open:

**The arming window is 15 minutes.** Long enough to go and configure a sender
in another product's UI, which is the actual task; short enough that a URL
somebody pasted into a chat stops working before the day is out. Re-arming is
one click and resets the clock, so a window that expires costs nothing.

**A capture stores one delivery, in its own table, and never starts a run.**
Re-arming clears the previous payload rather than appending. What comes through
here is real customer data more often than not — a webhook body is an order, an
email, a patient record — and a feature whose byproduct is a permanent archive
of everybody's test payloads is a liability nobody asked for. One row, one
payload, replaced on the next arming, gone when the flow is deleted.

Auth headers are stripped, exactly as `webhook.py` strips them on the real
ingress and for the same reason: the caller authenticates the *webhook*, and a
credential that becomes visible in an editor panel is a credential leaked.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7

__all__ = [
    "ARM_WINDOW",
    "CAPTURE_BODY_LIMIT",
    "STRIPPED_HEADERS",
    "arm_capture",
    "capture_url",
    "read_capture",
    "record_delivery",
    "release_capture",
]

#: How long an armed URL listens. See the module docstring for the reasoning.
ARM_WINDOW = timedelta(minutes=15)

#: The most of a delivery we will store. A capture exists to describe a shape,
#: and a shape is legible in the first few kilobytes; a 40MB body pasted into
#: an editor panel is not a schema, it is an outage.
CAPTURE_BODY_LIMIT = 256 * 1024

#: Never stored, never shown — the same set the live ingress drops.
STRIPPED_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization", "x-api-key"})


def capture_url(public_url: str, token: str) -> str:
    """Where a sender should post. A distinct prefix from the live ingress so
    the two can never be confused by eye or by route."""
    return f"{public_url.rstrip('/')}/webhook/test/{token}"


async def arm_capture(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    flow_id: str,
    node_id: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Arm (or re-arm) the capture for one step, and return its row.

    Re-arming mints a **new token**: the old URL stops working the moment the
    author asks for a fresh one, which is what "I pasted that somewhere I
    shouldn't have, give me another" has to mean. It also clears the previous
    payload — see the module docstring.
    """
    moment = now or datetime.now(UTC)
    row = (
        await conn.execute(
            text(
                """
                INSERT INTO webhook_captures
                  (id, workspace_id, flow_id, node_id, token, expires_at, armed_at)
                VALUES (:id, :ws, :flow, :node, :token, :expires, :armed)
                ON CONFLICT (workspace_id, flow_id, node_id) DO UPDATE SET
                  token = EXCLUDED.token,
                  expires_at = EXCLUDED.expires_at,
                  armed_at = EXCLUDED.armed_at,
                  captured_at = NULL,
                  payload = NULL,
                  headers = NULL,
                  content_type = NULL
                RETURNING token, expires_at, armed_at, captured_at, payload
                """
            ),
            {
                "id": str(uuid7()),
                "ws": workspace_id,
                "flow": flow_id,
                "node": node_id,
                "token": str(uuid7()),
                "expires": moment + ARM_WINDOW,
                "armed": moment,
            },
        )
    ).one()
    return dict(row._mapping)


async def read_capture(
    conn: AsyncConnection, *, workspace_id: str, flow_id: str, node_id: str
) -> dict[str, Any] | None:
    """The armed capture for one step, if there is one. Expiry is *reported*,
    not enforced by deletion: "the window closed and nothing arrived" is a
    different sentence from "you never armed this", and the author needs the
    first one."""
    row = (
        await conn.execute(
            text(
                "SELECT token, expires_at, armed_at, captured_at, payload"
                " FROM webhook_captures"
                " WHERE workspace_id = :ws AND flow_id = :flow AND node_id = :node"
            ),
            {"ws": workspace_id, "flow": flow_id, "node": node_id},
        )
    ).first()
    return dict(row._mapping) if row is not None else None


async def release_capture(
    conn: AsyncConnection, *, workspace_id: str, flow_id: str, node_id: str
) -> None:
    """Stop listening, and drop what was caught. The author's "done with this"
    has to actually delete the payload — a Stop button that only stops the
    clock leaves the data sitting there."""
    await conn.execute(
        text(
            "DELETE FROM webhook_captures"
            " WHERE workspace_id = :ws AND flow_id = :flow AND node_id = :node"
        ),
        {"ws": workspace_id, "flow": flow_id, "node": node_id},
    )


def stripped_headers(headers: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in headers.items() if k.lower() not in STRIPPED_HEADERS}


def parse_body(raw: bytes, content_type: str | None) -> Any:
    """A delivery's body as something a schema can be inferred from.

    JSON is the case that matters and the only one that yields fields. Anything
    else is kept as text under a `body` key rather than refused: a sender that
    posts form-encoded data has still proved the URL works, and telling the
    author "we got this, but it is not JSON" beats a silent nothing.
    """
    if len(raw) > CAPTURE_BODY_LIMIT:
        raw = raw[:CAPTURE_BODY_LIMIT]
    text_body = raw.decode("utf-8", errors="replace")
    looks_json = (content_type or "").split(";")[0].strip().lower().endswith("json")
    if looks_json or text_body.lstrip()[:1] in ("{", "["):
        try:
            return json.loads(text_body)
        except ValueError:
            pass
    return {"body": text_body}


async def record_delivery(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    token: str,
    payload: Any,
    headers: dict[str, str],
    content_type: str | None,
    now: datetime | None = None,
) -> bool:
    """Store one delivery against an armed, unexpired capture.

    Returns whether it was stored. **First delivery wins**: `captured_at IS
    NULL` is part of the WHERE, so a sender that retries — and webhook senders
    retry constantly — cannot overwrite the payload the author is already
    looking at. That is the difference between "review this" and "the fields
    changed while I was reading them".
    """
    moment = now or datetime.now(UTC)
    result = await conn.execute(
        text(
            """
            UPDATE webhook_captures
               SET payload = CAST(:payload AS jsonb),
                   headers = CAST(:headers AS jsonb),
                   content_type = :content_type,
                   captured_at = :now
             WHERE workspace_id = :ws
               AND token = :token
               AND captured_at IS NULL
               AND expires_at > :now
            """
        ),
        {
            "ws": workspace_id,
            "token": token,
            "payload": json.dumps(payload),
            "headers": json.dumps(stripped_headers(headers)),
            "content_type": content_type,
            "now": moment,
        },
    )
    return bool(result.rowcount)
