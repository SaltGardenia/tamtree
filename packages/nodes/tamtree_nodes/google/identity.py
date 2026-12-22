"""How a Google connection becomes an access token, and Tamtree's own Google bots.

Two kinds of Google identity end up here.

- **A service account key** someone pasted (`google_service_account`): signed
  into a short-lived token with the key itself (the JWT-bearer grant).
- **A workspace bot** (`google_workspace_bot`): a service account Tamtree made
  for one workspace, in a Google Cloud project the operator runs. It has no key
  at all. Tamtree's own Google identity, the key file `GOOGLE_APPLICATION_CREDENTIALS`
  names, holds the right to act as every bot in that project, and asks Google
  for a short-lived token for one of them when a step needs it. The customer
  stores nothing; they share their sheet with the bot's email.

The bot's email is derived from the workspace id, and the worker refuses a bot
connection whose email is not this workspace's. So a connection copied into
another workspace, or an email edited in the database, can never borrow another
workspace's bot: it is the same confused-deputy guard the AWS role's External
ID gives.

Tokens are cached in worker memory until a minute before they expire, as the
AWS role sessions are: one exchange an hour per identity, not one per call.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote

import jwt
from tamtree_plugin_sdk.http_client import AUTH_REQUEST

__all__ = [
    "BOT_KEY_ENV",
    "GoogleIdentityUnavailable",
    "bot_account_id",
    "bot_token",
    "clear_cache",
    "ensure_workspace_bot",
    "is_workspace_bot",
    "key_token",
    "platform_key",
]

TOKEN_URL: Final = "https://oauth2.googleapis.com/token"
IAM_API: Final = "https://iam.googleapis.com/v1"
IAM_CREDENTIALS_API: Final = "https://iamcredentials.googleapis.com/v1"
CLOUD_PLATFORM: Final = "https://www.googleapis.com/auth/cloud-platform"

#: The standard Google variable: the path of Tamtree's own service account key.
#: That account needs "Service Account Admin" (to create the bots) and "Service
#: Account Token Creator" (to act as them) on the bot project, and nothing else.
BOT_KEY_ENV: Final = "GOOGLE_APPLICATION_CREDENTIALS"

_tokens: dict[tuple[str, str], tuple[float, str]] = {}


class GoogleIdentityUnavailable(Exception):
    """Google, or this instance's setup, said no. The message is for a person."""


# `http` below is anything with httpx's `post`: a step's `ctx.http()` (which
# applies the egress rules), or the server's own client when it makes a bot.


def clear_cache() -> None:
    _tokens.clear()


def _cached(key: tuple[str, str]) -> str | None:
    hit = _tokens.get(key)
    return hit[1] if hit is not None and hit[0] > time.time() else None


# -- a pasted key ------------------------------------------------------------------


async def key_token(http: Any, key: Mapping[str, Any], scopes: Sequence[str]) -> str:
    """A token for a service account key, by the JWT-bearer grant."""
    email = str(key["client_email"])
    scope = " ".join(scopes)
    cached = _cached((email, scope))
    if cached is not None:
        return cached
    now = int(time.time())
    audience = str(key.get("token_uri") or TOKEN_URL)
    assertion = jwt.encode(
        {"iss": email, "scope": scope, "aud": audience, "iat": now, "exp": now + 3600},
        str(key["private_key"]),
        algorithm="RS256",
        headers={"kid": str(key.get("private_key_id", ""))},
    )
    response = await http.post(
        audience,
        data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        # Only obtains a token, so a dry run may make it.
        extensions=AUTH_REQUEST,
    )
    if response.status_code != 200:
        raise GoogleIdentityUnavailable(
            f"Google refused the service account key for {email}. It may have been "
            "deleted or disabled. Create a new key and update the connection."
        )
    body = response.json()
    token = str(body["access_token"])
    _tokens[(email, scope)] = (time.time() + int(body.get("expires_in", 3600)) - 60, token)
    return token


# -- Tamtree's own identity, and the workspace bots ---------------------------------


def platform_key() -> dict[str, Any]:
    """Tamtree's own service account key, from `GOOGLE_APPLICATION_CREDENTIALS`."""
    path = os.environ.get(BOT_KEY_ENV, "").strip()
    if not path:
        raise GoogleIdentityUnavailable(
            "this Tamtree instance has no Google bot set up. Use a Google service account "
            "connection instead, or ask whoever runs Tamtree to set one up."
        )
    try:
        key = json.loads(Path(path).read_text())
    except (OSError, ValueError) as error:
        raise GoogleIdentityUnavailable(
            "this Tamtree instance's Google identity could not be read"
        ) from error
    if not isinstance(key, dict) or not key.get("client_email") or not key.get("private_key"):
        raise GoogleIdentityUnavailable(
            "this Tamtree instance's Google identity is not a service account key"
        )
    return key


def bot_account_id(workspace_id: str) -> str:
    """The bot's account id: Google allows 6 to 30 lowercase letters, digits and
    dashes, starting with a letter. A hash, so the email says nothing about the
    workspace to the person the sheet is shared with."""
    return "tt-" + hashlib.sha256(workspace_id.encode()).hexdigest()[:24]


def is_workspace_bot(email: str, workspace_id: str) -> bool:
    name, _, domain = email.strip().lower().partition("@")
    return name == bot_account_id(workspace_id) and domain.endswith(".iam.gserviceaccount.com")


async def ensure_workspace_bot(http: Any, *, workspace_id: str, project: str) -> str:
    """Create this workspace's bot in `project` if it is not there yet; its email.

    Idempotent: a second connection in the same workspace gets the same bot,
    because there is one bot per workspace, not per connection.
    """
    if not project:
        raise GoogleIdentityUnavailable(
            "this Tamtree instance has no Google bot project set up. Use a Google service "
            "account connection instead."
        )
    account_id = bot_account_id(workspace_id)
    email = f"{account_id}@{project}.iam.gserviceaccount.com"
    token = await key_token(http, platform_key(), [CLOUD_PLATFORM])
    response = await http.post(
        f"{IAM_API}/projects/{quote(project, safe='')}/serviceAccounts",
        json={
            "accountId": account_id,
            "serviceAccount": {
                "displayName": "Tamtree workspace bot",
                "description": f"Reads the Google Sheets shared with workspace {workspace_id}",
            },
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    if response.status_code in (200, 409):  # made now, or made before
        return email
    raise GoogleIdentityUnavailable(
        f"Google would not create this workspace's bot ({response.status_code}). Ask whoever "
        "runs Tamtree to check its Google bot project."
    )


async def bot_token(http: Any, *, email: str, workspace_id: str, scopes: Sequence[str]) -> str:
    """A token for this workspace's bot, made by acting as it."""
    if not is_workspace_bot(email, workspace_id):
        raise GoogleIdentityUnavailable(
            "this Google bot connection belongs to another workspace. Create a new one here."
        )
    scope = " ".join(scopes)
    cached = _cached((email, scope))
    if cached is not None:
        return cached
    platform = await key_token(http, platform_key(), [CLOUD_PLATFORM])
    response = await http.post(
        f"{IAM_CREDENTIALS_API}/projects/-/serviceAccounts/{quote(email, safe='@')}"
        ":generateAccessToken",
        json={"scope": list(scopes), "lifetime": "3600s"},
        headers={"Authorization": f"Bearer {platform}"},
        extensions=AUTH_REQUEST,
    )
    if response.status_code != 200:
        # A bot made seconds ago can take a minute to be usable; Google says 404.
        raise GoogleIdentityUnavailable(
            "Google would not let Tamtree act as this workspace's bot "
            f"({response.status_code}). If the connection is new, wait a minute and try "
            "again; otherwise ask whoever runs Tamtree to check its Google bot project."
        )
    token = str(response.json()["accessToken"])
    _tokens[(email, scope)] = (time.time() + 3600 - 60, token)
    return token
