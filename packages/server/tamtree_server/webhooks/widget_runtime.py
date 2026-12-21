"""Widget runtime — the public `/v1/widgets/{id}` surface an
embedded chat widget talks to. Unlike the rest of `/v1` (API-key + scopes),
this surface authenticates a browser visitor with an origin check + an
HMAC-signed visitor JWT (`vt_`), so it is exempt from the `/v1`
Bearer gate (`_v1_auth` skips `/v1/widgets/*`; the scope-collection test
exempts it too) and does its own auth here.

Flow: the embed fetches `GET .../config` (public display config), mints a
session with `POST .../session` (origin allowlist → `vt_` token), opens a
conversation with `POST .../conversation`, sends turns with `POST
.../message`, and streams the run over `GET .../stream` (token via query —
`EventSource` cannot set headers). Every authenticated route re-validates the
request `Origin` against the token's `origin` claim. Widget traffic
is an **untrusted channel**: the conversation binds the visitor as an
`end_users` identity, so risky tool calls route through the approval gate and
the crew recalls the visitor's memory across sessions.
"""

import uuid
from dataclasses import replace
from typing import Any
from urllib.parse import unquote

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import text
from tamtree_engine import AttachmentRef, HumanMessage
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.agents.conversation_queue import start_routed_turn
from tamtree_server.auth.session import (
    STREAM_TICKET_TTL_S,
    VISITOR_TTL_S,
    VisitorClaims,
    mint_stream_ticket,
    mint_visitor_token,
    resolve_jwt_secret,
    verify_stream_ticket,
    verify_visitor_token,
    visitor_token_needs_refresh,
)
from tamtree_server.db.tenant import set_app_setting, set_tenant
from tamtree_server.platform.ratelimit import KeyLimits, RateLimited
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.events import run_sse_frames
from tamtree_server.v1.api import (
    MESSAGE_DISPOSITION_DESCRIPTION,
    ApiError,
    MessageAccepted,
    V1Deps,
    _base_deps,
    _publish_human_message,
    cancel_run,
    route_conversation_message,
)
from tamtree_server.workspaces.endusers_api import resolve_end_user

__all__ = ["WIDGET_CHANNEL", "widget_runtime_router"]

widget_runtime_router = APIRouter(prefix="/v1/widgets", tags=["widgets"])

# The `end_user_identities.channel` a widget visitor is resolved under.
WIDGET_CHANNEL = "widget"
# A visitor's most recent thread on a flow, run on every widget open. Named so
# `scripts/perf_check.py` checks the plan of this exact statement.
LATEST_CONVERSATION_SQL = (
    "SELECT id FROM conversations WHERE flow_id = :flow AND end_user_id = :eu"
    " ORDER BY created_at DESC LIMIT 1"
)
# Fallback per-visitor request budget when a widget sets no `rate_limit_rpm`.
DEFAULT_WIDGET_RPM = 60
# Sessions one client IP may mint per widget per minute. A visitor id is
# the visitor's own choice, so a per-visitor budget alone is reset by minting
# a fresh session; this is what stops that.
WIDGET_SESSION_RPM = 10

# Upload allowlist (untrusted channel): only these content
# types may be stored. The harness keys off the same list to pick the model
# input shape — images become multimodal blocks, text is inlined, `pdf` (and
# anything else here) degrades to a named reference for the crew.
WIDGET_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
WIDGET_TEXT_TYPES = frozenset({"text/plain", "text/markdown", "text/csv"})
WIDGET_UPLOAD_TYPES = WIDGET_IMAGE_TYPES | WIDGET_TEXT_TYPES | frozenset({"application/pdf"})


# -- widget lookup + auth ------------------------------------------------------


class _Widget:
    """A widget row loaded via the public (pre-auth) lookup policy."""

    def __init__(self, row: Any) -> None:
        self.id = str(row.id)
        self.workspace_id = str(row.workspace_id)
        self.flow_id = str(row.flow_id)
        self.name = str(row.name)
        self.widget_type = str(row.widget_type)
        self.allowed_origins: list[str] = list(row.allowed_origins or [])
        self.config: dict[str, Any] = dict(row.config or {})
        self.rate_limit_rpm: int | None = row.rate_limit_rpm
        self.is_active = bool(row.is_active)


async def _load_widget(deps: V1Deps, widget_id: str) -> _Widget:
    """Resolve a widget id → its row without any workspace context, via the
    `widget_public_lookup` RLS policy keyed by `app.widget_id` (0040), exactly
    as the webhook ingress resolves a path (0004). 404 for unknown ids."""
    try:
        uuid.UUID(widget_id)  # guard the policy's `::uuid` cast
    except ValueError:
        raise ApiError(404, "not_found", "no such widget") from None
    async with deps.db.begin() as conn:
        await set_app_setting(conn, "widget_id", widget_id)
        row = (
            await conn.execute(
                text(
                    "SELECT id, workspace_id, flow_id, name, widget_type, allowed_origins,"
                    " config, rate_limit_rpm, is_active FROM widgets WHERE id = :id"
                ),
                {"id": widget_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", "no such widget")
    return _Widget(row)


def _origin_allowed(origin: str | None, allowed: list[str]) -> bool:
    """Origin allowlist: an exact scheme+host+port match, or an
    explicit `"*"` wildcard the builder opts into. An empty allowlist denies
    everything (a widget must declare where it may be embedded)."""
    if "*" in allowed:
        return True
    return origin is not None and origin in allowed


def _require_origin(
    widget: _Widget, request: Request, *, allow_missing: bool = False
) -> str | None:
    """Return the request `Origin`, or `None` when it is absent and
    `allow_missing` is set.

    Same-origin `EventSource` (the SSE stream) often omits `Origin`; the
    stream endpoint passes `allow_missing=True` and `_verify_visitor` then
    re-checks the token's signed origin claim against the allowlist instead.
    Session mint and credentialed POSTs keep the default (Origin required).
    """
    origin = request.headers.get("origin")
    if origin is None:
        if allow_missing:
            return None
        raise ApiError(403, "forbidden", "this origin is not allowed to embed this widget")
    if not _origin_allowed(origin, widget.allowed_origins):
        raise ApiError(403, "forbidden", "this origin is not allowed to embed this widget")
    return origin


def _secret(request: Request) -> str:
    """The HMAC key for `vt_` tokens. In a real boot the session auth deps
    already hold the resolved `jwt_secret`, so widget and session tokens share
    one key; otherwise (injected test mode) resolve once from settings and
    cache it on `app.state` so mint and verify agree across requests (a fresh
    `resolve_jwt_secret` in dev mints a *new* random secret each call)."""
    state = request.app.state
    auth = getattr(state, "auth", None)
    if auth is not None:
        return str(auth.jwt_secret)
    cached = getattr(state, "widget_jwt_secret", None)
    if cached is None:
        settings: Settings = getattr(state, "settings", None) or Settings()
        cached = resolve_jwt_secret(settings)
        state.widget_jwt_secret = cached
    return str(cached)


def _verify_visitor(
    request: Request, widget: _Widget, token: str, origin: str | None
) -> VisitorClaims:
    """Verify a `vt_` token: signature/expiry, that it was minted for
    *this* widget, and that the presented `Origin` matches the token's claim
    (re-validated on every connect, not only at mint).

    When `origin` is `None` (same-origin EventSource may omit the header),
    fall back to the signed claim and re-check that claim against the
    allowlist — still, just without a live header to compare.
    """
    claims = verify_visitor_token(_secret(request), token)
    if claims is None or claims.widget_id != widget.id:
        raise ApiError(401, "unauthorized", "invalid or expired widget session token")
    _check_claim_origin(widget, claims, origin)
    return claims


def _check_claim_origin(widget: _Widget, claims: VisitorClaims, origin: str | None) -> None:
    """The origin re-check shared by the `vt_` token and the stream
    ticket (which carries the same claim)."""
    if origin is None:
        if not _origin_allowed(claims.origin or None, widget.allowed_origins):
            raise ApiError(403, "forbidden", "this origin is not allowed to embed this widget")
    elif origin != claims.origin:
        raise ApiError(403, "forbidden", "origin does not match this widget session")


def _deps_for(request: Request, widget: _Widget) -> V1Deps:
    """A workspace-scoped `V1Deps` for the widget's owning workspace (its
    `db`/`temporal`/`events` handles reused; RLS context set per `_tx`)."""
    return replace(_base_deps(request), workspace_id=widget.workspace_id)


async def _count(request: Request, limits: KeyLimits, message: str) -> None:
    """One request against `limits` on the limiter; fails open on Redis
    trouble (and when no limiter is configured)."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    try:
        await limiter.acquire(limits)
    except RateLimited as error:
        detail = {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
        raise ApiError(429, "rate_limited", message, detail=detail) from error


async def _rate_limit(request: Request, widget: _Widget, visitor_id: str) -> None:
    """Per-widget, per-visitor request budget ("per-widget rate
    limits"), and — — the widget's own ceiling across every visitor, so
    minting fresh visitors cannot multiply its budget."""
    await _count(
        request,
        KeyLimits(
            key_ref=f"widget:{widget.id}:{visitor_id}",
            rate_limit_rpm=widget.rate_limit_rpm or DEFAULT_WIDGET_RPM,
        ),
        "too many messages — slow down and retry",
    )
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    await _count(
        request,
        KeyLimits(key_ref=f"widget:{widget.id}:*", rate_limit_rpm=settings.widget_max_rpm),
        "this chat is busy right now — try again in a minute",
    )


# -- schemas ------------------------------------------------------------------


class WidgetConfigOut(BaseModel):
    """The public, secret-free display config the embed renders from."""

    widget_id: str
    name: str
    type: str
    config: dict[str, Any]


class SessionIn(BaseModel):
    # The localStorage visitor id, so a returning visitor keeps one `end_users`
    # identity (and their memory). Absent on a first visit — the server mints
    # one. Client-controlled by nature (anonymous public surface).
    visitor_id: str | None = None


class SessionOut(BaseModel):
    token: str
    visitor_id: str
    expires_in: int


class WidgetConversationIn(BaseModel):
    # Widget "New chat" button (additive): skip the latest-thread reuse below
    # and always open a fresh conversation. Absent/omitted body = unchanged
    # reuse behavior (back-compat with the pre-existing bare POST).
    new: bool = False


class WidgetConversationOut(BaseModel):
    conversation_id: str


class WidgetMessageIn(BaseModel):
    conversation_id: str
    content: str = ""
    # Uploads from `POST .../upload`. Each ref is re-validated
    # against the visitor's own key namespace before it reaches the crew, so a
    # forged/foreign key cannot smuggle in another visitor's file.
    attachments: list[AttachmentRef] = []
    # Chat midturn message: the visitor's idempotency key, as on `/v1`.
    client_message_id: str | None = Field(default=None, min_length=1, max_length=200)


class WidgetMessageOut(BaseModel):
    run_id: str
    # As `/v1`'s `ConversationMessageAccepted` — a message sent while the
    # crew is still answering comes back `queued`, under its own `run_id`.
    message_id: str
    disposition: str = Field(description=MESSAGE_DISPOSITION_DESCRIPTION)
    # A freshly rolled token when the presented one passed 50 % TTL;
    # the client swaps it in for subsequent requests. Null otherwise.
    token: str | None = None


class WidgetCancelIn(BaseModel):
    run_id: str


# -- routes -------------------------------------------------------------------


@widget_runtime_router.get("/{widget_id}/config")
async def get_widget_config(widget_id: str, request: Request) -> WidgetConfigOut:
    """Public display config for the embed. No token (the embed needs it to
    render the launcher), no secrets (none are stored)."""
    widget = await _load_widget(_base_deps(request), widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    return WidgetConfigOut(
        widget_id=widget.id, name=widget.name, type=widget.widget_type, config=widget.config
    )


@widget_runtime_router.post("/{widget_id}/session", status_code=201)
async def create_widget_session(widget_id: str, body: SessionIn, request: Request) -> SessionOut:
    """Session mint: origin allowlist check → a 7-day `vt_` visitor
    JWT bound to (widget, visitor, workspace, origin). 403 for a disallowed
    origin."""
    deps = _base_deps(request)
    widget = await _load_widget(deps, widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    origin = _require_origin(widget, request)
    assert origin is not None  # session mint requires Origin
    client_ip = request.client.host if request.client else "unknown"
    await _count(
        request,
        KeyLimits(
            key_ref=f"widget:{widget.id}:mint:{client_ip}", rate_limit_rpm=WIDGET_SESSION_RPM
        ),
        "too many new chat sessions — try again in a minute",
    )
    visitor_id = body.visitor_id or str(uuid.uuid4())
    token = mint_visitor_token(
        _secret(request),
        widget_id=widget.id,
        visitor_id=visitor_id,
        workspace_id=widget.workspace_id,
        origin=origin,
    )
    return SessionOut(token=token, visitor_id=visitor_id, expires_in=VISITOR_TTL_S)


def _bearer(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "unauthorized", "missing widget session token")
    return token.strip()


@widget_runtime_router.post("/{widget_id}/conversation", status_code=201)
async def open_widget_conversation(
    widget_id: str, request: Request, body: WidgetConversationIn | None = None
) -> WidgetConversationOut:
    """Open (or reuse) the visitor's durable thread on the widget's crew flow.
    The thread binds the visitor as an `end_users` identity → untrusted
    channel + cross-session memory. `body.new` (the widget's
    "New chat" button) skips the reuse and always opens a fresh thread."""
    deps = _base_deps(request)
    widget = await _load_widget(deps, widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    origin = _require_origin(widget, request)
    claims = _verify_visitor(request, widget, _bearer(request), origin)
    scoped = _deps_for(request, widget)
    force_new = body is not None and body.new
    async with scoped.db.begin() as conn:
        await set_tenant(conn, widget.workspace_id)
        flow = (
            await conn.execute(
                text("SELECT flow_type FROM flows WHERE id = :id"), {"id": widget.flow_id}
            )
        ).first()
        if flow is None:
            raise ApiError(404, "not_found", "widget flow not found")
        if flow.flow_type != "crew":
            raise ApiError(409, "conflict", "widget flow must be a crew flow")
        end_user_id = await resolve_end_user(
            conn, widget.workspace_id, channel=WIDGET_CHANNEL, external_id=claims.visitor_id
        )
        # Reuse the visitor's most recent thread on this flow so a reload
        # continues the same conversation; else open a new one. Skipped
        # entirely when the visitor asked for a new one via "New chat".
        if not force_new:
            existing = (
                await conn.execute(
                    text(LATEST_CONVERSATION_SQL),
                    {"flow": widget.flow_id, "eu": end_user_id},
                )
            ).first()
            if existing is not None:
                return WidgetConversationOut(conversation_id=str(existing.id))
        from tamtree_kernel.ids import uuid7

        conversation_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO conversations (id, workspace_id, flow_id, end_user_id)"
                " VALUES (:id, :ws, :flow, :eu)"
            ),
            {
                "id": conversation_id,
                "ws": widget.workspace_id,
                "flow": widget.flow_id,
                "eu": end_user_id,
            },
        )
    return WidgetConversationOut(conversation_id=conversation_id)


def _visitor_key_prefix(widget: _Widget, visitor_id: str) -> str:
    """The object-store namespace one visitor's uploads live under. It encodes
    workspace + widget + visitor, so ownership is provable from the key alone
    (no DB row) — a message can only reference a ref under its own prefix, so
    one visitor can never reference another visitor's (or another widget's)
    file."""
    return f"widgets/{widget.workspace_id}/{widget.id}/{visitor_id}/"


def _max_upload_bytes(request: Request) -> int:
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    return int(settings.widget_max_upload_bytes)


@widget_runtime_router.post("/{widget_id}/upload", status_code=201)
async def upload_widget_file(widget_id: str, request: Request) -> AttachmentRef:
    """Store one chat upload and return its ref. The file rides the
    raw request body (`Content-Type` is its type, `X-Filename` its name); the
    widget lists the returned ref on its next `POST .../message`. Strict
    untrusted-channel handling: origin + visitor-token re-check and the
    per-visitor rate limit, then a content-type allowlist (415), a hard size
    cap (413), and a secret-scan of text uploads (422) — all before a byte is
    stored."""
    deps = _base_deps(request)
    widget = await _load_widget(deps, widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    origin = _require_origin(widget, request)
    claims = _verify_visitor(request, widget, _bearer(request), origin)
    await _rate_limit(request, widget, claims.visitor_id)

    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type not in WIDGET_UPLOAD_TYPES:
        raise ApiError(
            415,
            "unsupported_media_type",
            f"files of type {content_type or 'unknown'} are not allowed",
        )

    cap = _max_upload_bytes(request)
    too_large = f"the file is too large (the limit is {cap} bytes)"
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > cap:
        raise ApiError(413, "payload_too_large", too_large)
    data = await request.body()
    if len(data) > cap:
        raise ApiError(413, "payload_too_large", too_large)
    if not data:
        raise ApiError(422, "validation_error", "the file is empty")

    # Secret-scan text-extractable uploads before anything is stored: a
    # customer must not be able to smuggle a credential into the crew's context
    # via an attachment. Reuses the skill scanner (lazy import — keeps the
    # widget router kernel-smoke-safe, tamtree_ai is not a kernel package).
    if content_type in WIDGET_TEXT_TYPES:
        from tamtree_ai.skills.scan import scan_skill_markdown

        verdict = scan_skill_markdown(data.decode("utf-8", errors="replace"))
        if verdict.status != "clean":
            rules = ", ".join(sorted({f.rule for f in verdict.findings}))
            raise ApiError(
                422,
                "secret_material_found",
                f"the file looks like it contains secrets ({rules}) and was not accepted",
            )

    store = deps.object_store
    if store is None:
        raise ApiError(500, "internal", "file storage is unavailable")
    name = unquote(request.headers.get("x-filename", "") or "").strip() or "upload"
    attachment_id = str(uuid.uuid4())
    key = f"{_visitor_key_prefix(widget, claims.visitor_id)}{attachment_id}"
    await store.put_bytes(key, data)
    return AttachmentRef(
        id=attachment_id, name=name, content_type=content_type, size=len(data), key=key
    )


@widget_runtime_router.post("/{widget_id}/message", status_code=202)
async def post_widget_message(
    widget_id: str, body: WidgetMessageIn, request: Request
) -> WidgetMessageOut:
    """Send a visitor turn: route it into the thread (signal a live crew or
    start one), returning the run id to stream. Rate-limited per visitor;
    rolls a fresh token when the presented one is past half its TTL."""
    deps = _base_deps(request)
    widget = await _load_widget(deps, widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    origin = _require_origin(widget, request)
    claims = _verify_visitor(request, widget, _bearer(request), origin)
    await _rate_limit(request, widget, claims.visitor_id)
    # A message may only reference uploads under this visitor's own key
    # namespace — a forged/foreign ref is rejected before it reaches the crew.
    prefix = _visitor_key_prefix(widget, claims.visitor_id)
    for att in body.attachments:
        if not att.key.startswith(prefix):
            raise ApiError(404, "not_found", "attachment not found")
    scoped = _deps_for(request, widget)
    message = HumanMessage(content=body.content, attachments=body.attachments)
    audit_ctx = WorkspaceContext(
        workspace_id=widget.workspace_id,
        principal=f"widget:{widget.id}",
        role=None,
        scopes=[],
    )
    async with scoped.db.begin() as conn:
        await set_tenant(conn, widget.workspace_id)
        # A visitor may only message a thread they own on this widget's flow.
        owns = (
            await conn.execute(
                text(
                    "SELECT eu.id FROM conversations c"
                    " JOIN end_user_identities eu ON eu.end_user_id = c.end_user_id"
                    " WHERE c.id = :cid AND c.flow_id = :flow"
                    " AND eu.channel = :ch AND eu.external_id = :vid"
                ),
                {
                    "cid": body.conversation_id,
                    "flow": widget.flow_id,
                    "ch": WIDGET_CHANNEL,
                    "vid": claims.visitor_id,
                },
            )
        ).first()
        if owns is None:
            raise ApiError(404, "not_found", "conversation not found")
        routed = await route_conversation_message(
            conn,
            scoped,
            body.conversation_id,
            message,
            audit_ctx,
            surface="widget",
            client_message_id=body.client_message_id,
        )
    await start_routed_turn(scoped.temporal, routed)
    run_id = routed.run_id
    await _publish_human_message(scoped, run_id, message, message_id=routed.message_id)
    refreshed = None
    if visitor_token_needs_refresh(claims):
        refreshed = mint_visitor_token(
            _secret(request),
            widget_id=widget.id,
            visitor_id=claims.visitor_id,
            workspace_id=widget.workspace_id,
            origin=origin or claims.origin,
        )
    return WidgetMessageOut(
        run_id=run_id,
        message_id=routed.message_id,
        disposition=routed.disposition,
        token=refreshed,
    )


@widget_runtime_router.post("/{widget_id}/cancel", status_code=202)
async def cancel_widget_run(
    widget_id: str, body: WidgetCancelIn, request: Request
) -> MessageAccepted:
    """The visitor's own "stop" button: withdraw *their own* request, for any
    parked state (`input` or `approval`), not only a pending approval gate.
    Wraps `cancel_run` (v1.py) with the same auth + ownership shape as
    `post_widget_message`/`stream_widget_run` — a visitor may only cancel a
    run on a thread they own on this widget's flow, and a run they do not own
    404s rather than 403s (a 403 would confirm the run exists at all)."""
    deps = _base_deps(request)
    widget = await _load_widget(deps, widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    origin = _require_origin(widget, request)
    claims = _verify_visitor(request, widget, _bearer(request), origin)
    scoped = _deps_for(request, widget)
    from tamtree_engine import TERMINAL_STATUSES

    async with scoped.db.begin() as conn:
        await set_tenant(conn, widget.workspace_id)
        # A visitor may only cancel a run on a thread they own on this
        # widget's flow — same ownership join `stream_widget_run` uses.
        row = (
            await conn.execute(
                text(
                    "SELECT r.status FROM runs r"
                    " JOIN conversations c ON c.id = r.conversation_id"
                    " JOIN end_user_identities eu ON eu.end_user_id = c.end_user_id"
                    " WHERE r.id = :rid AND c.flow_id = :flow"
                    " AND eu.channel = :ch AND eu.external_id = :vid"
                ),
                {
                    "rid": body.run_id,
                    "flow": widget.flow_id,
                    "ch": WIDGET_CHANNEL,
                    "vid": claims.visitor_id,
                },
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"run {body.run_id} not found")
        # A run that already finished (e.g. the answer landed just as the
        # visitor hit "stop") is a no-op success from the visitor's side, not
        # an error — unlike the studio operator surface, there is nothing
        # useful to tell an anonymous visitor about a race they cannot see.
        if str(row.status) in TERMINAL_STATUSES:
            return MessageAccepted(run_id=body.run_id)

    audit_ctx = WorkspaceContext(
        workspace_id=widget.workspace_id,
        principal=f"widget:{widget.id}",
        role=None,
        scopes=[],
    )
    return await cancel_run(body.run_id, scoped, audit_ctx)


@widget_runtime_router.get("/{widget_id}/stream", response_class=StreamingResponse)
async def stream_widget_run(widget_id: str, request: Request) -> Response:
    """Run lifecycle SSE for the widget. The token arrives via `?token=`
    (`EventSource` cannot set headers). When the browser sends `Origin` it is
    re-validated against the token claim; same-origin EventSource often omits
    it, in which case the signed claim is checked against the allowlist
    instead. `?run_id=` selects the run; `Last-Event-ID`/`?after=`
    replays; `?tokens=false` drops live deltas."""
    deps = _base_deps(request)
    widget = await _load_widget(deps, widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    # allow_missing: same-origin EventSource (dev Vite proxy / prod same-host)
    # often omits Origin — see `_require_origin` / `_verify_visitor`.
    origin = _require_origin(widget, request, allow_missing=True)
    run_id = request.query_params.get("run_id")
    if not run_id:
        raise ApiError(422, "validation_error", "run_id is required")
    ticket = request.query_params.get("ticket")
    if ticket is not None:
        claims = await _redeem_stream_ticket(request, widget, ticket, origin, run_id)
    else:
        # Older bundles still send the `vt_` token itself; accepted while a
        # cached old `widget.js` can still be out there.
        claims = _verify_visitor(request, widget, request.query_params.get("token", ""), origin)
    scoped = _deps_for(request, widget)
    if scoped.events is None:
        raise ApiError(500, "internal", "event stream is unavailable")
    status = await _visitor_run_status(scoped, widget, claims.visitor_id, run_id)
    if status is None:
        raise ApiError(404, "not_found", f"run {run_id} not found")
    from tamtree_engine import TERMINAL_STATUSES

    last_event_id = request.headers.get("Last-Event-ID") or request.query_params.get("after")
    include_tokens = request.query_params.get("tokens", "true").lower() != "false"
    return StreamingResponse(
        run_sse_frames(
            scoped.events,
            run_id,
            last_event_id=last_event_id,
            terminal_at_connect=status in TERMINAL_STATUSES,
            include_tokens=include_tokens,
        ),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def _visitor_run_status(
    scoped: V1Deps, widget: _Widget, visitor_id: str, run_id: str
) -> str | None:
    """The run's status if it belongs to a thread this visitor owns, else None.
    Workspace-scoped + visitor-scoped, so one widget's visitor can never reach
    another's run."""
    async with scoped.db.begin() as conn:
        await set_tenant(conn, widget.workspace_id)
        row = (
            await conn.execute(
                text(
                    "SELECT r.status FROM runs r"
                    " JOIN conversations c ON c.id = r.conversation_id"
                    " JOIN end_user_identities eu ON eu.end_user_id = c.end_user_id"
                    " WHERE r.id = :rid AND c.flow_id = :flow"
                    " AND eu.channel = :ch AND eu.external_id = :vid"
                ),
                {
                    "rid": run_id,
                    "flow": widget.flow_id,
                    "ch": WIDGET_CHANNEL,
                    "vid": visitor_id,
                },
            )
        ).first()
    return None if row is None else str(row.status)


async def _redeem_stream_ticket(
    request: Request, widget: _Widget, ticket: str, origin: str | None, run_id: str
) -> VisitorClaims:
    """A valid, unexpired, unused ticket for *this* widget and *this* run."""
    redeemed = verify_stream_ticket(_secret(request), ticket)
    if redeemed is None or redeemed.visitor.widget_id != widget.id or redeemed.run_id != run_id:
        raise ApiError(401, "unauthorized", "invalid or expired stream ticket")
    _check_claim_origin(widget, redeemed.visitor, origin)
    limiter = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None and not await limiter.claim_once(
        f"st:{redeemed.ticket_id}", ttl_s=STREAM_TICKET_TTL_S * 2
    ):
        raise ApiError(401, "unauthorized", "this stream ticket was already used")
    return redeemed.visitor


class StreamTicketIn(BaseModel):
    run_id: str = Field(min_length=1)


class StreamTicketOut(BaseModel):
    ticket: str
    expires_in: int


@widget_runtime_router.post("/{widget_id}/stream-ticket", status_code=201)
async def mint_widget_stream_ticket(
    widget_id: str, body: StreamTicketIn, request: Request
) -> StreamTicketOut:
    """Trade the `vt_` bearer (a header, so never logged) for a one-use,
    60-second ticket to open one run's stream. Checks exactly what the stream
    route checks, so a ticket is never minted for a run the visitor can't read."""
    deps = _base_deps(request)
    widget = await _load_widget(deps, widget_id)
    if not widget.is_active:
        raise ApiError(404, "not_found", "no such widget")
    origin = _require_origin(widget, request)
    claims = _verify_visitor(request, widget, _bearer(request), origin)
    if (
        await _visitor_run_status(
            _deps_for(request, widget), widget, claims.visitor_id, body.run_id
        )
        is None
    ):
        raise ApiError(404, "not_found", f"run {body.run_id} not found")
    return StreamTicketOut(
        ticket=mint_stream_ticket(_secret(request), claims, body.run_id),
        expires_in=STREAM_TICKET_TTL_S,
    )
