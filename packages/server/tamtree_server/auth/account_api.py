"""The signed-in user's own account (user-profile batch 1): profile fields,
profile picture, and signing out other devices.

Every route here is user-scoped: a session is required but no minimum role,
because each acts only on the caller's own `users` row (they are listed in
`STUDIO_AUTHZ_EXEMPT` for that reason). The one read of another user, the
avatar image, is limited to members of the caller's current workspace.
"""

import hashlib
import logging
import secrets
from typing import Any

from fastapi import APIRouter, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.profile import (
    AVATAR_PRESETS,
    PROFILE_COLUMNS,
    Preferences,
    clean_phone,
    parse_preferences,
    profile_from_row,
    valid_timezone,
)
from tamtree_server.auth.session import (
    MeOut,
    WorkspaceDep,
    _auth_deps,
    _client_ip,
    _mint_session,
    _session_capabilities,
    _set_session_cookie,
    _verify_password,
    build_me,
)
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.mailer import (
    MailError,
    MailNotConfigured,
    email_configured,
    send_email,
)
from tamtree_server.v1.api import ApiError, DepsDep
from tamtree_server.workspaces.email_settings_api import EMAIL_RE, smtp_provider

__all__ = ["account_router"]

logger = logging.getLogger(__name__)

account_router = APIRouter(prefix="/api")

AVATAR_MAX_BYTES = 512 * 1024
_READ_CHUNK = 64 * 1024


def _sniff_image(data: bytes) -> tuple[str, str] | None:
    """(extension, media type) from the file's leading bytes. The client's
    declared content type is never trusted."""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg", "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png", "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


_MEDIA_BY_EXT = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp"}


def _avatar_prefix(user_id: str) -> str:
    # Account-wide, like `users`: deliberately outside the `ws/{id}/…` tenant
    # prefix, and read only through the membership-checked route below.
    return f"accounts/{user_id}/avatar/"


class ProfilePatch(BaseModel):
    """Partial update: a field left out is untouched; an explicit null clears
    a nullable field. `preferences` is merged key by key."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, max_length=120)
    job_title: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=40)
    timezone: str | None = Field(default=None, max_length=64)
    avatar_preset: str | None = Field(default=None, max_length=32)
    preferences: dict[str, Any] | None = None


async def _me_out(request: Request, ctx: Any, conn: Any) -> MeOut:
    user_id = ctx.principal.removeprefix("user:")
    capabilities = await _session_capabilities(request, _auth_deps(request), ctx.workspace_id)
    row = (
        await conn.execute(
            text(
                f"SELECT u.email, u.display_name, {PROFILE_COLUMNS},"
                " w.name AS workspace_name FROM users u, workspaces w"
                " WHERE u.id = :id AND w.id = :ws"
            ),
            {"id": user_id, "ws": ctx.workspace_id},
        )
    ).one()
    return await build_me(
        request,
        user_id=user_id,
        email=str(row.email),
        name=str(row.display_name or ""),
        workspace_id=ctx.workspace_id,
        workspace_name=str(row.workspace_name),
        role=ctx.role or "",
        capabilities=capabilities,
        profile=profile_from_row(user_id, row),
    )


@account_router.patch("/auth/me")
async def update_profile(body: ProfilePatch, request: Request, ctx: WorkspaceDep) -> MeOut:
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    sent = body.model_fields_set
    sets: list[str] = []
    params: dict[str, Any] = {"id": user_id}

    if "name" in sent:
        name = (body.name or "").strip()
        if not name:
            raise ApiError(422, "validation_error", "Name cannot be empty")
        sets.append("display_name = :name")
        params["name"] = name
    if "job_title" in sent:
        sets.append("job_title = :job_title")
        params["job_title"] = (body.job_title or "").strip() or None
    if "phone" in sent:
        phone: str | None = None
        if body.phone and body.phone.strip():
            phone = clean_phone(body.phone)
            if phone is None:
                raise ApiError(
                    422,
                    "validation_error",
                    "Phone can hold digits, spaces and + ( ) . - only",
                )
        sets.append("phone = :phone")
        params["phone"] = phone
    if "timezone" in sent:
        if body.timezone is not None and not valid_timezone(body.timezone):
            raise ApiError(
                422,
                "validation_error",
                f"{body.timezone!r} is not a timezone name; try one like Europe/London",
            )
        sets.append("timezone = :timezone")
        params["timezone"] = body.timezone
    if "avatar_preset" in sent:
        if body.avatar_preset is not None and body.avatar_preset not in AVATAR_PRESETS:
            raise ApiError(422, "validation_error", "Unknown avatar")
        sets.append("avatar_preset = :avatar_preset")
        params["avatar_preset"] = body.avatar_preset

    async with deps.db.begin() as conn:
        if "preferences" in sent and body.preferences is not None:
            stored = (
                await conn.execute(
                    text("SELECT preferences FROM users WHERE id = :id FOR UPDATE"),
                    {"id": user_id},
                )
            ).scalar_one()
            merged = parse_preferences(stored).model_dump(exclude_defaults=True)
            merged.update(body.preferences)
            try:
                validated = Preferences.model_validate(merged)
            except ValueError as exc:
                raise ApiError(422, "validation_error", f"Invalid preference: {exc}") from exc
            sets.append("preferences = CAST(:preferences AS jsonb)")
            params["preferences"] = validated.model_dump_json(exclude_defaults=True)
        if sets:
            await conn.execute(
                text(f"UPDATE users SET {', '.join(sets)} WHERE id = :id"),
                params,
            )
            await set_tenant(conn, ctx.workspace_id)
            await record_audit(
                conn,
                ctx,
                action="account.profile_update",
                target_type="user",
                target_id=user_id,
                metadata={"fields": sorted(sent)},
            )
        return await _me_out(request, ctx, conn)


async def _read_avatar(file: UploadFile) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(_READ_CHUNK):
        total += len(chunk)
        if total > AVATAR_MAX_BYTES:
            raise ApiError(413, "payload_too_large", "Profile picture exceeds the 512 KB limit")
        chunks.append(chunk)
    return b"".join(chunks)


@account_router.put("/auth/me/avatar")
async def upload_avatar(file: UploadFile, request: Request, ctx: WorkspaceDep) -> MeOut:
    deps = _auth_deps(request)
    if deps.object_store is None:
        raise ApiError(503, "unavailable", "File storage is not configured")
    user_id = ctx.principal.removeprefix("user:")
    data = await _read_avatar(file)
    sniffed = _sniff_image(data)
    if sniffed is None:
        raise ApiError(415, "unsupported_media_type", "Profile picture must be JPEG, PNG or WebP")
    ext, _media = sniffed
    key = f"{_avatar_prefix(user_id)}{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
    # One photo per account: drop the old object first, then write the new one.
    await deps.object_store.delete_prefix(_avatar_prefix(user_id))
    await deps.object_store.put_bytes(key, data)
    async with deps.db.begin() as conn:
        await conn.execute(
            text("UPDATE users SET avatar_key = :key WHERE id = :id"),
            {"key": key, "id": user_id},
        )
        return await _me_out(request, ctx, conn)


@account_router.delete("/auth/me/avatar")
async def delete_avatar(request: Request, ctx: WorkspaceDep) -> MeOut:
    """Remove the photo. The picked avatar, if any, was kept and shows again."""
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    if deps.object_store is not None:
        await deps.object_store.delete_prefix(_avatar_prefix(user_id))
    async with deps.db.begin() as conn:
        await conn.execute(
            text("UPDATE users SET avatar_key = NULL WHERE id = :id"), {"id": user_id}
        )
        return await _me_out(request, ctx, conn)


@account_router.get("/users/{user_id}/avatar")
async def get_avatar(user_id: str, request: Request, ctx: WorkspaceDep) -> Response:
    """A user's photo, for themself or for a member of the caller's current
    workspace. Anyone else gets the same 404 as "no photo"."""
    deps = _auth_deps(request)
    me = ctx.principal.removeprefix("user:")
    not_found = ApiError(404, "not_found", "No profile picture")
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        try:
            key = (
                await conn.execute(
                    text(
                        "SELECT u.avatar_key FROM users u WHERE u.id = CAST(:id AS uuid)"
                        " AND (u.id = CAST(:me AS uuid) OR EXISTS ("
                        "  SELECT 1 FROM workspace_memberships m"
                        "  WHERE m.workspace_id = CAST(:ws AS uuid) AND m.user_id = u.id))"
                    ),
                    {"id": user_id, "me": me, "ws": ctx.workspace_id},
                )
            ).scalar_one_or_none()
        except Exception as exc:  # a malformed id is just "not found"
            raise not_found from exc
    if not key or deps.object_store is None:
        raise not_found
    data = await deps.object_store.get_bytes(key)
    if data is None:
        raise not_found
    media = _MEDIA_BY_EXT.get(key.rsplit(".", 1)[-1], "application/octet-stream")
    return Response(
        content=data,
        media_type=media,
        headers={
            "Cache-Control": "private, max-age=31536000, immutable",
            "X-Content-Type-Options": "nosniff",
        },
    )


@account_router.post("/auth/sessions/revoke-others", status_code=204)
async def revoke_other_sessions(
    request: Request, response: Response, ctx: WorkspaceDep
) -> Response:
    """Sign out every other device: the `token_version` bump revokes all live
    sessions, and this one gets a fresh cookie."""
    deps = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    async with deps.db.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE users SET token_version = token_version + 1"
                    " WHERE id = :id RETURNING token_version"
                ),
                {"id": user_id},
            )
        ).one()
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="auth.sessions_revoke_others",
            target_type="user",
            target_id=user_id,
        )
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


# -- changing the account's email ---------------------------------------------

EMAIL_CHANGE_TTL_MINUTES = 60


class EmailChangeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    new_email: str = Field(max_length=254)
    current_password: str = Field(max_length=1024)


class EmailChangeOut(BaseModel):
    # Always the same shape and text, whether or not a link was sent: the
    # reply must not reveal that an address already has an account.
    sent: bool = True
    message: str


class EmailConfirmBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=16, max_length=256)


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def _studio_origin(request: Request) -> str:
    """Where the link should open: the studio that made the request."""
    origin = request.headers.get("origin")
    if origin and origin.startswith(("http://", "https://")):
        return origin.rstrip("/")
    return str(request.base_url).rstrip("/")


@account_router.post("/auth/email/change", status_code=202)
async def request_email_change(
    body: EmailChangeBody, request: Request, deps: DepsDep, ctx: WorkspaceDep
) -> EmailChangeOut:
    """Mail a one-hour confirmation link to the new address. The current
    password gates it, with the same throttle and audit as a password change:
    a hijacked session cannot quietly move the account to another inbox."""
    auth = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    new_email = body.new_email.strip()
    if not EMAIL_RE.match(new_email):
        raise ApiError(422, "validation_error", "Enter a valid email address")
    async with auth.db.begin() as conn:
        user = (
            await conn.execute(
                text("SELECT email, password_hash FROM users WHERE id = :id"), {"id": user_id}
            )
        ).one()
        configured = await email_configured(conn, ctx.workspace_id)
    ip = _client_ip(request)
    if await auth.throttle.throttled(str(user.email), ip):
        raise ApiError(429, "rate_limited", "Too many failed attempts — try again later")
    if not await _verify_password(str(user.password_hash), body.current_password):
        await auth.throttle.record_failure(str(user.email), ip)
        try:
            async with auth.db.begin() as conn:
                await set_tenant(conn, ctx.workspace_id)
                await record_audit(
                    conn,
                    ctx,
                    action="auth.email_change_request",
                    target_type="user",
                    target_id=user_id,
                    outcome="denied",
                    metadata={"reason": "bad_current_password"},
                )
        except Exception:
            logger.warning("auth.email_change_request denied-audit write failed", exc_info=True)
        raise ApiError(403, "forbidden", "Current password is incorrect")
    if new_email.lower() == str(user.email).lower():
        raise ApiError(422, "validation_error", "That is already your email address")
    if not configured:
        raise ApiError(
            409,
            "mail_not_configured",
            "Email changes need a mail server. Ask a workspace admin to set one up.",
        )

    reply = EmailChangeOut(message=f"If {new_email} can be used, we sent it a confirmation link.")
    token = secrets.token_urlsafe(32)
    async with auth.db.begin() as conn:
        taken = (
            await conn.execute(
                text("SELECT 1 FROM users WHERE email = :email"), {"email": new_email}
            )
        ).first()
        # One live request per account: a new one replaces any earlier link.
        await conn.execute(
            text("DELETE FROM email_change_requests WHERE user_id = :id"), {"id": user_id}
        )
        if taken is None:
            await conn.execute(
                text(
                    "INSERT INTO email_change_requests (user_id, new_email, token_hash, expires_at)"
                    " VALUES (:id, :email, :hash,"
                    " now() + make_interval(mins => :minutes))"
                ),
                {
                    "id": user_id,
                    "email": new_email,
                    "hash": _token_hash(token),
                    "minutes": EMAIL_CHANGE_TTL_MINUTES,
                },
            )
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="auth.email_change_request",
            target_type="user",
            target_id=user_id,
        )
    if taken is not None:
        return reply

    link = f"{_studio_origin(request)}/confirm-email?token={token}"
    try:
        await send_email(
            deps,
            smtp_provider(deps),
            ctx.workspace_id,
            to=new_email,
            subject="Confirm your new Tamtree email address",
            body=(
                "Someone asked to use this address for a Tamtree account.\n\n"
                f"To confirm, sign in to Tamtree and open this link within "
                f"{EMAIL_CHANGE_TTL_MINUTES} minutes:\n\n{link}\n\n"
                "If this was not you, ignore this email and nothing will change."
            ),
        )
    except MailNotConfigured as error:
        raise ApiError(409, "mail_not_configured", str(error)) from error
    except MailError as error:
        async with auth.db.begin() as conn:
            await conn.execute(
                text("DELETE FROM email_change_requests WHERE user_id = :id"), {"id": user_id}
            )
        raise ApiError(
            502, "mail_failed", f"The confirmation email could not be sent. {error}"
        ) from error
    return reply


@account_router.post("/auth/email/confirm")
async def confirm_email_change(
    body: EmailConfirmBody,
    request: Request,
    response: Response,
    deps: DepsDep,
    ctx: WorkspaceDep,
) -> MeOut:
    """Apply a pending email change. The caller must be signed in as the
    account that asked: the link alone is not enough, because whoever runs the
    workspace's mail server can read it."""
    auth = _auth_deps(request)
    user_id = ctx.principal.removeprefix("user:")
    gone = ApiError(410, "gone", "This link is invalid or has expired")
    async with auth.db.begin() as conn:
        pending = (
            await conn.execute(
                text(
                    "UPDATE email_change_requests SET consumed_at = now()"
                    " WHERE token_hash = :hash AND user_id = :id"
                    " AND consumed_at IS NULL AND expires_at > now()"
                    " RETURNING new_email"
                ),
                {"hash": _token_hash(body.token), "id": user_id},
            )
        ).one_or_none()
        if pending is None:
            raise gone
        old_email = (
            await conn.execute(text("SELECT email FROM users WHERE id = :id"), {"id": user_id})
        ).scalar_one()
        taken = (
            await conn.execute(
                text("SELECT 1 FROM users WHERE email = :email AND id <> :id"),
                {"email": pending.new_email, "id": user_id},
            )
        ).first()
        if taken is not None:
            raise ApiError(409, "conflict", "That email address is no longer available")
        row = (
            await conn.execute(
                text(
                    "UPDATE users SET email = :email, token_version = token_version + 1"
                    " WHERE id = :id RETURNING token_version"
                ),
                {"email": pending.new_email, "id": user_id},
            )
        ).one()
        await set_tenant(conn, ctx.workspace_id)
        await record_audit(
            conn,
            ctx,
            action="auth.email_change",
            target_type="user",
            target_id=user_id,
        )
    # Other devices are signed out; this one continues on a fresh cookie.
    token = _mint_session(
        auth,
        user_id=user_id,
        ws=ctx.workspace_id,
        role=ctx.role or "",
        tv=int(row.token_version),
    )
    _set_session_cookie(response, auth, token)
    try:  # Tell the old inbox. Best-effort: the change has already happened.
        await send_email(
            deps,
            smtp_provider(deps),
            ctx.workspace_id,
            to=str(old_email),
            subject="Your Tamtree email address was changed",
            body=(
                f"The email address on your Tamtree account was changed to {pending.new_email}.\n\n"
                "If this was not you, contact your workspace admin straight away."
            ),
        )
    except Exception:
        logger.warning("email-change notice to the old address failed", exc_info=True)
    async with auth.db.begin() as conn:
        return await _me_out(request, ctx, conn)
