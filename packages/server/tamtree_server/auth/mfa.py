"""The authenticator-app second factor.

- **TOTP** per RFC 6238 from the standard library: HMAC-SHA1, 30-second steps,
  6 digits, one step of drift either way. `user_mfa.last_used_step` is the
  newest step a code was accepted for; a code for that step or an older one is
  refused, so a code cannot be replayed, and the update that records it is
  conditional so two requests racing with the same code cannot both pass.
- **The secret** is sealed with the instance root key, bound to the user id
  (`crypto.account_secret_aad`): a user spans workspaces, so there is no
  workspace key to put it under. `tamtree keys rotate-root` re-seals it.
- **Recovery codes:** ten, shown once at enrolment, each usable once, hashed
  with Argon2id. Each carries about 50 random bits, so they use lighter
  Argon2id parameters than passwords (the OWASP minimum); checking a code may
  try every unused hash, and the password parameters would make that a
  second of CPU per attempt.
- **Login:** a correct password for an account with the factor on returns
  `{"mfa_required": true}` and a 5-minute signed pending cookie (`auth.py`),
  not a session. `POST /api/auth/mfa/verify` takes a code or a recovery code
  and issues the session through the same path a password login uses.
- **Throttle:** the second step and every code check share one window
  per account (`mfa:<user id>`, whatever the address), so guessing codes from
  many addresses does not multiply the budget.
- **Owner reset** is `POST /api/workspaces/members/{user_id}/mfa/reset`
  (`workspace_api.py`).

`has_second_factor` answers "does this account have a second factor" for any
caller that needs to know, an extension included.
"""

import asyncio
import base64
import hashlib
import hmac
import logging
import secrets
import struct
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import APIRouter, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.crypto import EnvelopeCrypto, account_secret_aad
from tamtree_server.auth.session import (
    AuthDeps,
    MeOut,
    WorkspaceDep,
    _audit_login_denied,
    _auth_deps,
    _client_ip,
    _complete_login,
    _decode_mfa_pending,
    _mint_session,
    _set_session_cookie,
    _slots,
    _verify_password,
    clear_mfa_pending_cookie,
    mfa_pending_cookie_name,
)
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.settings import Settings

__all__ = [
    "RECOVERY_CODE_COUNT",
    "TOTP_PERIOD_S",
    "clear_second_factor",
    "has_second_factor",
    "match_totp",
    "mfa_router",
    "otpauth_uri",
    "totp_code",
]

logger = logging.getLogger("tamtree.mfa")

TOTP_PERIOD_S = 30
TOTP_DIGITS = 6
TOTP_DRIFT_STEPS = 1
TOTP_SECRET_BYTES = 20  # 160 bits, the RFC 4226 recommendation for HMAC-SHA1
TOTP_ISSUER = "Tamtree"
RECOVERY_CODE_COUNT = 10
_RECOVERY_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"  # no 0/o, 1/l/i
_RECOVERY_HALF = 5

# OWASP's Argon2id minimum. Enough for a code with ~50 random bits.
_RECOVERY_HASHER = PasswordHasher(
    time_cost=2, memory_cost=19 * 1024, parallelism=1, hash_len=32, salt_len=16
)

_BAD_CODE = (401, "unauthorized", "That code is not right")
_PENDING_EXPIRED = (401, "unauthorized", "Your sign-in timed out. Enter your password again.")


# -- TOTP (RFC 6238) ----------------------------------------------------------


def totp_code(secret: bytes, step: int) -> str:
    """The code for one time step (RFC 4226 dynamic truncation)."""
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**TOTP_DIGITS).zfill(TOTP_DIGITS)


def match_totp(
    secret: bytes, code: str, *, now: float | None = None, last_used_step: int | None = None
) -> int | None:
    """The step `code` is valid for, within one step of `now` and newer than
    `last_used_step`; None when it matches none."""
    candidate = "".join(code.split())
    if len(candidate) != TOTP_DIGITS or not candidate.isdigit():
        return None
    current = int((time.time() if now is None else now) // TOTP_PERIOD_S)
    matched: int | None = None
    # Every window is checked whatever matches, so the time taken does not say which.
    for step in range(current - TOTP_DRIFT_STEPS, current + TOTP_DRIFT_STEPS + 1):
        fresh = last_used_step is None or step > last_used_step
        if hmac.compare_digest(totp_code(secret, step), candidate) and fresh and matched is None:
            matched = step
    return matched


def otpauth_uri(secret: bytes, account: str) -> str:
    """The `otpauth://` URI an authenticator app reads from a QR code."""
    label = quote(f"{TOTP_ISSUER}:{account}", safe="")
    params = urlencode(
        {
            "secret": _base32(secret),
            "issuer": TOTP_ISSUER,
            "algorithm": "SHA1",
            "digits": TOTP_DIGITS,
            "period": TOTP_PERIOD_S,
        }
    )
    return f"otpauth://totp/{label}?{params}"


def _base32(secret: bytes) -> str:
    return base64.b32encode(secret).decode().rstrip("=")


# -- recovery codes -----------------------------------------------------------


def _new_recovery_code() -> str:
    chars = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(2 * _RECOVERY_HALF))
    return f"{chars[:_RECOVERY_HALF]}-{chars[_RECOVERY_HALF:]}"


def _normalise_recovery_code(code: str) -> str:
    return "".join(ch for ch in code.lower() if ch.isalnum())


def _hash_recovery_code(code: str) -> str:
    return _RECOVERY_HASHER.hash(_normalise_recovery_code(code))


def _recovery_code_matches(code_hash: str, code: str) -> bool:
    try:
        return _RECOVERY_HASHER.verify(code_hash, _normalise_recovery_code(code))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def _hash_recovery_codes(codes: list[str]) -> list[str]:
    async with _slots():
        return await asyncio.to_thread(lambda: [_hash_recovery_code(code) for code in codes])


async def _matching_recovery_code(rows: list[Any], code: str) -> str | None:
    """The id of the unused row `code` matches, or None."""
    if not _normalise_recovery_code(code):
        return None
    for row in rows:
        async with _slots():
            matched = await asyncio.to_thread(_recovery_code_matches, str(row.code_hash), code)
        if matched:
            return str(row.id)
    return None


# -- storage ------------------------------------------------------------------


async def has_second_factor(conn: AsyncConnection, user_id: str) -> bool:
    """Whether the account has a confirmed second factor."""
    row = (
        await conn.execute(
            text("SELECT 1 FROM user_mfa WHERE user_id = :id AND enabled_at IS NOT NULL"),
            {"id": user_id},
        )
    ).first()
    return row is not None


def _crypto(deps: AuthDeps) -> EnvelopeCrypto:
    if deps.crypto is None:
        raise ApiError(503, "unavailable", "The second factor is not available on this server")
    return deps.crypto


def _open_secret(deps: AuthDeps, user_id: str, blob: bytes) -> bytes:
    return _crypto(deps).open_account_secret(blob, aad=account_secret_aad("user_mfa", user_id))


def _throttle_key(user_id: str) -> tuple[str, str]:
    # One window per account across addresses (see the module docstring).
    return (f"mfa:{user_id}", "*")


async def _match_code(
    deps: AuthDeps, user_id: str, *, code: str | None, recovery: str | None
) -> tuple[str, int | str] | None:
    """Which of the account's enabled factor a one-time code or a recovery
    code matches: `("totp", step)` or `("recovery_code", row id)`, or None.
    Reads in its own connection and hashes outside any transaction;
    `_consume` then claims the match."""
    async with deps.db.connect() as conn:
        if code:
            row = (
                await conn.execute(
                    text(
                        "SELECT totp_secret_enc, last_used_step FROM user_mfa"
                        " WHERE user_id = :id AND enabled_at IS NOT NULL"
                    ),
                    {"id": user_id},
                )
            ).one_or_none()
            if row is None:
                return None
            secret = _open_secret(deps, user_id, bytes(row.totp_secret_enc))
            step = match_totp(secret, code, last_used_step=row.last_used_step)
            return None if step is None else ("totp", step)
        if not recovery:
            return None
        rows = (
            await conn.execute(
                text(
                    "SELECT id, code_hash FROM user_recovery_codes"
                    " WHERE user_id = :id AND used_at IS NULL ORDER BY created_at, id"
                ),
                {"id": user_id},
            )
        ).all()
    code_id = await _matching_recovery_code(list(rows), recovery)
    return None if code_id is None else ("recovery_code", code_id)


async def _consume(conn: AsyncConnection, user_id: str, match: tuple[str, int | str]) -> bool:
    """Claim a matched code inside the caller's transaction. Conditional, so
    the same code sent twice at once passes once."""
    kind, value = match
    if kind == "totp":
        statement = (
            "UPDATE user_mfa SET last_used_step = :value WHERE user_id = :id"
            " AND enabled_at IS NOT NULL"
            " AND (last_used_step IS NULL OR last_used_step < :value) RETURNING user_id"
        )
    else:
        statement = (
            "UPDATE user_recovery_codes SET used_at = now()"
            " WHERE id = :value AND user_id = :id AND used_at IS NULL RETURNING id"
        )
    claimed = (await conn.execute(text(statement), {"id": user_id, "value": value})).first()
    return claimed is not None


async def clear_second_factor(conn: AsyncConnection, user_id: str) -> bool:
    """Remove the account's factor and recovery codes; True if one was on."""
    removed = (
        await conn.execute(
            text("DELETE FROM user_mfa WHERE user_id = :id RETURNING enabled_at"),
            {"id": user_id},
        )
    ).first()
    await conn.execute(text("DELETE FROM user_recovery_codes WHERE user_id = :id"), {"id": user_id})
    return removed is not None and removed.enabled_at is not None


async def _bump_token_version(conn: AsyncConnection, user_id: str) -> int:
    """Revoke every live session of the account."""
    return int(
        (
            await conn.execute(
                text(
                    "UPDATE users SET token_version = token_version + 1"
                    " WHERE id = :id RETURNING token_version"
                ),
                {"id": user_id},
            )
        ).scalar_one()
    )


# -- routes -------------------------------------------------------------------

mfa_router = APIRouter(prefix="/api/auth/mfa")


class MfaStatusOut(BaseModel):
    enabled: bool
    enabled_at: datetime | None = None
    recovery_codes_left: int = 0


class TotpStartBody(BaseModel):
    #: The account's password. Required when it has one, so a borrowed session
    #: cannot turn on a factor that locks the owner out.
    password: str | None = None


class TotpStartOut(BaseModel):
    #: Base32, for typing into an app by hand.
    secret: str
    #: For the QR code.
    otpauth_uri: str


class TotpConfirmBody(BaseModel):
    code: str


class TotpConfirmOut(BaseModel):
    #: Shown once. Each signs in once in place of a code.
    recovery_codes: list[str]


class MfaDisableBody(BaseModel):
    #: The account's password, or a current code, or a recovery code.
    password: str | None = None
    code: str | None = None
    recovery_code: str | None = None


class MfaVerifyBody(BaseModel):
    code: str | None = None
    recovery_code: str | None = None
    #: The invite the sign-in started with, if any (`LoginBody.invite_token`).
    invite_token: str | None = None


@mfa_router.get("")
async def mfa_status(request: Request, ctx: WorkspaceDep) -> MfaStatusOut:
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    async with deps.db.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT m.enabled_at, (SELECT count(*) FROM user_recovery_codes c"
                    " WHERE c.user_id = m.user_id AND c.used_at IS NULL) AS codes_left"
                    " FROM user_mfa m WHERE m.user_id = :id AND m.enabled_at IS NOT NULL"
                ),
                {"id": user_id},
            )
        ).one_or_none()
    if row is None:
        return MfaStatusOut(enabled=False)
    return MfaStatusOut(
        enabled=True, enabled_at=row.enabled_at, recovery_codes_left=int(row.codes_left)
    )


@mfa_router.post("/totp/start")
async def totp_start(body: TotpStartBody, request: Request, ctx: WorkspaceDep) -> TotpStartOut:
    deps = _auth_deps(request)
    crypto = _crypto(deps)
    user_id = ctx.principal.removeprefix("user:")
    ip = _client_ip(request)
    async with deps.db.connect() as conn:
        user = (
            await conn.execute(
                text("SELECT email, password_hash FROM users WHERE id = :id"), {"id": user_id}
            )
        ).one()
        if await has_second_factor(conn, user_id):
            raise ApiError(409, "conflict", "The second factor is already on")
    if user.password_hash:
        if await deps.throttle.throttled(str(user.email), ip):
            raise ApiError(429, "rate_limited", "Too many failed attempts — try again later")
        if not body.password or not await _verify_password(str(user.password_hash), body.password):
            await deps.throttle.record_failure(str(user.email), ip)
            raise ApiError(403, "forbidden", "Current password is incorrect")
    secret = secrets.token_bytes(TOTP_SECRET_BYTES)
    sealed = crypto.seal_account_secret(secret, aad=account_secret_aad("user_mfa", user_id))
    async with deps.db.begin() as conn:
        # A started, unconfirmed enrolment is replaced; a confirmed one is not.
        written = (
            await conn.execute(
                text(
                    "INSERT INTO user_mfa (user_id, totp_secret_enc) VALUES (:id, :secret)"
                    " ON CONFLICT (user_id) DO UPDATE"
                    " SET totp_secret_enc = EXCLUDED.totp_secret_enc, last_used_step = NULL,"
                    " created_at = now() WHERE user_mfa.enabled_at IS NULL"
                    " RETURNING user_id"
                ),
                {"id": user_id, "secret": sealed},
            )
        ).first()
    if written is None:
        raise ApiError(409, "conflict", "The second factor is already on")
    return TotpStartOut(secret=_base32(secret), otpauth_uri=otpauth_uri(secret, str(user.email)))


@mfa_router.post("/totp/confirm")
async def totp_confirm(
    body: TotpConfirmBody, request: Request, response: Response, ctx: WorkspaceDep
) -> TotpConfirmOut:
    """Turn the factor on with a first code from the app. Every other session
    of the account is signed out (the factor now guards them) and this one
    gets a fresh cookie."""
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    email, ip = _throttle_key(user_id)
    if await deps.throttle.throttled(email, ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts — try again later")
    async with deps.db.connect() as conn:
        pending = (
            await conn.execute(
                text("SELECT totp_secret_enc, enabled_at FROM user_mfa WHERE user_id = :id"),
                {"id": user_id},
            )
        ).one_or_none()
    if pending is None:
        raise ApiError(409, "conflict", "Start turning on the second factor first")
    if pending.enabled_at is not None:
        raise ApiError(409, "conflict", "The second factor is already on")
    step = match_totp(_open_secret(deps, user_id, bytes(pending.totp_secret_enc)), body.code)
    if step is None:
        await deps.throttle.record_failure(email, ip)
        raise ApiError(
            422,
            "validation_error",
            "That code is not right. Check that your device's clock is correct and try again.",
        )
    codes = [_new_recovery_code() for _ in range(RECOVERY_CODE_COUNT)]
    hashes = await _hash_recovery_codes(codes)  # Before the transaction
    async with deps.db.begin() as conn:
        enabled = (
            await conn.execute(
                text(
                    "UPDATE user_mfa SET enabled_at = now(), last_used_step = :step"
                    " WHERE user_id = :id AND enabled_at IS NULL RETURNING user_id"
                ),
                {"id": user_id, "step": step},
            )
        ).first()
        if enabled is None:
            raise ApiError(409, "conflict", "The second factor is already on")
        await conn.execute(
            text("DELETE FROM user_recovery_codes WHERE user_id = :id"), {"id": user_id}
        )
        for code_hash in hashes:
            await conn.execute(
                text("INSERT INTO user_recovery_codes (user_id, code_hash) VALUES (:id, :hash)"),
                {"id": user_id, "hash": code_hash},
            )
        token_version = await _bump_token_version(conn, user_id)
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn, ctx, action="auth.mfa_enable", target_type="user", target_id=user_id
        )
    await deps.throttle.clear(email, ip)
    _reissue_session(response, deps, ctx, user_id, token_version)
    return TotpConfirmOut(recovery_codes=codes)


@mfa_router.post("/disable", status_code=204)
async def mfa_disable(
    body: MfaDisableBody, request: Request, response: Response, ctx: WorkspaceDep
) -> Response:
    """Turn the factor off, proven by the password, a code or a recovery code.
    Every other session is signed out and this one gets a fresh cookie."""
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    email, ip = _throttle_key(user_id)
    if await deps.throttle.throttled(email, ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts — try again later")
    async with deps.db.connect() as conn:
        if not await has_second_factor(conn, user_id):
            raise ApiError(409, "conflict", "The second factor is not on")
        password_hash = (
            await conn.execute(
                text("SELECT password_hash FROM users WHERE id = :id"), {"id": user_id}
            )
        ).scalar_one()
    proven: str | None = None
    match: tuple[str, int | str] | None = None
    if body.password:
        if password_hash and await _verify_password(str(password_hash), body.password):
            proven = "password"
    elif body.code or body.recovery_code:
        match = await _match_code(deps, user_id, code=body.code, recovery=body.recovery_code)
    async with deps.db.begin() as conn:
        if match is not None and await _consume(conn, user_id, match):
            proven = match[0]
        if proven is None:
            await set_tenant(conn, ctx.workspace_id)
            await record_audit(
                conn,
                ctx,
                action="auth.mfa_disable",
                target_type="user",
                target_id=user_id,
                outcome="denied",
                metadata={"reason": "not_proven"},
            )
        else:
            await clear_second_factor(conn, user_id)
            token_version = await _bump_token_version(conn, user_id)
            await set_tenant(conn, ctx.workspace_id)
            await record_audit(
                conn,
                ctx,
                action="auth.mfa_disable",
                target_type="user",
                target_id=user_id,
                metadata={"proof": proven},
            )
    if proven is None:
        await deps.throttle.record_failure(email, ip)
        raise ApiError(403, "forbidden", "Enter your password or a current code")
    await deps.throttle.clear(email, ip)
    _reissue_session(response, deps, ctx, user_id, token_version)
    response.status_code = 204
    return response


@mfa_router.post("/verify")
async def mfa_verify(body: MfaVerifyBody, request: Request, response: Response) -> MeOut:
    """The second sign-in step: the pending cookie from a correct password,
    plus a code or a recovery code, becomes a session."""
    deps = _auth_deps(request)
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    if bool(body.code) == bool(body.recovery_code):
        raise ApiError(422, "validation_error", "Send either a code or a recovery code")
    # The second step is a sign-in attempt like the first.
    if not await deps.throttle.login_admitted(
        _client_ip(request), per_minute=settings.login_max_per_ip_per_minute
    ):
        raise ApiError(429, "rate_limited", "Too many sign-in attempts — try again in a minute")
    token = request.cookies.get(mfa_pending_cookie_name(deps))
    claims = _decode_mfa_pending(deps, token) if token else None
    if claims is None:
        raise ApiError(*_PENDING_EXPIRED)
    user_id = str(claims["sub"])
    email, ip = _throttle_key(user_id)
    if await deps.throttle.throttled(email, ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts — try again later")
    async with deps.db.connect() as conn:
        user = (
            await conn.execute(
                text("SELECT email, token_version FROM users WHERE id = :id"), {"id": user_id}
            )
        ).one_or_none()
    # A password change or an owner reset since the password step bumps
    # `token_version`, which ends the pending sign-in too.
    if user is None or user.token_version != claims["tv"]:
        raise ApiError(*_PENDING_EXPIRED)
    match = await _match_code(deps, user_id, code=body.code, recovery=body.recovery_code)
    passed: str | None = None
    if match is not None:
        async with deps.db.begin() as conn:
            if await _consume(conn, user_id, match):
                passed = match[0]
    if passed is None:
        await deps.throttle.record_failure(email, ip)
        await _audit_login_denied(
            deps, user_id=user_id, email=str(user.email), reason="bad_second_factor"
        )
        raise ApiError(*_BAD_CODE)
    await deps.throttle.clear(email, ip)
    me = await _complete_login(
        request,
        response,
        deps,
        user_id=user_id,
        invite_token=body.invite_token or claims.get("inv"),
        audit_metadata={"second_factor": passed},
    )
    clear_mfa_pending_cookie(response, deps)
    return me


def _reissue_session(
    response: Response, deps: AuthDeps, ctx: Any, user_id: str, token_version: int
) -> None:
    token = _mint_session(
        deps, user_id=user_id, ws=ctx.workspace_id, role=ctx.role or "", tv=token_version
    )
    _set_session_cookie(response, deps, token)
