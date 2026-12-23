"""Verified targets: what a Target is, what it covers, and how a check moves it.

A Target is a domain or a URL a workspace has proved it controls. Steps that
probe or scan a host (the Security pack's) act only on a host a `verified`
Target covers. Everything here is pure: no I/O, so the API, the daily sweep
and the steps that consult a Target all apply the same rules.
"""

from __future__ import annotations

import ipaddress
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal
from urllib.parse import urlsplit

__all__ = [
    "LAPSE_AFTER",
    "TOKEN_PREFIX",
    "WELL_KNOWN_PATH",
    "CheckOutcome",
    "TargetError",
    "TargetKind",
    "TargetMethod",
    "TargetState",
    "apply_check",
    "covers",
    "new_token",
    "normalize_value",
    "token_matches",
]

TargetKind = Literal["domain", "url"]
TargetMethod = Literal["dns", "http"]
TargetState = Literal["pending", "verified", "lapsed"]

#: A TXT record holds `tamtree-verify=<token>`; the HTTP file holds the token
#: alone or the same `tamtree-verify=<token>` line.
TOKEN_PREFIX: Final = "tamtree-verify="
WELL_KNOWN_PATH: Final = "/.well-known/tamtree-verify.txt"
#: Consecutive failed re-checks after which a verified Target lapses. One
#: failure is often a deploy or a DNS blip; two a day apart is not.
LAPSE_AFTER: Final = 2

_MAX_HOST = 253


class TargetError(ValueError):
    """A Target value or option that cannot be accepted, in plain words."""


def new_token() -> str:
    return secrets.token_urlsafe(24)


def _host(raw: str) -> str:
    host = raw.strip().rstrip(".").lower()
    if not host or len(host) > _MAX_HOST:
        raise TargetError("Enter a domain name, such as example.com.")
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        pass
    else:
        raise TargetError("Enter a domain name, not an IP address.")
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError as error:
        raise TargetError(f"{raw!r} is not a valid domain name.") from error
    labels = ascii_host.split(".")
    if len(labels) < 2 or any(not label or len(label) > 63 for label in labels):
        raise TargetError(f"{raw!r} is not a valid domain name.")
    if any(not (c.isalnum() or c == "-") for label in labels for c in label):
        raise TargetError(f"{raw!r} is not a valid domain name.")
    return ascii_host


def normalize_value(kind: TargetKind, raw: str) -> str:
    """The stored, comparable form: a lowercase ASCII domain, or a URL reduced
    to scheme, host, port (only when not the default) and path, with no query
    or fragment. Raises `TargetError` for anything else."""
    if kind == "domain":
        if "/" in raw or ":" in raw:
            raise TargetError(
                "Enter just the domain, such as example.com, with no https:// or path."
            )
        return _host(raw)
    parts = urlsplit(raw.strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise TargetError("Enter a full address that starts with https:// or http://.")
    if parts.username or parts.password:
        raise TargetError("Leave the user name and password out of the address.")
    host = _host(parts.hostname)
    try:
        port = parts.port
    except ValueError as error:
        raise TargetError("The address has an invalid port.") from error
    default = 443 if parts.scheme == "https" else 80
    netloc = host if port in (None, default) else f"{host}:{port}"
    path = parts.path or "/"
    return f"{parts.scheme}://{netloc}{path}"


def token_matches(content: str, token: str) -> bool:
    """Whether a TXT record or the well-known file carries `token`."""
    for line in content.splitlines():
        value = line.strip().strip('"').strip()
        if value.startswith(TOKEN_PREFIX):
            value = value[len(TOKEN_PREFIX) :].strip()
        if value and secrets.compare_digest(value, token):
            return True
    return False


def covers(kind: TargetKind, value: str, include_subdomains: bool, address: str) -> bool:
    """Whether a Target covers `address`, a URL or a bare host.

    A `domain` Target covers its own host, and its subdomains only when it was
    added with "include subdomains" (which DNS verification alone allows). A
    `url` Target covers the same scheme, host and port, at or under its path.
    """
    try:
        if "://" in address:
            target = normalize_value("url", address)
        else:
            target = normalize_value("domain", address)
    except TargetError:
        return False
    if kind == "domain":
        host = urlsplit(target).hostname if "://" in target else target
        if host is None:
            return False
        return host == value or (include_subdomains and host.endswith("." + value))
    if "://" not in target:
        return False
    base = urlsplit(value)
    other = urlsplit(target)
    if (base.scheme, base.netloc) != (other.scheme, other.netloc):
        return False
    prefix = base.path if base.path.endswith("/") else base.path + "/"
    return other.path == base.path or other.path.startswith(prefix)


@dataclass(frozen=True)
class CheckOutcome:
    """A Target's fields after one verification attempt."""

    state: TargetState
    failures: int
    verified_at: datetime | None
    last_error: str | None


def apply_check(
    state: TargetState,
    failures: int,
    verified_at: datetime | None,
    *,
    ok: bool,
    error: str | None,
    now: datetime,
) -> CheckOutcome:
    """Move a Target after one check.

    Success verifies it and clears the failure count. A failure counts only
    against a verified Target, which lapses after `LAPSE_AFTER` failures in a
    row; a pending or lapsed one stays as it is, with the error to show. A
    lapsed Target is verified again only by a check that passes, so the sweep
    never quietly brings one back without the token being there.
    """
    if ok:
        since = verified_at if state == "verified" and verified_at else now
        return CheckOutcome("verified", 0, since, None)
    if state != "verified":
        return CheckOutcome(state, failures, verified_at, error)
    failed = failures + 1
    if failed >= LAPSE_AFTER:
        return CheckOutcome("lapsed", failed, verified_at, error)
    return CheckOutcome("verified", failed, verified_at, error)
