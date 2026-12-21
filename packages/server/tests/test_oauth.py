"""OAuth2 acceptance: authorize/callback, state CSRF, auto-refresh, mock IdP."""

from __future__ import annotations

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
from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.auth.oauth import load_oauth_state, oauth_status, parse_token_response
from tamtree_server.auth.oauth_api import assert_response_has_no_oauth_secrets
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x09" * 32
PUBLIC_URL = "http://test.local"


class MockIdpTransport(httpx.MockTransport):
    """In-process mock OAuth2 IdP (authorize redirect + token form POST)."""

    def __init__(self) -> None:
        super().__init__(self._handler)
        #: Every `redirect_uri` a token exchange quoted, in order. LinkedIn and
        #: Google reject a code whose exchange quotes a different URI than the
        #: authorize did, so the tests assert on this rather than trusting it.
        self.exchange_redirect_uris: list[str] = []

    def _handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/authorize":
            query = parse_qs(request.url.query.decode())
            redirect_uri = query["redirect_uri"][0]
            state = query["state"][0]
            return httpx.Response(
                302, headers={"Location": f"{redirect_uri}?code=mock-code&state={state}"}
            )
        if request.method == "POST" and path == "/token":
            body = parse_qs(request.content.decode())
            grant_type = body.get("grant_type", [""])[0]
            if grant_type == "authorization_code":
                assert body.get("code", [""])[0] == "mock-code"
                self.exchange_redirect_uris.append(body.get("redirect_uri", [""])[0])
                return httpx.Response(
                    200,
                    json={
                        "access_token": "access-mock",
                        "refresh_token": "refresh-mock",
                        "expires_in": 3600,
                        "token_type": "bearer",
                    },
                )
            if grant_type == "refresh_token":
                assert body.get("refresh_token", [""])[0] == "refresh-mock"
                return httpx.Response(
                    200,
                    json={
                        "access_token": "access-refreshed",
                        "expires_in": 3600,
                        "token_type": "bearer",
                    },
                )
        raise AssertionError(f"unexpected mock IdP request: {request.method} {request.url}")


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
def idp() -> MockIdpTransport:
    return MockIdpTransport()


@pytest.fixture
def oauth_app(
    app_engine: AsyncEngine, crypto: EnvelopeCrypto, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="oauth-test-secret-0123456789abcd"),
        cors_origin=PUBLIC_URL,
    )


@pytest.fixture
async def api(
    oauth_app: FastAPI, idp: MockIdpTransport, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    monkeypatch.setattr(
        "tamtree_server.auth.oauth.SafeHttpClient",
        lambda **kwargs: httpx.AsyncClient(transport=idp, base_url="http://idp"),
    )
    transport = httpx.ASGITransport(app=oauth_app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", follow_redirects=False
    ) as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "OAuth Tester",
                "email": f"oauth-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = register.json()["workspace_id"]
        oauth_app.state.v1.workspace_id = workspace_id
        yield client, workspace_id


async def _create_oauth(client: httpx.AsyncClient, *, name: str = "Slack OAuth") -> dict[str, Any]:
    payload = {
        "name": name,
        "type": "oauth2",
        "data": {
            "client_id": "client-1",
            "client_secret": "secret-1",
            "authorize_url": "http://idp/authorize",
            "token_url": "http://idp/token",
            "scopes": "read",
        },
    }
    response = await client.post("/api/credentials", json=payload, headers=CSRF)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    assert body["oauth_status"] == "pending"
    assert_response_has_no_oauth_secrets(response.text)
    return body


async def _bounce_to_callback(
    client: httpx.AsyncClient, authorize: httpx.Response
) -> httpx.Response:
    """Follow the vendor's redirect back the way a browser would.

    The callback path is taken from the `redirect_uri` the authorize actually
    sent, so these tests keep exercising whatever URL shape ships rather than a
    hardcoded one.
    """
    query = parse_qs(urlparse(authorize.headers["location"]).query)
    return await client.get(
        urlparse(query["redirect_uri"][0]).path,
        params={"code": "mock-code", "state": query["state"][0]},
    )


async def test_authorize_refuses_a_non_http_authorize_url(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The authorize endpoint 302s the browser to the stored URL, so a
    `javascript:` value must be refused rather than followed."""
    client, _ = api
    payload = {
        "name": "Hostile OAuth",
        "type": "oauth2",
        "data": {
            "client_id": "client-1",
            "client_secret": "secret-1",
            "authorize_url": "javascript:alert(document.domain)",
            "token_url": "http://idp/token",
        },
    }
    created = await client.post("/api/credentials", json=payload, headers=CSRF)
    assert created.status_code == 201, created.text
    response = await client.get(f"/api/credentials/{created.json()['id']}/authorize")
    assert response.status_code == 422
    assert "location" not in response.headers


async def test_oauth_type_listed(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    items = (await client.get("/api/credentials/types")).json()["items"]
    oauth = next(item for item in items if item["type"] == "oauth2")
    assert oauth["auth_kind"] == "oauth2"


async def test_authorize_redirect_stores_state(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _create_oauth(client)
    response = await client.get(f"/api/credentials/{created['id']}/authorize")
    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith("http://idp/authorize")
    query = parse_qs(urlparse(location).query)
    assert query["client_id"] == ["client-1"]
    assert query["state"]
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "pending"


async def test_callback_exchanges_code_and_connects(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _create_oauth(client)
    authorize = await client.get(f"/api/credentials/{created['id']}/authorize")
    callback = await _bounce_to_callback(client, authorize)
    assert callback.status_code == 302, callback.text
    assert callback.headers["location"].endswith("/credentials?oauth=connected")
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "connected"
    assert "access_token" not in json.dumps(listed)
    assert_response_has_no_oauth_secrets(json.dumps(listed))


async def test_callback_rejects_bad_state(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await _create_oauth(client)
    await client.get(f"/api/credentials/{created['id']}/authorize")
    callback = await client.get(
        f"/api/oauth/callback/{created['id']}",
        params={"code": "mock-code", "state": "wrong-state"},
    )
    assert callback.status_code == 403


async def test_callback_rejects_an_expired_state(
    api: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A state that was issued but never redeemed stops working after the
    TTL. A negative TTL makes the one just issued already stale."""
    client, _ = api
    created = await _create_oauth(client)
    authorize = await client.get(f"/api/credentials/{created['id']}/authorize")
    monkeypatch.setenv("TAMTREE_OAUTH_STATE_TTL_S", "-1")
    callback = await _bounce_to_callback(client, authorize)
    assert callback.status_code == 403
    assert "expired" in callback.text
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "pending"


def test_a_state_without_an_issue_time_counts_as_expired() -> None:
    assert load_oauth_state({"state": "s"}).is_expired(600)  # type: ignore[union-attr]
    fresh = load_oauth_state({"state": "s", "created_at": "1000"})
    assert fresh is not None
    assert not fresh.is_expired(600, now=1500)
    assert fresh.is_expired(600, now=1601)


async def test_auto_refresh_on_get(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine, crypto: EnvelopeCrypto
) -> None:
    client, workspace_id = api
    created = await _create_oauth(client)
    authorize = await client.get(f"/api/credentials/{created['id']}/authorize")
    await _bounce_to_callback(client, authorize)
    expired_at = str(int(time.time()) - 10)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :workspace_id, true)"),
            {"workspace_id": workspace_id},
        )
        row = (
            await conn.execute(
                text("SELECT data_enc FROM credentials WHERE id = :id"),
                {"id": created["id"]},
            )
        ).first()
        assert row is not None
        aad = credential_aad(workspace_id, created["id"])
        plaintext = await crypto.decrypt(conn, workspace_id, row.data_enc, aad=aad)
        data = json.loads(plaintext)
        data["expires_at"] = expired_at
        data_enc = await crypto.encrypt(
            conn, workspace_id, json.dumps(data, separators=(",", ":")), aad=aad
        )
        await conn.execute(
            text("UPDATE credentials SET data_enc = :data WHERE id = :id"),
            {"data": data_enc, "id": created["id"]},
        )
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "connected"


def test_parse_token_response() -> None:
    parsed = parse_token_response({"access_token": "a", "refresh_token": "r", "expires_in": 60})
    assert parsed["access_token"] == "a"
    assert parsed["refresh_token"] == "r"
    assert int(parsed["expires_at"]) > int(time.time())


def test_oauth_status_states() -> None:
    connected = {
        "access_token": "tok",
        "expires_at": str(int(time.time()) + 3600),
    }
    # Expired but with a refresh token -> auto-refreshes silently, so it reads
    # as connected (no reconnect prompt); without one it needs a reconnect.
    refreshable = {"access_token": "tok", "expires_at": "1", "refresh_token": "r"}
    expired = {"access_token": "tok", "expires_at": "1"}
    assert oauth_status("api_key", {}) is None
    assert oauth_status("oauth2", {"client_id": "x"}) == "pending"
    assert oauth_status("oauth2", connected) == "connected"
    assert oauth_status("oauth2", refreshable) == "connected"
    assert oauth_status("oauth2", expired) == "expired"


async def test_maybe_refresh_missing_idp_config_does_not_raise() -> None:
    """A refreshable-looking credential lacking token_url/client_id/secret must
    degrade to the untouched (expired) token instead of raising KeyError."""
    from tamtree_server.auth.oauth import maybe_refresh_oauth_tokens

    data = {"access_token": "tok", "expires_at": "1", "refresh_token": "r"}
    result = await maybe_refresh_oauth_tokens(data, block_private=False)
    assert result == data


async def test_maybe_refresh_uses_refresh_token_when_config_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With full IdP config, an expired token is refreshed via the mock IdP."""
    from tamtree_server.auth import oauth

    idp = MockIdpTransport()
    monkeypatch.setattr(
        oauth,
        "SafeHttpClient",
        lambda **kwargs: httpx.AsyncClient(transport=idp, base_url="http://idp"),
    )
    data = {
        "access_token": "stale",
        "expires_at": "1",
        "refresh_token": "refresh-mock",
        "token_url": "http://idp/token",
        "client_id": "client-1",
        "client_secret": "secret-1",
    }
    result = await oauth.maybe_refresh_oauth_tokens(data, block_private=False)
    assert result["access_token"] == "access-refreshed"
    assert result["refresh_token"] == "refresh-mock"  # preserved across refresh


# --- named OAuth types: auth_kind, not the type name ------------------
# `oauth2` is one OAuth type among several. `google_api` ships built-in and a
# plugin may contribute `linkedin_api`; both are auth_kind="oauth2" with names
# of their own. Gating the OAuth surface on `row.type == "oauth2"` left those
# creatable but not connectable — 422 on authorize.

LINKEDIN_TYPE = CredentialTypeSpec(
    type="linkedin_api",
    display_name="LinkedIn",
    description="OAuth2 access to the LinkedIn API.",
    auth_kind="oauth2",
    fields=[
        CredentialFieldSpec(name="client_id", label="Client ID", secret=False),
        CredentialFieldSpec(name="client_secret", label="Client secret", secret=True),
        # Fixed by the vendor, so the type answers for them (1.28.0 `default`)
        # instead of every author retyping two URLs exactly.
        CredentialFieldSpec(
            name="authorize_url",
            label="Authorize URL",
            secret=False,
            default="http://idp/authorize",
        ),
        CredentialFieldSpec(
            name="token_url", label="Token URL", secret=False, default="http://idp/token"
        ),
    ],
)


@pytest.fixture
def plugin_oauth_app(
    app_engine: AsyncEngine, crypto: EnvelopeCrypto, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    """Same app, plus a plugin-contributed OAuth type."""
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    registry.register(
        GROUP_CREDENTIAL_TYPES, LINKEDIN_TYPE.type, LINKEDIN_TYPE, plugin="linkedin-connector"
    )
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4()), crypto=crypto),
        auth=AuthDeps(db=app_engine, jwt_secret="oauth-test-secret-0123456789abcd"),
        cors_origin=PUBLIC_URL,
    )


@pytest.fixture
async def plugin_api(
    plugin_oauth_app: FastAPI, idp: MockIdpTransport, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    monkeypatch.setattr(
        "tamtree_server.auth.oauth.SafeHttpClient",
        lambda **kwargs: httpx.AsyncClient(transport=idp, base_url="http://idp"),
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=plugin_oauth_app),
        base_url="http://test",
        follow_redirects=False,
    ) as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "OAuth Tester",
                "email": f"oauth-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = register.json()["workspace_id"]
        plugin_oauth_app.state.v1.workspace_id = workspace_id
        yield client, workspace_id


async def _create_named(
    client: httpx.AsyncClient, type_: str, *, name: str = "Named OAuth"
) -> dict[str, Any]:
    payload = {
        "name": name,
        "type": type_,
        "data": {
            "client_id": "client-1",
            "client_secret": "secret-1",
            "authorize_url": "http://idp/authorize",
            "token_url": "http://idp/token",
        },
    }
    response = await client.post("/api/credentials", json=payload, headers=CSRF)
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    assert_response_has_no_oauth_secrets(response.text)
    return body


async def test_plugin_oauth_type_completes_the_flow(
    plugin_api: tuple[httpx.AsyncClient, str],
) -> None:
    """Test 1 — a contributed `linkedin_api` connects like built-in `oauth2`."""
    client, _ = plugin_api
    created = await _create_named(client, "linkedin_api", name="LinkedIn")
    assert created["auth_kind"] == "oauth2"

    authorize = await client.get(f"/api/credentials/{created['id']}/authorize")
    assert authorize.status_code == 302, authorize.text  # was 422 before wiring

    callback = await _bounce_to_callback(client, authorize)
    assert callback.status_code == 302, callback.text
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "connected"
    assert listed["auth_kind"] == "oauth2"
    assert_response_has_no_oauth_secrets(json.dumps(listed))


async def test_builtin_google_api_completes_the_flow(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Test 1b — the same for shipped `google_api`, so Gmail/Sheets are covered
    without the LinkedIn plugin in-tree. This never worked before."""
    client, _ = api
    created = await _create_named(client, "google_api", name="Gmail")
    assert created["auth_kind"] == "oauth2"

    authorize = await client.get(f"/api/credentials/{created['id']}/authorize")
    assert authorize.status_code == 302, authorize.text

    callback = await _bounce_to_callback(client, authorize)
    assert callback.status_code == 302, callback.text
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "connected"


@pytest.mark.parametrize("type_", ["api_key", "slack_api"])
async def test_non_oauth_types_still_refuse_authorize(
    api: tuple[httpx.AsyncClient, str], type_: str
) -> None:
    """Test 2 — widening the gate to auth_kind must not open it to everything."""
    client, _ = api
    data = {"api_key": "k"} if type_ == "api_key" else {"token": "t"}
    created = await client.post(
        "/api/credentials",
        json={"name": f"{type_} cred", "type": type_, "data": data},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["auth_kind"] != "oauth2"
    assert body["oauth_status"] is None

    authorize = await client.get(f"/api/credentials/{body['id']}/authorize")
    assert authorize.status_code == 422, authorize.text


async def test_plugin_oauth_type_rejects_bad_state(
    plugin_api: tuple[httpx.AsyncClient, str],
) -> None:
    """Test 5 — CSRF still bites on a named type."""
    client, _ = plugin_api
    created = await _create_named(client, "linkedin_api")
    await client.get(f"/api/credentials/{created['id']}/authorize")
    callback = await client.get(
        f"/api/oauth/callback/{created['id']}",
        params={"code": "mock-code", "state": "wrong-state"},
    )
    assert callback.status_code == 403


def test_oauth_status_takes_auth_kind_not_type_name() -> None:
    connected = {"access_token": "tok", "expires_at": str(int(time.time()) + 3600)}
    # The argument is the spec's auth_kind, so a named type reports normally
    # instead of returning None and rendering a permanent em-dash.
    assert oauth_status("oauth2", connected) == "connected"
    assert oauth_status("bearer", connected) is None
    assert oauth_status(None, connected) is None


async def test_stable_callback_url_carries_no_credential_id(
    plugin_api: tuple[httpx.AsyncClient, str], idp: MockIdpTransport
) -> None:
    """Test 3 — one redirect URL per instance, and the exchange quotes it.

    LinkedIn and Google require the redirect URL to be pre-registered on the
    app, so a per-credential UUID in the path made "paste this URL, then
    connect" unusable.
    """
    client, _ = plugin_api
    created = await _create_named(client, "linkedin_api", name="LinkedIn")

    authorize = await client.get(f"/api/credentials/{created['id']}/authorize")
    redirect_uri = parse_qs(urlparse(authorize.headers["location"]).query)["redirect_uri"][0]
    assert redirect_uri == f"{PUBLIC_URL}/api/oauth/callback"
    assert created["id"] not in redirect_uri

    callback = await _bounce_to_callback(client, authorize)
    assert callback.status_code == 302, callback.text
    assert idp.exchange_redirect_uris == [redirect_uri]
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "connected"


async def test_stable_callback_routes_tokens_by_state(
    plugin_api: tuple[httpx.AsyncClient, str],
) -> None:
    """Test 3b — with the id gone from the path, `state` alone picks the row."""
    client, _ = plugin_api
    first = await _create_named(client, "linkedin_api", name="LinkedIn one")
    second = await _create_named(client, "linkedin_api", name="LinkedIn two")

    # Both in flight at once: the callback must land on the second, not the
    # first row the lookup happens to touch.
    await client.get(f"/api/credentials/{first['id']}/authorize")
    authorize = await client.get(f"/api/credentials/{second['id']}/authorize")
    assert parse_qs(urlparse(authorize.headers["location"]).query)["redirect_uri"] == [
        f"{PUBLIC_URL}/api/oauth/callback"
    ]
    callback = await _bounce_to_callback(client, authorize)
    assert callback.status_code == 302, callback.text

    listed = (await client.get("/api/credentials")).json()["items"]
    by_id = {item["id"]: item for item in listed}
    assert by_id[second["id"]]["oauth_status"] == "connected"
    assert by_id[first["id"]]["oauth_status"] == "pending"


async def test_legacy_callback_alias_still_completes(
    plugin_api: tuple[httpx.AsyncClient, str], idp: MockIdpTransport
) -> None:
    """Test 4 — a flow authorized before the deploy comes back to the old path.

    The vendor bounces to whatever URI that authorize sent, so the alias has to
    survive *and* quote the per-credential URI at exchange time — quoting the
    new stable one would make the IdP reject the code.
    """
    client, _ = plugin_api
    created = await _create_named(client, "linkedin_api", name="LinkedIn legacy")
    authorize = await client.get(f"/api/credentials/{created['id']}/authorize")
    state = parse_qs(urlparse(authorize.headers["location"]).query)["state"][0]

    callback = await client.get(
        f"/api/oauth/callback/{created['id']}",
        params={"code": "mock-code", "state": state},
    )
    assert callback.status_code == 302, callback.text
    assert idp.exchange_redirect_uris == [f"{PUBLIC_URL}/api/oauth/callback/{created['id']}"]
    listed = (await client.get("/api/credentials")).json()["items"][0]
    assert listed["oauth_status"] == "connected"


async def test_stable_callback_rejects_unknown_state(
    plugin_api: tuple[httpx.AsyncClient, str],
) -> None:
    """Test 5 (stable path) — a state that matches no in-flight row is 403.

    Looking the row up *by* state would naturally 404; pinning 403 keeps the
    CSRF failure indistinguishable from the old explicit compare.
    """
    client, _ = plugin_api
    created = await _create_named(client, "linkedin_api")
    await client.get(f"/api/credentials/{created['id']}/authorize")
    callback = await client.get(
        "/api/oauth/callback",
        params={"code": "mock-code", "state": "wrong-state"},
    )
    assert callback.status_code == 403, callback.text


async def test_field_defaults_fill_blank_urls_on_create(
    plugin_api: tuple[httpx.AsyncClient, str],
) -> None:
    """Test 6 — client id + secret is the whole form for a vendor-fixed type."""
    client, _ = plugin_api
    created = await client.post(
        "/api/credentials",
        json={
            "name": "LinkedIn defaults",
            "type": "linkedin_api",
            "data": {"client_id": "client-1", "client_secret": "secret-1"},
        },
        headers=CSRF,
    )
    # Without the defaults this is a 422: both URL fields are required.
    assert created.status_code == 201, created.text

    authorize = await client.get(f"/api/credentials/{created.json()['id']}/authorize")
    assert authorize.status_code == 302, authorize.text
    assert authorize.headers["location"].startswith("http://idp/authorize?")
    callback = await _bounce_to_callback(client, authorize)
    assert callback.status_code == 302, callback.text


async def test_field_defaults_never_overwrite_a_supplied_value(
    plugin_api: tuple[httpx.AsyncClient, str],
) -> None:
    """Test 6b — a default answers for a blank field, it does not win over one."""
    client, _ = plugin_api
    created = await client.post(
        "/api/credentials",
        json={
            "name": "LinkedIn tenant",
            "type": "linkedin_api",
            "data": {
                "client_id": "client-1",
                "client_secret": "secret-1",
                "authorize_url": "http://idp/authorize?tenant=acme",
            },
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text

    authorize = await client.get(f"/api/credentials/{created.json()['id']}/authorize")
    assert authorize.status_code == 302, authorize.text
    assert parse_qs(urlparse(authorize.headers["location"]).query)["tenant"] == ["acme"]
