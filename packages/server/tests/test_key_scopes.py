"""Tamtree MCP: what a key holds.

Rewritten in against `key_grants`, keeping every case the scope table had:
implications, narrowing to the creator's current role, an unknown role, the
mint-time check, plus the legacy key with no creator and the `admin` wildcard.
"""

from tamtree_kernel.hooks import Grants, WorkspaceContext
from tamtree_server.auth.authz import Authz, RoleTablePolicy
from tamtree_server.auth.key_scopes import ALL_V1, key_grants
from tamtree_server.auth.permissions import CATALOGUE, ROLE_PERMISSIONS
from tamtree_server.v1.api import V1_SCOPES

POLICY = RoleTablePolicy()
CREATOR = "user-1"


async def _held(
    declared: list[str], role: str | None, created_by: str | None = CREATOR
) -> set[str]:
    grants = await key_grants(POLICY, "ws", created_by, role, declared)
    assert grants.by_project == {}
    return set(grants.workspace)


def test_every_v1_scope_is_a_permission_held_by_some_fixed_role() -> None:
    assert set(V1_SCOPES) == ALL_V1
    assert all(CATALOGUE[scope].v1_scope for scope in V1_SCOPES)
    assert all(scope in ROLE_PERMISSIONS["admin"] for scope in V1_SCOPES)


async def test_write_flows_still_carries_the_routes_it_had() -> None:
    """Additive split: a key minted before `draft:flows`/`read:workspace`
    existed keeps reading and saving flows."""
    carried = {"write:flows", "draft:flows", "read:workspace"}
    assert carried <= await _held(["write:flows"], "owner")
    assert carried <= await _held(["write:flows"], None, None)


async def test_draft_flows_does_not_imply_publishing() -> None:
    held = await _held(["draft:flows"], "owner")
    assert "write:flows" not in held
    assert "read:workspace" in held


async def test_a_key_shrinks_to_its_creators_current_role() -> None:
    declared = ["read:workspace", "draft:flows", "write:settings", "manage:keys"]
    assert await _held(declared, "owner") == set(declared)
    assert await _held(declared, "admin") == set(declared)
    assert await _held(declared, "editor") == {"read:workspace", "draft:flows"}
    assert await _held(declared, "viewer") == {"read:workspace"}


async def test_an_unknown_role_keeps_nothing() -> None:
    assert await _held(["read:runs"], "stranger") == set()
    assert await _held(["read:runs"], "none") == set()


async def test_a_legacy_key_with_no_creator_is_not_narrowed() -> None:
    declared = ["read:runs", "write:settings"]
    assert await _held(declared, None, None) == {"read:runs", "write:settings", "read:workspace"}
    assert await _held(["admin"], None, None) == ALL_V1
    assert await _held(["bogus"], None, None) == set()


async def test_an_admin_key_is_its_creator_while_the_creator_holds_admin() -> None:
    for role in ("admin", "owner"):
        grants = await key_grants(POLICY, "ws", CREATOR, role, ["admin"])
        assert grants.workspace == ROLE_PERMISSIONS[role]


async def test_an_admin_key_whose_creator_was_demoted_loses_the_wildcard() -> None:
    """Keeps what an editor holds of its other scopes and what they imply
    (`write:settings` implies `read:workspace`), nothing else."""
    held = await _held(["admin", "run:flow", "write:settings", "read:runs"], "editor")
    assert held == {"run:flow", "read:runs", "read:workspace"}
    assert await _held(["admin"], "editor") == set()


async def test_project_grants_narrow_to_the_declared_scopes() -> None:
    class Scoped:
        resource_scoped = True

        async def grants(self, workspace_id: str, user_id: str, role: str | None) -> Grants:
            return Grants(
                workspace=frozenset({"read:workspace"}),
                by_project={
                    "A": frozenset({"draft:flows", "run:flow"}),
                    "B": frozenset({"read:runs"}),
                },
            )

    grants = await key_grants(Scoped(), "ws", CREATOR, None, ["draft:flows"])
    assert grants.workspace == {"read:workspace"}
    assert grants.by_project == {"A": {"draft:flows"}}  # B shares nothing: dropped


def test_mint_check_names_what_the_minter_cannot_grant() -> None:
    """`POST /api/keys` refuses each requested scope `authz.can` says no to."""

    def above(role: str, scopes: list[str]) -> list[str]:
        ctx = WorkspaceContext(workspace_id="ws", principal="user:u", role=role, scopes=[])
        authz = Authz(ctx, Grants(workspace=ROLE_PERMISSIONS[role]), resource_scoped=False)
        return [scope for scope in scopes if not authz.can(scope)]

    assert above("editor", ["run:flow", "write:settings"]) == ["write:settings"]
    assert above("owner", ["admin"]) == []
    assert above("viewer", ["read:runs"]) == []
