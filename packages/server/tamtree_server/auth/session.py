"""Session auth for the `/api` studio surface —….

- Argon2id (memory 64 MiB, iterations 3, parallelism 4, salt 16 B,
  hash 32 B); passwords < 10 or > 1024 chars are `validation_error`; an
  outdated-parameter hash is re-hashed on successful login.
- sliding-window throttle per (email, ip): 10 failures / 15 min →
  `429 rate_limited` for 15 min. Unknown email and wrong password return the
  identical body and both run one Argon2id verification (dummy hash) so
  timing is uniform. The window lives in process memory — the spec allows
  Redis, and loss here is benign (never system-of-record).
- `tamtree_session` JWT: `alg` pinned to HS256, claims
  `{sub, ws, role, tv}`, 24 h; `tv` is checked against `users.token_version`
  on every request (single-column revocation). Cookie `HttpOnly; SameSite=Lax;
  Path=/` (+ `Secure` in prod). Prod boot refuses a missing/short secret.
- enforced in `app.py`: state-changing `/api/*` requests require
  `X-Tamtree-Client: studio`; CORS is locked to `TAMTREE_PUBLIC_URL`; `/v1`
  never reads cookies.

`SessionAuthProvider` / `SessionWorkspaceResolver` implement the hooks
and replace the core `NullAuthProvider` / `DefaultWorkspaceResolver`
registrations at boot (last registration wins).
"""

import asyncio
import hashlib
import hmac
import logging
import secrets
import time
import uuid
import weakref
from collections import deque
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import ObjectStore
from tamtree_kernel.hooks import AuthorizationPolicy, Grants, WorkspaceContext
from tamtree_kernel.ids import uuid7

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.profile import PROFILE_COLUMNS, ProfileFields, profile_from_row
from tamtree_server.db.tenant import set_app_setting, set_tenant
from tamtree_server.platform.ratelimit import KeyLimits
from tamtree_server.platform.settings import Settings
from tamtree_server.platform.telemetry import record_soft_failure
from tamtree_server.v1.api import ApiError

__all__ = [
    "VISITOR_TTL_S",
    "ApiKeyAuth",
    "AuthDeps",
    "LoginThrottle",
    "SessionAuthProvider",
    "SessionWorkspaceResolver",
    "VisitorClaims",
    "api_key_context",
    "auth_router",
    "generate_api_key",
    "hash_api_key",
    "mint_visitor_token",
    "require_workspace",
    "resolve_jwt_secret",
    "session_context",
    "studio_router",
    "verify_visitor_token",
    "visitor_token_needs_refresh",
]

logger = logging.getLogger("tamtree.auth")

SESSION_COOKIE = "tamtree_session"
# On a secure deployment the session cookie carries
# the `__Host-` prefix, so a page on a subdomain (an App endpoint, a webhook
# origin) cannot set a domain cookie that shadows it. Browsers accept the
# prefix only with `Secure`, `Path=/` and no `Domain`, so plain-http dev keeps
# the old name. A secure deployment read the old name too for one release
# (a pre-release build), so the upgrade logged nobody out; it reads only the prefixed
# name now, as a shadowing domain cookie would carry the old one.
SECURE_SESSION_COOKIE = "__Host-tamtree_session"
SESSION_TTL_S = 24 * 3600
JWT_ALG = "HS256"  # pinned; decode rejects everything else incl. "none"
MIN_PASSWORD_CHARS = 10
MAX_PASSWORD_CHARS = 1024  # hash-DoS guard
THROTTLE_MAX_FAILURES = 10
THROTTLE_WINDOW_S = 15 * 60

# Parameters, exactly.
_HASHER = PasswordHasher(
    time_cost=3, memory_cost=64 * 1024, parallelism=4, hash_len=32, salt_len=16
)
# Verified for unknown emails so their timing matches wrong-password.
_DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(16))

_INVALID_CREDENTIALS = (401, "unauthorized", "Invalid email or password")


# -- API-key auth ----------------------------------------------------

# The `/v1` header surface authenticates with `Authorization: Bearer <token>`
# where the token is `ttk_<workspace_id>_<secret>`. Carrying the workspace in
# the token lets the `api_keys` lookup run under that workspace's RLS scope —
# a key can therefore only ever match a row of its own workspace.
API_KEY_SCHEME = "ttk"
API_KEY_PREFIX_LEN = 8


def hash_api_key(token: str) -> bytes:
    """Digest: SHA-256 of the presented token, compared against the
    stored `api_keys.key_hash` with `hmac.compare_digest`."""
    return hashlib.sha256(token.encode()).digest()


def generate_api_key(workspace_id: str) -> tuple[str, str, bytes]:
    """Mint a key bound to one workspace. Returns the plaintext token (shown
    exactly once at creation), its indexed `prefix`, and the `key_hash` to
    persist."""
    secret = secrets.token_urlsafe(32)
    token = f"{API_KEY_SCHEME}_{workspace_id}_{secret}"
    return token, secret[:API_KEY_PREFIX_LEN], hash_api_key(token)


def _split_prefixed_token(token: str, scheme: str) -> tuple[str, str] | None:
    parts = token.split("_", 2)
    if len(parts) != 3 or parts[0] != scheme:
        return None
    workspace_id, secret = parts[1], parts[2]
    if len(secret) < API_KEY_PREFIX_LEN:
        return None
    try:
        uuid.UUID(workspace_id)  # guard the RLS `::uuid` cast below
    except ValueError:
        return None
    return workspace_id, secret


def _split_api_key(token: str) -> tuple[str, str] | None:
    return _split_prefixed_token(token, API_KEY_SCHEME)


@dataclass(frozen=True)
class ApiKeyAuth:
    """A verified key: the workspace context plus its limit columns (the
    `/v1` gate enforces them through `KeyRateLimiter`)."""

    context: WorkspaceContext
    limits: KeyLimits
    #: The user who minted the key, for audit attribution (`None` before).
    created_by: str | None = None
    #: What the key holds now: its creator's grants narrowed to its scopes
    #: (`key_scopes.key_grants`). Every `/v1` and MCP decision reads this.
    grants: Grants = field(default_factory=lambda: Grants(workspace=frozenset()))
    #: Whether the key *declares* `admin` (refused on `/v1/mcp`).
    declared_admin: bool = False
    #: The policy's `resource_scoped` when the key was resolved.
    resource_scoped: bool = False


async def api_key_context(
    engine: AsyncEngine, token: str, policy: AuthorizationPolicy | None = None
) -> ApiKeyAuth | None:
    """Verification for `/v1`: resolve the workspace from the token,
    look up live keys by `prefix` under that workspace's RLS scope, and match
    on a timing-safe digest comparison. Returns `None` for any malformed,
    unknown, revoked or expired key.

    Tamtree MCP: a key with a recorded creator is narrowed to what that
    person holds *now* (`key_scopes.key_grants`, through `policy`, the role
    table when `None`), looked up on every request — never cached — so a
    demotion or removal takes effect on the next call. A creator with no
    membership here resolves the key to `None`."""
    from tamtree_server.auth.authz import policy_of
    from tamtree_server.auth.key_scopes import key_grants

    policy = policy if policy is not None else policy_of(None)

    parsed = _split_api_key(token)
    if parsed is None:
        return None
    workspace_id, secret = parsed
    expected = hash_api_key(token)
    async with engine.begin() as conn:
        await set_tenant(conn, workspace_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT k.key_hash, k.scopes, k.rate_limit_rpm, k.daily_quota,"
                    " k.max_concurrency, k.created_by, m.role AS creator_role"
                    " FROM api_keys k"
                    " LEFT JOIN workspace_memberships m"
                    " ON m.workspace_id = k.workspace_id AND m.user_id = k.created_by"
                    " WHERE k.prefix = :prefix AND k.revoked_at IS NULL"
                    " AND (k.expires_at IS NULL OR k.expires_at > now())"
                ),
                {"prefix": secret[:API_KEY_PREFIX_LEN]},
            )
        ).all()
    for row in rows:
        if hmac.compare_digest(bytes(row.key_hash), expected):
            if row.created_by is not None and row.creator_role is None:
                return None  # the person who minted it is no longer a member
            await _touch_api_key(engine, workspace_id, expected)
            prefix = secret[:API_KEY_PREFIX_LEN]
            creator_role = str(row.creator_role) if row.creator_role is not None else None
            created_by = str(row.created_by) if row.created_by is not None else None
            declared = [str(scope) for scope in row.scopes]
            grants = await key_grants(policy, workspace_id, created_by, creator_role, declared)
            return ApiKeyAuth(
                context=WorkspaceContext(
                    workspace_id=workspace_id,
                    principal=f"api_key:{prefix}",
                    role=None,
                    # Kept for anything that reads it; decisions read `grants`.
                    scopes=sorted(grants.workspace),
                ),
                limits=KeyLimits(
                    key_ref=f"{workspace_id}:{prefix}",
                    rate_limit_rpm=row.rate_limit_rpm,
                    daily_quota=row.daily_quota,
                    max_concurrency=row.max_concurrency,
                ),
                created_by=created_by,
                grants=grants,
                declared_admin="admin" in declared,
                resource_scoped=policy.resource_scoped,
            )
    return None


async def _touch_api_key(engine: AsyncEngine, workspace_id: str, key_hash: bytes) -> None:
    """`last_used_at`, throttled to once per minute per key.
    Best-effort in its own transaction: only `tamtree_app` holds the
    `api_keys` UPDATE grant, and verification must keep working
    (read-only) under any role."""
    try:
        async with engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            await conn.execute(
                text(
                    "UPDATE api_keys SET last_used_at = now() WHERE key_hash = :key_hash"
                    " AND (last_used_at IS NULL OR last_used_at < now() - interval '60 seconds')"
                ),
                {"key_hash": key_hash},
            )
    except Exception:
        logger.debug("api_keys.last_used_at update skipped", exc_info=True)


# -- Workspace invites (member provisioning) ------------------------------

# Same shape as API keys so redemption can set the RLS context from the token
# itself: `tti_<workspace_id>_<secret>`, stored as a SHA-256 hash only.
INVITE_SCHEME = "tti"
INVITE_DEFAULT_TTL_HOURS = 7 * 24


def generate_invite_token(workspace_id: str) -> tuple[str, bytes]:
    """Mint a single-use invite token bound to one workspace. Returns the
    plaintext (shown exactly once at creation) and the `token_hash` to
    persist."""
    token = f"{INVITE_SCHEME}_{workspace_id}_{secrets.token_urlsafe(32)}"
    return token, hash_api_key(token)


_INVITE_INVALID = (410, "invite_invalid", "This invite is invalid, expired, or already used")


@dataclass
class RedeemedInvite:
    invite_id: str
    workspace_id: str
    role: str


async def _redeem_invite(conn: Any, token: str, email: str) -> RedeemedInvite:
    """Validate + consume an invite inside the caller's transaction. The
    token names the workspace, so this sets the RLS context; the email must
    match the invite (an invite link is not transferable). Raises the
    envelope with a 410 for anything not redeemable."""
    parsed = _split_prefixed_token(token, INVITE_SCHEME)
    if parsed is None:
        raise ApiError(*_INVITE_INVALID)
    workspace_id, _ = parsed
    await set_tenant(conn, workspace_id)
    row = (
        await conn.execute(
            text(
                "UPDATE workspace_invites SET accepted_at = now()"
                " WHERE token_hash = :token_hash AND email = :email"
                " AND accepted_at IS NULL AND revoked_at IS NULL AND expires_at > now()"
                " RETURNING id, role"
            ),
            {"token_hash": hash_api_key(token), "email": email},
        )
    ).first()
    if row is None:
        raise ApiError(*_INVITE_INVALID)
    return RedeemedInvite(invite_id=str(row.id), workspace_id=workspace_id, role=str(row.role))


def _validate_password(password: str) -> None:
    if len(password) < MIN_PASSWORD_CHARS:
        raise ApiError(
            422,
            "validation_error",
            f"password must be at least {MIN_PASSWORD_CHARS} characters",
        )
    if len(password) > MAX_PASSWORD_CHARS:
        raise ApiError(
            422,
            "validation_error",
            f"password must be at most {MAX_PASSWORD_CHARS} characters",
        )


def _verify_password_sync(password_hash: str, password: str) -> bool:
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


# Argon2id at 64 MiB and three passes is a
# deliberate cost, and it was paid on the event loop: while one password was
# checked, no other request, stream or health check on the process moved. Now
# each hash runs in a worker thread, and at most this many at once, so a burst
# waits its turn (holding 64 MiB each only while it runs) instead of stalling
# everything else. One semaphore per event loop: tests run several.
_HASH_CONCURRENCY = 4
_hash_slots: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = (
    weakref.WeakKeyDictionary()
)


def _slots() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    slots = _hash_slots.get(loop)
    if slots is None:
        slots = _hash_slots[loop] = asyncio.Semaphore(_HASH_CONCURRENCY)
    return slots


async def _verify_password(password_hash: str, password: str) -> bool:
    async with _slots():
        return await asyncio.to_thread(_verify_password_sync, password_hash, password)


async def _hash_password(password: str) -> str:
    async with _slots():
        return await asyncio.to_thread(_HASHER.hash, password)


def resolve_jwt_secret(settings: Settings) -> str:
    """Boot rule: prod refuses to start on a missing or short secret;
    dev auto-generates an ephemeral one with a loud warning."""
    secret = settings.jwt_secret
    if secret and len(secret.encode()) >= 32:
        return secret
    if settings.env == "prod":
        raise RuntimeError(
            "TAMTREE_JWT_SECRET must be set to at least 32 bytes in TAMTREE_ENV=prod"
        )
    if secret:
        logger.warning("TAMTREE_JWT_SECRET is shorter than 32 bytes — generating an ephemeral one")
    else:
        logger.warning("TAMTREE_JWT_SECRET is unset — sessions will not survive a restart")
    return secrets.token_urlsafe(48)


# -- widget visitor tokens --------------------------------------

# The `/v1/widgets/{id}` runtime authenticates a browser visitor with an
# HMAC-signed JWT (`vt_<jwt>`) minted by the session endpoint after an origin
# check. The claims bind the token to one widget, one visitor, one workspace,
# and the origin it was minted for; the SSE/message routes re-validate the
# request `Origin` against the `origin` claim on every connect (not only at
# mint). A fresh token is rolled when the presented one is past 50 % TTL, so
# sessions live 7 days without any long-lived static token.
VISITOR_SCHEME = "vt"
VISITOR_TTL_S = 7 * 24 * 3600
VISITOR_ISS = "tamtree"
VISITOR_AUD = "widget"


@dataclass(frozen=True)
class VisitorClaims:
    """A verified `vt_` token: the widget/visitor/workspace it is bound to,
    the origin it was minted for, and its `iat`/`exp` (for the rolling
    refresh)."""

    widget_id: str
    visitor_id: str
    workspace_id: str
    origin: str
    issued_at: int
    expires_at: int


def mint_visitor_token(
    secret: str, *, widget_id: str, visitor_id: str, workspace_id: str, origin: str
) -> str:
    """Visitor JWT: `vt_<HS256 jwt>` with the claim set, TTL 7 d."""
    now = int(time.time())
    claims = {
        "widget_id": widget_id,
        "visitor_id": visitor_id,
        "workspace_id": workspace_id,
        "origin": origin,
        "iss": VISITOR_ISS,
        "aud": VISITOR_AUD,
        "iat": now,
        "exp": now + VISITOR_TTL_S,
    }
    return f"{VISITOR_SCHEME}_{jwt.encode(claims, secret, algorithm=JWT_ALG)}"


def verify_visitor_token(secret: str, token: str) -> VisitorClaims | None:
    """Decode + verify a `vt_` token (signature, `iss`/`aud`, expiry, pinned
    HS256). Returns `None` for any malformed, forged, or expired
    token. Origin is *not* checked here — the route re-validates the request
    `Origin` against `VisitorClaims.origin` on every connect."""
    prefix = f"{VISITOR_SCHEME}_"
    if not token.startswith(prefix):
        return None
    try:
        decoded = jwt.decode(
            token[len(prefix) :],
            secret,
            algorithms=[JWT_ALG],  # pinned
            issuer=VISITOR_ISS,
            audience=VISITOR_AUD,
        )
    except jwt.InvalidTokenError:
        return None
    try:
        return VisitorClaims(
            widget_id=str(decoded["widget_id"]),
            visitor_id=str(decoded["visitor_id"]),
            workspace_id=str(decoded["workspace_id"]),
            origin=str(decoded["origin"]),
            issued_at=int(decoded["iat"]),
            expires_at=int(decoded["exp"]),
        )
    except (KeyError, TypeError, ValueError):
        return None


# `EventSource` cannot set a header, so the stream is opened with a ticket
# in the query string rather than the 7-day `vt_` token — whatever lands in a
# proxy or CDN log is then good for one run's stream, for a minute, once.
STREAM_TICKET_SCHEME = "st"
STREAM_TICKET_AUD = "widget-stream"
STREAM_TICKET_TTL_S = 60


@dataclass(frozen=True)
class StreamTicket:
    visitor: VisitorClaims
    run_id: str
    ticket_id: str


def mint_stream_ticket(secret: str, visitor: VisitorClaims, run_id: str) -> str:
    """`st_<jwt>`: the visitor's bindings plus one run, a nonce, and 60 s."""
    now = int(time.time())
    claims = {
        "widget_id": visitor.widget_id,
        "visitor_id": visitor.visitor_id,
        "workspace_id": visitor.workspace_id,
        "origin": visitor.origin,
        "run_id": run_id,
        "jti": secrets.token_urlsafe(12),
        "iss": VISITOR_ISS,
        "aud": STREAM_TICKET_AUD,
        "iat": now,
        "exp": now + STREAM_TICKET_TTL_S,
    }
    return f"{STREAM_TICKET_SCHEME}_{jwt.encode(claims, secret, algorithm=JWT_ALG)}"


def verify_stream_ticket(secret: str, ticket: str) -> StreamTicket | None:
    """Decode an `st_` ticket (signature, `iss`, the stream audience — so a
    `vt_` token can never pass as one, nor one as a `vt_` — and expiry).
    Single use is the route's job; it needs Redis."""
    prefix = f"{STREAM_TICKET_SCHEME}_"
    if not ticket.startswith(prefix):
        return None
    try:
        decoded = jwt.decode(
            ticket[len(prefix) :],
            secret,
            algorithms=[JWT_ALG],
            issuer=VISITOR_ISS,
            audience=STREAM_TICKET_AUD,
        )
        return StreamTicket(
            visitor=VisitorClaims(
                widget_id=str(decoded["widget_id"]),
                visitor_id=str(decoded["visitor_id"]),
                workspace_id=str(decoded["workspace_id"]),
                origin=str(decoded["origin"]),
                issued_at=int(decoded["iat"]),
                expires_at=int(decoded["exp"]),
            ),
            run_id=str(decoded["run_id"]),
            ticket_id=str(decoded["jti"]),
        )
    except (jwt.InvalidTokenError, KeyError, TypeError, ValueError):
        return None


def visitor_token_needs_refresh(claims: VisitorClaims) -> bool:
    """Rolling refresh: true once the token is past 50 % of its TTL."""
    return int(time.time()) >= claims.issued_at + (claims.expires_at - claims.issued_at) // 2


class LoginThrottle:
    """Sliding window per (email, ip).

    Shared across replicas through Redis once `attach` is called at boot —
    an in-process window alone let N replicas each allow the full budget. The
    in-process window stays as the fallback when Redis is absent or failing
    (fail-open to *this process's* limit, never to no limit at all).

    Also holds the per-IP register window (`register_admitted`), which is
    Redis-only: registration has no in-process budget worth keeping."""

    def __init__(
        self,
        max_failures: int = THROTTLE_MAX_FAILURES,
        window_s: float = THROTTLE_WINDOW_S,
    ) -> None:
        self._max_failures = max_failures
        self._window_s = window_s
        self._failures: dict[tuple[str, str], deque[float]] = {}
        self._ip_attempts: dict[str, deque[float]] = {}  # The local fallback
        self._redis: Any | None = None

    def attach(self, redis: Any) -> None:
        self._redis = redis

    @staticmethod
    def _key(email: str, ip: str) -> str:
        # Hashed: an email address has no business sitting in Redis in clear.
        digest = hashlib.sha256(f"{email.lower()}\x00{ip}".encode()).hexdigest()[:32]
        return f"lt:{digest}"

    def _window(self, email: str, ip: str) -> deque[float]:
        window = self._failures.setdefault((email.lower(), ip), deque())
        cutoff = time.monotonic() - self._window_s
        while window and window[0] < cutoff:
            window.popleft()
        return window

    async def _redis_count(self, key: str, window_s: float, *, add: bool) -> int | None:
        """Events in `key`'s sliding window (after adding one, if asked);
        None when Redis is absent or failing — the caller falls back."""
        if self._redis is None:
            return None
        now = time.time()
        try:
            pipe = self._redis.pipeline()
            pipe.zremrangebyscore(key, 0, now - window_s)
            if add:
                pipe.zadd(key, {f"{now}:{secrets.token_hex(4)}": now})
                pipe.expire(key, int(window_s) + 1)
            pipe.zcard(key)
            results = await pipe.execute()
            return int(results[-1])
        except Exception:
            logger.warning("login throttle: Redis unavailable, using the local window")
            record_soft_failure("limits.login_throttle")
            return None

    async def throttled(self, email: str, ip: str) -> bool:
        count = await self._redis_count(self._key(email, ip), self._window_s, add=False)
        if count is None:
            count = len(self._window(email, ip))
        return count >= self._max_failures

    async def record_failure(self, email: str, ip: str) -> None:
        self._window(email, ip).append(time.monotonic())
        await self._redis_count(self._key(email, ip), self._window_s, add=True)

    async def clear(self, email: str, ip: str) -> None:
        self._failures.pop((email.lower(), ip), None)
        if self._redis is not None:
            try:
                await self._redis.delete(self._key(email, ip))
            except Exception:
                logger.warning("login throttle: Redis unavailable, local window cleared")

    async def login_admitted(self, ip: str, *, per_minute: int) -> bool:
        """Count one login attempt from `ip`, whatever the email; False
        once it is over `per_minute`. Unlike `register_admitted` this does not
        fail open: without Redis it counts in this process."""
        if per_minute <= 0:
            return True
        key = "li:" + hashlib.sha256(ip.encode()).hexdigest()[:32]
        count = await self._redis_count(key, 60, add=True)
        if count is None:
            window = self._ip_attempts.setdefault(ip, deque())
            now = time.monotonic()
            while window and window[0] < now - 60:
                window.popleft()
            window.append(now)
            count = len(window)
        return count <= per_minute

    async def register_admitted(self, ip: str, *, per_hour: int) -> bool:
        """Count one registration from `ip`; False once it is over
        `per_hour`. Admits when the limit is off (0) or Redis is absent or
        failing — the same fail-open as the `/v1` key limiter."""
        if per_hour <= 0:
            return True
        key = "rg:" + hashlib.sha256(ip.encode()).hexdigest()[:32]
        count = await self._redis_count(key, 3600, add=True)
        return count is None or count <= per_hour


@dataclass
class AuthDeps:
    """Composed at boot (lifespan) or injected by tests."""

    db: AsyncEngine
    jwt_secret: str
    secure_cookies: bool = False
    throttle: LoginThrottle = field(default_factory=LoginThrottle)
    # Profile pictures (user-profile). None: uploads answer 503, reads 404.
    object_store: ObjectStore | None = None
    # Seals the second factor's secret (`mfa.py`). None: turning the
    # factor on answers 503; accounts without one sign in as before.
    crypto: EnvelopeCrypto | None = None


def _auth_deps(request: Request) -> AuthDeps:
    deps = getattr(request.app.state, "auth", None)
    if not isinstance(deps, AuthDeps):
        raise ApiError(500, "internal", "auth dependencies are not initialized")
    return deps


AuthDep = Annotated[AuthDeps, Depends(_auth_deps)]


# -- session tokens -----------------------------------------------------------


def _mint_session(deps: AuthDeps, *, user_id: str, ws: str, role: str, tv: int) -> str:
    now = int(time.time())
    claims = {
        "sub": user_id,
        "ws": ws,
        "role": role,
        "tv": tv,
        "iat": now,
        "exp": now + SESSION_TTL_S,
    }
    return jwt.encode(claims, deps.jwt_secret, algorithm=JWT_ALG)


def _decode_session(deps: AuthDeps, token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(token, deps.jwt_secret, algorithms=[JWT_ALG])  # pinned
    except jwt.InvalidTokenError:
        return None


def session_cookie_name(deps: AuthDeps) -> str:
    return SECURE_SESSION_COOKIE if deps.secure_cookies else SESSION_COOKIE


def clear_session_cookie(response: Response, deps: AuthDeps) -> None:
    """Expire the session under every name it may have."""
    response.delete_cookie(SESSION_COOKIE, path="/")
    if deps.secure_cookies:
        response.delete_cookie(SECURE_SESSION_COOKIE, path="/", secure=True, httponly=True)


def _set_session_cookie(response: Response, deps: AuthDeps, token: str) -> None:
    if deps.secure_cookies:
        # An upgraded browser would otherwise send both names.
        response.delete_cookie(SESSION_COOKIE, path="/")
    response.set_cookie(
        session_cookie_name(deps),
        token,
        max_age=SESSION_TTL_S,
        httponly=True,
        samesite="lax",
        path="/",
        secure=deps.secure_cookies,
    )


# -- second-factor pending sign-in (`mfa.py`) ----------------------------------
#
# A correct password for an account with a second factor gets this, not a
# session: a 5-minute token naming the account, which `/api/auth/mfa/verify`
# exchanges for a session with a code. Its `aud` keeps it from ever passing
# as a session (`_decode_session` rejects a token with an audience) and a
# session from passing as it. `tv` ties it to the password step: a password
# change or an owner reset in between ends it.

MFA_PENDING_COOKIE = "tamtree_mfa_pending"
SECURE_MFA_PENDING_COOKIE = "__Host-tamtree_mfa_pending"
MFA_PENDING_TTL_S = 5 * 60
MFA_PENDING_AUD = "mfa-pending"


def _mint_mfa_pending(
    deps: AuthDeps, *, user_id: str, tv: int, invite_token: str | None = None
) -> str:
    """`invite_token`: the invite a provider sign-in carried, so the second
    step still redeems it (the password login page sends it again itself)."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "sub": user_id,
        "tv": tv,
        "aud": MFA_PENDING_AUD,
        "iat": now,
        "exp": now + MFA_PENDING_TTL_S,
    }
    if invite_token:
        claims["inv"] = invite_token
    return jwt.encode(claims, deps.jwt_secret, algorithm=JWT_ALG)


def _decode_mfa_pending(deps: AuthDeps, token: str) -> dict[str, Any] | None:
    try:
        return jwt.decode(
            token,
            deps.jwt_secret,
            algorithms=[JWT_ALG],
            audience=MFA_PENDING_AUD,
            options={"require": ["sub", "tv", "aud", "exp"]},
        )
    except jwt.InvalidTokenError:
        return None


def mfa_pending_cookie_name(deps: AuthDeps) -> str:
    return SECURE_MFA_PENDING_COOKIE if deps.secure_cookies else MFA_PENDING_COOKIE


def set_mfa_pending_cookie(response: Response, deps: AuthDeps, token: str) -> None:
    response.set_cookie(
        mfa_pending_cookie_name(deps),
        token,
        max_age=MFA_PENDING_TTL_S,
        httponly=True,
        samesite="lax",
        path="/",
        secure=deps.secure_cookies,
    )


def clear_mfa_pending_cookie(response: Response, deps: AuthDeps) -> None:
    response.delete_cookie(
        mfa_pending_cookie_name(deps), path="/", secure=deps.secure_cookies, httponly=True
    )


async def session_context(request: Request) -> WorkspaceContext | None:
    """Cookie → verified claims → `tv` check against `users.token_version`
    (single-column revocation) → WorkspaceContext."""
    deps = _auth_deps(request)
    # One name per deployment. The old-name fallback shipped for one
    # release and is gone, so a subdomain-set `tamtree_session` is ignored.
    token = request.cookies.get(session_cookie_name(deps))
    if not token:
        return None
    claims = _decode_session(deps, token)
    if claims is None:
        return None
    async with deps.db.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT token_version FROM users WHERE id = :id"), {"id": claims["sub"]}
            )
        ).one_or_none()
    if row is None or row.token_version != claims["tv"]:
        return None
    return WorkspaceContext(
        workspace_id=claims["ws"],
        principal=f"user:{claims['sub']}",
        role=claims["role"],
        scopes=["*"],
    )


async def require_workspace(request: Request) -> WorkspaceContext:
    """The workspace gate on every `/api` handler: resolves the session or
    raises the 401, and parks the context and its `Authz` on
    `request.state`."""
    context = await session_context(request)
    if context is None:
        raise ApiError(401, "unauthorized", "Sign in required")
    request.state.workspace = context
    # The member's grants, resolved once per request and
    # parked beside the context for the route gate and handlers (`AuthzDep`).
    from tamtree_server.auth.authz import Authz, is_extended, policy_of, resolve_grants

    policy = policy_of(getattr(request.app.state, "registry", None))
    grants = await resolve_grants(
        policy, context.workspace_id, context.principal.removeprefix("user:"), context.role
    )
    request.state.authz = Authz(
        context, grants, policy.resource_scoped, request=request, extended=is_extended(policy)
    )
    return context


WorkspaceDep = Annotated[WorkspaceContext, Depends(require_workspace)]


# -- Hook implementations ----------------------------------------------


class SessionAuthProvider:
    def routers(self) -> list[APIRouter]:
        return [auth_router]

    async def authenticate(self, request: Request) -> WorkspaceContext | None:
        return await session_context(request)


class SessionWorkspaceResolver:
    async def resolve(self, request: Request) -> WorkspaceContext:
        return await require_workspace(request)


# -- routes -------------------------------------------------------------------


class RegisterBody(BaseModel):
    name: str
    email: str
    password: str
    invite_token: str | None = None  # join an existing workspace


class LoginBody(BaseModel):
    email: str
    password: str
    invite_token: str | None = None  # add this account to the inviting workspace


class MfaRequiredOut(BaseModel):
    """A correct password for an account with a second factor: no session
    yet. Send a code to `POST /api/auth/mfa/verify` (`mfa.py`)."""

    mfa_required: Literal[True] = True


class MeCapabilities(BaseModel):
    # Instance-level flags the studio UI reads (e.g. to show/hide the
    # "Create workspace" menu item). Populated on the session-source endpoints
    # (/me, /login, /register); None on the re-mint responses, whose callers
    # refetch /me anyway.
    can_create_workspace: bool
    # user-profile: the current workspace has a mail server, so a verification
    # link can be sent. False on /register (a new workspace has none).
    can_change_email: bool = False


class MeOut(ProfileFields):
    # The profile fields (timezone, avatar, preferences, …) are filled on the
    # session-source endpoints (/me, /login); a new account and the re-mint
    # responses carry the defaults, and the re-mint callers refetch /me.
    id: str
    email: str
    name: str
    workspace_id: str
    workspace_name: str
    #: For display only; the studio decides from `permissions`.
    role: str
    #: Every permission held anywhere in this workspace, sorted (authz).
    permissions: list[str] = Field(default_factory=list)
    #: The policy grants per project: `permissions` may hold only on some.
    resource_scoped: bool = False
    capabilities: MeCapabilities | None = None


async def build_me(
    request: Request,
    *,
    user_id: str,
    email: str,
    name: str,
    workspace_id: str,
    workspace_name: str,
    role: str,
    capabilities: MeCapabilities | None = None,
    profile: ProfileFields | None = None,
) -> MeOut:
    """The one builder of every `MeOut` (`/me`, register, login, switch, invite
    accept, workspace create and leave): each is written into the studio's
    session cache, so none may lack the permission list. Grants are resolved
    for the workspace and role being returned, which after a switch or a
    re-mint is not the request's own."""
    from tamtree_server.auth.authz import Authz, policy_of, resolve_grants

    policy = policy_of(getattr(request.app.state, "registry", None))
    grants = await resolve_grants(policy, workspace_id, user_id, role)
    context = WorkspaceContext(
        workspace_id=workspace_id, principal=f"user:{user_id}", role=role, scopes=[]
    )
    authz = Authz(context, grants, policy.resource_scoped)
    return MeOut(
        id=user_id,
        email=email,
        name=name,
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        role=role,
        permissions=authz.held(),
        resource_scoped=authz.resource_scoped,
        capabilities=capabilities,
        **(profile.model_dump() if profile is not None else {}),
    )


class WorkspaceMembershipOut(BaseModel):
    id: str  # the workspace id
    name: str
    slug: str
    role: str  # the caller's role in that workspace


class WorkspaceMembershipList(BaseModel):
    items: list[WorkspaceMembershipOut]
    current_workspace_id: str


class SwitchWorkspaceBody(BaseModel):
    workspace_id: uuid.UUID  # non-UUID → the standard 422


class InviteTokenBody(BaseModel):
    token: str


class InvitePreview(BaseModel):
    workspace_name: str
    role: str


auth_router = APIRouter(prefix="/api/auth")
# Everything on this router runs inside a resolved workspace context.
studio_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _capabilities(request: Request) -> MeCapabilities:
    """Instance capability flags for the studio UI. Reads the same
    settings the create endpoint gates on (app.state at boot, else env)."""
    settings = getattr(request.app.state, "settings", None) or Settings()
    return MeCapabilities(can_create_workspace=settings.allow_workspace_create)


async def _session_capabilities(
    request: Request, deps: "AuthDeps", workspace_id: str
) -> MeCapabilities:
    """`_capabilities` plus the flags that depend on the current workspace."""
    from tamtree_server.platform.mailer import email_configured

    capabilities = _capabilities(request)
    async with deps.db.begin() as conn:
        capabilities.can_change_email = await email_configured(conn, workspace_id)
    return capabilities


async def _create_workspace(conn: Any, name: str, owner_user_id: str) -> tuple[str, str]:
    """Create a workspace owned by `owner_user_id`, set the RLS context to
    it, and point the owner's landing pointer at it. Returns `(id, slug)`.
    Shared by register (the first workspace) and the signed-in create endpoint —
    the three inserts live here, never duplicated."""
    workspace_id = str(uuid7())
    slug = f"ws-{secrets.token_hex(6)}"
    await conn.execute(
        text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
        {"id": workspace_id, "name": name, "slug": slug},
    )
    await set_tenant(conn, workspace_id)
    await conn.execute(
        text(
            "INSERT INTO workspace_memberships (workspace_id, user_id, role) "
            "VALUES (:ws, :user, 'owner')"
        ),
        {"ws": workspace_id, "user": owner_user_id},
    )
    await conn.execute(
        text("UPDATE users SET last_workspace_id = :ws WHERE id = :id"),
        {"ws": workspace_id, "id": owner_user_id},
    )
    # Audit the birth of the workspace once, here — so the signup path
    # (register) and the signed-in create endpoint record it identically.
    await record_audit(
        conn,
        WorkspaceContext(
            workspace_id=workspace_id, principal=f"user:{owner_user_id}", role="owner", scopes=[]
        ),
        action="workspace.create",
        target_type="workspace",
        target_id=workspace_id,
        metadata={"name": name},
    )
    return workspace_id, slug


async def _redeem_and_join(conn: Any, token: str, user_id: str, email: str) -> RedeemedInvite:
    """Consume an invite for `email`, attach `user_id` to the inviting
    workspace (idempotent — an existing membership keeps its role), and write
    the `invite.accept` row. `_redeem_invite` sets the RLS context.
    Shared by register/login and the signed-in accept endpoint."""
    invite = await _redeem_invite(conn, token, email)
    await conn.execute(
        text(
            "INSERT INTO workspace_memberships (workspace_id, user_id, role) "
            "VALUES (:ws, :user, :role) ON CONFLICT DO NOTHING"
        ),
        {"ws": invite.workspace_id, "user": user_id, "role": invite.role},
    )
    await record_audit(
        conn,
        WorkspaceContext(
            workspace_id=invite.workspace_id,
            principal=f"user:{user_id}",
            role=invite.role,
            scopes=[],
        ),
        action="invite.accept",
        target_type="workspace_invite",
        target_id=invite.invite_id,
        metadata={"email": email, "role": invite.role},
    )
    return invite


# One lock key for "is this the instance's first account", so two
# sign-ups racing on an empty instance cannot both become its first owner.
_FIRST_ACCOUNT_LOCK = 0x7A6D_5EC7


async def _require_first_account(conn: Any) -> None:
    """Without an invite, sign-up is the first-run
    bootstrap and nothing more. Inside the register transaction, under an
    advisory lock, so the check and the INSERT are one step."""
    await conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _FIRST_ACCOUNT_LOCK})
    has_accounts = (await conn.execute(text("SELECT EXISTS (SELECT 1 FROM users)"))).scalar_one()
    if has_accounts:
        raise ApiError(403, "forbidden", "Sign-up on this instance is by invitation only")


@auth_router.post("/register", status_code=201)
async def register(body: RegisterBody, request: Request, response: Response) -> MeOut:
    deps = _auth_deps(request)
    # Before the Argon2id hash — the hash is the amplifier (64 MiB, 3
    # passes), so an over-limit caller must not get one.
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    if not await deps.throttle.register_admitted(
        _client_ip(request), per_hour=settings.register_max_per_ip_per_hour
    ):
        raise ApiError(429, "rate_limited", "Too many sign-ups from this network — try again later")
    if body.invite_token is None and not settings.allow_workspace_create:
        # Without an invite, register creates a workspace — the same act
        # `POST /api/workspaces` refuses when the instance has turned it off.
        # Checked before the INSERT so a refused signup leaves no user behind.
        raise ApiError(403, "forbidden", "Sign-up on this instance is by invitation only")
    _validate_password(body.password)
    password_hash = await _hash_password(body.password)
    role = "owner"
    try:
        async with deps.db.begin() as conn:
            if body.invite_token is None and not settings.allow_open_signup:
                await _require_first_account(conn)
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO users (email, password_hash, display_name) "
                        "VALUES (:email, :hash, :name) RETURNING id, token_version"
                    ),
                    {"email": body.email, "hash": password_hash, "name": body.name},
                )
            ).one()
            if body.invite_token is not None:
                # Invite path: join the inviting workspace instead of
                # creating one (a failed redeem rolls the user INSERT back).
                invite = await _redeem_and_join(conn, body.invite_token, str(row.id), body.email)
                workspace_id, role = invite.workspace_id, invite.role
                workspace_name = (
                    await conn.execute(
                        text("SELECT name FROM workspaces WHERE id = :id"), {"id": workspace_id}
                    )
                ).scalar_one()
                # A new account lands in the workspace it just joined.
                await conn.execute(
                    text("UPDATE users SET last_workspace_id = :ws WHERE id = :id"),
                    {"ws": workspace_id, "id": str(row.id)},
                )
            else:
                workspace_name = f"{body.name}'s workspace"
                workspace_id, _ = await _create_workspace(conn, workspace_name, str(row.id))
    except IntegrityError as error:
        raise ApiError(409, "conflict", "An account with this email already exists") from error
    if body.invite_token is None:  # a new workspace: its starter workflows, once committed
        from tamtree_server.templates.starters import seed_starter_workflows

        await seed_starter_workflows(request, workspace_id, str(row.id))
    token = _mint_session(
        deps, user_id=str(row.id), ws=workspace_id, role=role, tv=row.token_version
    )
    _set_session_cookie(response, deps, token)
    return await build_me(
        request,
        user_id=str(row.id),
        email=body.email,
        name=body.name,
        workspace_id=workspace_id,
        workspace_name=workspace_name,
        role=role,
        capabilities=_capabilities(request),
    )


async def _audit_login_denied(
    deps: AuthDeps, *, user_id: str, email: str, reason: str = "bad_password"
) -> None:
    """One `auth.login` denied row in the account's landing workspace, in its
    own short transaction (the 401 raises right after). Best-effort: the
    uniform credentials error must never turn into a 500 over an audit
    write."""
    try:
        async with deps.db.begin() as conn:
            # 0003 user_own_memberships: membership reads before any
            # workspace context exists are scoped by app.user_id.
            await set_app_setting(conn, "user_id", user_id)
            membership = (
                await conn.execute(
                    text(
                        "SELECT workspace_id, role FROM workspace_memberships"
                        " WHERE user_id = :user ORDER BY created_at LIMIT 1"
                    ),
                    {"user": user_id},
                )
            ).first()
            if membership is None:
                return
            await set_tenant(conn, str(membership.workspace_id))
            await record_audit(
                conn,
                WorkspaceContext(
                    workspace_id=str(membership.workspace_id),
                    principal=f"user:{user_id}",
                    role=str(membership.role),
                    scopes=[],
                ),
                action="auth.login",
                target_type="user",
                target_id=user_id,
                outcome="denied",
                metadata={"email": email, "reason": reason},
            )
    except Exception:
        logger.warning("auth.login denied-audit write failed", exc_info=True)


@auth_router.post("/login")
async def login(body: LoginBody, request: Request, response: Response) -> MeOut | MfaRequiredOut:
    deps = _auth_deps(request)
    ip = _client_ip(request)
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    # Before anything is hashed, and whatever the email.
    if not await deps.throttle.login_admitted(ip, per_minute=settings.login_max_per_ip_per_minute):
        raise ApiError(429, "rate_limited", "Too many sign-in attempts — try again in a minute")
    if await deps.throttle.throttled(body.email, ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts — try again later")

    async with deps.db.connect() as conn:
        user = (
            await conn.execute(
                text(
                    "SELECT id, email, password_hash, display_name, token_version, "
                    f"last_workspace_id, {PROFILE_COLUMNS} FROM users WHERE email = :email"
                ),
                {"email": body.email},
            )
        ).one_or_none()

    # Unknown email and wrong password take the same code path: one Argon2id
    # verification, identical error body (enumeration resistance).
    stored_hash = user.password_hash if user is not None and user.password_hash else _DUMMY_HASH
    if not await _verify_password(stored_hash, body.password) or user is None:
        await deps.throttle.record_failure(body.email, ip)
        if user is not None:
            # A failed login for a *known* account is auditable in
            # the account's landing workspace. Unknown emails have no
            # workspace to attribute the row to (documented gap).
            await _audit_login_denied(deps, user_id=str(user.id), email=str(user.email))
        raise ApiError(*_INVALID_CREDENTIALS)

    # Parameter upgrade, hashed before the transaction opens.
    if _HASHER.check_needs_rehash(user.password_hash):
        rehashed = await _hash_password(body.password)
        async with deps.db.begin() as conn:
            await conn.execute(
                text("UPDATE users SET password_hash = :hash WHERE id = :id"),
                {"hash": rehashed, "id": str(user.id)},
            )
    await deps.throttle.clear(body.email, ip)

    # The password was right; an account with a second
    # factor gets a pending sign-in, and the session waits for the code.
    from tamtree_server.auth.mfa import has_second_factor

    async with deps.db.connect() as conn:
        second_factor = await has_second_factor(conn, str(user.id))
    if second_factor:
        set_mfa_pending_cookie(
            response, deps, _mint_mfa_pending(deps, user_id=str(user.id), tv=user.token_version)
        )
        return MfaRequiredOut()
    return await _complete_login(
        request, response, deps, user_id=str(user.id), invite_token=body.invite_token
    )


async def _complete_login(
    request: Request,
    response: Response,
    deps: AuthDeps,
    *,
    user_id: str,
    invite_token: str | None,
    audit_metadata: dict[str, Any] | None = None,
) -> MeOut:
    """Issue the session for an account that has proven who it is: the
    password, or the password and then a second factor (`mfa.py`). Redeems
    the invite the sign-in carried, lands in a workspace, audits
    `auth.login` and sets the cookie. Every sign-in path ends here,
    so `token_version`, apply the same to each."""
    async with deps.db.begin() as conn:
        user = (
            await conn.execute(
                text(
                    "SELECT id, email, display_name, token_version, "
                    f"last_workspace_id, {PROFILE_COLUMNS} FROM users WHERE id = :id"
                ),
                {"id": user_id},
            )
        ).one()
        if invite_token is not None:
            # An existing account joins the inviting workspace. Redeem
            # sets the RLS context; an existing membership keeps its role.
            invite = await _redeem_and_join(conn, invite_token, str(user.id), str(user.email))
        await set_app_setting(conn, "user_id", str(user.id))
        membership_where = (
            "m.user_id = :user AND m.workspace_id = :ws"
            if invite_token is not None
            else "m.user_id = :user"
        )
        # Landing rule: prefer the workspace this account last used (a NULL
        # `last_workspace_id`, or one it was since removed from, matches no row
        # and falls through to the oldest membership — the ASC tie-break). The
        # invite branch still filters to the inviting workspace, so its landing
        # is unchanged; binding :last_ws there is harmless.
        membership_params: dict[str, str | None] = {
            "user": str(user.id),
            "last_ws": str(user.last_workspace_id) if user.last_workspace_id else None,
        }
        if invite_token is not None:
            membership_params["ws"] = invite.workspace_id
        membership = (
            await conn.execute(
                text(
                    "SELECT m.workspace_id, m.role, w.name AS workspace_name "
                    "FROM workspace_memberships m JOIN workspaces w ON w.id = m.workspace_id "
                    f"WHERE {membership_where} "
                    "ORDER BY (m.workspace_id = CAST(:last_ws AS uuid)) DESC NULLS LAST, "
                    "m.created_at ASC LIMIT 1"
                ),
                membership_params,
            )
        ).one_or_none()
        if membership is not None:
            # Auth.login, atomic with the session issuance path. The
            # plain login tx only carries app.user_id; the audit row needs
            # the landing workspace's RLS context.
            await set_tenant(conn, str(membership.workspace_id))
            await record_audit(
                conn,
                WorkspaceContext(
                    workspace_id=str(membership.workspace_id),
                    principal=f"user:{user.id}",
                    role=str(membership.role),
                    scopes=[],
                ),
                action="auth.login",
                target_type="user",
                target_id=str(user.id),
                metadata={"email": str(user.email), **(audit_metadata or {})},
            )
            # Remember where this login landed for the next one.
            await conn.execute(
                text("UPDATE users SET last_workspace_id = :ws WHERE id = :id"),
                {"ws": str(membership.workspace_id), "id": str(user.id)},
            )
    if membership is None:
        raise ApiError(403, "forbidden", "This account has no workspace")

    token = _mint_session(
        deps,
        user_id=str(user.id),
        ws=str(membership.workspace_id),
        role=str(membership.role),
        tv=user.token_version,
    )
    _set_session_cookie(response, deps, token)
    return await build_me(
        request,
        user_id=str(user.id),
        email=str(user.email),
        name=str(user.display_name or ""),
        workspace_id=str(membership.workspace_id),
        workspace_name=str(membership.workspace_name),
        role=str(membership.role),
        capabilities=await _session_capabilities(request, deps, str(membership.workspace_id)),
        profile=profile_from_row(str(user.id), user),
    )


@auth_router.post("/logout", status_code=204)
async def logout(request: Request, response: Response) -> Response:
    # Auth.logout — best-effort: an anonymous or stale-cookie logout
    # has no session to attribute, and clearing the cookie must never fail
    # (including in apps composed without AuthDeps).
    try:
        context = await session_context(request)
    except ApiError:
        context = None
    if context is not None:
        deps = _auth_deps(request)
        try:
            async with deps.db.begin() as conn:
                await set_tenant(conn, context.workspace_id)
                await record_audit(
                    conn,
                    context,
                    action="auth.logout",
                    target_type="user",
                    target_id=context.principal.removeprefix("user:"),
                )
        except Exception:
            logger.warning("auth.logout audit write failed", exc_info=True)
    clear_session_cookie(response, _auth_deps(request))
    response.status_code = 204
    return response


class PasswordChangeBody(BaseModel):
    current_password: str
    new_password: str


@auth_router.post("/password", status_code=204)
async def change_password(
    body: PasswordChangeBody, request: Request, response: Response, ctx: WorkspaceDep
) -> Response:
    """Password change. Verifying the current password gates the
    change (a hijacked session cannot rotate the credential silently — the
    denied attempt is audited); the `token_version` bump revokes every other
    live session, and this one gets a fresh cookie."""
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    _validate_password(body.new_password)
    async with deps.db.connect() as conn:
        user = (
            await conn.execute(
                text("SELECT email, password_hash FROM users WHERE id = :id"), {"id": user_id}
            )
        ).one()
    ip = _client_ip(request)
    if await deps.throttle.throttled(str(user.email), ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts — try again later")
    if not await _verify_password(str(user.password_hash), body.current_password):
        await deps.throttle.record_failure(str(user.email), ip)
        try:
            async with deps.db.begin() as conn:
                await set_tenant(conn, ctx.workspace_id)
                await record_audit(
                    conn,
                    ctx,
                    action="auth.password_change",
                    target_type="user",
                    target_id=user_id,
                    outcome="denied",
                    metadata={"reason": "bad_current_password"},
                )
        except Exception:
            logger.warning("auth.password_change denied-audit write failed", exc_info=True)
        raise ApiError(403, "forbidden", "Current password is incorrect")
    new_hash = await _hash_password(body.new_password)  # Before the transaction
    async with deps.db.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE users SET password_hash = :hash,"
                    " token_version = token_version + 1"
                    " WHERE id = :id RETURNING token_version"
                ),
                {"hash": new_hash, "id": user_id},
            )
        ).one()
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="auth.password_change",
            target_type="user",
            target_id=user_id,
        )
    await deps.throttle.clear(str(user.email), ip)
    token = _mint_session(
        deps,
        user_id=user_id,
        ws=ctx.workspace_id,
        role=ctx.role or "",
        tv=int(row.token_version),
    )
    _set_session_cookie(response, deps, token)
    response.status_code = 204
    return response


@auth_router.get("/me")
async def me(request: Request, context: WorkspaceDep) -> MeOut:
    deps = _auth_deps(request)
    user_id = context.principal.removeprefix("user:")
    async with deps.db.connect() as conn:
        row = (
            await conn.execute(
                text(
                    f"SELECT u.email, u.display_name, {PROFILE_COLUMNS}, "
                    "w.name AS workspace_name "
                    "FROM users u, workspaces w WHERE u.id = :id AND w.id = :ws"
                ),
                {"id": user_id, "ws": context.workspace_id},
            )
        ).one()
    return await build_me(
        request,
        user_id=user_id,
        email=str(row.email),
        name=str(row.display_name or ""),
        workspace_id=context.workspace_id,
        workspace_name=str(row.workspace_name),
        role=context.role or "",
        capabilities=await _session_capabilities(request, deps, context.workspace_id),
        profile=profile_from_row(user_id, row),
    )


@auth_router.get("/workspaces")
async def list_workspaces(request: Request, context: WorkspaceDep) -> WorkspaceMembershipList:
    """Every workspace this account belongs to, for the sidebar switcher.
    The current-workspace role is irrelevant here (a viewer must still see the
    menu) — membership, resolved pre-context under the 0003 `app.user_id`
    policy, is the gate. Ordered by join time, like the login landing."""
    deps = _auth_deps(request)
    user_id = context.principal.removeprefix("user:")
    async with deps.db.begin() as conn:
        await set_app_setting(conn, "user_id", user_id)
        rows = (
            await conn.execute(
                text(
                    "SELECT m.workspace_id, m.role, w.name, w.slug "
                    "FROM workspace_memberships m JOIN workspaces w ON w.id = m.workspace_id "
                    "WHERE m.user_id = :user ORDER BY m.created_at"
                ),
                {"user": user_id},
            )
        ).all()
    return WorkspaceMembershipList(
        items=[
            WorkspaceMembershipOut(
                id=str(row.workspace_id),
                name=str(row.name),
                slug=str(row.slug),
                role=str(row.role),
            )
            for row in rows
        ],
        current_workspace_id=context.workspace_id,
    )


@auth_router.post("/workspaces/switch")
async def switch_workspace(
    body: SwitchWorkspaceBody, request: Request, response: Response, context: WorkspaceDep
) -> MeOut:
    """Re-mint the session into another of the caller's workspaces
    (one session seam, no second cookie). A switch is not re-authentication: no
    password, no throttle. Non-membership returns the same 404 whether the
    workspace exists or not (enumeration resistance)."""
    deps = _auth_deps(request)
    user_id = context.principal.removeprefix("user:")
    target = str(body.workspace_id)
    async with deps.db.begin() as conn:
        await set_app_setting(conn, "user_id", user_id)
        # One read: the membership (RLS-scoped to the caller) plus the identity
        # columns MeOut needs and the *live* token_version. Re-reading tv here,
        # not trusting the cookie's, lets a concurrent password change or
        # membership removal win over the stale claim. `users` and
        # `workspaces` are grants-only, so the join crosses no RLS boundary.
        membership = (
            await conn.execute(
                text(
                    "SELECT m.role, w.name AS workspace_name, "
                    "u.email, u.display_name, u.token_version "
                    "FROM workspace_memberships m "
                    "JOIN workspaces w ON w.id = m.workspace_id "
                    "JOIN users u ON u.id = m.user_id "
                    "WHERE m.user_id = :user AND m.workspace_id = :target"
                ),
                {"user": user_id, "target": target},
            )
        ).one_or_none()
        if membership is None:
            raise ApiError(404, "not_found", "You are not a member of this workspace")
        await conn.execute(
            text("UPDATE users SET last_workspace_id = :ws WHERE id = :id"),
            {"ws": target, "id": user_id},
        )
        # The audit row lives in the target workspace.
        await set_tenant(conn, target)
        await record_audit(
            conn,
            WorkspaceContext(
                workspace_id=target,
                principal=f"user:{user_id}",
                role=str(membership.role),
                scopes=[],
            ),
            action="auth.workspace_switch",
            target_type="workspace",
            target_id=target,
            metadata={"from": context.workspace_id},
        )
    token = _mint_session(
        deps,
        user_id=user_id,
        ws=target,
        role=str(membership.role),
        tv=int(membership.token_version),
    )
    _set_session_cookie(response, deps, token)
    return await build_me(
        request,
        user_id=user_id,
        email=str(membership.email),
        name=str(membership.display_name or ""),
        workspace_id=target,
        workspace_name=str(membership.workspace_name),
        role=str(membership.role),
    )


@auth_router.post("/invites/preview")
async def preview_invite(
    body: InviteTokenBody, request: Request, context: WorkspaceDep
) -> InvitePreview:
    """What a signed-in user would join by accepting this invite, without
    consuming it. Anything not redeemable for *this* account — wrong email,
    expired, revoked, unknown, malformed — returns the one uniform 410
    (`_INVITE_INVALID`); the response never distinguishes the cases."""
    deps = _auth_deps(request)
    user_id = context.principal.removeprefix("user:")
    parsed = _split_prefixed_token(body.token, INVITE_SCHEME)
    if parsed is None:
        raise ApiError(*_INVITE_INVALID)
    workspace_id, _ = parsed
    async with deps.db.begin() as conn:
        email = (
            (await conn.execute(text("SELECT email FROM users WHERE id = :id"), {"id": user_id}))
            .one()
            .email
        )
        # The token names its workspace, so scope the invites read to it (RLS).
        await set_tenant(conn, workspace_id)
        row = (
            await conn.execute(
                text(
                    "SELECT i.role, w.name AS workspace_name FROM workspace_invites i"
                    " JOIN workspaces w ON w.id = i.workspace_id"
                    " WHERE i.token_hash = :token_hash AND i.email = :email"
                    " AND i.accepted_at IS NULL AND i.revoked_at IS NULL AND i.expires_at > now()"
                ),
                {"token_hash": hash_api_key(body.token), "email": str(email)},
            )
        ).one_or_none()
    if row is None:
        raise ApiError(*_INVITE_INVALID)
    return InvitePreview(workspace_name=str(row.workspace_name), role=str(row.role))


@auth_router.post("/invites/accept")
async def accept_invite(
    body: InviteTokenBody, request: Request, response: Response, context: WorkspaceDep
) -> MeOut:
    """A signed-in user joins the inviting workspace and switches into it
    (phase-1 switch semantics — one re-minted session). Idempotent for an
    account that is already a member: the invite is still consumed and the
    session still switches. Any non-redeemable token is the uniform 410."""
    deps = _auth_deps(request)
    user_id = context.principal.removeprefix("user:")
    async with deps.db.begin() as conn:
        user = (
            await conn.execute(
                text("SELECT email, display_name, token_version FROM users WHERE id = :id"),
                {"id": user_id},
            )
        ).one()
        invite = await _redeem_and_join(conn, body.token, user_id, str(user.email))
        await conn.execute(
            text("UPDATE users SET last_workspace_id = :ws WHERE id = :id"),
            {"ws": invite.workspace_id, "id": user_id},
        )
        # The *actual* membership role, not the invite's: an already-a-member
        # accept keeps its existing role (ON CONFLICT DO NOTHING), so an
        # editor accepting an admin invite stays an editor. `_redeem_invite`
        # already set the RLS context to the joined workspace.
        joined = (
            await conn.execute(
                text(
                    "SELECT m.role, w.name AS workspace_name"
                    " FROM workspace_memberships m JOIN workspaces w ON w.id = m.workspace_id"
                    " WHERE m.workspace_id = :ws AND m.user_id = :user"
                ),
                {"ws": invite.workspace_id, "user": user_id},
            )
        ).one()
    token = _mint_session(
        deps,
        user_id=user_id,
        ws=invite.workspace_id,
        role=str(joined.role),
        tv=int(user.token_version),
    )
    _set_session_cookie(response, deps, token)
    return await build_me(
        request,
        user_id=user_id,
        email=str(user.email),
        name=str(user.display_name or ""),
        workspace_id=invite.workspace_id,
        workspace_name=str(joined.workspace_name),
        role=str(joined.role),
    )


@studio_router.get("/node-types")
async def node_types(request: Request, ctx: WorkspaceDep) -> dict[str, Any]:
    """Manifest catalog for the editor (palette, port handles, param panel).

    Both tiers since: the workspace's declarative nodes arrive as ordinary
    `NodeManifest`s, so the palette lists them and the param panel renders them
    with no new field types — which was the whole point's shared field
    vocabulary. `tier` on each manifest is provenance for the badge, never a
    behavioural branch (the rule).
    """
    from tamtree_server.plugins.declarative import resolve_node_manifests

    registry = getattr(request.app.state, "registry", None)
    if registry is None:
        raise ApiError(500, "internal", "plugin registry is not initialized")
    disabled: set[str] = set()
    v1 = getattr(request.app.state, "v1", None)
    engine = None
    if v1 is not None:
        from tamtree_server.plugins.api import disabled_plugins

        disabled = await disabled_plugins(v1, ctx.workspace_id)
        engine = v1.db
    manifests = await resolve_node_manifests(registry, workspace_id=ctx.workspace_id, engine=engine)
    node_plugins = registry.node_plugins()
    items = [
        manifest.model_dump(mode="json")
        for name, manifest in sorted(manifests.items())
        if node_plugins.get(name) not in disabled
    ]
    return {"items": items}
