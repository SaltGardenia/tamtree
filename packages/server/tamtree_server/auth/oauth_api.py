"""OAuth2 surface: authorize redirect + callback."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, Query
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.auth.oauth import (
    OAuthState,
    build_authorize_url,
    exchange_code,
    load_oauth_state,
    oauth_redirect_uri,
    store_oauth_state,
)
from tamtree_server.auth.session import WorkspaceDep
from tamtree_server.credentials.api import _CREDENTIAL_SELECT, _fetch, _provider
from tamtree_server.credentials.builtin_types import oauth_type_spec
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import ApiError, DepsDep, V1Deps

__all__ = ["oauth_router"]

oauth_router = APIRouter()

# Only reachable with a state that matched, so saying why leaks nothing.
_STATE_EXPIRED = "OAuth sign-in expired; start it again"


@oauth_router.get("/api/credentials/{credential_id}/authorize")
async def start_oauth_authorize(
    credential_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> RedirectResponse:
    """Start the OAuth2 authorization-code flow for a stored credential."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, ctx.workspace_id, credential_id)
    spec = oauth_type_spec(str(row.type), deps.registry)
    if spec is None:
        raise ApiError(422, "validation_error", "credential type does not support OAuth")
    provider = _provider(deps)
    try:
        data = await provider.get(ctx.workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(404, "not_found", str(error)) from error
    token_fields = {"access_token", "refresh_token", "expires_at"}
    for field in spec.fields:
        if (
            field.required
            and field.name not in token_fields
            and not str(data.get(field.name, "")).strip()
        ):
            raise ApiError(422, "validation_error", f"credential field {field.name!r} is required")
    settings = Settings()
    state = OAuthState.generate(workspace_id=ctx.workspace_id)
    async with _tx(deps, ctx.workspace_id) as conn:
        await conn.execute(
            text(
                "UPDATE credentials SET oauth_state = CAST(:state AS jsonb), updated_at = now()"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {
                "state": store_oauth_state(state),
                "id": credential_id,
                "ws": ctx.workspace_id,
            },
        )
    if urlparse(str(data.get("authorize_url", ""))).scheme not in ("http", "https"):
        # The 302 below sends the browser to this stored value; a `javascript:`
        # or `data:` target must never be what it follows.
        raise ApiError(422, "validation_error", "authorize_url must be an http(s) URL")
    redirect_uri = oauth_redirect_uri(settings.public_url)
    authorize = build_authorize_url(
        authorize_url=data["authorize_url"],
        client_id=data["client_id"],
        redirect_uri=redirect_uri,
        state=state.state,
        scopes=data.get("scopes", ""),
        client_id_param=spec.client_id_param,
    )
    return RedirectResponse(authorize, status_code=302)


@oauth_router.get("/api/oauth/callback")
async def oauth_callback_stable(
    ctx: WorkspaceDep,
    deps: DepsDep,
    code: str = Query(min_length=1),
    state: str = Query(min_length=1),
) -> RedirectResponse:
    """OAuth2 redirect target — one URL per instance, not one per credential.

    The credential is recovered from the in-flight `state` rather than from the
    path, so nothing secret rides the vendor's `state` param and an operator
    registers a single redirect URL with LinkedIn / Google.
    """
    settings = Settings()
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_in_flight(
            conn, ctx.workspace_id, state, ttl_s=settings.oauth_state_ttl_s
        )
        await _exchange_and_store(
            conn,
            deps,
            workspace_id=ctx.workspace_id,
            row=row,
            code=code,
            redirect_uri=oauth_redirect_uri(settings.public_url),
            settings=settings,
        )
    return _connected_redirect(settings)


@oauth_router.get("/api/oauth/callback/{credential_id}")
async def oauth_callback(
    credential_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    code: str = Query(min_length=1),
    state: str = Query(min_length=1),
) -> RedirectResponse:
    """Legacy per-credential redirect target, kept as an alias.

    An authorize started before the stable URL shipped sent this path to the
    IdP, so the vendor will bounce back here and the exchange has to quote the
    same URI. New authorizes never emit it; drop this route once no in-flight
    flow can predate the deploy.
    """
    settings = Settings()
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, ctx.workspace_id, credential_id)
        stored = load_oauth_state(row.oauth_state)
        if stored is None or stored.state != state:
            raise ApiError(403, "forbidden", "invalid OAuth state")
        if stored.workspace_id and stored.workspace_id != ctx.workspace_id:
            raise ApiError(403, "forbidden", "invalid OAuth state")
        if stored.is_expired(settings.oauth_state_ttl_s):
            raise ApiError(403, "forbidden", _STATE_EXPIRED)
        await _exchange_and_store(
            conn,
            deps,
            workspace_id=ctx.workspace_id,
            row=row,
            code=code,
            redirect_uri=oauth_redirect_uri(settings.public_url, credential_id),
            settings=settings,
        )
    return _connected_redirect(settings)


async def _fetch_in_flight(
    conn: AsyncConnection, workspace_id: str, state: str, *, ttl_s: int
) -> Any:
    """The credential this `state` was issued for, or 403.

    The CSRF check has not gone away — it moved from an equality compare into
    this `WHERE` clause. `state` is `secrets.token_urlsafe(32)`, so a value an
    attacker chose matches no row; raising 403 rather than letting the miss
    surface as a 404 keeps the failure indistinguishable from the old explicit
    compare and stops the callback being probeable.
    """
    row = (
        await conn.execute(
            text(
                f"{_CREDENTIAL_SELECT} WHERE workspace_id = :ws AND oauth_state->>'state' = :state"
            ),
            {"ws": workspace_id, "state": state},
        )
    ).first()
    if row is None:
        raise ApiError(403, "forbidden", "invalid OAuth state")
    stored = load_oauth_state(row.oauth_state)
    if stored is None or stored.is_expired(ttl_s):
        raise ApiError(403, "forbidden", _STATE_EXPIRED)
    return row


async def _exchange_and_store(
    conn: AsyncConnection,
    deps: V1Deps,
    *,
    workspace_id: str,
    row: Any,
    code: str,
    redirect_uri: str,
    settings: Settings,
) -> None:
    """Trade the code for tokens against `redirect_uri` and clear the state."""
    spec = oauth_type_spec(str(row.type), deps.registry)
    if spec is None:
        raise ApiError(422, "validation_error", "credential type does not support OAuth")
    credential_id = str(row.id)
    provider = _provider(deps)
    try:
        data = await provider.get(workspace_id, credential_id)
    except KeyError as error:
        raise ApiError(404, "not_found", str(error)) from error
    try:
        tokens = await exchange_code(
            token_url=data["token_url"],
            client_id=data["client_id"],
            client_secret=data["client_secret"],
            code=code,
            redirect_uri=redirect_uri,
            block_private=settings.egress_block_private_effective(),
            client_id_param=spec.client_id_param,
        )
    except Exception as error:
        raise ApiError(502, "internal", f"token exchange failed: {error}") from error
    merged = dict(data)
    merged.update(tokens)
    await provider.put(workspace_id, credential_id, merged)
    await conn.execute(
        text(
            "UPDATE credentials SET oauth_state = NULL, updated_at = now()"
            " WHERE id = :id AND workspace_id = :ws"
        ),
        {"id": credential_id, "ws": workspace_id},
    )


def _connected_redirect(settings: Settings) -> RedirectResponse:
    connected_url = f"{settings.public_url.rstrip('/')}/credentials?oauth=connected"
    return RedirectResponse(connected_url, status_code=302)


def assert_response_has_no_oauth_secrets(payload: str) -> None:
    """Test helper: tokens must not appear in API responses."""
    lowered = payload.lower()
    for needle in ("access_token", "refresh_token", "client_secret"):
        if needle in lowered and f'"{needle}":' in lowered:
            raise AssertionError(f"response leaked OAuth secret field {needle!r}")
