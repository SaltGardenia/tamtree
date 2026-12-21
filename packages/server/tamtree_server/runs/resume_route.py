"""Step suspension: `POST /webhook/resume/{token}`.

A suspended step waits for someone outside Tamtree to call its resume URL — a
Cloud Function reporting that its long job finished, a person clicking an
approval link. This route is that URL. It stores the callback, spends the
token, and signals the waiting workflow, which then finishes the step in an
ordinary activity (`finish_node`).

It is served by the webhook role, the one public unauthenticated ingress, and
not under `/v1`: that prefix is API-key authenticated and rate-limited per key,
and a function calling back has no key. **The token is the credential** — 256
random bits, looked up only by its sha256 under the `app.resume_token_hash`
escape hatch (migration 1790560000), so exactly one row is ever readable here.

The order matters, and each step is chosen so a sender's retry does the right
thing:

1. **Size** — the body is read with a cap (`TAMTREE_RESUME_MAX_BYTES`), 413 over.
2. **Lookup** — by hash; 404 when unknown.
3. **State** — 410 when revoked, expired or past `expires_at`. A token already
   spent by a delivery with the same `webhook-id` is a sender retrying after a
   lost response: the signal is **sent again** (the workflow keys on the token,
   so a second one is a no-op) and the answer is 200 `duplicate` (review).
4. **Signature** — required when the token's connection says so; a present
   signature is always checked. A 401 leaves the token unspent, so a correctly
   signed retry still works.
5. **Store, then spend** — the body goes to the object store first, then one
   conditional UPDATE spends the token; losing that race to a concurrent
   delivery is answered as step 3 would.
6. **Signal** — to the row's `workflow_id`, recorded at prepare (review). A
   closed workflow is 410 (and the row `expired`); Temporal unreachable is 503,
   with the row left `spent` so the sender's retry takes the duplicate path.
7. **202** — accepted, not finished: the step has not run yet.

404 and 410 carry fixed sentences, so the answer never says whether a token
exists for somebody else.
"""

import logging
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import PipelineWorkflow
from tamtree_engine.models import ResumeSignal
from tamtree_engine.suspension import resume_event_key, resume_event_to_doc
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_plugin_sdk.standard_webhooks import WebhookVerificationError, verify
from tamtree_plugin_sdk.suspension import ResumeEvent
from temporalio.service import RPCError, RPCStatusCode

from tamtree_server.audit.writer import record_audit
from tamtree_server.db.tenant import set_app_setting, set_tenant
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import IngressDepsDep, V1Deps
from tamtree_server.platform.ratelimit import KeyLimits, RateLimited
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.resume_tokens import token_hash

__all__ = ["RESUME_RATE_PER_MIN", "resume_router"]

logger = logging.getLogger(__name__)

resume_router = APIRouter()

# Per token: a real sender calls once, and retries a handful of times at most.
RESUME_RATE_PER_MIN = 10

# The only request headers a node's `resume` ever sees (`ResumeEvent`).
_KEPT_HEADER_PREFIXES = ("webhook-", "content-")

_UNKNOWN = "This resume URL is not known."
_GONE = "This resume URL has already been used or has expired."
_TOO_MANY = "Too many callbacks. Slow down and retry."
_UNAVAILABLE = (
    "The callback could not be accepted right now. Retry it with the same webhook-id header."
)


class _Token:
    """The one row the hash made readable, as this route needs it."""

    def __init__(self, row: Any) -> None:
        self.id = str(row.id)
        self.workspace_id = str(row.workspace_id)
        self.run_id = str(row.run_id)
        self.workflow_id = str(row.workflow_id)
        self.status = str(row.status)
        self.expires_at: datetime = row.expires_at
        self.spent_webhook_id: str | None = row.spent_webhook_id
        self.event_ref: str | None = row.event_ref
        self.connection_id = None if row.connection_id is None else str(row.connection_id)


@resume_router.post("/webhook/resume/{token}")
async def resume_suspended_step(token: str, request: Request, deps: IngressDepsDep) -> Response:
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    if deps.temporal is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    settings = Settings()
    digest = token_hash(token).hex()
    await _check_rate(request, digest, ip_rate_per_min=settings.resume_ip_rate_per_min)
    body = await _read_capped(request, settings.resume_max_bytes)

    found = await _lookup(deps, digest)
    if found is None:
        logger.info("resume refused: unknown token hash=%s", digest[:12])
        raise ApiError(404, "not_found", _UNKNOWN)
    webhook_id = request.headers.get("webhook-id") or None
    early = await _answer_used(deps, digest, found, webhook_id)
    if early is not None:
        return early

    verified = await _check_signature(deps, found, request, body)
    received_at = datetime.now(UTC)
    event = ResumeEvent(
        body=body,
        content_type=request.headers.get("content-type"),
        headers={
            name.lower(): value
            for name, value in request.headers.items()
            if name.lower().startswith(_KEPT_HEADER_PREFIXES)
        },
        signature_verified=verified,
        received_at=received_at,
    )
    event_ref = resume_event_key(found.workspace_id, found.run_id, found.id)
    await deps.object_store.put_json(event_ref, resume_event_to_doc(event))

    if not await _spend(deps, digest, webhook_id=webhook_id, event_ref=event_ref):
        # A concurrent delivery spent it first. Answer exactly as if this one
        # had arrived second, which it did.
        again = await _lookup(deps, digest)
        answer = None if again is None else await _answer_used(deps, digest, again, webhook_id)
        if answer is not None:
            return answer
        raise ApiError(410, "gone", _GONE)

    await _signal(deps, digest, found, event_ref)
    await _audit(deps, found, "accepted", verified=verified)
    return JSONResponse({"ok": True}, status_code=202)


async def _answer_used(
    deps: V1Deps, digest: str, found: _Token, webhook_id: str | None
) -> Response | None:
    """Step 3: the answer for a token that can no longer be spent, or None
    when it still can."""
    if found.status in ("expired", "revoked") or found.expires_at <= datetime.now(UTC):
        await _audit(deps, found, "rejected", reason=found.status)
        raise ApiError(410, "gone", _GONE)
    if found.status != "spent":
        return None
    if webhook_id is not None and webhook_id == found.spent_webhook_id and found.event_ref:
        # The sender is retrying after losing our answer. The signal may be
        # the part that never landed (a 503 last time), so send it again.
        await _signal(deps, digest, found, found.event_ref)
        await _audit(deps, found, "duplicate")
        return JSONResponse({"ok": True, "duplicate": True}, status_code=200)
    await _audit(deps, found, "rejected", reason="spent")
    raise ApiError(410, "gone", _GONE)


async def _check_rate(request: Request, digest: str, *, ip_rate_per_min: int) -> None:
    """Per client address, then per token hash. Fails open, like every use of
    the limiter. The token is 256 bits, so the per-token limit bounds a
    noisy sender, not a guesser; the per-address one bounds a flood of made-up
    tokens, each of which would otherwise cost a lookup."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    limits = [KeyLimits(key_ref=f"resume:{digest[:32]}", rate_limit_rpm=RESUME_RATE_PER_MIN)]
    if ip_rate_per_min:
        address = request.client.host if request.client else "unknown"
        limits.insert(0, KeyLimits(key_ref=f"resume-ip:{address}", rate_limit_rpm=ip_rate_per_min))
    for limit in limits:
        try:
            await limiter.acquire(limit)
        except RateLimited as error:
            detail = (
                {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
            )
            # The limiter's own sentence speaks of an API key, which a callback
            # does not have.
            raise ApiError(429, error.code, _TOO_MANY, detail=detail) from error


async def _read_capped(request: Request, cap: int) -> bytes:
    """Read the body without ever holding more than `cap` + one chunk."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > cap:
        raise _too_large(cap)
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > cap:
            raise _too_large(cap)
        chunks.append(chunk)
    return b"".join(chunks)


def _too_large(cap: int) -> ApiError:
    return ApiError(
        413,
        "payload_too_large",
        f"The callback is larger than {cap} bytes. Put large results in the object store"
        " and send a reference instead.",
    )


async def _by_hash(conn: AsyncConnection, digest: str) -> None:
    await set_app_setting(conn, "resume_token_hash", digest)


async def _lookup(deps: V1Deps, digest: str) -> _Token | None:
    async with deps.db.begin() as conn:
        await _by_hash(conn, digest)
        row = (
            await conn.execute(
                text(
                    "SELECT id, workspace_id, run_id, workflow_id, status, expires_at,"
                    " spent_webhook_id, event_ref, connection_id FROM resume_tokens"
                    " WHERE token_hash = decode(:h, 'hex')"
                ),
                {"h": digest},
            )
        ).first()
    return None if row is None else _Token(row)


async def _spend(deps: V1Deps, digest: str, *, webhook_id: str | None, event_ref: str) -> bool:
    async with deps.db.begin() as conn:
        await _by_hash(conn, digest)
        spent = await conn.execute(
            text(
                "UPDATE resume_tokens SET status = 'spent', spent_at = now(),"
                " spent_webhook_id = :wid, event_ref = :ref"
                " WHERE token_hash = decode(:h, 'hex')"
                " AND status IN ('prepared', 'suspended') AND expires_at > now()"
            ),
            {"wid": webhook_id, "ref": event_ref, "h": digest},
        )
    return bool(spent.rowcount)


async def _expire(deps: V1Deps, digest: str) -> None:
    async with deps.db.begin() as conn:
        await _by_hash(conn, digest)
        await conn.execute(
            text(
                "UPDATE resume_tokens SET status = 'expired'"
                " WHERE token_hash = decode(:h, 'hex') AND status = 'spent'"
            ),
            {"h": digest},
        )


async def _signal(deps: V1Deps, digest: str, found: _Token, event_ref: str) -> None:
    assert deps.temporal is not None
    try:
        await deps.temporal.get_workflow_handle(found.workflow_id).signal(
            PipelineWorkflow.resume_step,
            ResumeSignal(token_id=found.id, event_ref=event_ref),
        )
    except RPCError as error:
        if error.status == RPCStatusCode.NOT_FOUND:
            # The run ended (finished, failed, cancelled) while this was in
            # flight. Nothing will ever resume the step, so the token is dead.
            await _expire(deps, digest)
            await _audit(deps, found, "rejected", reason="run_closed")
            raise ApiError(410, "gone", _GONE) from error
        logger.warning("resume signal failed token=%s status=%s", found.id, error.status)
        raise ApiError(503, "unavailable", _UNAVAILABLE) from error


async def _check_signature(deps: V1Deps, found: _Token, request: Request, body: bytes) -> bool:
    """Step 4. Returns whether a signature was present and valid; raises
    401 when one is required and missing, or present and wrong — a wrong
    signature is never silently ignored."""
    secret, required = await _signing_policy(deps, found)
    present = "webhook-signature" in request.headers
    if not present:
        if required:
            await _audit(deps, found, "rejected", reason="unsigned")
            raise ApiError(401, "unauthorized", "This callback must be signed.")
        return False
    if secret is None:
        # Signed, but there is nothing to check it against. Not verified —
        # and not refused, because the sender did nothing wrong.
        return False
    try:
        verify(secret, dict(request.headers), body)
    except WebhookVerificationError as error:
        await _audit(deps, found, "rejected", reason="bad_signature")
        raise ApiError(401, "unauthorized", "The callback's signature does not verify.") from error
    return True


async def _signing_policy(deps: V1Deps, found: _Token) -> tuple[str | None, bool]:
    """The token's connection's `signing_secret`, and whether it requires
    signed callbacks: yes whenever a secret is set, unless
    `require_signed_callbacks` says no. No connection, no policy."""
    if found.connection_id is None or deps.crypto is None:
        return None, False
    from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider

    try:
        fields = await EnvelopeEncryptionProvider(deps.db, deps.crypto).get(
            found.workspace_id, found.connection_id, run_id=found.run_id
        )
    except KeyError:
        # The connection was deleted while the step waited. A deleted
        # connection cannot vouch for anything, so a callback that needed it
        # cannot be accepted.
        await _audit(deps, found, "rejected", reason="connection_gone")
        raise ApiError(410, "gone", _GONE) from None
    secret = (fields.get("signing_secret") or "").strip() or None
    # On by default whenever there is a secret to sign with; only an
    # explicit no turns it off.
    opted_out = str(fields.get("require_signed_callbacks") or "").strip().lower() in (
        "no",
        "false",
        "0",
        "off",
    )
    return secret, secret is not None and not opted_out


async def _audit(deps: V1Deps, found: _Token, result: str, **extra: Any) -> None:
    """`run.resume`: accepted, duplicate or rejected, with the token id
    and never the token. Best effort — an audit hiccup must not turn an
    accepted callback into a failure the sender retries."""
    try:
        async with deps.db.begin() as conn:
            await set_tenant(conn, found.workspace_id)
            await record_audit(
                conn,
                WorkspaceContext(
                    workspace_id=found.workspace_id,
                    principal=f"resume:{found.id}",
                    role=None,
                    scopes=[],
                ),
                action="run.resume",
                target_type="run",
                target_id=found.run_id,
                outcome="success" if result in ("accepted", "duplicate") else "denied",
                metadata={"token_id": found.id, "result": result, **extra},
            )
    except Exception:
        logger.warning("run.resume audit write failed token=%s", found.id, exc_info=True)
