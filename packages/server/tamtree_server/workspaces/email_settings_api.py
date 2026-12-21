"""Workspace Settings → Email: the workspace's own SMTP server (user-profile
batch 2). Needs `write:settings` (see `ROUTE_TABLE` in `authz.py`).

The form's fields are stored as one `smtp` credential, so the password gets
the same envelope encryption as every other secret and is write-only: no
response here ever carries it. `workspace_email_settings` points at that
credential and holds the From identity.
"""

import re
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep
from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.mailer import (
    MailError,
    allowed_ports,
    config_from,
    instance_mail,
    send_with,
)
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["EMAIL_RE", "email_settings_router", "smtp_provider"]

email_settings_router = APIRouter(prefix="/api")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,253}$")
_CREDENTIAL_NAME = "Workspace mail server"


def smtp_provider(deps: V1Deps) -> EnvelopeEncryptionProvider:
    provider = deps.registry.credential_providers().get("envelope")
    if not isinstance(provider, EnvelopeEncryptionProvider):
        raise ApiError(500, "internal", "envelope credential provider is unavailable")
    return provider


class EmailSettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = Field(min_length=1, max_length=253)
    port: int
    security: Literal["starttls", "ssl", "none"] = "starttls"
    username: str = Field(default="", max_length=320)
    # Left out (or null) on an update: keep the stored password.
    password: str | None = Field(default=None, max_length=1024)
    from_name: str = Field(default="", max_length=120)
    from_address: str = Field(max_length=254)


class EmailSettingsOut(BaseModel):
    configured: bool
    host: str = ""
    port: int = 587
    security: str = "starttls"
    username: str = ""
    has_password: bool = False
    from_name: str = ""
    from_address: str = ""
    updated_at: datetime | None = None
    #: The ports this deployment accepts, for the form's picker.
    allowed_ports: list[int] = []
    #: The operator's instance-wide server, used while this workspace has none
    #: of its own. Only its From address is shown, never where it connects.
    instance_fallback: bool = False
    instance_from_address: str = ""


class EmailTestOut(BaseModel):
    ok: bool
    message: str


def _ports(request: Request) -> list[int]:
    settings = getattr(request.app.state, "settings", None) or Settings()
    return sorted(allowed_ports(settings.env))


def _validate(body: EmailSettingsBody, ports: list[int]) -> None:
    if not _HOST_RE.match(body.host.strip()):
        raise ApiError(422, "validation_error", "Host must be a server name like smtp.example.com")
    if body.port not in ports:
        listed = ", ".join(str(port) for port in ports)
        raise ApiError(422, "validation_error", f"Port must be one of {listed}")
    if not EMAIL_RE.match(body.from_address.strip()):
        raise ApiError(422, "validation_error", "From address must be an email address")
    if "\n" in body.from_name or "\r" in body.from_name:
        raise ApiError(422, "validation_error", "From name cannot contain a line break")


async def _row(deps: V1Deps, workspace_id: str):  # type: ignore[no-untyped-def]
    async with deps.db.begin() as conn:
        await set_tenant(conn, workspace_id)
        return (
            await conn.execute(
                text(
                    "SELECT credential_id, from_name, from_address, updated_at"
                    " FROM workspace_email_settings WHERE workspace_id = :ws"
                ),
                {"ws": workspace_id},
            )
        ).one_or_none()


async def _out(deps: V1Deps, workspace_id: str, ports: list[int]) -> EmailSettingsOut:
    row = await _row(deps, workspace_id)
    fallback = instance_mail()
    has_fallback = fallback is not None
    fallback_from = fallback.from_address if fallback is not None else ""
    if row is None:
        return EmailSettingsOut(
            configured=False,
            allowed_ports=ports,
            instance_fallback=has_fallback,
            instance_from_address=fallback_from,
        )
    data = await smtp_provider(deps).get(workspace_id, str(row.credential_id))
    return EmailSettingsOut(
        configured=True,
        host=data.get("host", ""),
        port=int(data.get("port", "587") or 587),
        security=data.get("security", "starttls"),
        username=data.get("username", ""),
        has_password=bool(data.get("password")),
        from_name=row.from_name or "",
        from_address=str(row.from_address),
        updated_at=row.updated_at,
        allowed_ports=ports,
        instance_fallback=has_fallback,
        instance_from_address=fallback_from,
    )


@email_settings_router.get("/settings/email")
async def get_email_settings(
    request: Request, deps: DepsDep, ctx: WorkspaceDep
) -> EmailSettingsOut:
    return await _out(deps, ctx.workspace_id, _ports(request))


@email_settings_router.put("/settings/email")
async def put_email_settings(
    body: EmailSettingsBody, request: Request, deps: DepsDep, ctx: WorkspaceDep
) -> EmailSettingsOut:
    ports = _ports(request)
    _validate(body, ports)
    provider = smtp_provider(deps)
    existing = await _row(deps, ctx.workspace_id)
    password = body.password
    if password is None and existing is not None:
        stored = await provider.get(ctx.workspace_id, str(existing.credential_id))
        password = stored.get("password", "")
    data = {
        "host": body.host.strip(),
        "port": str(body.port),
        "security": body.security,
        "username": body.username.strip(),
        "password": password or "",
    }
    user_id = ctx.principal.removeprefix("user:") if ctx.principal.startswith("user:") else None
    params = {
        "ws": ctx.workspace_id,
        "from_name": body.from_name.strip() or None,
        "from_address": body.from_address.strip(),
        "by": user_id,
    }
    if existing is not None:
        await provider.put(ctx.workspace_id, str(existing.credential_id), data)
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        if existing is None:
            credential_id = await provider.create(
                conn, ctx.workspace_id, name=_CREDENTIAL_NAME, type_="smtp", data=data
            )
            await conn.execute(
                text(
                    "INSERT INTO workspace_email_settings"
                    " (workspace_id, credential_id, from_name, from_address, updated_by)"
                    " VALUES (:ws, :cred, :from_name, :from_address, :by)"
                ),
                params | {"cred": credential_id},
            )
        else:
            await conn.execute(
                text(
                    "UPDATE workspace_email_settings SET from_name = :from_name,"
                    " from_address = :from_address, updated_at = now(), updated_by = :by"
                    " WHERE workspace_id = :ws"
                ),
                params,
            )
        await record_audit(
            conn,
            ctx,
            action="email_settings.update",
            target_type="workspace",
            target_id=ctx.workspace_id,
            metadata={"host": data["host"], "port": body.port, "security": body.security},
        )
    return await _out(deps, ctx.workspace_id, ports)


@email_settings_router.delete("/settings/email", status_code=204)
async def delete_email_settings(deps: DepsDep, ctx: WorkspaceDep) -> None:
    existing = await _row(deps, ctx.workspace_id)
    if existing is None:
        return
    async with deps.db.begin() as conn:
        await set_tenant(conn, ctx.workspace_id)
        # The settings row goes with the credential (ON DELETE CASCADE).
        await conn.execute(
            text("DELETE FROM credentials WHERE id = :id AND workspace_id = :ws"),
            {"id": str(existing.credential_id), "ws": ctx.workspace_id},
        )
        await record_audit(
            conn,
            ctx,
            action="email_settings.delete",
            target_type="workspace",
            target_id=ctx.workspace_id,
        )


@email_settings_router.post("/settings/email/test")
async def test_email_settings(deps: DepsDep, ctx: WorkspaceDep) -> EmailTestOut:
    """Send a test message to the calling admin's own address, through the
    workspace's server or, while it has none, the instance's."""
    row = await _row(deps, ctx.workspace_id)
    config = instance_mail()
    if row is not None:
        data = await smtp_provider(deps).get(ctx.workspace_id, str(row.credential_id))
        config = config_from(data, from_name=row.from_name, from_address=str(row.from_address))
    if config is None:
        raise ApiError(409, "mail_not_configured", "Save a mail server first")
    async with deps.db.begin() as conn:
        to = (
            await conn.execute(
                text("SELECT email FROM users WHERE id = :id"),
                {"id": ctx.principal.removeprefix("user:")},
            )
        ).scalar_one()
    try:
        await send_with(
            config,
            to=str(to),
            subject="Tamtree test email",
            body="This is a test from Tamtree. The mail server this workspace uses is working.",
        )
    except MailError as error:
        return EmailTestOut(ok=False, message=str(error))
    return EmailTestOut(ok=True, message=f"Sent to {to}")
