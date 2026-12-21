"""OAuth vendor parameters and serialized refresh (social-publish, TikTok part A).

Two generic changes, neither naming a vendor:

* `CredentialTypeSpec.client_id_param` — the wire name of the client id in the
  authorize query and the token-endpoint form. TikTok calls it `client_key`; the
  stored field stays `client_id`, and the default keeps every existing type
  byte-for-byte unchanged.
* The refresh on the credential read path runs under a per-credential advisory
  lock and re-reads once it holds it, so two steps reading an expiring
  credential at once make **one** vendor call. Vendors that rotate the refresh
  token on use (TikTok) retire the old one immediately; without the lock the
  loser of the race stores a dead token.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.credential_types import CredentialFieldSpec, CredentialTypeSpec
from tamtree_plugin_sdk.groups import GROUP_CREDENTIAL_TYPES
from tamtree_server.auth import oauth
from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x0a" * 32
PUBLIC_URL = "http://test.local"

#: A vendor-shaped type exercising the new field — named for no vendor.
KEYED_TYPE = CredentialTypeSpec(
    type="keyed_oauth",
    display_name="Keyed OAuth",
    description="OAuth2 whose client id travels as `client_key`.",
    auth_kind="oauth2",
    client_id_param="client_key",
    fields=[
        CredentialFieldSpec(name="client_id", label="Client key", secret=False),
        CredentialFieldSpec(name="client_secret", label="Client secret", secret=True),
        CredentialFieldSpec(
            name="authorize_url",
            label="Authorize URL",
            required=False,
            default="http://idp/authorize",
        ),
        CredentialFieldSpec(
            name="token_url", label="Token URL", required=False, default="http://idp/token"
        ),
        CredentialFieldSpec(
            name="scopes", label="Scopes", required=False, default="user.info.basic,video.upload"
        ),
    ],
)


class RotatingIdp:
    """A mock IdP that names the client `client_key` and rotates refresh tokens.

    A refresh presenting anything but the latest refresh token is refused, the
    way a rotating vendor refuses a retired one. `refreshes` counts the calls
    that reached it.
    """

    def __init__(self, *, delay_s: float = 0.0) -> None:
        self.delay_s = delay_s
        self.refreshes = 0
        self.current_refresh = "refresh-0"
        self.forms: list[dict[str, str]] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.forms.append(form)
            if form.get("client_key") != "client-1" or "client_id" in form:
                return httpx.Response(400, json={"error": "invalid_client"})
            if form["grant_type"] == "authorization_code":
                return httpx.Response(200, json=self._tokens())
            if form["grant_type"] == "refresh_token":
                await asyncio.sleep(self.delay_s)  # widen the race window
                if form.get("refresh_token") != self.current_refresh:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                self.refreshes += 1
                return httpx.Response(200, json=self._tokens(rotate=True))
        raise AssertionError(f"unexpected IdP request: {request.method} {request.url}")

    def _tokens(self, *, rotate: bool = False) -> dict[str, Any]:
        if rotate:
            self.current_refresh = f"refresh-{self.refreshes}"
        return {
            "access_token": f"access-{self.refreshes}",
            "refresh_token": self.current_refresh,
            "expires_in": 86400,
        }

    def client(self, **_: Any) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle))


# -- unit: the wire name -------------------------------------------------------


def test_authorize_url_uses_the_declared_client_id_name() -> None:
    url = oauth.build_authorize_url(
        authorize_url="https://vendor/auth",
        client_id="client-1",
        redirect_uri="http://test.local/api/oauth/callback",
        state="s",
        scopes="a,b",
        client_id_param="client_key",
    )
    query = parse_qs(urlparse(url).query)
    assert query["client_key"] == ["client-1"]
    assert "client_id" not in query
    assert query["scope"] == ["a,b"]  # passed through verbatim, separator and all


def test_the_default_is_still_client_id() -> None:
    url = oauth.build_authorize_url(
        authorize_url="https://vendor/auth", client_id="c", redirect_uri="r", state="s"
    )
    assert parse_qs(urlparse(url).query)["client_id"] == ["c"]
    spec = CredentialTypeSpec(type="t", display_name="T", description="", auth_kind="oauth2")
    assert spec.client_id_param == "client_id"


async def test_refresh_sends_the_declared_client_id_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    idp = RotatingIdp()
    monkeypatch.setattr(oauth, "SafeHttpClient", idp.client)
    data = {
        "access_token": "stale",
        "expires_at": "1",
        "refresh_token": "refresh-0",
        "token_url": "http://idp/token",
        "client_id": "client-1",
        "client_secret": "secret-1",
    }
    result = await oauth.maybe_refresh_oauth_tokens(
        data, block_private=False, client_id_param="client_key"
    )
    assert result["refresh_token"] == "refresh-1"  # the rotated one is stored
    assert idp.forms[0]["client_key"] == "client-1"


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        ({"refresh_token": "r", "expires_at": "1"}, True),
        ({"refresh_token": "r", "expires_at": str(int(time.time()) + 3600)}, False),
        ({"expires_at": "1"}, False),  # nothing to refresh with
        ({"refresh_token": "r"}, False),  # no expiry recorded
        ({"refresh_token": "r", "expires_at": "soon"}, False),
    ],
)
def test_needs_refresh(data: dict[str, str], expected: bool) -> None:
    assert oauth.needs_refresh(data) is expected


# -- integration: connect, then race two reads --------------------------------


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def registry(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> PluginRegistry:
    # Configure before discovering: discovery registers the envelope provider,
    # which captures the engine and crypto it is configured with at that moment.
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    registry.register(GROUP_CREDENTIAL_TYPES, KEYED_TYPE.type, KEYED_TYPE, plugin="keyed-test")
    return registry


@pytest.fixture
def app(
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    registry: PluginRegistry,
    monkeypatch: pytest.MonkeyPatch,
) -> FastAPI:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="oauth-test-secret-0123456789abcd"),
        cors_origin=PUBLIC_URL,
    )


@pytest.fixture
def idp(monkeypatch: pytest.MonkeyPatch) -> RotatingIdp:
    idp = RotatingIdp(delay_s=0.2)
    monkeypatch.setattr(oauth, "SafeHttpClient", idp.client)
    return idp


@pytest.fixture
async def connected(
    app: FastAPI, idp: RotatingIdp
) -> AsyncIterator[tuple[httpx.AsyncClient, str, str]]:
    """A workspace with one `keyed_oauth` credential, connected through the API."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test", follow_redirects=False
    ) as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Keyed Tester",
                "email": f"keyed-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = register.json()["workspace_id"]
        app.state.v1.workspace_id = workspace_id
        created = await client.post(
            "/api/credentials",
            json={
                "name": "Keyed",
                "type": "keyed_oauth",
                "data": {"client_id": "client-1", "client_secret": "secret-1"},
            },
            headers=CSRF,
        )
        assert created.status_code == 201, created.text
        credential_id = created.json()["id"]

        authorize = await client.get(f"/api/credentials/{credential_id}/authorize")
        assert authorize.status_code == 302, authorize.text
        query = parse_qs(urlparse(authorize.headers["location"]).query)
        assert query["client_key"] == ["client-1"]
        assert "client_id" not in query
        callback = await client.get(
            urlparse(query["redirect_uri"][0]).path,
            params={"code": "mock-code", "state": query["state"][0]},
        )
        assert callback.status_code == 302, callback.text
        yield client, workspace_id, credential_id


async def _expire(
    engine: AsyncEngine, crypto: EnvelopeCrypto, workspace_id: str, credential_id: str
) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT data_enc FROM credentials WHERE id = :id"), {"id": credential_id}
            )
        ).first()
        assert row is not None
        aad = credential_aad(workspace_id, credential_id)
        data = json.loads(await crypto.decrypt(conn, workspace_id, row.data_enc, aad=aad))
        data["expires_at"] = str(int(time.time()) - 10)
        blob = await crypto.encrypt(conn, workspace_id, json.dumps(data), aad=aad)
        await conn.execute(
            text("UPDATE credentials SET data_enc = :d WHERE id = :id"),
            {"d": blob, "id": credential_id},
        )


async def test_connect_exchanges_with_the_declared_client_id_name(
    connected: tuple[httpx.AsyncClient, str, str], idp: RotatingIdp
) -> None:
    client, _, _ = connected
    assert idp.forms[0]["grant_type"] == "authorization_code"
    assert idp.forms[0]["client_key"] == "client-1"
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "connected"


async def test_concurrent_reads_of_an_expiring_credential_refresh_once(
    connected: tuple[httpx.AsyncClient, str, str],
    idp: RotatingIdp,
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    registry: PluginRegistry,
) -> None:
    _, workspace_id, credential_id = connected
    await _expire(app_engine, crypto, workspace_id, credential_id)
    provider = EnvelopeEncryptionProvider(app_engine, crypto, registry=registry)

    first, second = await asyncio.gather(
        provider.get(workspace_id, credential_id), provider.get(workspace_id, credential_id)
    )

    assert idp.refreshes == 1  # the waiter found the fresh token and did not call
    assert first["access_token"] == second["access_token"] == "access-1"
    assert first["refresh_token"] == second["refresh_token"] == idp.current_refresh
    stored = await provider.get(workspace_id, credential_id)
    assert stored["refresh_token"] == idp.current_refresh  # not a retired token


async def test_a_fresh_credential_takes_no_lock_and_makes_no_call(
    connected: tuple[httpx.AsyncClient, str, str],
    idp: RotatingIdp,
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    registry: PluginRegistry,
) -> None:
    _, workspace_id, credential_id = connected
    provider = EnvelopeEncryptionProvider(app_engine, crypto, registry=registry)
    data = await provider.get(workspace_id, credential_id)
    assert data["access_token"] == "access-0"
    assert idp.refreshes == 0


# -- refresh on refusal (2.5.0) ------------------------------------------------


async def test_a_refused_token_is_refreshed_though_the_clock_calls_it_good(
    connected: tuple[httpx.AsyncClient, str, str],
    idp: RotatingIdp,
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    registry: PluginRegistry,
) -> None:
    _, workspace_id, credential_id = connected
    provider = EnvelopeEncryptionProvider(app_engine, crypto, registry=registry)
    rejected = await provider.get(workspace_id, credential_id)  # access-0, a day to go

    fresh = await provider.refresh(workspace_id, credential_id, rejected=rejected)

    assert fresh is not None and fresh["access_token"] == "access-1"
    assert idp.refreshes == 1
    stored = await provider.get(workspace_id, credential_id)
    assert stored["access_token"] == "access-1"
    assert stored["refresh_token"] == idp.current_refresh


async def test_the_worker_role_can_store_a_refreshed_token(
    connected: tuple[httpx.AsyncClient, str, str],
    idp: RotatingIdp,
    engine_role_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    registry: PluginRegistry,
) -> None:
    """Steps read credentials on the worker, as `tamtree_engine`, and a refresh
    writes the new tokens back from there. As the app role this always worked;
    as the worker's it failed with "permission denied for table credentials"
    until 1791100000."""
    _, workspace_id, credential_id = connected
    provider = EnvelopeEncryptionProvider(engine_role_engine, crypto, registry=registry)
    rejected = await provider.get(workspace_id, credential_id)

    fresh = await provider.refresh(workspace_id, credential_id, rejected=rejected)

    assert fresh is not None and fresh["access_token"] == "access-1"
    assert (await provider.get(workspace_id, credential_id))["access_token"] == "access-1"


async def test_steps_refused_together_refresh_once(
    connected: tuple[httpx.AsyncClient, str, str],
    idp: RotatingIdp,
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    registry: PluginRegistry,
) -> None:
    _, workspace_id, credential_id = connected
    provider = EnvelopeEncryptionProvider(app_engine, crypto, registry=registry)
    rejected = await provider.get(workspace_id, credential_id)

    first, second = await asyncio.gather(
        provider.refresh(workspace_id, credential_id, rejected=rejected),
        provider.refresh(workspace_id, credential_id, rejected=rejected),
    )

    # The waiter found a different token stored and took it: a second refresh
    # with the rotated-out token would have been refused, killing the grant.
    assert idp.refreshes == 1
    assert first is not None and second is not None
    assert first["access_token"] == second["access_token"] == "access-1"


async def test_a_refused_refresh_returns_nothing_and_keeps_the_credential(
    connected: tuple[httpx.AsyncClient, str, str],
    idp: RotatingIdp,
    app_engine: AsyncEngine,
    crypto: EnvelopeCrypto,
    registry: PluginRegistry,
) -> None:
    _, workspace_id, credential_id = connected
    provider = EnvelopeEncryptionProvider(app_engine, crypto, registry=registry)
    rejected = await provider.get(workspace_id, credential_id)
    idp.current_refresh = "revoked-elsewhere"  # the grant is dead at the IdP

    assert await provider.refresh(workspace_id, credential_id, rejected=rejected) is None
    assert (await provider.get(workspace_id, credential_id)) == rejected
