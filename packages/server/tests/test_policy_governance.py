"""Governance accept suite: mandatory-policy changes are
owner/admin-only and every attempt (allowed or denied) writes an `audit_log`
row; `policy_compliance` can't be disabled while a mandatory policy exists
(API write guard + gateway carve-out). The resolver's mandatory auto-attach
is proven in test_agentresolver; the advisory-never-blocks detector verdict
in packages/guardrails/tests/test_judges.py.
"""

import json
import uuid
from typing import Any

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.guardrails.gateway import PgGuardrailGateway
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

# Low-cost params: login verifies then rehashes to anyway.
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p7-test-secret-0123456789abcdef0"),
    )


async def _register_owner(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    """Register a fresh owner; returns (client, workspace_id)."""
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Gov Owner",
            "email": f"gov-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


async def _login_editor(
    app: FastAPI, admin_engine: AsyncEngine, workspace_id: str
) -> httpx.AsyncClient:
    """Seed an editor membership in `workspace_id` and log the user in."""
    email = f"editor-{uuid.uuid4().hex[:10]}@example.com"
    password = "editor pass long enough"
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Gov Editor') RETURNING id"
                ),
                {"email": email, "hash": _TEST_HASHER.hash(password)},
            )
        ).one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'editor')"
            ),
            {"ws": workspace_id, "user": str(row.id)},
        )
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    login = await client.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
    )
    assert login.status_code == 200, login.text
    assert login.json()["role"] == "editor"
    return client


async def _audit_rows(admin_engine: AsyncEngine, workspace_id: str) -> list[Any]:
    # These tests assert the exact policy-governance row set; the auth
    # events (`auth.login` from the login fixtures) and the `workspace.create`
    # row the register fixture now writes are workspace/auth lifecycle noise,
    # covered elsewhere (test_audit_events / test_workspace_lifecycle) and
    # filtered out here.
    async with admin_engine.begin() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT action, outcome, actor_role, actor_user_id,"
                        " target_type, target_id, metadata"
                        " FROM audit_log WHERE workspace_id = :ws"
                        " AND action NOT LIKE 'auth.%' AND action <> 'workspace.create'"
                        " ORDER BY created_at"
                    ),
                    {"ws": workspace_id},
                )
            ).all()
        )


def _meta(row: Any) -> dict[str, Any]:
    metadata = row.metadata
    parsed = json.loads(metadata) if isinstance(metadata, str) else metadata
    assert isinstance(parsed, dict)
    return parsed


async def _create_policy(
    client: httpx.AsyncClient, *, name: str, enforcement: str
) -> httpx.Response:
    return await client.post(
        "/api/policies",
        json={"name": name, "content_md": f"{name} body.", "enforcement": enforcement},
        headers=CSRF,
    )


# -- RBAC + audit on /api/policies --------------------------------------------


async def test_editor_cannot_downgrade_or_delete_mandatory(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    owner, ws = await _register_owner(ws_app)
    editor = await _login_editor(ws_app, admin_engine, ws)
    try:
        created = await _create_policy(owner, name="No legal advice", enforcement="mandatory")
        assert created.status_code == 201, created.text
        policy_id = created.json()["id"]

        downgrade = await editor.patch(
            f"/api/policies/{policy_id}", json={"enforcement": "advisory"}, headers=CSRF
        )
        assert downgrade.status_code == 403
        delete = await editor.delete(f"/api/policies/{policy_id}", headers=CSRF)
        assert delete.status_code == 403
        # Plain edits of a mandatory policy are gated too.
        edit = await editor.patch(
            f"/api/policies/{policy_id}", json={"content_md": "weaker"}, headers=CSRF
        )
        assert edit.status_code == 403

        # Policy unchanged.
        listed = await owner.get("/api/policies")
        (row,) = [p for p in listed.json()["items"] if p["id"] == policy_id]
        assert row["enforcement"] == "mandatory"
        assert row["content_md"] == "No legal advice body."

        denied = [r for r in await _audit_rows(admin_engine, ws) if r.outcome == "denied"]
        assert sorted(r.action for r in denied) == [
            "policy.delete",
            "policy.downgrade",
            "policy.update",
        ]
        assert all(r.actor_role == "editor" for r in denied)
        assert all(r.target_type == "policy" and r.target_id == policy_id for r in denied)
    finally:
        await owner.aclose()
        await editor.aclose()


async def test_owner_can_downgrade_and_delete_mandatory(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    owner, ws = await _register_owner(ws_app)
    try:
        created = await _create_policy(owner, name="Data handling", enforcement="mandatory")
        assert created.status_code == 201
        policy_id = created.json()["id"]

        downgrade = await owner.patch(
            f"/api/policies/{policy_id}", json={"enforcement": "advisory"}, headers=CSRF
        )
        assert downgrade.status_code == 200
        assert downgrade.json()["enforcement"] == "advisory"

        # Promote back, then delete while mandatory.
        promote = await owner.patch(
            f"/api/policies/{policy_id}", json={"enforcement": "mandatory"}, headers=CSRF
        )
        assert promote.status_code == 200
        deleted = await owner.delete(f"/api/policies/{policy_id}", headers=CSRF)
        assert deleted.status_code == 204

        rows = await _audit_rows(admin_engine, ws)
        assert sorted((r.action, r.outcome) for r in rows) == [
            ("policy.create", "success"),
            ("policy.delete", "success"),
            ("policy.downgrade", "success"),
            ("policy.update", "success"),
        ]
        assert all(r.actor_role == "owner" and r.actor_user_id is not None for r in rows)
        (downgrade_row,) = [r for r in rows if r.action == "policy.downgrade"]
        assert _meta(downgrade_row)["old_enforcement"] == "mandatory"
        assert _meta(downgrade_row)["new_enforcement"] == "advisory"
    finally:
        await owner.aclose()


async def test_create_mandatory_requires_owner_or_admin(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    owner, ws = await _register_owner(ws_app)
    editor = await _login_editor(ws_app, admin_engine, ws)
    try:
        denied = await _create_policy(editor, name="Editor tries", enforcement="mandatory")
        assert denied.status_code == 403
        allowed = await _create_policy(owner, name="Owner creates", enforcement="mandatory")
        assert allowed.status_code == 201

        rows = await _audit_rows(admin_engine, ws)
        assert sorted((r.action, r.outcome) for r in rows) == [
            ("policy.create", "denied"),
            ("policy.create", "success"),
        ]
        (denied_row,) = [r for r in rows if r.outcome == "denied"]
        assert denied_row.actor_role == "editor"
        assert _meta(denied_row)["name"] == "Editor tries"
        (success_row,) = [r for r in rows if r.outcome == "success"]
        assert success_row.target_id == allowed.json()["id"]
    finally:
        await owner.aclose()
        await editor.aclose()


async def test_advisory_changes_stay_editor_grade_and_unaudited(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    owner, ws = await _register_owner(ws_app)
    editor = await _login_editor(ws_app, admin_engine, ws)
    try:
        created = await _create_policy(editor, name="Tone", enforcement="advisory")
        assert created.status_code == 201
        policy_id = created.json()["id"]
        edited = await editor.patch(
            f"/api/policies/{policy_id}", json={"content_md": "Be kind."}, headers=CSRF
        )
        assert edited.status_code == 200
        deleted = await editor.delete(f"/api/policies/{policy_id}", headers=CSRF)
        assert deleted.status_code == 204
        assert await _audit_rows(admin_engine, ws) == []
    finally:
        await owner.aclose()
        await editor.aclose()


# -- the per-rule on/off switch (0084) -----------------------------------------


async def test_switching_a_rule_off_keeps_the_document_and_its_history(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """Off is not a disguised delete: the policy, its active version and its
    whole `policy_versions` history survive untouched."""
    owner, _ws = await _register_owner(ws_app)
    try:
        created = await _create_policy(owner, name="Tone", enforcement="advisory")
        policy_id = created.json()["id"]
        assert created.json()["enabled"] is True
        edited = await owner.patch(
            f"/api/policies/{policy_id}", json={"content_md": "Be kind."}, headers=CSRF
        )
        assert edited.json()["version"] == 2

        off = await owner.patch(f"/api/policies/{policy_id}", json={"enabled": False}, headers=CSRF)
        assert off.status_code == 200
        assert off.json()["enabled"] is False
        assert off.json()["content_md"] == "Be kind."
        assert off.json()["version"] == 2

        versions = await owner.get(f"/api/policies/{policy_id}/versions")
        assert [v["version"] for v in versions.json()["items"]] == [2, 1]

        listed = await owner.get("/api/policies")
        assert [(p["name"], p["enabled"]) for p in listed.json()["items"]] == [("Tone", False)]

        back_on = await owner.patch(
            f"/api/policies/{policy_id}", json={"enabled": True}, headers=CSRF
        )
        assert back_on.json()["enabled"] is True
    finally:
        await owner.aclose()


async def test_toggling_an_advisory_rule_stays_editor_grade_and_unaudited(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    owner, ws = await _register_owner(ws_app)
    editor = await _login_editor(ws_app, admin_engine, ws)
    try:
        created = await _create_policy(editor, name="Tone", enforcement="advisory")
        policy_id = created.json()["id"]
        off = await editor.patch(
            f"/api/policies/{policy_id}", json={"enabled": False}, headers=CSRF
        )
        assert off.status_code == 200
        assert await _audit_rows(admin_engine, ws) == []
    finally:
        await owner.aclose()
        await editor.aclose()


async def test_switching_a_mandatory_rule_off_is_governed_like_a_downgrade(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """Off takes a mandatory policy out of force, so it may not be the
    cheap way around the downgrade gate — owner/admin only, and audited under
    its own action so the log distinguishes the two."""
    owner, ws = await _register_owner(ws_app)
    editor = await _login_editor(ws_app, admin_engine, ws)
    try:
        created = await _create_policy(owner, name="Data handling", enforcement="mandatory")
        policy_id = created.json()["id"]

        denied = await editor.patch(
            f"/api/policies/{policy_id}", json={"enabled": False}, headers=CSRF
        )
        assert denied.status_code == 403
        still_on = await owner.get("/api/policies")
        assert still_on.json()["items"][0]["enabled"] is True

        allowed = await owner.patch(
            f"/api/policies/{policy_id}", json={"enabled": False}, headers=CSRF
        )
        assert allowed.status_code == 200
        back_on = await owner.patch(
            f"/api/policies/{policy_id}", json={"enabled": True}, headers=CSRF
        )
        assert back_on.status_code == 200

        rows = await _audit_rows(admin_engine, ws)
        assert sorted((r.action, r.outcome) for r in rows) == [
            ("policy.create", "success"),
            ("policy.disable", "denied"),
            ("policy.disable", "success"),
            ("policy.enable", "success"),
        ]
        (denied_row,) = [r for r in rows if r.outcome == "denied"]
        assert denied_row.actor_role == "editor"
        assert _meta(denied_row)["old_enabled"] is True
        assert _meta(denied_row)["new_enabled"] is False
        (enable_row,) = [r for r in rows if r.action == "policy.enable"]
        assert _meta(enable_row)["new_enabled"] is True
    finally:
        await owner.aclose()
        await editor.aclose()


async def test_a_switched_off_mandatory_rule_releases_policy_compliance(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """The whole point of the switch reaching the enforcement path: while the
    only mandatory policy is off, `policy_compliance` is neither pinned on by
    the gateway nor undisableable through the API."""
    owner, ws = await _register_owner(ws_app)
    try:
        created = await _create_policy(owner, name="Hard rule", enforcement="mandatory")
        policy_id = created.json()["id"]
        gateway = PgGuardrailGateway(admin_engine)

        blocked = await owner.put(
            "/api/guardrails/policy_compliance", json={"enabled": False}, headers=CSRF
        )
        assert blocked.status_code == 409
        assert await gateway.policy_docs(ws) != []

        off = await owner.patch(f"/api/policies/{policy_id}", json={"enabled": False}, headers=CSRF)
        assert off.status_code == 200

        # Not sent to the detector, and no longer forcing the check on.
        assert await gateway.policy_docs(ws) == []
        allowed = await owner.put(
            "/api/guardrails/policy_compliance", json={"enabled": False}, headers=CSRF
        )
        assert allowed.status_code == 200
        rules = {r.detector: r for r in await gateway.rules(ws)}
        assert rules["policy_compliance"].enabled is False
    finally:
        await owner.aclose()


# -- guardrails write guard + gateway carve-out --------------------------------


async def test_disable_policy_compliance_conflicts_while_mandatory_exists(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    owner, ws = await _register_owner(ws_app)
    try:
        # No mandatory policy yet: disabling is allowed (control).
        off = await owner.put(
            "/api/guardrails/policy_compliance", json={"enabled": False}, headers=CSRF
        )
        assert off.status_code == 200, off.text

        created = await _create_policy(owner, name="Hard rule", enforcement="mandatory")
        assert created.status_code == 201
        policy_id = created.json()["id"]

        blocked = await owner.put(
            "/api/guardrails/policy_compliance", json={"enabled": False}, headers=CSRF
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "conflict"

        denied = [r for r in await _audit_rows(admin_engine, ws) if r.outcome == "denied"]
        assert [(r.action, r.target_type, r.target_id) for r in denied] == [
            ("guardrail.disable", "guardrail", "policy_compliance")
        ]

        # Escape hatch: downgrade the policy, then disabling works again.
        downgraded = await owner.patch(
            f"/api/policies/{policy_id}", json={"enforcement": "advisory"}, headers=CSRF
        )
        assert downgraded.status_code == 200
        off_again = await owner.put(
            "/api/guardrails/policy_compliance", json={"enabled": False}, headers=CSRF
        )
        assert off_again.status_code == 200
    finally:
        await owner.aclose()


async def test_gateway_forces_policy_compliance_when_mandatory_exists(
    admin_engine: AsyncEngine,
) -> None:
    """An `agent_guardrails` (or `guardrails`) row disabling policy_compliance
    is inert while the workspace has a mandatory policy."""
    ws = str(uuid.uuid4())
    agent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'gov', :slug)"),
            {"id": ws, "slug": f"gov-{ws[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Lead')"),
            {"id": agent_id, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Be helpful.')"
            ),
            {"id": version_id, "ws": ws, "aid": agent_id},
        )
        await conn.execute(
            text(
                "INSERT INTO guardrails (workspace_id, detector, enabled)"
                " VALUES (:ws, 'policy_compliance', false)"
            ),
            {"ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_guardrails"
                " (workspace_id, agent_version_id, detector, enabled, action, fail_closed)"
                " VALUES (:ws, :vid, 'policy_compliance', false, 'flag', true)"
            ),
            {"ws": ws, "vid": version_id},
        )

    gateway = PgGuardrailGateway(admin_engine)

    # No mandatory policy: the disabling override applies as written.
    rules = {r.detector: r for r in await gateway.rules(ws, agent_version_id=version_id)}
    assert rules["policy_compliance"].enabled is False

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO policies (workspace_id, name, enforcement)"
                " VALUES (:ws, 'Hard rule', 'mandatory')"
            ),
            {"ws": ws},
        )

    # Mandatory policy present: the override is inert — enabled, verdict's
    # own action (blocks on mandatory), other knobs preserved.
    rules = {r.detector: r for r in await gateway.rules(ws, agent_version_id=version_id)}
    forced = rules["policy_compliance"]
    assert forced.enabled is True
    assert forced.action is None
    assert forced.fail_closed is True  # kept from the agent override

    # Workspace-scope disable (no agent rows in play) is inert too.
    workspace_scope = {r.detector: r for r in await gateway.rules(ws)}
    assert workspace_scope["policy_compliance"].enabled is True
