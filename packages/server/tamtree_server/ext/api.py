"""An application extension's API routes: the ones an API key reaches.

They come from `api_routers()` and mount under `/v1/x/{name}`, where the core's
`/v1` key gate applies to them as to its own routes: key authentication, the
key's rate limits, audit attribution, and the one scope each route declares.

    @router.get("/things", dependencies=[scope("read:things")])
    async def list_things(context: V1AuthDep, authz: V1AuthzDep) -> ...: ...

`scope` names a core scope or one the extension registers with
`ExtensionPermission(..., v1_scope=True)`; `feature=` makes the route ask the
`EntitlementGate` too (402 when the workspace's plan does not include it). The
app refuses to start when a route
declares no scope, more than one, or one nobody registered. `V1AuthDep` is the
key's workspace context and `V1AuthzDep` its `Authz`, for a listing filter or a
body-target check. Failures answer with the `/v1` error envelope (`ApiError`).
"""

from typing import Any, Literal

from tamtree_server.auth.key_gate import V1AuthDep, V1AuthzDep, scope_dependency
from tamtree_server.platform.api_errors import ApiError

__all__ = ["ApiError", "V1AuthDep", "V1AuthzDep", "scope"]


def scope(
    required: str,
    *,
    wide: bool = False,
    partial: Literal["deny", "shared", "handler"] = "deny",
    feature: str | None = None,
) -> Any:
    """The route's one scope declaration. `wide` and `partial` mean what they
    mean on a core `/v1` route (`tamtree_server.auth.authz.Rule`). With `feature`,
    the registered `EntitlementGate` must turn that feature on for the key's
    workspace, after the scope check, or the route answers
    `402 entitlement_denied` with `detail.feature`."""
    return scope_dependency(required, wide=wide, partial=partial, feature=feature)
