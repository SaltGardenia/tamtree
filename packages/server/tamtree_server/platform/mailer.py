"""Outbound email through the workspace's own SMTP server (user-profile batch 2).

Tamtree ships no mail service. A workspace admin enters an SMTP server in
Settings → Email; it is stored as an `smtp` credential (envelope-encrypted like
every other) and `workspace_email_settings` names it plus the From identity.
An operator may also set one instance-wide (`TAMTREE_SMTP_*`,
`configure_instance_mail`): a workspace without its own server uses that one.

`send_email` is the one sending path. Today it carries the email-change link
and notice, and the notification mail `notifications.py` sends.

Standard library only (`smtplib` in a worker thread): no new dependency.
"""

import asyncio
import ipaddress
import logging
import smtplib
import socket
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.auth.profile import Preferences
from tamtree_server.db.tenant import set_tenant

__all__ = [
    "ALLOWED_PORTS",
    "DEV_PORTS",
    "MailError",
    "MailNotConfigured",
    "NotificationKind",
    "SmtpConfig",
    "allowed_ports",
    "build_message",
    "configure_instance_mail",
    "email_configured",
    "instance_mail",
    "load_smtp",
    "send_email",
    "set_instance_mail",
    "set_transport",
    "vet_address",
    "wants_notification",
    "wants_notifications",
]

logger = logging.getLogger(__name__)

ALLOWED_PORTS: frozenset[int] = frozenset({25, 465, 587, 2525})
# The port local mail catchers listen on (Mailpit in `make infra`, MailHog).
# Offered outside production only, so the dev stack can send to its own inbox.
DEV_PORTS: frozenset[int] = frozenset({1025})


def allowed_ports(env: str) -> frozenset[int]:
    return ALLOWED_PORTS if env == "prod" else ALLOWED_PORTS | DEV_PORTS


SMTP_TIMEOUT_S = 15.0

Security = Literal["starttls", "ssl", "none"]


class MailError(Exception):
    """The mail server refused or could not be reached. The message is safe to
    show an admin: it is the server's own reply, never a credential."""


class MailNotConfigured(MailError):
    """The workspace has no mail server set up."""


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: Security
    username: str
    password: str
    from_name: str
    from_address: str


def wants_notifications(preferences: Preferences) -> bool:
    """Whether to send this account any notification. Account-security mail
    (the email-change link and notice) is not a notification and ignores it."""
    return preferences.notifications_enabled


NotificationKind = Literal["approval", "run_failed"]


def wants_notification(preferences: Preferences, kind: NotificationKind) -> bool:
    """The master switch, then the switch for this kind."""
    if not preferences.notifications_enabled:
        return False
    if kind == "approval":
        return preferences.notify_approvals
    return preferences.notify_run_failures


def build_message(config: SmtpConfig, *, to: str, subject: str, body: str) -> EmailMessage:
    message = EmailMessage()
    message["From"] = formataddr((config.from_name, config.from_address))
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    return message


# -- where the server may connect ---------------------------------------------

# AWS's IPv6 metadata endpoint is unique-local, not link-local, so it is named.
_METADATA_V6 = ipaddress.ip_address("fd00:ec2::254")


def vet_address(address: str) -> None:
    """Refuse the addresses an admin-supplied host must never reach: link-local
    (which is where cloud metadata services live), loopback-adjacent wildcards
    and multicast. Private ranges are allowed on purpose: a self-hosted team
    commonly relays through an internal mail server."""
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip == _METADATA_V6:
        raise MailError("That mail server address is not allowed")


def _resolve(host: str, port: int) -> str:
    """Resolve once, vet every answer, and return the address to connect to.
    The connection is then made to that address (not re-resolved), so a name
    cannot answer safely here and differently at connect time."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise MailError(f"Could not find the mail server {host!r}") from exc
    addresses = [str(info[4][0]) for info in infos]
    if not addresses:
        raise MailError(f"Could not find the mail server {host!r}")
    for address in addresses:
        vet_address(address)
    return addresses[0]


class _PinnedSMTP(smtplib.SMTP):
    """Connects to a pre-vetted address while keeping the host name for TLS."""

    pinned: str = ""

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        return socket.create_connection((self.pinned, port), timeout)


class _PinnedSMTPSSL(smtplib.SMTP_SSL):
    pinned: str = ""
    tls_name: str = ""  # the name the certificate must match

    def _get_socket(self, host: str, port: int, timeout: float) -> socket.socket:
        raw = socket.create_connection((self.pinned, port), timeout)
        return self.context.wrap_socket(raw, server_hostname=self.tls_name)


def _send_blocking(config: SmtpConfig, message: EmailMessage) -> None:
    if config.port not in ALLOWED_PORTS | DEV_PORTS:
        raise MailError("That mail server port is not allowed")
    pinned = _resolve(config.host, config.port)
    context = ssl.create_default_context()
    client: smtplib.SMTP
    try:
        if config.security == "ssl":
            ssl_client = _PinnedSMTPSSL(timeout=SMTP_TIMEOUT_S, context=context)
            ssl_client.pinned = pinned
            ssl_client.tls_name = config.host
            client = ssl_client
        else:
            plain_client = _PinnedSMTP(timeout=SMTP_TIMEOUT_S)
            plain_client.pinned = pinned
            client = plain_client
        with client:
            client.connect(config.host, config.port)
            client.ehlo()
            if config.security == "starttls":
                client.starttls(context=context)
                client.ehlo()
            if config.username:
                client.login(config.username, config.password)
            client.send_message(message)
    except MailError:
        raise
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError("The mail server rejected the username or password") from exc
    except ssl.SSLError as exc:
        raise MailError(f"Secure connection to the mail server failed: {exc.reason}") from exc
    except smtplib.SMTPResponseException as exc:
        reply = exc.smtp_error
        detail = reply.decode("utf-8", "replace") if isinstance(reply, bytes) else str(reply)
        raise MailError(f"The mail server replied {exc.smtp_code}: {detail[:200]}") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"Could not send through the mail server: {exc}") from exc


Transport = Callable[[SmtpConfig, EmailMessage], Awaitable[None]]


async def _smtp_transport(config: SmtpConfig, message: EmailMessage) -> None:
    await asyncio.to_thread(_send_blocking, config, message)


_transport: Transport = _smtp_transport


def set_transport(transport: Transport | None) -> None:
    """Swap the sending function (tests). None restores real SMTP."""
    global _transport
    _transport = transport if transport is not None else _smtp_transport


# -- the instance-wide fallback --------------------------------------------------

_instance: SmtpConfig | None = None


def configure_instance_mail(settings: Any) -> SmtpConfig | None:
    """Read `TAMTREE_SMTP_*` from `settings` (at boot). A host with no From
    address is ignored, loudly: mail with no sender would be refused anyway."""
    global _instance
    host = (getattr(settings, "smtp_host", "") or "").strip()
    from_address = (getattr(settings, "smtp_from_address", "") or "").strip()
    if not host:
        _instance = None
        return None
    if not from_address:
        logger.warning("TAMTREE_SMTP_HOST is set without TAMTREE_SMTP_FROM_ADDRESS; ignored")
        _instance = None
        return None
    security: Security = "starttls"
    if settings.smtp_security in ("starttls", "ssl", "none"):
        security = settings.smtp_security
    _instance = SmtpConfig(
        host=host,
        port=int(settings.smtp_port),
        security=security,
        username=settings.smtp_username or "",
        password=settings.smtp_password or "",
        from_name=settings.smtp_from_name or "",
        from_address=from_address,
    )
    return _instance


def set_instance_mail(config: SmtpConfig | None) -> None:
    """Set or clear the fallback directly (tests)."""
    global _instance
    _instance = config


def instance_mail() -> SmtpConfig | None:
    return _instance


# -- the workspace's settings --------------------------------------------------


async def email_configured(conn: AsyncConnection, workspace_id: str) -> bool:
    """Whether mail can be sent for this workspace: its own server, or the
    instance's."""
    if _instance is not None:
        return True
    await set_tenant(conn, workspace_id)
    return bool(
        (
            await conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM workspace_email_settings"
                    " WHERE workspace_id = :ws)"
                ),
                {"ws": workspace_id},
            )
        ).scalar()
    )


def config_from(data: dict[str, str], *, from_name: str | None, from_address: str) -> SmtpConfig:
    security = data.get("security", "starttls")
    return SmtpConfig(
        host=data.get("host", ""),
        port=int(data.get("port", "587") or 587),
        security=security if security in ("starttls", "ssl", "none") else "starttls",  # type: ignore[arg-type]
        username=data.get("username", ""),
        password=data.get("password", ""),
        from_name=from_name or "",
        from_address=from_address,
    )


async def load_smtp(deps: Any, provider: Any, workspace_id: str) -> SmtpConfig | None:
    """The workspace's mail server with its password decrypted, else the
    instance's, else None."""
    async with deps.db.begin() as conn:
        await set_tenant(conn, workspace_id)
        row = (
            await conn.execute(
                text(
                    "SELECT credential_id, from_name, from_address"
                    " FROM workspace_email_settings WHERE workspace_id = :ws"
                ),
                {"ws": workspace_id},
            )
        ).one_or_none()
    if row is None:
        return _instance
    data = await provider.get(workspace_id, str(row.credential_id))
    return config_from(data, from_name=row.from_name, from_address=str(row.from_address))


async def send_with(config: SmtpConfig, *, to: str, subject: str, body: str) -> None:
    await _transport(config, build_message(config, to=to, subject=subject, body=body))


async def send_email(
    deps: Any, provider: Any, workspace_id: str, *, to: str, subject: str, body: str
) -> None:
    """Send one plain-text email through the workspace's mail server.
    Raises `MailNotConfigured` or `MailError`."""
    config = await load_smtp(deps, provider, workspace_id)
    if config is None:
        raise MailNotConfigured("This workspace has no mail server set up")
    await send_with(config, to=to, subject=subject, body=body)
    logger.info("email sent for workspace %s (subject=%r)", workspace_id, subject)
