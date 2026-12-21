"""Tamtree MCP: what an API key may do.

A key's authority is its declared scopes, widened by the implications in
`permissions.IMPLIED` (so a key minted before a scope existed keeps working),
then narrowed to what the person who minted it holds *today*. Demote that
person and their keys shrink on the next request; remove them and their keys
stop verifying. This is the GitHub fine-grained-PAT model: a token is never
more than its owner.

`admin` is the one wildcard, and only on a key: a key declaring it is its
creator, for as long as the creator holds `admin` themselves.

`key_grants` asks the policy through `resolve_grants`, like every other
caller; the membership lookup lives in `auth.api_key_context`.
"""

from collections.abc import Iterable

from tamtree_kernel.hooks import AuthorizationPolicy, Grants

from tamtree_server.auth.authz import resolve_grants
from tamtree_server.auth.permissions import CORE_API_SCOPES, api_scopes, expand

__all__ = ["ALL_V1", "key_grants"]

#: The core's API-key scopes. A key is checked against `api_scopes()`, which
#: also holds an application extension's.
ALL_V1: frozenset[str] = frozenset(CORE_API_SCOPES)


async def key_grants(
    policy: AuthorizationPolicy,
    workspace_id: str,
    created_by: str | None,
    creator_role: str | None,
    declared: Iterable[str],
) -> Grants:
    """The key's grants: its creator's, narrowed to the declared scopes and
    what they imply. A key with no recorded creator (minted before) is not
    narrowed."""
    expanded = frozenset(expand(declared))
    if created_by is None:
        every = frozenset(api_scopes())
        return Grants(workspace=every if "admin" in expanded else expanded & every)
    creator = await resolve_grants(policy, workspace_id, created_by, creator_role)
    if "admin" in expanded and "admin" in creator.workspace:
        return creator  # the wildcard: the key is its creator
    return Grants(
        workspace=creator.workspace & expanded,
        by_project={
            project: names & expanded
            for project, names in creator.by_project.items()
            if names & expanded
        },
    )
