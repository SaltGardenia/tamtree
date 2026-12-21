"""OAuth2 helpers — authorize URL, code exchange, token refresh."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from typing import Any
from urllib.parse import urlencode, urlparse, urlunparse

from tamtree_plugin_sdk.http_client import SafeHttpClient

__all__ = [
    "OAuthState",
    "authorization_code_form",
    "build_authorize_url",
    "exchange_code",
    "oauth_redirect_uri",
    "oauth_status",
    "parse_token_response",
    "pkce_pair",
    "refresh_access_token",
    "store_oauth_state",
]

_OAUTH_STATUS_CONNECTED = "connected"
_OAUTH_STATUS_EXPIRED = "expired"
_OAUTH_STATUS_PENDING = "pending"
_REFRESH_SKEW_SECONDS = 60


class OAuthState:
    def __init__(
        self, state: str, *, workspace_id: str | None = None, created_at: int | None = None
    ) -> None:
        self.state = state
        self.workspace_id = workspace_id
        self.created_at = created_at

    @classmethod
    def generate(cls, *, workspace_id: str) -> OAuthState:
        return cls(secrets.token_urlsafe(32), workspace_id=workspace_id)

    def is_expired(self, ttl_s: int, *, now: float | None = None) -> bool:
        """An abandoned state must not stay redeemable forever. A state
        with no issue time predates the timestamp and counts as expired."""
        if self.created_at is None:
            return True
        return (time.time() if now is None else now) - self.created_at > ttl_s

    def as_json(self) -> dict[str, str]:
        created_at = self.created_at if self.created_at is not None else int(time.time())
        payload = {"state": self.state, "created_at": str(created_at)}
        if self.workspace_id:
            payload["workspace_id"] = self.workspace_id
        return payload


def oauth_redirect_uri(public_url: str, credential_id: str | None = None) -> str:
    """The redirect URI sent to the IdP — stable for the life of the instance.

    Vendors like LinkedIn and Google require the exact redirect URL to be
    pre-registered on the app, so a per-credential UUID in the path would mean
    re-registering a URL for every credential anyone creates. New authorizes
    therefore always use the id-less form.

    `credential_id` is only for the legacy `/api/oauth/callback/{id}` alias: a
    flow started before this change must be exchanged against the *same* URI it
    sent to authorize, or the vendor rejects the code.
    """
    base = public_url.rstrip("/")
    if credential_id is None:
        return f"{base}/api/oauth/callback"
    return f"{base}/api/oauth/callback/{credential_id}"


def build_authorize_url(
    *,
    authorize_url: str,
    client_id: str,
    redirect_uri: str,
    state: str,
    scopes: str = "",
    client_id_param: str = "client_id",
    extra: dict[str, str] | None = None,
) -> str:
    """`extra` adds parameters such as the PKCE challenge (`pkce_pair`) and an
    OpenID Connect `nonce`; it cannot replace the ones above."""
    query = {
        "response_type": "code",
        client_id_param: client_id,
        "redirect_uri": redirect_uri,
        "state": state,
    }
    if scopes.strip():
        query["scope"] = scopes.strip()
    for key, value in (extra or {}).items():
        query.setdefault(key, value)
    parts = urlparse(authorize_url)
    merged = urlencode(query)
    separator = "&" if parts.query else "?"
    query_string = f"{parts.query}{separator}{merged}" if parts.query else merged
    return urlunparse(parts._replace(query=query_string))


def pkce_pair() -> tuple[str, str]:
    """RFC 7636: a fresh `(code_verifier, S256 code_challenge)`."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def authorization_code_form(
    *,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    client_id_param: str = "client_id",
    code_verifier: str | None = None,
) -> dict[str, str]:
    """The token-endpoint form for an authorization code, with the PKCE
    verifier when the authorize step sent a challenge."""
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        client_id_param: client_id,
        "client_secret": client_secret,
    }
    if code_verifier is not None:
        form["code_verifier"] = code_verifier
    return form


async def exchange_code(
    *,
    token_url: str,
    client_id: str,
    client_secret: str,
    code: str,
    redirect_uri: str,
    block_private: bool,
    client_id_param: str = "client_id",
    code_verifier: str | None = None,
) -> dict[str, str]:
    client = SafeHttpClient(block_private=block_private)
    try:
        response = await client.post(
            token_url,
            data=authorization_code_form(
                client_id=client_id,
                client_secret=client_secret,
                code=code,
                redirect_uri=redirect_uri,
                client_id_param=client_id_param,
                code_verifier=code_verifier,
            ),
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        return parse_token_response(response.json())
    finally:
        await client.aclose()


async def refresh_access_token(
    *,
    token_url: str,
    client_id: str,
    client_secret: str,
    refresh_token: str,
    block_private: bool,
    client_id_param: str = "client_id",
) -> dict[str, str]:
    client = SafeHttpClient(block_private=block_private)
    try:
        response = await client.post(
            token_url,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                client_id_param: client_id,
                "client_secret": client_secret,
            },
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        return parse_token_response(response.json())
    finally:
        await client.aclose()


def parse_token_response(payload: Any) -> dict[str, str]:
    if not isinstance(payload, dict):
        raise ValueError("token response must be a JSON object")
    access = payload.get("access_token")
    if not access:
        raise ValueError("token response missing access_token")
    result: dict[str, str] = {"access_token": str(access)}
    if payload.get("refresh_token"):
        result["refresh_token"] = str(payload["refresh_token"])
    expires_in = payload.get("expires_in")
    if expires_in is not None:
        try:
            expires_at = int(time.time()) + int(expires_in)
        except (TypeError, ValueError) as error:
            raise ValueError("token response expires_in must be an integer") from error
        result["expires_at"] = str(expires_at)
    return result


def oauth_status(auth_kind: str | None, data: dict[str, str]) -> str | None:
    """Connect state for a credential, or `None` when it is not an OAuth one.

    Takes the spec's `auth_kind` rather than the type name so `google_api` and
    contributed types (`linkedin_api`) report status like any other OAuth
    credential instead of showing a permanent em-dash.
    """
    if auth_kind != "oauth2":
        return None
    access = data.get("access_token", "").strip()
    if not access:
        return _OAUTH_STATUS_PENDING
    expires_raw = data.get("expires_at", "").strip()
    if not expires_raw:
        return _OAUTH_STATUS_CONNECTED
    try:
        expires_at = int(expires_raw)
    except ValueError:
        return _OAUTH_STATUS_CONNECTED
    if expires_at <= int(time.time()) + _REFRESH_SKEW_SECONDS:
        # A refresh token means the access token silently auto-refreshes on the
        # next use (`maybe_refresh_oauth_tokens`), so no user action is needed —
        # only a token with no refresh path truly needs a reconnect.
        if data.get("refresh_token", "").strip():
            return _OAUTH_STATUS_CONNECTED
        return _OAUTH_STATUS_EXPIRED
    return _OAUTH_STATUS_CONNECTED


def store_oauth_state(state: OAuthState) -> str:
    import json

    return json.dumps(state.as_json(), separators=(",", ":"))


def load_oauth_state(raw: Any) -> OAuthState | None:
    import json

    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
    elif isinstance(raw, dict):
        parsed = raw
    else:
        return None
    state = parsed.get("state")
    if not isinstance(state, str) or not state:
        return None
    workspace_id = parsed.get("workspace_id")
    try:
        created_at: int | None = int(parsed["created_at"])
    except (KeyError, TypeError, ValueError):
        created_at = None
    return OAuthState(
        state, workspace_id=str(workspace_id) if workspace_id else None, created_at=created_at
    )


def needs_refresh(data: dict[str, str]) -> bool:
    """Whether `maybe_refresh_oauth_tokens` would call the vendor for `data`:
    a refresh token exists and the access token is expired or about to be.

    Cheap and side-effect free, so the read path can ask it before paying for
    the lock a refresh is serialized under.
    """
    expires_raw = data.get("expires_at", "").strip()
    if not data.get("refresh_token", "").strip() or not expires_raw:
        return False
    try:
        expires_at = int(expires_raw)
    except ValueError:
        return False
    return expires_at <= int(time.time()) + _REFRESH_SKEW_SECONDS


async def maybe_refresh_oauth_tokens(
    data: dict[str, str],
    *,
    block_private: bool,
    client_id_param: str = "client_id",
    force: bool = False,
) -> dict[str, str]:
    """Refresh OAuth tokens when access is expired and a refresh token exists.

    `force` refreshes whatever `expires_at` says — the vendor has just refused
    the access token, so the clock is not the authority any more."""
    if not (force or needs_refresh(data)):
        return data
    refresh = data.get("refresh_token", "").strip()
    if not refresh:
        return data
    token_url = data.get("token_url", "").strip()
    client_id = data.get("client_id", "").strip()
    client_secret = data.get("client_secret", "").strip()
    if not (token_url and client_id and client_secret):
        # No IdP config to refresh against (legacy or partial credential) —
        # leave the expired token untouched so it surfaces as needing a
        # reconnect rather than raising a KeyError on the read path.
        return data
    refreshed = await refresh_access_token(
        token_url=token_url,
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh,
        block_private=block_private,
        client_id_param=client_id_param,
    )
    merged = dict(data)
    merged.update(refreshed)
    if "refresh_token" not in refreshed and refresh:
        merged["refresh_token"] = refresh
    return merged
