"""Sign-in through identity providers the operator configures for the install.

Presets for Google, GitLab and Microsoft, plus one generic OpenID Connect
issuer, all over the authorization code flow with PKCE (`S256`), `state` and a
`nonce`. GitHub speaks OAuth 2.0 only, with no ID token, so it has its own
adapter behind the same `ProviderConfig` and the same account rules.

- **Configuration** is `TAMTREE_AUTH_*` (`settings.py`); `providers_from_settings`
  turns it into `ProviderConfig` objects. The client below takes those objects
  and never reads the environment, so an extension can build them from other
  configuration and reuse the client and `login_accounts.resolve_account`.
- **ID tokens** are verified against the issuer's discovered JWKS: signature
  (asymmetric algorithms only), `iss`, `aud`, `exp`, `iat` and `nonce`.
  Microsoft's multi-tenant endpoints issue per tenant, so its `iss` is checked
  against the discovery document's `{tenantid}` template filled from `tid`, and
  the identity is the tenant's issuer plus `oid`.
- **Who gets an account** is `login_accounts.py`; a provider sign-in never
  opens sign-up.
- **Second factor:** an account with one is asked for it after any provider
  here, since none of them guarantees one. `ProviderConfig.enforces_second_factor`
  lets a configuration that does vouch for it skip the step; none here sets it.
- **The session** comes from `auth._complete_login`, like a password sign-in.

Origin and channel: the flow redirects only to fixed paths on the studio origin
(`/login`, `/account`, `/`, or a same-origin path the editor sent, checked by
`_safe_return_to`), never to a provider-supplied address. Provider addresses
come from the operator's environment, a trusted channel, so the calls to them
may reach a private network (a self-managed GitLab or Keycloak); configuration
from any other channel keeps `block_private=True`.
"""

import hmac
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlencode

import jwt
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import text
from tamtree_plugin_sdk.http_client import SafeHttpClient

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.identities import IdentityTaken, link_identity, touch_identity
from tamtree_server.auth.login_accounts import (
    AccountRefused,
    ExternalIdentity,
    parse_domain_map,
    resolve_account,
)
from tamtree_server.auth.oauth import authorization_code_form, build_authorize_url, pkce_pair
from tamtree_server.auth.session import (
    JWT_ALG,
    AuthDeps,
    WorkspaceDep,
    _audit_login_denied,
    _auth_deps,
    _client_ip,
    _complete_login,
    _mint_mfa_pending,
    session_context,
    set_mfa_pending_cookie,
)
from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.settings import Settings

__all__ = [
    "HttpFetcher",
    "LoginProviderError",
    "ProviderConfig",
    "ProviderRuntime",
    "authenticate_callback",
    "login_providers_router",
    "providers_from_settings",
]

logger = logging.getLogger("tamtree.login_providers")

FLOW_COOKIE = "tamtree_login_flow"
SECURE_FLOW_COOKIE = "__Host-tamtree_login_flow"
FLOW_TTL_S = 10 * 60
FLOW_AUD = "login-flow"
_CACHE_TTL_S = 3600
_CLOCK_LEEWAY_S = 60
# Asymmetric only: an HS256 ID token would be signed with the client secret,
# which this install shares with the provider, and `none` is never accepted.
_ALLOWED_ALGS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)


@dataclass(frozen=True)
class ProviderConfig:
    """One identity provider. Built from the environment by
    `providers_from_settings`, or by any other code from its own settings."""

    #: Path segment and stored provider name: `google`, `github`, `oidc`, …
    id: str
    label: str
    #: An icon name the login page knows (`google`, `github`, `gitlab`,
    #: `microsoft`, `key`).
    icon: str
    kind: Literal["oidc", "github"]
    client_id: str
    client_secret: str
    scopes: str
    #: OpenID Connect: the issuer, as discovery must report it. GitHub: the
    #: web address, which is also the stored issuer of its identities.
    issuer: str
    #: Default `{issuer}/.well-known/openid-configuration`.
    discovery_url: str | None = None
    #: Accept a discovery `issuer` holding `{tenantid}`, filled from the
    #: token's `tid` (Microsoft's multi-tenant endpoints).
    tenant_issuer: bool = False
    #: The claims that make the subject, joined with `:`.
    subject_claims: tuple[str, ...] = ("sub",)
    #: May a verified email from here link to an existing account.
    trust_email: bool = True
    #: Google: only this Workspace domain (`hd`).
    hosted_domain: str | None = None
    #: GitHub: the REST API base.
    api_url: str | None = None
    #: The provider vouches for a second factor, so Tamtree does not ask for
    #: its own. Never set for the presets here.
    enforces_second_factor: bool = False
    block_private: bool = True
    extra_authorize_params: dict[str, str] = field(default_factory=dict)


def providers_from_settings(settings: Settings) -> dict[str, ProviderConfig]:
    """The providers the operator configured, by id. A block counts only when
    its client id and secret are both set."""
    providers: list[ProviderConfig] = []
    if settings.auth_google_client_id and settings.auth_google_client_secret:
        hosted = settings.auth_google_hosted_domain.strip() or None
        providers.append(
            ProviderConfig(
                id="google",
                label="Google",
                icon="google",
                kind="oidc",
                client_id=settings.auth_google_client_id,
                client_secret=settings.auth_google_client_secret,
                scopes="openid email profile",
                issuer="https://accounts.google.com",
                hosted_domain=hosted,
                block_private=False,
                extra_authorize_params={"hd": hosted} if hosted else {},
            )
        )
    if settings.auth_github_client_id and settings.auth_github_client_secret:
        base = settings.auth_github_base_url.strip().rstrip("/")
        providers.append(
            ProviderConfig(
                id="github",
                label="GitHub",
                icon="github",
                kind="github",
                client_id=settings.auth_github_client_id,
                client_secret=settings.auth_github_client_secret,
                scopes="read:user user:email",
                issuer=base or "https://github.com",
                api_url=f"{base}/api/v3" if base else "https://api.github.com",
                block_private=False,
            )
        )
    if settings.auth_gitlab_client_id and settings.auth_gitlab_client_secret:
        providers.append(
            ProviderConfig(
                id="gitlab",
                label="GitLab",
                icon="gitlab",
                kind="oidc",
                client_id=settings.auth_gitlab_client_id,
                client_secret=settings.auth_gitlab_client_secret,
                scopes="openid email profile",
                issuer=settings.auth_gitlab_issuer.strip().rstrip("/") or "https://gitlab.com",
                block_private=False,
            )
        )
    if settings.auth_microsoft_client_id and settings.auth_microsoft_client_secret:
        tenant = settings.auth_microsoft_tenant.strip() or "organizations"
        issuer = f"https://login.microsoftonline.com/{tenant}/v2.0"
        providers.append(
            ProviderConfig(
                id="microsoft",
                label="Microsoft",
                icon="microsoft",
                kind="oidc",
                client_id=settings.auth_microsoft_client_id,
                client_secret=settings.auth_microsoft_client_secret,
                scopes="openid email profile",
                issuer=issuer,
                discovery_url=f"{issuer}/.well-known/openid-configuration",
                tenant_issuer=True,
                subject_claims=("oid",),
                trust_email=False,
                block_private=False,
            )
        )
    if (
        settings.auth_oidc_issuer
        and settings.auth_oidc_client_id
        and settings.auth_oidc_client_secret
    ):
        providers.append(
            ProviderConfig(
                id="oidc",
                label=settings.auth_oidc_label.strip() or "Single sign-on",
                icon="key",
                kind="oidc",
                client_id=settings.auth_oidc_client_id,
                client_secret=settings.auth_oidc_client_secret,
                scopes=settings.auth_oidc_scopes.strip() or "openid email profile",
                issuer=settings.auth_oidc_issuer.strip().rstrip("/"),
                block_private=False,
            )
        )
    return {provider.id: provider for provider in providers}


# -- HTTP -----------------------------------------------------------------------


class HttpFetcher(Protocol):
    async def get_json(self, url: str, *, headers: dict[str, str] | None = None) -> Any: ...

    async def post_form(self, url: str, data: dict[str, str]) -> Any: ...


class SafeFetcher:
    """`HttpFetcher` over `SafeHttpClient`: every SSRF control on every hop."""

    def __init__(self, *, block_private: bool) -> None:
        self._block_private = block_private

    async def get_json(self, url: str, *, headers: dict[str, str] | None = None) -> Any:
        async with SafeHttpClient(block_private=self._block_private) as client:
            response = await client.request(
                "GET", url, headers={"Accept": "application/json", **(headers or {})}
            )
            response.raise_for_status()
            return response.json()

    async def post_form(self, url: str, data: dict[str, str]) -> Any:
        async with SafeHttpClient(block_private=self._block_private) as client:
            response = await client.request(
                "POST", url, data=data, headers={"Accept": "application/json"}
            )
            response.raise_for_status()
            return response.json()


class LoginProviderError(Exception):
    """A provider answered something this install will not accept. The reason
    is logged; the person sees a generic failure."""


class ProviderRuntime:
    """Talks to providers: discovery and JWKS (cached an hour, refetched on an
    unknown key id), the code exchange, and ID token or GitHub API checks."""

    def __init__(self, fetcher: Any = None) -> None:
        #: An `HttpFetcher`, or None for `SafeFetcher` per provider.
        self._fetcher = fetcher
        self._cache: dict[str, tuple[float, Any]] = {}

    def _http(self, config: ProviderConfig) -> HttpFetcher:
        if self._fetcher is not None:
            return self._fetcher  # type: ignore[no-any-return]
        return SafeFetcher(block_private=config.block_private)

    async def _cached(self, config: ProviderConfig, url: str, *, refresh: bool = False) -> Any:
        hit = self._cache.get(url)
        if hit is not None and not refresh and hit[0] > time.monotonic():
            return hit[1]
        value = await self._http(config).get_json(url)
        self._cache[url] = (time.monotonic() + _CACHE_TTL_S, value)
        return value

    async def discovery(self, config: ProviderConfig) -> dict[str, Any]:
        url = config.discovery_url or f"{config.issuer}/.well-known/openid-configuration"
        document = await self._cached(config, url)
        if not isinstance(document, dict):
            raise LoginProviderError("discovery document is not an object")
        return document

    async def authorize_url(
        self, config: ProviderConfig, *, redirect_uri: str, state: str, nonce: str, challenge: str
    ) -> str:
        if config.kind == "github":
            endpoint = f"{config.issuer}/login/oauth/authorize"
            extra = {"code_challenge": challenge, "code_challenge_method": "S256"}
        else:
            endpoint = str((await self.discovery(config))["authorization_endpoint"])
            extra = {
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                **config.extra_authorize_params,
            }
        return build_authorize_url(
            authorize_url=endpoint,
            client_id=config.client_id,
            redirect_uri=redirect_uri,
            state=state,
            scopes=config.scopes,
            extra=extra,
        )

    async def _exchange(
        self, config: ProviderConfig, token_url: str, code: str, redirect_uri: str, verifier: str
    ) -> dict[str, Any]:
        tokens = await self._http(config).post_form(
            token_url,
            authorization_code_form(
                client_id=config.client_id,
                client_secret=config.client_secret,
                code=code,
                redirect_uri=redirect_uri,
                code_verifier=verifier,
            ),
        )
        if not isinstance(tokens, dict) or tokens.get("error"):
            raise LoginProviderError(f"token endpoint refused the code: {tokens!r:.200}")
        return tokens

    async def identify(
        self, config: ProviderConfig, *, code: str, redirect_uri: str, verifier: str, nonce: str
    ) -> ExternalIdentity:
        if config.kind == "github":
            return await self._identify_github(config, code, redirect_uri, verifier)
        discovery = await self.discovery(config)
        tokens = await self._exchange(
            config, str(discovery["token_endpoint"]), code, redirect_uri, verifier
        )
        id_token = tokens.get("id_token")
        if not isinstance(id_token, str):
            raise LoginProviderError("token response has no id_token")
        claims = await self.verify_id_token(config, discovery, id_token, nonce=nonce)
        return self._identity_from_claims(config, claims)

    async def verify_id_token(
        self, config: ProviderConfig, discovery: dict[str, Any], id_token: str, *, nonce: str
    ) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.InvalidTokenError as error:
            raise LoginProviderError(f"unreadable id_token: {error}") from error
        algorithm = str(header.get("alg", ""))
        if algorithm not in _ALLOWED_ALGS:
            raise LoginProviderError(f"id_token algorithm {algorithm!r} is not accepted")
        key = await self._signing_key(config, discovery, header.get("kid"))
        try:
            claims: dict[str, Any] = jwt.decode(
                id_token,
                key=key,
                algorithms=[algorithm],
                audience=config.client_id,
                leeway=_CLOCK_LEEWAY_S,
                options={"require": ["iss", "aud", "exp", "iat"], "verify_iss": False},
            )
        except jwt.InvalidTokenError as error:
            raise LoginProviderError(f"id_token rejected: {error}") from error
        expected = str(discovery.get("issuer", ""))
        if config.tenant_issuer and "{tenantid}" in expected:
            expected = expected.replace("{tenantid}", str(claims.get("tid", "")))
        elif expected.rstrip("/") != config.issuer.rstrip("/"):
            raise LoginProviderError(f"discovery issuer {expected!r} is not {config.issuer!r}")
        if not hmac.compare_digest(str(claims.get("iss", "")), expected):
            raise LoginProviderError(f"id_token issuer {claims.get('iss')!r} is not {expected!r}")
        if not hmac.compare_digest(str(claims.get("nonce", "")), nonce):
            raise LoginProviderError("id_token nonce does not match")
        audience = claims.get("aud")
        if (
            isinstance(audience, list)
            and len(audience) > 1
            and claims.get("azp") != config.client_id
        ):
            raise LoginProviderError("id_token has other audiences and names another party")
        if config.hosted_domain and claims.get("hd") != config.hosted_domain:
            raise LoginProviderError(f"account is not in {config.hosted_domain}")
        return claims

    async def _signing_key(
        self, config: ProviderConfig, discovery: dict[str, Any], key_id: Any
    ) -> Any:
        jwks_uri = str(discovery.get("jwks_uri", ""))
        if not jwks_uri:
            raise LoginProviderError("discovery has no jwks_uri")
        for refresh in (False, True):  # an unknown key id: the provider rotated
            document = await self._cached(config, jwks_uri, refresh=refresh)
            try:
                keys = jwt.PyJWKSet.from_dict(document).keys
            except jwt.PyJWKSetError as error:
                raise LoginProviderError(f"unusable JWKS: {error}") from error
            for candidate in keys:
                if key_id is None or candidate.key_id == key_id:
                    return candidate.key
        raise LoginProviderError(f"no JWKS key {key_id!r}")

    def _identity_from_claims(
        self, config: ProviderConfig, claims: dict[str, Any]
    ) -> ExternalIdentity:
        parts = [str(claims.get(name) or "") for name in config.subject_claims]
        if not all(parts):
            raise LoginProviderError(f"id_token lacks {config.subject_claims}")
        email = claims.get("email")
        if config.tenant_issuer:
            # Microsoft: `email` is not verified unless the optional claim
            # `xms_edov` (email domain owner verified) says so.
            verified = claims.get("xms_edov") in (True, "true", "1", 1)
        else:
            verified = claims.get("email_verified") in (True, "true")
        return ExternalIdentity(
            provider=config.id,
            issuer=str(claims["iss"]),
            subject=":".join(parts),
            email=str(email).strip().lower() if email else None,
            email_verified=bool(email) and verified,
            name=str(claims.get("name") or "") or None,
            trust_email=config.trust_email,
        )

    async def _identify_github(
        self, config: ProviderConfig, code: str, redirect_uri: str, verifier: str
    ) -> ExternalIdentity:
        tokens = await self._exchange(
            config, f"{config.issuer}/login/oauth/access_token", code, redirect_uri, verifier
        )
        access = tokens.get("access_token")
        if not isinstance(access, str) or not access:
            raise LoginProviderError("GitHub returned no access token")
        headers = {"Authorization": f"Bearer {access}", "X-GitHub-Api-Version": "2022-11-28"}
        http = self._http(config)
        user = await http.get_json(f"{config.api_url}/user", headers=headers)
        emails = await http.get_json(f"{config.api_url}/user/emails", headers=headers)
        if not isinstance(user, dict) or not user.get("id"):
            raise LoginProviderError("GitHub /user has no id")
        # The numeric id, not the login name, which its owner can change.
        primary = next(
            (
                str(entry["email"]).strip().lower()
                for entry in (emails if isinstance(emails, list) else [])
                if isinstance(entry, dict)
                and entry.get("primary")
                and entry.get("verified")
                and entry.get("email")
            ),
            None,
        )
        return ExternalIdentity(
            provider=config.id,
            issuer=config.issuer,
            subject=str(user["id"]),
            email=primary,
            email_verified=primary is not None,
            name=str(user.get("name") or user.get("login") or "") or None,
            trust_email=config.trust_email,
        )


# -- the flow cookie ------------------------------------------------------------


def _flow_cookie_name(deps: AuthDeps) -> str:
    return SECURE_FLOW_COOKIE if deps.secure_cookies else FLOW_COOKIE


def _mint_flow(deps: AuthDeps, claims: dict[str, Any]) -> str:
    now = int(time.time())
    payload = {**claims, "aud": FLOW_AUD, "iat": now, "exp": now + FLOW_TTL_S}
    return jwt.encode(payload, deps.jwt_secret, algorithm=JWT_ALG)


def _read_flow(deps: AuthDeps, request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(_flow_cookie_name(deps))
    if not token:
        return None
    try:
        return jwt.decode(token, deps.jwt_secret, algorithms=[JWT_ALG], audience=FLOW_AUD)
    except jwt.InvalidTokenError:
        return None


def _safe_return_to(value: str | None) -> str | None:
    """A same-origin path, or None: never a scheme, a host or `//`."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return None
    return value


# -- routes ---------------------------------------------------------------------

login_providers_router = APIRouter(prefix="/api/auth")


def _settings(request: Request) -> Settings:
    return getattr(request.app.state, "settings", None) or Settings()


def _providers(request: Request) -> dict[str, ProviderConfig]:
    """The install's providers: `app.state.login_providers` when something
    set it (a test, an extension), else the environment's."""
    providers = getattr(request.app.state, "login_providers", None)
    if providers is None:
        providers = providers_from_settings(_settings(request))
        request.app.state.login_providers = providers
    return providers


def _runtime(request: Request) -> ProviderRuntime:
    runtime = getattr(request.app.state, "login_runtime", None)
    if not isinstance(runtime, ProviderRuntime):
        runtime = ProviderRuntime()
        request.app.state.login_runtime = runtime
    return runtime


def _provider(request: Request, provider_id: str) -> ProviderConfig:
    config = _providers(request).get(provider_id)
    if config is None:
        raise ApiError(404, "not_found", "No such sign-in provider")
    return config


def _redirect_uri(request: Request, provider_id: str) -> str:
    return f"{_settings(request).public_url.rstrip('/')}/api/auth/callback/{provider_id}"


class ProviderOut(BaseModel):
    id: str
    label: str
    icon: str


class ProviderList(BaseModel):
    items: list[ProviderOut]


class ProviderStartBody(BaseModel):
    #: The invite the login page was opened with (`/login?invite=…`).
    invite_token: str | None = None
    #: Where to land after signing in: a path on this site.
    return_to: str | None = None


class ProviderStartOut(BaseModel):
    #: Send the browser here.
    authorize_url: str


@login_providers_router.get("/providers")
async def list_providers(request: Request) -> ProviderList:
    """The configured providers for the login page. No secrets."""
    return ProviderList(
        items=[
            ProviderOut(id=config.id, label=config.label, icon=config.icon)
            for config in _providers(request).values()
        ]
    )


async def _start(request: Request, config: ProviderConfig, flow: dict[str, Any]) -> JSONResponse:
    """The provider's authorize address, and a 10-minute cookie holding the
    `state`, `nonce` and PKCE verifier the callback checks."""
    deps = _auth_deps(request)
    state, nonce = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    verifier, challenge = pkce_pair()
    try:
        url = await _runtime(request).authorize_url(
            config,
            redirect_uri=_redirect_uri(request, config.id),
            state=state,
            nonce=nonce,
            challenge=challenge,
        )
    except Exception as error:
        logger.warning("sign-in with %s could not start: %s", config.id, error)
        raise ApiError(502, "upstream_error", f"{config.label} cannot be reached") from error
    response = JSONResponse(ProviderStartOut(authorize_url=url).model_dump())
    response.set_cookie(
        _flow_cookie_name(deps),
        _mint_flow(deps, {**flow, "p": config.id, "st": state, "n": nonce, "v": verifier}),
        max_age=FLOW_TTL_S,
        httponly=True,
        samesite="lax",
        path="/",
        secure=deps.secure_cookies,
    )
    return response


@login_providers_router.post("/providers/{provider_id}/login", response_model=ProviderStartOut)
async def start_login(provider_id: str, body: ProviderStartBody, request: Request) -> JSONResponse:
    """Begin a sign-in. The editor sends the browser to `authorize_url`."""
    config = _provider(request, provider_id)
    flow = {"i": "login", "inv": body.invite_token, "r": _safe_return_to(body.return_to)}
    return await _start(request, config, flow)


@login_providers_router.post("/providers/{provider_id}/link", response_model=ProviderStartOut)
async def start_link(provider_id: str, request: Request, ctx: WorkspaceDep) -> JSONResponse:
    """Begin linking a provider to the signed-in account."""
    config = _provider(request, provider_id)
    return await _start(request, config, {"i": "link", "u": ctx.principal.removeprefix("user:")})


def _go(path: str, deps: AuthDeps, **query: str) -> RedirectResponse:
    target = f"{path}?{urlencode(query)}" if query else path
    response = RedirectResponse(target, status_code=303)
    response.delete_cookie(_flow_cookie_name(deps), path="/", secure=deps.secure_cookies)
    return response


@login_providers_router.get("/callback/{provider_id}")
async def provider_callback(
    provider_id: str,
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    """Where the provider sends the browser back. Every outcome is a redirect
    to a fixed page on this site; errors travel as a short code."""
    deps = _auth_deps(request)
    settings = _settings(request)
    flow = _read_flow(deps, request)
    intent = flow.get("i") if flow else None
    error_page = "/account" if intent == "link" else "/login"
    error_key = "link_error" if intent == "link" else "error"
    if error:
        return _go(error_page, deps, **{error_key: "cancelled"})
    if (
        flow is None
        or flow.get("p") != provider_id
        or not code
        or not state
        or not hmac.compare_digest(str(flow.get("st", "")), state)
    ):
        return _go(error_page, deps, **{error_key: "expired"})
    if not await deps.throttle.login_admitted(
        _client_ip(request), per_minute=settings.login_max_per_ip_per_minute
    ):
        return _go(error_page, deps, **{error_key: "rate_limited"})
    config = _providers(request).get(provider_id)
    if config is None:
        return _go(error_page, deps, **{error_key: "failed"})
    try:
        identity = await authenticate_callback(
            _runtime(request),
            config,
            code=code,
            redirect_uri=_redirect_uri(request, provider_id),
            verifier=str(flow["v"]),
            nonce=str(flow["n"]),
        )
    except LoginProviderError as failure:
        logger.warning("sign-in with %s failed: %s", provider_id, failure)
        return _go(error_page, deps, **{error_key: "failed"})

    if intent == "link":
        return await _finish_link(request, deps, config, identity, str(flow.get("u", "")))
    return await _finish_login(request, deps, config, identity, flow)


async def authenticate_callback(
    runtime: ProviderRuntime,
    config: ProviderConfig,
    *,
    code: str,
    redirect_uri: str,
    verifier: str,
    nonce: str,
) -> ExternalIdentity:
    """Exchange the code and verify what came back. Any transport or
    protocol failure is a `LoginProviderError`."""
    try:
        return await runtime.identify(
            config, code=code, redirect_uri=redirect_uri, verifier=verifier, nonce=nonce
        )
    except LoginProviderError:
        raise
    except Exception as error:
        raise LoginProviderError(f"{type(error).__name__}: {error}") from error


async def _finish_link(
    request: Request,
    deps: AuthDeps,
    config: ProviderConfig,
    identity: ExternalIdentity,
    user_id: str,
) -> RedirectResponse:
    context = await session_context(request)
    if context is None or context.principal != f"user:{user_id}":
        return _go("/account", deps, link_error="expired")
    try:
        async with deps.db.begin() as conn:
            added = await link_identity(
                conn,
                user_id=user_id,
                provider=config.id,
                issuer=identity.issuer,
                subject=identity.subject,
                email=identity.email,
            )
            if added:
                await set_tenant(conn, context.workspace_id)
                await record_audit(
                    conn,
                    context,
                    action="auth.identity_link",
                    target_type="user",
                    target_id=user_id,
                    metadata={"provider": config.id, "email": identity.email},
                )
    except IdentityTaken:
        return _go("/account", deps, link_error="identity_taken")
    return _go("/account", deps, linked=config.id)


async def _finish_login(
    request: Request,
    deps: AuthDeps,
    config: ProviderConfig,
    identity: ExternalIdentity,
    flow: dict[str, Any],
) -> RedirectResponse:
    from tamtree_server.auth.mfa import has_second_factor

    invite_token = flow.get("inv") or None
    try:
        async with deps.db.begin() as conn:
            account = await resolve_account(
                conn,
                identity,
                invite_token=invite_token,
                domain_map=parse_domain_map(_settings(request).auth_domain_map),
            )
            await touch_identity(conn, identity.issuer, identity.subject)
            row = (
                await conn.execute(
                    text("SELECT email, token_version FROM users WHERE id = :id"),
                    {"id": account.user_id},
                )
            ).one()
            second_factor = await has_second_factor(conn, account.user_id)
    except AccountRefused as refused:
        if refused.code == "link_required" and identity.email:
            await _audit_existing_denied(deps, identity.email, f"provider_{refused.code}")
        return _go("/login", deps, error=refused.code)

    remaining_invite = None if account.invite_consumed else invite_token
    # None of these providers guarantees a second factor, so an account
    # with one is asked for it here too.
    if second_factor and not config.enforces_second_factor:
        response = _go("/login", deps, step="mfa")
        set_mfa_pending_cookie(
            response,
            deps,
            _mint_mfa_pending(
                deps,
                user_id=account.user_id,
                tv=int(row.token_version),
                invite_token=remaining_invite,
            ),
        )
        return response

    response = _go(_safe_return_to(flow.get("r")) or "/", deps)
    try:
        await _complete_login(
            request,
            response,
            deps,
            user_id=account.user_id,
            invite_token=remaining_invite,
            audit_metadata={"provider": config.id, "via": account.how},
        )
    except ApiError as failure:
        code = "invite_invalid" if failure.status == 410 else "no_workspace"
        return _go("/login", deps, error=code)
    return response


async def _audit_existing_denied(deps: AuthDeps, email: str, reason: str) -> None:
    async with deps.db.connect() as conn:
        row = (
            await conn.execute(text("SELECT id FROM users WHERE email = :email"), {"email": email})
        ).first()
    if row is not None:
        await _audit_login_denied(deps, user_id=str(row.id), email=email, reason=reason)
