"""The permission table reproduces the role ladder exactly.

`fixtures/authz_snapshot.json` was generated once, at the authz-framework
branch point (`3cd51016`, commit `5cd836a4`), from the role matrix and scope
table this framework replaced. It is never regenerated: these tests compare
today's route table, role sets and key narrowing against that record, so a
change of who may call what fails here rather than shipping silently.
"""

import json
from pathlib import Path

import pytest
from tamtree_kernel.hooks import Grants, WorkspaceContext
from tamtree_server.auth.authz import (
    HANDLER_ROUTES,
    ROUTE_TABLE,
    SHARED_ROUTES,
    WIDE_ROUTES,
    Authz,
    RoleTablePolicy,
)
from tamtree_server.auth.key_scopes import key_grants
from tamtree_server.auth.permissions import (
    ANY_MEMBER,
    CATALOGUE,
    FIXED_ROLES,
    IMPLIED,
    ROLE_PERMISSIONS,
)
from tamtree_server.platform.app import create_app

from .test_api_keys import _v1_api_routes

SNAPSHOT = json.loads((Path(__file__).parent / "fixtures" / "authz_snapshot.json").read_text())

#: Routes mounted after the baseline, which is never regenerated: each with
#: the roles that reach it, checked here instead of against the fixture.
ADDED_AFTER_BASELINE: dict[str, list[str]] = {
    "POST /api/authz/check": list(FIXED_ROLES),  # Any member, about their own grants
    "GET /api/authz/roles": list(FIXED_ROLES),  # The fixed-role reference
    # user-profile: the workspace mail server holds an SMTP password.
    "GET /api/settings/email": ["admin", "owner"],
    "PUT /api/settings/email": ["admin", "owner"],
    "DELETE /api/settings/email": ["admin", "owner"],
    "POST /api/settings/email/test": ["admin", "owner"],
    # A read across the indexed content.
    "GET /api/search": list(FIXED_ROLES),
    "GET /api/search/recent": list(FIXED_ROLES),
    "POST /api/search/recent": list(FIXED_ROLES),
    # lead-agent follow-up: Save as new agent creates an agent.
    "POST /api/agents/{agent_id}/derive": ["editor", "admin", "owner"],
    # Second factor: only an owner resets a member's.
    "POST /api/workspaces/members/{user_id}/mfa/reset": ["owner"],
    # Ask: talking to your own assistant starts runs, like a Try-it chat.
    "GET /api/assistant": ["editor", "admin", "owner"],
    "PATCH /api/assistant": ["editor", "admin", "owner"],
    "POST /api/assistant/reset": ["editor", "admin", "owner"],
    "GET /api/assistant/readiness": ["editor", "admin", "owner"],
    # Managed templates: reads are what any member sees; take, copy and apply
    # re-import as an import does; auto-update decides what gets published.
    "GET /api/flows/{flow_id}/template-update": list(FIXED_ROLES),
    "GET /api/templates/updates": list(FIXED_ROLES),
    "POST /api/flows/{flow_id}/template-update": ["editor", "admin", "owner"],
    "POST /api/templates/updates/apply": ["editor", "admin", "owner"],
    "PUT /api/templates/installs/{install_id}/auto-update": ["editor", "admin", "owner"],
    "GET /api/assistant/sessions": ["editor", "admin", "owner"],
    "POST /api/assistant/sessions": ["editor", "admin", "owner"],
    "PATCH /api/assistant/sessions/{session_id}": ["editor", "admin", "owner"],
    "POST /api/assistant/sessions/{session_id}/message": ["editor", "admin", "owner"],
    "POST /api/assistant/evals/run": ["editor", "admin", "owner"],
    # Verified targets: any member sees them; a verified one lets a step
    # probe a host, so adding, checking and removing is an admin's.
    "GET /api/targets": list(FIXED_ROLES),
    "GET /api/targets/{target_id}": list(FIXED_ROLES),
    "POST /api/targets": ["admin", "owner"],
    "PATCH /api/targets/{target_id}": ["admin", "owner"],
    "DELETE /api/targets/{target_id}": ["admin", "owner"],
    "POST /api/targets/{target_id}/verify": ["admin", "owner"],
}
SNAPSHOT["api"].update(ADDED_AFTER_BASELINE)
#: `/v1` routes mounted after the baseline, with the scope each declares.
V1_ADDED_AFTER_BASELINE: dict[str, str | None] = {
    "GET /v1/me": None,  # MP5: any key reads itself, so it declares no scope
}
SNAPSHOT["v1"].update(V1_ADDED_AFTER_BASELINE)


def _authz(role: str) -> Authz:
    ctx = WorkspaceContext(workspace_id="ws", principal="user:u", role=role, scopes=[])
    return Authz(ctx, Grants(workspace=ROLE_PERMISSIONS[role]), resource_scoped=False)


def test_the_route_table_has_the_snapshots_keys() -> None:
    assert {f"{m} {p}" for m, p in ROUTE_TABLE} == set(SNAPSHOT["api"])


@pytest.mark.parametrize("role", FIXED_ROLES)
def test_each_role_reaches_exactly_the_routes_it_did(role: str) -> None:
    authz = _authz(role)
    drift: list[str] = []
    for (method, path), rule in ROUTE_TABLE.items():
        allowed = rule.permission == ANY_MEMBER or authz.can(rule.permission)
        if allowed != (role in SNAPSHOT["api"][f"{method} {path}"]):
            drift.append(f"{method} {path}: {rule.permission} -> {allowed}")
    assert not drift, "\n".join(drift)


def test_any_member_is_only_where_every_role_was_allowed() -> None:
    for (method, path), rule in ROUTE_TABLE.items():
        if rule.permission == ANY_MEMBER:
            assert SNAPSHOT["api"][f"{method} {path}"] == list(FIXED_ROLES)


def test_phase_2_markings_are_where_the_classification_puts_them() -> None:
    """`wide` and `partial` change nothing under the role table (every
    grant is workspace-wide); they are set only from the three sets in
    `authz.py`, and only on rows whose permission can be held per project."""
    for key, rule in ROUTE_TABLE.items():
        assert rule.wide == (key in WIDE_ROUTES), key
        expected = (
            "shared" if key in SHARED_ROUTES else "handler" if key in HANDLER_ROUTES else "deny"
        )
        assert rule.partial == expected, key
        if rule.wide or rule.partial != "deny":
            assert CATALOGUE[rule.permission].kind == "project", key


def test_v1_routes_declare_the_scopes_they_did() -> None:
    declared: dict[str, str | None] = {}
    for route in _v1_api_routes(create_app()):
        scopes = [
            required
            for dep in route.dependencies
            if (required := getattr(dep.dependency, "required_scope", None)) is not None
        ]
        for method in (route.methods or set()) - {"HEAD", "OPTIONS"}:
            declared[f"{method} {route.path_format}"] = scopes[0] if scopes else None
    assert declared == SNAPSHOT["v1"]


@pytest.mark.parametrize("role", FIXED_ROLES)
async def test_a_single_scope_key_holds_it_exactly_when_its_creator_could(role: str) -> None:
    for scope, minimum in SNAPSHOT["scope_min_role"].items():
        grants = await key_grants(RoleTablePolicy(), "ws", "creator", role, [scope])
        expected = FIXED_ROLES.index(role) >= FIXED_ROLES.index(minimum)
        assert (scope in grants.workspace) is expected, f"{scope} for a {role}'s key"


def test_implications_match() -> None:
    assert {k: list(v) for k, v in IMPLIED.items()} == SNAPSHOT["implied"]
