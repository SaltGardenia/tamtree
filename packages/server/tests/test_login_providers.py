"""Sign-in through identity providers (`login_providers.py`, `login_accounts.py`,
`identities.py`), against a fake issuer: a local RSA key, its JWKS, discovery,
and signed ID tokens. GitHub against a fake REST API."""

import base64
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.login_accounts import parse_domain_map
from tamtree_server.auth.login_providers import (
    ProviderConfig,
    ProviderRuntime,
    _safe_return_to,
    providers_from_settings,
)
from tamtree_server.auth.mfa import TOTP_PERIOD_S, totp_code
from tamtree_server.auth.session import MFA_PENDING_COOKIE, SESSION_COOKIE, AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import V1Deps

JWT_SECRET = "providers-test-secret-0123456789ab"
CSRF = {"X-Tamtree-Client": "studio"}
PASSWORD = "correct horse ok"
ISSUER = "https://idp.test"
MS_TEMPLATE = "https://login.microsoftonline.com/{tenantid}/v2.0"
MS_DISCOVERY = (
    "https://login.microsoftonline.com/organizations/v2.0/.well-known/openid-configuration"
)
TENANT = "11111111-2222-3333-4444-555555555555"


# -- the fake web ---------------------------------------------------------------


class FakeWeb:
    """An `HttpFetcher` standing in for the providers. Each sign-in's claims
    are set with `next_claims`; the nonce comes from the authorize URL."""

    def __init__(self) -> None:
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        self.jwks = {"keys": [{**jwk, "kid": "k1", "alg": "RS256", "use": "sig"}]}
        self.claims: dict[str, Any] = {}
        self.nonce = ""
        self.sign_with: tuple[Any, str] | None = None  # (key, alg) override
        self.github_user: dict[str, Any] = {}
        self.github_emails: list[dict[str, Any]] = []
        self.forms: list[dict[str, str]] = []

    def discovery(self, issuer: str, *, advertised: str | None = None) -> dict[str, str]:
        return {
            "issuer": advertised or issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "jwks_uri": f"{issuer}/jwks",
        }

    async def get_json(self, url: str, *, headers: dict[str, str] | None = None) -> Any:
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return self.discovery(ISSUER)
        if url == MS_DISCOVERY:
            ms = "https://login.microsoftonline.com/organizations/v2.0"
            return self.discovery(ms, advertised=MS_TEMPLATE)
        if url.endswith("/jwks"):
            return self.jwks
        if url == "https://api.github.test/user":
            return self.github_user
        if url == "https://api.github.test/user/emails":
            return self.github_emails
        raise AssertionError(f"unexpected GET {url}")

    async def post_form(self, url: str, data: dict[str, str]) -> Any:
        self.forms.append(data)
        assert data["code_verifier"]  # PKCE on every exchange
        if url.startswith("https://github.test/"):
            return {"access_token": "gh-token", "token_type": "bearer"}
        now = int(time.time())
        claims = {"iat": now, "exp": now + 300, "nonce": self.nonce, **self.claims}
        key, alg = self.sign_with or (self.key, "RS256")
        id_token = jwt.encode(claims, key, algorithm=alg, headers={"kid": "k1"})
        return {"access_token": "at", "token_type": "Bearer", "id_token": id_token}


OIDC = ProviderConfig(
    id="oidc",
    label="Acme SSO",
    icon="key",
    kind="oidc",
    client_id="client-1",
    client_secret="secret-1",
    scopes="openid email profile",
    issuer=ISSUER,
    block_private=False,
)
MICROSOFT = ProviderConfig(
    id="microsoft",
    label="Microsoft",
    icon="microsoft",
    kind="oidc",
    client_id="ms-client",
    client_secret="ms-secret",
    scopes="openid email profile",
    issuer="https://login.microsoftonline.com/organizations/v2.0",
    discovery_url=MS_DISCOVERY,
    tenant_issuer=True,
    subject_claims=("oid",),
    trust_email=False,
)
GITHUB = ProviderConfig(
    id="github",
    label="GitHub",
    icon="github",
    kind="github",
    client_id="gh-client",
    client_secret="gh-secret",
    scopes="read:user user:email",
    issuer="https://github.test",
    api_url="https://api.github.test",
)


@pytest.fixture
def web() -> FakeWeb:
    return FakeWeb()


@pytest.fixture
def app(app_engine: AsyncEngine, web: FakeWeb) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    application = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret=JWT_SECRET, crypto=EnvelopeCrypto(b"k" * 32)),
    )
    application.state.registry = registry
    application.state.login_providers = {c.id: c for c in (OIDC, MICROSOFT, GITHUB)}
    application.state.login_runtime = ProviderRuntime(fetcher=web)
    return application


@pytest.fixture
async def clients(app: FastAPI) -> AsyncIterator[Any]:
    opened: list[httpx.AsyncClient] = []

    def make() -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app=app, client=("203.0.113.21", 40000))
        client = httpx.AsyncClient(transport=transport, base_url="http://localhost:5173")
        opened.append(client)
        return client

    yield make
    for client in opened:
        await client.aclose()


def _email() -> str:
    return f"sso-{uuid.uuid4().hex[:10]}@acme.test"


async def _register(client: httpx.AsyncClient, email: str) -> dict[str, Any]:
    response = await client.post(
        "/api/auth/register",
        json={"name": "Ada", "email": email, "password": PASSWORD},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    return dict(response.json())


async def _sign_in(
    client: httpx.AsyncClient,
    web: FakeWeb,
    provider: str = "oidc",
    *,
    claims: dict[str, Any] | None = None,
    intent: str = "login",
    body: dict[str, Any] | None = None,
    tamper_state: bool = False,
) -> httpx.Response:
    """Start, then come back to the callback as the provider would. Returns
    the callback's redirect."""
    start = await client.post(
        f"/api/auth/providers/{provider}/{intent}", json=body or {}, headers=CSRF
    )
    assert start.status_code == 200, start.text
    query = parse_qs(urlparse(start.json()["authorize_url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    web.nonce = query.get("nonce", [""])[0]
    web.claims = claims or {}
    state = "forged" if tamper_state else query["state"][0]
    return await client.get(
        f"/api/auth/callback/{provider}", params={"code": "the-code", "state": state}
    )


def _oidc_claims(sub: str, email: str, **extra: Any) -> dict[str, Any]:
    return {
        "iss": ISSUER,
        "aud": "client-1",
        "sub": sub,
        "email": email,
        "email_verified": True,
        "name": "Ada Lovelace",
        **extra,
    }


def _where(response: httpx.Response) -> tuple[str, dict[str, list[str]]]:
    assert response.status_code == 303, response.text
    location = urlparse(response.headers["location"])
    assert not location.netloc  # always a path on this site
    return location.path, parse_qs(location.query)


# -- configuration ---------------------------------------------------------------


def test_nothing_configured_means_no_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(Settings.model_fields):
        alias = str(Settings.model_fields[key].validation_alias)
        if alias.startswith("TAMTREE_AUTH_"):
            monkeypatch.delenv(alias, raising=False)
    assert providers_from_settings(Settings()) == {}


def test_providers_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {
        "TAMTREE_AUTH_GOOGLE_CLIENT_ID": "g",
        "TAMTREE_AUTH_GOOGLE_CLIENT_SECRET": "gs",
        "TAMTREE_AUTH_GOOGLE_HOSTED_DOMAIN": "acme.test",
        "TAMTREE_AUTH_GITHUB_CLIENT_ID": "h",
        "TAMTREE_AUTH_GITHUB_CLIENT_SECRET": "hs",
        "TAMTREE_AUTH_GITHUB_BASE_URL": "https://github.acme.test/",
        "TAMTREE_AUTH_GITLAB_CLIENT_ID": "l",  # no secret: not configured
        "TAMTREE_AUTH_MICROSOFT_CLIENT_ID": "m",
        "TAMTREE_AUTH_MICROSOFT_CLIENT_SECRET": "ms",
        "TAMTREE_AUTH_OIDC_ISSUER": "https://sso.acme.test/",
        "TAMTREE_AUTH_OIDC_CLIENT_ID": "o",
        "TAMTREE_AUTH_OIDC_CLIENT_SECRET": "os",
        "TAMTREE_AUTH_OIDC_LABEL": "Acme",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    providers = providers_from_settings(Settings())
    assert sorted(providers) == ["github", "google", "microsoft", "oidc"]
    assert providers["google"].extra_authorize_params == {"hd": "acme.test"}
    assert providers["github"].issuer == "https://github.acme.test"
    assert providers["github"].api_url == "https://github.acme.test/api/v3"
    assert providers["microsoft"].issuer.endswith("/organizations/v2.0")
    assert providers["microsoft"].trust_email is False
    assert providers["oidc"].issuer == "https://sso.acme.test"
    assert providers["oidc"].label == "Acme"
    assert not any(p.enforces_second_factor for p in providers.values())


def test_domain_map_parsing_skips_bad_entries() -> None:
    grants = parse_domain_map(
        "Acme.test=ws-1:editor, bad, other.test=ws-2:owner, x.test=ws-3:viewer"
    )
    assert {d: (g.workspace_id, g.role) for d, g in grants.items()} == {
        "acme.test": ("ws-1", "editor"),
        "x.test": ("ws-3", "viewer"),  # an owner grant by domain is refused
    }


@pytest.mark.parametrize(
    ("value", "safe"),
    [
        ("/flows/1", "/flows/1"),
        ("//evil.test", None),
        ("https://evil.test", None),
        ("/\\evil", None),
    ],
)
def test_return_to_is_a_path_on_this_site(value: str, safe: str | None) -> None:
    assert _safe_return_to(value) == safe


async def test_the_login_page_lists_providers_without_secrets(clients: Any) -> None:
    listed = (await clients().get("/api/auth/providers")).json()
    assert listed["items"][0] == {"id": "oidc", "label": "Acme SSO", "icon": "key"}
    assert "secret" not in str(listed)


# -- OpenID Connect ----------------------------------------------------------------


async def test_a_verified_email_links_and_the_identity_signs_in_after(
    clients: Any, web: FakeWeb
) -> None:
    client = clients()
    email = _email()
    registered = await _register(client, email)
    client.cookies.clear()

    path, _ = _where(await _sign_in(client, web, claims=_oidc_claims("u-1", email)))
    assert path == "/"
    me = (await client.get("/api/auth/me")).json()
    assert me["id"] == registered["id"]

    # Next time the identity alone is enough, whatever email it now asserts.
    client.cookies.clear()
    later = _oidc_claims("u-1", "changed@elsewhere.test", email_verified=False)
    assert _where(await _sign_in(client, web, claims=later))[0] == "/"
    assert (await client.get("/api/auth/me")).json()["id"] == registered["id"]

    listed = (await client.get("/api/auth/identities")).json()
    assert [(i["provider"], i["email_at_link"]) for i in listed["items"]] == [("oidc", email)]
    assert listed["items"][0]["last_login_at"] is not None


@pytest.mark.parametrize(
    "tamper",
    [
        {"aud": "someone-else"},
        {"iss": "https://evil.test"},
        {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
        {"nonce": "replayed"},
    ],
    ids=["bad-aud", "wrong-issuer", "expired", "bad-nonce"],
)
async def test_a_bad_id_token_is_refused(
    clients: Any, web: FakeWeb, tamper: dict[str, Any]
) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    client.cookies.clear()
    claims = {**_oidc_claims("u-bad", email), **tamper}
    path, query = _where(await _sign_in(client, web, claims=claims))
    assert (path, query) == ("/login", {"error": ["failed"]})
    assert SESSION_COOKIE not in client.cookies


async def test_a_symmetric_or_foreign_signature_is_refused(clients: Any, web: FakeWeb) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    client.cookies.clear()
    web.sign_with = ("secret-1", "HS256")  # the client secret, which the install knows
    assert _where(await _sign_in(client, web, claims=_oidc_claims("u-hs", email)))[1] == {
        "error": ["failed"]
    }
    web.sign_with = (rsa.generate_private_key(public_exponent=65537, key_size=2048), "RS256")
    assert _where(await _sign_in(client, web, claims=_oidc_claims("u-rs", email)))[1] == {
        "error": ["failed"]
    }


async def test_a_forged_state_or_missing_flow_is_refused(clients: Any, web: FakeWeb) -> None:
    client = clients()
    response = await _sign_in(client, web, claims=_oidc_claims("u-s", _email()), tamper_state=True)
    assert _where(response) == ("/login", {"error": ["expired"]})
    fresh = clients()
    no_flow = await fresh.get("/api/auth/callback/oidc", params={"code": "c", "state": "s"})
    assert _where(no_flow) == ("/login", {"error": ["expired"]})
    cancelled = await fresh.get("/api/auth/callback/oidc", params={"error": "access_denied"})
    assert _where(cancelled) == ("/login", {"error": ["cancelled"]})


async def test_an_unverified_email_neither_links_nor_signs_up(clients: Any, web: FakeWeb) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    client.cookies.clear()
    claims = _oidc_claims("u-unv", email, email_verified=False)
    assert _where(await _sign_in(client, web, claims=claims))[1] == {"error": ["link_required"]}
    stranger = _oidc_claims("u-unv2", _email(), email_verified=False)
    assert _where(await _sign_in(client, web, claims=stranger))[1] == {
        "error": ["unverified_email"]
    }


async def test_an_unknown_person_without_an_invite_is_refused(
    clients: Any, web: FakeWeb, admin_engine: AsyncEngine
) -> None:
    email = _email()
    response = await _sign_in(clients(), web, claims=_oidc_claims("u-new", email))
    assert _where(response) == ("/login", {"error": ["no_account"]})
    async with admin_engine.connect() as conn:
        count = (
            await conn.execute(text("SELECT count(*) FROM users WHERE email = :e"), {"e": email})
        ).scalar_one()
    assert count == 0  # no account was left behind


async def test_an_invite_is_redeemed_through_a_provider(clients: Any, web: FakeWeb) -> None:
    owner, invitee = clients(), clients()
    await _register(owner, _email())
    email = _email()
    invite = await owner.post(
        "/api/workspaces/invites", json={"email": email, "role": "editor"}, headers=CSRF
    )
    token = invite.json()["token"]
    response = await _sign_in(
        invitee, web, claims=_oidc_claims("u-inv", email), body={"invite_token": token}
    )
    assert _where(response)[0] == "/"
    me = (await invitee.get("/api/auth/me")).json()
    assert me["email"] == email and me["role"] == "editor"
    assert me["workspace_id"] == (await owner.get("/api/auth/me")).json()["workspace_id"]

    # Used once: the same invite does not admit a second person.
    again = await _sign_in(
        clients(), web, claims=_oidc_claims("u-inv2", _email()), body={"invite_token": token}
    )
    assert _where(again)[1] == {"error": ["invite_invalid"]}


async def test_the_domain_map_admits_a_new_person(
    clients: Any, web: FakeWeb, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = clients()
    await _register(owner, _email())
    workspace_id = (await owner.get("/api/auth/me")).json()["workspace_id"]
    domain = f"{uuid.uuid4().hex[:8]}.test"
    monkeypatch.setenv("TAMTREE_AUTH_DOMAIN_MAP", f"{domain}={workspace_id}:viewer")
    newcomer = clients()
    email = f"new@{domain}"
    assert _where(await _sign_in(newcomer, web, claims=_oidc_claims("u-dom", email)))[0] == "/"
    me = (await newcomer.get("/api/auth/me")).json()
    assert (me["email"], me["workspace_id"], me["role"]) == (email, workspace_id, "viewer")


async def test_a_second_factor_is_still_asked_after_a_provider(clients: Any, web: FakeWeb) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    start = await client.post("/api/auth/mfa/totp/start", json={"password": PASSWORD}, headers=CSRF)
    raw = start.json()["secret"]
    secret = base64.b32decode(raw + "=" * (-len(raw) % 8))
    step = int(time.time() // TOTP_PERIOD_S)
    confirm = await client.post(
        "/api/auth/mfa/totp/confirm", json={"code": totp_code(secret, step)}, headers=CSRF
    )
    assert confirm.status_code == 200
    client.cookies.clear()

    response = await _sign_in(client, web, claims=_oidc_claims("u-mfa", email))
    assert _where(response) == ("/login", {"step": ["mfa"]})
    assert SESSION_COOKIE not in client.cookies and MFA_PENDING_COOKIE in client.cookies
    verified = await client.post(
        "/api/auth/mfa/verify", json={"code": totp_code(secret, step + 1)}, headers=CSRF
    )
    assert verified.status_code == 200, verified.text


async def test_microsoft_checks_the_tenant_issuer_and_never_links_by_email(
    clients: Any, web: FakeWeb
) -> None:
    client = clients()
    email = _email()
    await _register(client, email)
    client.cookies.clear()
    issuer = MS_TEMPLATE.replace("{tenantid}", TENANT)
    claims = {
        "iss": issuer,
        "aud": "ms-client",
        "tid": TENANT,
        "oid": "oid-1",
        "sub": "pairwise",
        "email": email,
        "xms_edov": True,
    }
    # A matching email does not link (the claim is set by the tenant's admin).
    assert _where(await _sign_in(client, web, "microsoft", claims=claims))[1] == {
        "error": ["link_required"]
    }
    # The issuer must be the token's own tenant.
    other = {**claims, "iss": MS_TEMPLATE.replace("{tenantid}", str(uuid.uuid4()))}
    assert _where(await _sign_in(client, web, "microsoft", claims=other))[1] == {
        "error": ["failed"]
    }

    # Linked from the profile instead, it signs in as tenant issuer + oid.
    await client.post("/api/auth/login", json={"email": email, "password": PASSWORD}, headers=CSRF)
    assert _where(await _sign_in(client, web, "microsoft", claims=claims, intent="link")) == (
        "/account",
        {"linked": ["microsoft"]},
    )
    client.cookies.clear()
    assert _where(await _sign_in(client, web, "microsoft", claims=claims))[0] == "/"
    identities = (await client.get("/api/auth/identities")).json()["items"]
    assert [(i["issuer"]) for i in identities] == [issuer]


# -- GitHub ------------------------------------------------------------------------


async def test_github_links_by_verified_primary_email_and_survives_a_rename(
    clients: Any, web: FakeWeb
) -> None:
    client = clients()
    email = _email()
    registered = await _register(client, email)
    client.cookies.clear()
    gh_id = int(uuid.uuid4().int % 10**9)
    web.github_user = {"id": gh_id, "login": "ada", "name": "Ada"}
    web.github_emails = [
        {"email": "old@x.test", "primary": False, "verified": True},
        {"email": email, "primary": True, "verified": True},
    ]
    assert _where(await _sign_in(client, web, "github"))[0] == "/"
    assert (await client.get("/api/auth/me")).json()["id"] == registered["id"]

    client.cookies.clear()
    web.github_user = {"id": gh_id, "login": "ada-renamed", "name": "Ada"}
    web.github_emails = []
    assert _where(await _sign_in(client, web, "github"))[0] == "/"
    assert (await client.get("/api/auth/me")).json()["id"] == registered["id"]


async def test_github_without_a_verified_primary_email_cannot_link_or_redeem(
    clients: Any, web: FakeWeb
) -> None:
    owner, client = clients(), clients()
    await _register(owner, _email())
    email = _email()
    await _register(client, email)
    client.cookies.clear()
    web.github_user = {"id": int(uuid.uuid4().int % 10**9), "login": "x"}
    web.github_emails = [{"email": email, "primary": True, "verified": False}]
    assert _where(await _sign_in(client, web, "github"))[1] == {"error": ["unverified_email"]}

    invited = _email()
    token = (
        await owner.post(
            "/api/workspaces/invites", json={"email": invited, "role": "editor"}, headers=CSRF
        )
    ).json()["token"]
    web.github_emails = [{"email": invited, "primary": True, "verified": False}]
    response = await _sign_in(clients(), web, "github", body={"invite_token": token})
    assert _where(response)[1] == {"error": ["unverified_email"]}


# -- linking and unlinking -----------------------------------------------------------


async def test_link_from_profile_and_one_identity_cannot_serve_two_accounts(
    clients: Any, web: FakeWeb
) -> None:
    first, second = clients(), clients()
    await _register(first, _email())
    await _register(second, _email())
    claims = _oidc_claims("u-shared", "whoever@acme.test")
    assert _where(await _sign_in(first, web, claims=claims, intent="link")) == (
        "/account",
        {"linked": ["oidc"]},
    )
    assert _where(await _sign_in(second, web, claims=claims, intent="link")) == (
        "/account",
        {"link_error": ["identity_taken"]},
    )
    # Linking needs a session.
    anonymous = await clients().post("/api/auth/providers/oidc/link", json={}, headers=CSRF)
    assert anonymous.status_code == 401


async def test_unlink_but_never_the_last_way_in(
    clients: Any, web: FakeWeb, admin_engine: AsyncEngine
) -> None:
    client = clients()
    registered = await _register(client, _email())
    await _sign_in(client, web, claims=_oidc_claims("u-a", "a@acme.test"), intent="link")
    await _sign_in(client, web, claims=_oidc_claims("u-b", "b@acme.test"), intent="link")
    items = (await client.get("/api/auth/identities")).json()["items"]
    assert len(items) == 2

    # With a password, any identity may go.
    first = await client.delete(f"/api/auth/identities/{items[0]['id']}", headers=CSRF)
    assert first.status_code == 204
    # Without one, the last identity stays.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE users SET password_hash = NULL WHERE id = :id"), {"id": registered["id"]}
        )
    last = await client.delete(f"/api/auth/identities/{items[1]['id']}", headers=CSRF)
    assert last.status_code == 409
    listed = (await client.get("/api/auth/identities")).json()
    assert listed["has_password"] is False and len(listed["items"]) == 1
    missing = await client.delete(f"/api/auth/identities/{uuid.uuid4()}", headers=CSRF)
    assert missing.status_code == 404
