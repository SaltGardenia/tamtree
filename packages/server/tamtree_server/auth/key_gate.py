"""The `/v1` API-key gate: who a keyed request is and what its key may do.

Every `/v1` route reaches it through its one `scope()` declaration:
`_v1_auth` authenticates the Bearer key, applies the key's rate limits and
sets audit attribution; `scope()` checks the key's grants for the route. An
application extension's API routes (`/v1/x/{name}`) pass the same gate
(`ext.api`). Split out of `v1.py` so modules other than the route module can
use the gate without importing it (`test_studio_v1_importers.py`).
"""

import contextvars
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import Depends, Request
from fastapi.routing import APIRoute
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.audit.writer import KEY_AUDIT_EXTRAS
from tamtree_server.auth.permissions import CORE_API_SCOPES
from tamtree_server.platform.api_errors import ApiError
from tamtree_server.platform.deps import base_deps
from tamtree_server.platform.ratelimit import KeyRateLimiter, RateLimited, RateWindow

__all__ = [
    "MCP_INNER",
    "V1_SCOPES",
    "V1AuthDep",
    "V1AuthzDep",
    "rate_limit_headers",
    "scope",
    "scope_dependency",
]


# The scope catalog: `admin` is a superset of every other scope.
# `read:usage` and `read:assets` are opt-in — never in a
# fresh key's defaults.
#
# `read:apps` / `publish:app` are the App Runtime's pair. They are separate
# scopes rather than a reuse of `write:flows` because the principal is different:
# a CI key exists to publish one App's code on every merge, and `write:flows`
# would let it rewrite the workflows that pin that App. `publish:app` deliberately
# does *not* cover creating an App — registering a new deployable unit is the
# governance moment (the `/api` matrix gates it at admin for the same reason), so
# the `/v1` create route asks for `admin` and a publish key cannot widen its own
# blast radius by inventing a second App to publish into.
#
# Tamtree MCP M1.3 adds the authoring split. `read:workspace` reads the catalog,
# flows and configuration; `draft:flows` creates and edits drafts, validates and
# restores draft history — it can never publish, delete or activate, which stay
# `write:flows`. `write:skills`, `write:credentials` (metadata and setup links,
# never secrets), `write:settings` (the budget/model/plugin allow-list) and
# `manage:keys` (list and revoke, never mint) are each opt-in. Additive only:
# `write:flows` implies `draft:flows` + `read:workspace` (`key_scopes.py`), so
# every key minted before the split keeps every route it had.
#
# The scopes are permissions in `permissions.CATALOGUE`
# (marked `v1_scope`), and this tuple is a view of the core's. The literal below
# is the order the OpenAPI document and the key-minting screen have always shown;
# the assert keeps the view from reordering or growing silently. An application
# extension's scopes (for its routes under `/v1/x/{name}`) are not in it: what a
# key may be minted with is `permissions.api_scopes()`.
V1_SCOPES: tuple[str, ...] = CORE_API_SCOPES
assert V1_SCOPES == (
    "run:flow",
    "read:runs",
    "write:flows",
    "read:usage",
    "read:assets",
    "read:apps",
    "publish:app",
    "read:workspace",
    "draft:flows",
    "write:skills",
    "write:credentials",
    "write:settings",
    "manage:keys",
    "admin",
), V1_SCOPES


#: MP2: set only by the `/v1/mcp` mount, around the in-process `/v1` requests
#: it makes for one MCP request, never from anything a client sends. `call` is
#: a tool's request: counted and audited like any other, as `surface: "mcp"`.
#: `preflight` is the mount's own `GET /v1/me` (authentication, the admin-key
#: refusal, the tool list): not counted, so an MCP request costs the key what
#: its tool calls cost and nothing more.
MCP_INNER: contextvars.ContextVar[Literal["preflight", "call"] | None] = contextvars.ContextVar(
    "mcp_inner", default=None
)


async def _v1_auth(request: Request) -> AsyncIterator[WorkspaceContext | None]:
    """Bearer gate on every `/v1` route. Yields `None` (no key
    context) in two cases:

    - the matched route is not on the `/v1` surface — the studio `/api`
      routers reuse `DepsDep` for engine access but authenticate with the
      session gate (`require_workspace` + the authz matrix), never keys;
    - the app was constructed without `AuthDeps` (tests / kernel smoke inject
      `V1Deps` directly) — that injected mode keeps the earlier fallback to
      `V1Deps.workspace_id` and skips scope checks.

    This is also the one chokepoint every keyed request passes, so the
    key's `rate_limit_rpm`/`daily_quota`/`max_concurrency` columns are
    enforced here (429; a concurrency permit is returned after the response
    via the dependency teardown).

    The tightest counted window lands on `request.state` —
    on a 429 too — for `rate_limit_headers` to turn into `X-RateLimit-*`."""
    # Call-time imports: `auth` and `authz` import `v1`, which imports this
    # module, so importing them at the top would be a cycle.
    from tamtree_server.auth.authz import Authz, policy_of, route_template
    from tamtree_server.auth.session import api_key_context

    route = request.scope.get("route")
    # The full template, not `route.path_format`: an application extension's
    # API router is included with its `/v1/x/{name}` prefix, and its routes'
    # own `path_format` lacks it. Deciding from that would leave them open.
    template = route_template(request, route) if isinstance(route, APIRoute) else ""
    if (
        not template.startswith("/v1")
        # The widget runtime (`/v1/widgets/*`) authenticates browser
        # visitors with an origin check + a `vt_` visitor token, not an API
        # key — it does its own auth in `widget_runtime.py`, so it must not
        # hit the Bearer gate here.
        or template.startswith("/v1/widgets")
    ):
        yield None
        return
    if getattr(request.app.state, "auth", None) is None:
        yield None
        return

    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "unauthorized", "missing Authorization: Bearer API key")
    deps = base_deps(request)
    auth = await api_key_context(deps.db, token.strip(), policy_of(deps.registry))
    if auth is None:
        raise ApiError(401, "unauthorized", "unknown or revoked API key")
    # The key's grants, for `scope()` and handlers.
    request.state.authz = Authz(auth.context, auth.grants, auth.resource_scoped, request=request)
    limiter: KeyRateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    holds_permit = False
    if limiter is not None and auth.limits.enforced() and MCP_INNER.get() != "preflight":
        try:
            admission = await limiter.admit(auth.limits)
        except RateLimited as error:
            request.state.rate_window = error.window
            detail = (
                {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
            )
            raise ApiError(429, error.code, error.message, detail=detail) from error
        holds_permit = admission.permit
        request.state.rate_window = admission.window
    # Audit attribution for this request. Set, not reset: the request
    # runs in its own context copy, and a yield dependency's teardown may run
    # in another one, where resetting a token raises.
    surface = "mcp" if MCP_INNER.get() == "call" else "v1"
    KEY_AUDIT_EXTRAS.set({"surface": surface, "created_by": auth.created_by})
    try:
        yield auth.context
    finally:
        if holds_permit and limiter is not None:
            await limiter.release(auth.limits)


V1AuthDep = Annotated[WorkspaceContext | None, Depends(_v1_auth)]

if TYPE_CHECKING:
    from tamtree_server.auth.authz import Authz


def rate_limit_headers(request: Request) -> dict[str, str]:
    """The `X-RateLimit-*` headers for the window `_v1_auth`
    counted this request against. Empty — the headers are omitted, never
    zeroed — when the key has no rpm or daily limit (NULL = unlimited) or
    Redis failed open: a `0` would read as "you have none left"."""
    window: RateWindow | None = getattr(request.state, "rate_window", None)
    if window is None:
        return {}
    return {
        "X-RateLimit-Limit": str(window.limit),
        "X-RateLimit-Remaining": str(window.remaining),
        "X-RateLimit-Reset": str(window.reset_at),
    }


def scope(
    required: str, *, wide: bool = False, partial: Literal["deny", "shared", "handler"] = "deny"
) -> Any:
    """Per-route scope declaration, e.g.
    `@router.post("/flows", dependencies=[scope("write:flows")])`. The
    collection test in `test_api_keys.py` fails any `/v1` route that does not
    carry exactly one declaration (default-deny, not default-allow). The check
    is the same `authz.enforce` the studio routes use; `wide` marks a route
    that returns or changes workspace-wide data (phase 2); `partial` is the
    route's answer for a key holding the scope on some projects only, when no
    resource is in the path (`authz.Rule.partial`)."""
    assert required in V1_SCOPES, f"undeclared scope {required!r}"
    return scope_dependency(required, wide=wide, partial=partial)


def scope_dependency(
    required: str,
    *,
    wide: bool = False,
    partial: Literal["deny", "shared", "handler"] = "deny",
    feature: str | None = None,
) -> Any:
    """`scope()` without the check that `required` is one of the core's
    scopes. An application extension's routes declare scopes it registers when
    the app is created, after its modules were imported, so the name is checked
    then (`application.extension_api_routers`) instead.

    With `feature`, the registered `EntitlementGate` must also turn it on for
    the key's workspace, or the route answers `402 entitlement_denied` (as the
    App Runtime does). It is asked after the scope check, so a key that may not
    use the route learns nothing about the workspace's plan."""

    async def check(request: Request, context: V1AuthDep) -> None:
        from tamtree_server.auth.authz import Rule, current_authz, enforce, route_template
        from tamtree_server.system_flows.guard import check_route

        if context is not None:  # None: injected mode, no key auth configured
            await enforce(
                request,
                current_authz(request, context),
                Rule(required, wide=wide, partial=partial),
            )
        # A key never reaches a generated flow (`system_flows.guard`).
        route = request.scope["route"]
        workspace_id = (
            context.workspace_id if context is not None else base_deps(request).workspace_id
        )
        principal = context.principal if context is not None else None
        await check_route(request, workspace_id, principal, route_template(request, route))
        if feature is not None:
            await _require_feature(request, context, feature)

    check.required_scope = required  # type: ignore[attr-defined]  # collection-test marker
    check.required_feature = feature  # type: ignore[attr-defined]
    return Depends(check)


async def _require_feature(
    request: Request, context: WorkspaceContext | None, feature: str
) -> None:
    deps = base_deps(request)
    workspace_id = context.workspace_id if context is not None else deps.workspace_id
    if not await deps.registry.entitlement_gate().check(workspace_id, feature):
        raise ApiError(
            402,
            "entitlement_denied",
            "this workspace's plan does not include this feature",
            detail={"feature": feature},
        )


async def _v1_authz(request: Request, context: V1AuthDep) -> "Authz | None":
    """The key's `Authz`, for a handler's listing filter or body-target check;
    `None` in injected mode (no key auth), where nothing is limited."""
    if context is None:
        return None
    from tamtree_server.auth.authz import current_authz

    return current_authz(request, context)


#: A `/v1` handler's `Authz` (or `None` without key auth).
V1AuthzDep = Annotated["Authz | None", Depends(_v1_authz)]
