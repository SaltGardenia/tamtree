"""Who is calling, and what they may do.

`require_workspace` is the dependency behind every session route: it resolves
the signed-in member or raises the 401 envelope. `AuthzDep` gives a handler the
caller's `Authz`, the only place access is decided: `authz.can(permission)`,
`authz.require(permission, ref)`. An extension never compares role names.
"""

from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.auth.authz import Authz, AuthzDep, ResourceRef
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.api_errors import ApiError

__all__ = [
    "ApiError",
    "Authz",
    "AuthzDep",
    "ResourceRef",
    "WorkspaceContext",
    "WorkspaceDep",
    "require_workspace",
]
