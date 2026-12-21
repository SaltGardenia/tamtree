"""The grants evaluator, row by row against plan 3.3.

Pure: no database, no app. The evaluator is the only code that turns grants
into decisions, so its truth table is tested here once rather than per route.
"""

from types import SimpleNamespace
from typing import Any

import pytest
from tamtree_kernel import AuthorizationPolicy, Grants, PluginRefusedError, PluginRegistry
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.registry import _Registrar
from tamtree_kernel.testing import AuthorizationPolicyContract
from tamtree_server.auth.authz import (
    Authz,
    ListScope,
    ResourceRef,
    ResourceType,
    RoleTablePolicy,
    policy_of,
    resolve_grants,
)
from tamtree_server.auth.permissions import ROLE_PERMISSIONS
from tamtree_server.platform.api_errors import ApiError

CTX = WorkspaceContext(workspace_id="ws", principal="user:u", role=None, scopes=[])
TYPES = {
    "flow": ResourceType("flow", read="read:workspace", project_sql="SELECT 1"),
    "agent": ResourceType("agent", read="read:workspace"),
    "run": ResourceType("run", read="read:runs", project_sql="SELECT 1"),
}
FLOW_A = ResourceRef("flow", "f-a", "A")
FLOW_B = ResourceRef("flow", "f-b", "B")
FLOW_UNFILED = ResourceRef("flow", "f-u", None)
AGENT = ResourceRef("agent", "ag", None)


def _authz(
    workspace: frozenset[str] | set[str] = frozenset(),
    request: Any = None,
    **by_project: set[str],
) -> Authz:
    grants = Grants(
        workspace=frozenset(workspace),
        by_project={p: frozenset(names) for p, names in by_project.items()},
    )
    return Authz(CTX, grants, resource_scoped=True, request=request, resource_types=TYPES)


# -- wide / can --------------------------------------------------------------


def test_wide_is_membership_of_the_workspace_set() -> None:
    authz = _authz({"read:workspace"}, A={"draft:flows"})
    assert authz.wide("read:workspace")
    assert not authz.wide("draft:flows")


def test_can_holds_anywhere_for_project_kind_only() -> None:
    authz = _authz(set(), A={"draft:flows"})
    assert authz.can("draft:flows")  # project kind, held on A
    assert not authz.can("write:agents")


def test_unknown_names_are_always_false() -> None:
    authz = _authz({"bogus:thing"}, A={"bogus:thing"})
    for check in (authz.wide, authz.can):
        assert not check("bogus:thing")
    assert not authz.can_on("bogus:thing", FLOW_A)
    assert authz.list_scope("bogus:thing") == ListScope(all=False, project_ids=())


# -- can_on ------------------------------------------------------------------


def test_can_on_wide_holds_everywhere() -> None:
    authz = _authz({"draft:flows", "write:agents"})
    for ref in (FLOW_A, FLOW_B, FLOW_UNFILED, AGENT):
        assert authz.can_on("draft:flows", ref)
    assert authz.can_on("write:agents", AGENT)


def test_can_on_workspace_kind_needs_the_workspace_set() -> None:
    # Even a workspace-kind name smuggled into a project set (resolve_grants
    # strips it; Authz must not rely on that) does not count.
    authz = _authz(set(), A={"write:agents"})
    assert not authz.can_on("write:agents", AGENT)
    assert not authz.can_on("write:agents", FLOW_A)


def test_can_on_a_shared_type_is_can() -> None:
    authz = _authz(set(), A={"read:workspace"})
    assert authz.can_on("read:workspace", AGENT)
    assert not _authz().can_on("read:workspace", AGENT)


def test_can_on_a_project_bearing_type_reads_that_project() -> None:
    authz = _authz(set(), A={"draft:flows"})
    assert authz.can_on("draft:flows", FLOW_A)
    assert not authz.can_on("draft:flows", FLOW_B)
    assert not authz.can_on("draft:flows", FLOW_UNFILED)  # not in a project


def test_can_on_an_unknown_resource_type_is_refused() -> None:
    authz = _authz(set(), A={"draft:flows"})
    assert not authz.can_on("draft:flows", ResourceRef("mystery", "x", "A"))


# -- list_scope --------------------------------------------------------------


def test_list_scope_all_when_wide() -> None:
    assert _authz({"read:runs"}, A={"read:runs"}).list_scope("read:runs") == ListScope(True, ())


def test_list_scope_sorted_projects_holding_it() -> None:
    authz = _authz(set(), C={"read:runs"}, A={"read:runs"}, B={"draft:flows"})
    assert authz.list_scope("read:runs") == ListScope(False, ("A", "C"))
    assert authz.list_scope("write:agents") == ListScope(False, ())


# -- require -----------------------------------------------------------------


def _status(call: Any) -> tuple[int, str]:
    with pytest.raises(ApiError) as caught:
        call()
    return caught.value.status, caught.value.code


def test_require_without_a_ref_is_can_or_403() -> None:
    request = SimpleNamespace(state=SimpleNamespace())
    authz = _authz(set(), request=request, A={"draft:flows"})
    authz.require("draft:flows")
    assert not hasattr(request.state, "authz_denied")
    assert _status(lambda: authz.require("write:agents")) == (403, "forbidden")
    assert request.state.authz_denied is True


def test_require_on_a_target_answers_404_when_it_cannot_be_read() -> None:
    authz = _authz(set(), A={"read:workspace", "draft:flows"})
    authz.require("draft:flows", FLOW_A)
    # Readable, not writable: 403.
    assert _status(lambda: authz.require("write:flows", FLOW_A)) == (403, "forbidden")
    # Not readable: 404, so B's flow does not leak its existence.
    assert _status(lambda: authz.require("draft:flows", FLOW_B)) == (404, "not_found")
    assert _status(lambda: authz.require("draft:flows", FLOW_UNFILED)) == (404, "not_found")
    assert _status(lambda: authz.require("draft:flows", ResourceRef("mystery", "x", "A"))) == (
        404,
        "not_found",
    )


def test_the_403_message_names_the_permission() -> None:
    with pytest.raises(ApiError) as caught:
        _authz().require("write:settings")
    assert "'write:settings'" in caught.value.message


# -- resolve_grants: sanitizing and failure ----------------------------------


class _FixedPolicy:
    resource_scoped = True

    def __init__(self, result: Any) -> None:
        self.result = result

    async def grants(self, workspace_id: str, user_id: str, role: str | None) -> Grants:
        if isinstance(self.result, Exception):
            raise self.result
        return self.result  # type: ignore[no-any-return]


async def test_resolve_grants_strips_unknown_and_workspace_kind_names() -> None:
    raw = Grants(
        workspace=frozenset({"read:workspace", "made:up"}),
        by_project={
            "A": frozenset({"draft:flows", "write:agents", "made:up"}),
            "B": frozenset({"write:settings"}),  # workspace kind only: emptied, dropped
            "C": frozenset(),
        },
    )
    grants = await resolve_grants(_FixedPolicy(raw), "ws", "u", None)
    assert grants.workspace == {"read:workspace"}
    assert grants.by_project == {"A": {"draft:flows"}}


class _UnscopedPolicy(_FixedPolicy):
    resource_scoped = False


async def test_project_grants_from_an_unscoped_policy_are_dropped() -> None:
    """Without resource scoping nothing checks a target, so a project
    grant would act workspace-wide. It is ignored instead."""
    raw = Grants(
        workspace=frozenset({"read:workspace"}),
        by_project={"A": frozenset({"draft:flows"})},
    )
    grants = await resolve_grants(_UnscopedPolicy(raw), "ws", "u", None)
    assert grants.workspace == {"read:workspace"}
    assert grants.by_project == {}


@pytest.mark.parametrize("result", [RuntimeError("db down"), {"workspace": []}, None])
async def test_a_failing_policy_is_503(result: Any) -> None:
    with pytest.raises(ApiError) as caught:
        await resolve_grants(_FixedPolicy(result), "ws", "u", "owner")
    assert (caught.value.status, caught.value.code) == (503, "authz_unavailable")


# -- the default policy and the hook -------------------------------------------


@pytest.mark.parametrize("role", ["viewer", "editor", "admin", "owner", "none", None, "bogus"])
async def test_role_table_policy_returns_the_role_set_workspace_wide(role: str | None) -> None:
    policy = RoleTablePolicy()
    assert policy.resource_scoped is False
    grants = await resolve_grants(policy, "ws", "u", role)
    assert grants.workspace == ROLE_PERMISSIONS.get(role or "", frozenset())
    assert grants.by_project == {}


class TestRoleTablePolicyContract(AuthorizationPolicyContract):
    def make_policy(self) -> AuthorizationPolicy:
        return RoleTablePolicy()


def test_policy_of_falls_back_to_the_role_table() -> None:
    registry = PluginRegistry()
    assert isinstance(policy_of(registry), RoleTablePolicy)
    assert isinstance(policy_of(None), RoleTablePolicy)
    custom = _FixedPolicy(Grants(workspace=frozenset()))
    registry.register_hook("authorization_policy", custom)
    assert policy_of(registry) is custom


def test_the_hook_refuses_a_non_policy() -> None:
    with pytest.raises(PluginRefusedError, match="AuthorizationPolicy"):
        PluginRegistry().register_hook("authorization_policy", object())


def test_a_plugin_cannot_register_the_policy() -> None:
    registrar = _Registrar(PluginRegistry(), plugin="sneaky")
    with pytest.raises(PluginRefusedError, match="application hook"):
        registrar.register_hook("authorization_policy", RoleTablePolicy())


# -- register_routes (contract 3.7) -------------------------------------------


@pytest.fixture
def open_route_table(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[str, str], Any]:
    """A private copy of the route table, with registration still open."""
    from tamtree_server.auth import authz, permissions

    table = dict(authz.ROUTE_TABLE)
    monkeypatch.setattr(authz, "ROUTE_TABLE", table)
    monkeypatch.setattr(permissions, "is_frozen", lambda: False)
    monkeypatch.setattr(authz, "is_frozen", lambda: False)
    return table


def test_register_routes_adds_rows(open_route_table: dict[tuple[str, str], Any]) -> None:
    from tamtree_server.auth.authz import Rule, register_routes

    key = ("GET", "/api/acme/roles")
    register_routes({key: Rule("write:settings", wide=True)})
    assert open_route_table[key] == Rule("write:settings", wide=True)


def test_register_routes_refuses_bad_rows(open_route_table: dict[tuple[str, str], Any]) -> None:
    from tamtree_server.auth.authz import Rule, register_routes

    before = dict(open_route_table)
    with pytest.raises(ValueError, match="already defined"):
        register_routes({("GET", "/api/flows"): Rule("read:workspace")})
    with pytest.raises(ValueError, match="already defined"):
        register_routes({("GET", "/api/health"): Rule("read:workspace")})
    with pytest.raises(ValueError, match="unknown permissions"):
        register_routes(
            {
                ("GET", "/api/acme/a"): Rule("read:workspace"),
                ("GET", "/api/acme/b"): Rule("bogus:thing"),
            }
        )
    assert open_route_table == before  # all or nothing


def test_register_routes_after_freeze_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    from tamtree_server.auth import authz
    from tamtree_server.auth.authz import Rule, register_routes
    from tamtree_server.auth.permissions import CatalogueFrozenError

    monkeypatch.setattr(authz, "is_frozen", lambda: True)
    with pytest.raises(CatalogueFrozenError):
        register_routes({("GET", "/api/acme/roles"): Rule("write:settings")})
