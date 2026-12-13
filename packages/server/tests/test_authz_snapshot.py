"""authz-framework A3: the permission table reproduces the role ladder exactly.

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
from tamtree_server.app import create_app
from tamtree_server.authz import (
    HANDLER_ROUTES,
    ROUTE_TABLE,
    SHARED_ROUTES,
    WIDE_ROUTES,
    Authz,
    RoleTablePolicy,
)
from tamtree_server.key_scopes import key_grants
from tamtree_server.permissions import (
    ANY_MEMBER,
    CATALOGUE,
    FIXED_ROLES,
    IMPLIED,
    ROLE_PERMISSIONS,
)

from .test_api_keys import _v1_api_routes

SNAPSHOT = json.loads((Path(__file__).parent / "fixtures" / "authz_snapshot.json").read_text())

#: Routes mounted after the A0 baseline, which is never regenerated: each with
#: the roles that reach it, checked here instead of against the fixture.
ADDED_AFTER_BASELINE: dict[str, list[str]] = {
    "POST /api/authz/check": list(FIXED_ROLES),  # A6: any member, about their own grants
    "GET /api/authz/roles": list(FIXED_ROLES),  # A10: the fixed-role reference
    # user-profile: the workspace mail server holds an SMTP password.
    "GET /api/settings/email": ["admin", "owner"],
    "PUT /api/settings/email": ["admin", "owner"],
    "DELETE /api/settings/email": ["admin", "owner"],
    "POST /api/settings/email/test": ["admin", "owner"],
    # search-box S2: a read across the indexed content.
    "GET /api/search": list(FIXED_ROLES),
    "GET /api/search/recent": list(FIXED_ROLES),
    "POST /api/search/recent": list(FIXED_ROLES),
    # lead-agent follow-up LA5: Save as new agent creates an agent.
    "POST /api/agents/{agent_id}/derive": ["editor", "admin", "owner"],
    # Second factor: only an owner resets a member's.
    "POST /api/workspaces/members/{user_id}/mfa/reset": ["owner"],
    # Knowledge indexing 1.4: why a document is still queued, for anyone who
    # can see the document.
    "GET /api/knowledge-bases/indexing-health": list(FIXED_ROLES),
    # Knowledge indexing 1.6: the upload types and size limit.
    "GET /api/knowledge-bases/document-types": list(FIXED_ROLES),
    # Knowledge indexing 4.3: the document drawer and its passages.
    "GET /api/knowledge-bases/{kb_id}/documents/{document_id}": list(FIXED_ROLES),
    "GET /api/knowledge-bases/{kb_id}/documents/{document_id}/chunks": list(FIXED_ROLES),
    # Knowledge indexing 4.4: the splitting preview, an editor's.
    "POST /api/knowledge-bases/{kb_id}/split-preview": ["editor", "admin", "owner"],
    # Knowledge indexing 4.6: the answer preview, an editor's (it spends tokens).
    "POST /api/knowledge-bases/{kb_id}/answer": ["editor", "admin", "owner"],
    # Knowledge indexing 5.5: the used-by panel.
    "GET /api/knowledge-bases/{kb_id}/usage": list(FIXED_ROLES),
    # Knowledge indexing 4.7: saved test questions.
    "GET /api/knowledge-bases/{kb_id}/test-questions": list(FIXED_ROLES),
    "POST /api/knowledge-bases/{kb_id}/test-questions": ["editor", "admin", "owner"],
    "DELETE /api/knowledge-bases/{kb_id}/test-questions/{question_id}": [
        "editor",
        "admin",
        "owner",
    ],
    "POST /api/knowledge-bases/{kb_id}/test-questions/run": ["editor", "admin", "owner"],
    # Knowledge indexing 3.4: the Vector stores page's pending drops.
    "GET /api/vector-store-connections/pending-drops": list(FIXED_ROLES),
    "DELETE /api/vector-store-connections/pending-drops/{drop_id}": ["editor", "admin", "owner"],
    # 4.8: does an embedding model fit a store (embeds a text, probes the store).
    "POST /api/vector-store-connections/{connection_id}/fit": ["editor", "admin", "owner"],
    # ADR D3: browsing an attached base's points.
    "GET /api/knowledge-bases/{kb_id}/attached/points": list(FIXED_ROLES),
    # ADR D3: listing and describing a store's collections, for attaching.
    "GET /api/vector-store-connections/{connection_id}/collections": ["editor", "admin", "owner"],
    "GET /api/vector-store-connections/{connection_id}/collections/{collection}": [
        "editor",
        "admin",
        "owner",
    ],
    # Knowledge indexing 2.3: rebuilds, editor actions like reindex.
    "GET /api/knowledge-bases/{kb_id}/rebuild/preflight": ["editor", "admin", "owner"],
    "POST /api/knowledge-bases/{kb_id}/rebuild": ["editor", "admin", "owner"],
    "POST /api/knowledge-bases/{kb_id}/rebuild/cancel": ["editor", "admin", "owner"],
    "POST /api/knowledge-bases/{kb_id}/rebuild/swap": ["editor", "admin", "owner"],
    # Knowledge indexing 4.2: stopping an ingest, an editor's action.
    "POST /api/knowledge-bases/{kb_id}/documents/{document_id}/cancel": [
        "editor",
        "admin",
        "owner",
    ],
}
SNAPSHOT["api"].update(ADDED_AFTER_BASELINE)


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
    """A6: `wide` and `partial` change nothing under the role table (every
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
