"""The personal profile carried on `users` (user-profile batch 1).

Pure models and one loader, with no dependency on `auth.py`, so both the
session endpoints (`/me`, `/login`) and the account routes can use them.

The avatar has three sources, resolved in one place (`avatar_out`) so no
screen re-derives the order: an uploaded photo, else a picked built-in
avatar, else initials (which the frontend draws from the name).
"""

import re
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

__all__ = [
    "AVATAR_PRESETS",
    "START_PAGES",
    "AvatarOut",
    "Preferences",
    "ProfileFields",
    "avatar_out",
    "clean_phone",
    "load_profile",
    "parse_preferences",
    "valid_timezone",
]

# The built-in avatar gallery. The frontend ships one SVG per id
# (`src/assets/avatars/`); a frontend test pins the two lists together.
AVATAR_PRESETS: tuple[str, ...] = (
    "acorn",
    "blossom",
    "cloud",
    "fern",
    "leaf",
    "moon",
    "mushroom",
    "pine",
    "river",
    "sprout",
    "stone",
    "sun",
)

# Where the studio may open after sign-in. Keys, not paths: the frontend maps
# each to a route (`lib/start-pages.ts`), so the setting can never hold a URL.
START_PAGES: tuple[str, ...] = ("dashboard", "flows", "runs", "agents", "knowledge", "assets")

StartPage = Literal["dashboard", "flows", "runs", "agents", "knowledge", "assets"]


class Preferences(BaseModel):
    """Per-account look-and-feel choices. `extra="forbid"` so a typo'd key is
    a 422, not a silently stored no-op."""

    model_config = ConfigDict(extra="forbid")

    # None: the account has made no choice, so the browser keeps its own.
    theme: Literal["light", "dark", "system"] | None = None
    time_format: Literal["auto", "12h", "24h"] = "auto"
    start_page: StartPage = "dashboard"
    # The master switch for notification mail (`notifications.py`). Each kind
    # has its own switch under it; all default on.
    notifications_enabled: bool = True
    notify_approvals: bool = True
    notify_run_failures: bool = True


class AvatarOut(BaseModel):
    kind: Literal["photo", "preset", "initials"] = "initials"
    url: str | None = None  # kind == "photo"
    preset: str | None = None  # kind == "preset"


class ProfileFields(BaseModel):
    """The profile part of `MeOut`."""

    timezone: str | None = None  # IANA name; None follows the device
    job_title: str | None = None
    phone: str | None = None
    avatar: AvatarOut = AvatarOut()
    preferences: Preferences = Preferences()


def parse_preferences(raw: Any) -> Preferences:
    """Stored preferences → the model, tolerantly: a key this build no longer
    knows, or a value it no longer accepts, is dropped rather than failing the
    session endpoint that reads it."""
    if not isinstance(raw, dict):
        return Preferences()
    try:
        return Preferences.model_validate(raw)
    except ValidationError:
        kept: dict[str, Any] = {}
        for key, value in raw.items():
            if key not in Preferences.model_fields:
                continue
            try:
                Preferences.model_validate({key: value})
            except ValidationError:
                continue
            kept[key] = value
        return Preferences.model_validate(kept)


def avatar_out(user_id: str, avatar_key: str | None, avatar_preset: str | None) -> AvatarOut:
    """Photo, else picked avatar, else initials."""
    if avatar_key:
        # The key ends in the content hash, so the URL changes when the photo
        # does and the response can be cached as immutable.
        version = avatar_key.rsplit("/", 1)[-1].split(".", 1)[0]
        return AvatarOut(kind="photo", url=f"/api/users/{user_id}/avatar?v={version}")
    if avatar_preset in AVATAR_PRESETS:
        return AvatarOut(kind="preset", preset=avatar_preset)
    return AvatarOut()


def valid_timezone(name: str) -> bool:
    if not name or len(name) > 64:
        return False
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


_PHONE = re.compile(r"^\+?[0-9 ().\-]{3,32}$")


def clean_phone(raw: str) -> str | None:
    """Loose on purpose: digits and the usual separators, no country rules.
    Returns None for an invalid number."""
    value = raw.strip()
    return value if _PHONE.match(value) else None


PROFILE_COLUMNS = "timezone, job_title, phone, avatar_key, avatar_preset, preferences"


def profile_from_row(user_id: str, row: Any) -> ProfileFields:
    return ProfileFields(
        timezone=row.timezone,
        job_title=row.job_title,
        phone=row.phone,
        avatar=avatar_out(user_id, row.avatar_key, row.avatar_preset),
        preferences=parse_preferences(row.preferences),
    )


async def load_profile(conn: AsyncConnection, user_id: str) -> ProfileFields:
    row = (
        await conn.execute(
            text(f"SELECT {PROFILE_COLUMNS} FROM users WHERE id = :id"),
            {"id": user_id},
        )
    ).one_or_none()
    return profile_from_row(user_id, row) if row is not None else ProfileFields()
