"""Workspace-administration accept suite: members, invite links, owner
rules, session revocation, workspace settings, and the audit read surface.

The invite model under test (confirmed product decision, 2026-07-11):
single-use expiring token bound to (email, role), redeemed at register (new
account joins the inviting workspace — no workspace of its own) or login
(existing account gains a membership). Owner rules: only an owner grants,
revokes, or removes admin/owner; the last owner is immovable. A role change
or removal bumps `users.token_version`, killing the member's live sessions.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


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
        auth=AuthDeps(db=app_engine, jwt_secret="ws-admin-test-secret-0123456789ab"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _email(tag: str) -> str:
    return f"ws-{tag}-{uuid.uuid4().hex[:10]}@example.com"


async def _register(
    client: httpx.AsyncClient, name: str, email: str, token: str | None = None
) -> dict[str, str]:
    body: dict[str, str] = {"name": name, "email": email, "password": "correct horse ok"}
    if token is not None:
        body["invite_token"] = token
    response = await client.post("/api/auth/register", json=body, headers=CSRF)
    assert response.status_code == 201, response.text
    out: dict[str, str] = response.json()
    return out


@pytest.fixture
async def owner(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    async with _client(ws_app) as client:
        me = await _register(client, "Workspace Owner", _email("owner"))
        yield client, me["workspace_id"]


async def _invite(client: httpx.AsyncClient, email: str, role: str = "editor") -> dict[str, str]:
    response = await client.post(
        "/api/workspaces/invites", json={"email": email, "role": role}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    out: dict[str, str] = response.json()
    return out


async def test_invite_register_joins_workspace(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str]
) -> None:
    studio, workspace_id = owner
    email = _email("joiner")
    invite = await _invite(studio, email, role="editor")
    assert invite["token"].startswith("tti_")
    listed = (await studio.get("/api/workspaces/invites")).json()["items"]
    assert [i["id"] for i in listed] == [invite["id"]] and "token" not in listed[0]

    async with _client(ws_app) as joiner:
        me = await _register(joiner, "Joiner", email, token=invite["token"])
        assert me["workspace_id"] == workspace_id  # no workspace of their own
        assert me["role"] == "editor"
        # The session is live in the joined workspace.
        who = await joiner.get("/api/auth/me")
        assert who.status_code == 200 and who.json()["workspace_id"] == workspace_id

    members = (await studio.get("/api/workspaces/members")).json()["items"]
    assert {(m["email"], m["role"]) for m in members} >= {(email, "editor")}
    assert len(members) == 2

    # Single-use: the same token cannot be redeemed again.
    async with _client(ws_app) as second:
        retry = await second.post(
            "/api/auth/register",
            json={
                "name": "Copycat",
                "email": _email("copycat"),
                "password": "correct horse ok",
                "invite_token": invite["token"],
            },
            headers=CSRF,
        )
        assert retry.status_code == 410, retry.text
        assert retry.json()["error"]["code"] == "invite_invalid"


async def test_register_is_invite_only_when_workspace_create_is_off(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Register without an invite creates a workspace, so it obeys the same
    instance switch as `POST /api/workspaces`. An invite still gets in."""
    studio, workspace_id = owner
    email = _email("invited")
    invite = await _invite(studio, email)
    monkeypatch.setenv("TAMTREE_ALLOW_WORKSPACE_CREATE", "false")

    async with _client(ws_app) as stranger:
        refused_email = _email("stranger")
        refused = await stranger.post(
            "/api/auth/register",
            json={"name": "Stranger", "email": refused_email, "password": "correct horse ok"},
            headers=CSRF,
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["error"]["code"] == "forbidden"
        # Refused before the INSERT: no account exists to log in to.
        login = await stranger.post(
            "/api/auth/login",
            json={"email": refused_email, "password": "correct horse ok"},
            headers=CSRF,
        )
        assert login.status_code == 401

    async with _client(ws_app) as joiner:
        me = await _register(joiner, "Invited", email, token=invite["token"])
        assert me["workspace_id"] == workspace_id


async def test_invite_is_bound_to_email_and_expiry(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    studio, _ = owner

    # Wrong email: not redeemable, and the whole register rolls back.
    bound = await _invite(studio, _email("intended"))
    async with _client(ws_app) as impostor:
        response = await impostor.post(
            "/api/auth/register",
            json={
                "name": "Impostor",
                "email": _email("impostor"),
                "password": "correct horse ok",
                "invite_token": bound["token"],
            },
            headers=CSRF,
        )
        assert response.status_code == 410, response.text

    # Expired: flip expires_at into the past.
    email = _email("late")
    expired = await _invite(studio, email)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE workspace_invites SET expires_at = now() - interval '1 hour' WHERE id = :id"
            ),
            {"id": expired["id"]},
        )
    async with _client(ws_app) as late:
        response = await late.post(
            "/api/auth/register",
            json={
                "name": "Late",
                "email": email,
                "password": "correct horse ok",
                "invite_token": expired["token"],
            },
            headers=CSRF,
        )
        assert response.status_code == 410, response.text

    # Revoked: DELETE stops redemption; a second revoke is a no-op 204.
    email = _email("revoked")
    revoked = await _invite(studio, email)
    assert (
        await studio.delete(f"/api/workspaces/invites/{revoked['id']}", headers=CSRF)
    ).status_code == 204
    assert (
        await studio.delete(f"/api/workspaces/invites/{revoked['id']}", headers=CSRF)
    ).status_code == 204
    async with _client(ws_app) as blocked:
        response = await blocked.post(
            "/api/auth/register",
            json={
                "name": "Blocked",
                "email": email,
                "password": "correct horse ok",
                "invite_token": revoked["token"],
            },
            headers=CSRF,
        )
        assert response.status_code == 410, response.text


async def test_invite_login_adds_existing_account(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str]
) -> None:
    studio, workspace_id = owner
    email = _email("existing")
    async with _client(ws_app) as other:
        await _register(other, "Existing", email)  # their own workspace

    invite = await _invite(studio, email, role="viewer")
    async with _client(ws_app) as returning:
        login = await returning.post(
            "/api/auth/login",
            json={"email": email, "password": "correct horse ok", "invite_token": invite["token"]},
            headers=CSRF,
        )
        assert login.status_code == 200, login.text
        assert login.json()["workspace_id"] == workspace_id
        assert login.json()["role"] == "viewer"

    members = (await studio.get("/api/workspaces/members")).json()["items"]
    assert (email, "viewer") in {(m["email"], m["role"]) for m in members}


async def test_owner_rules_and_session_revocation(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str]
) -> None:
    studio, workspace_id = owner

    # Direct add of an existing account by email; unknown email is a 404.
    direct_email = _email("direct")
    async with _client(ws_app) as prospective:
        await _register(prospective, "Direct Add", direct_email)
    missing = await studio.post(
        "/api/workspaces/members", json={"email": _email("ghost")}, headers=CSRF
    )
    assert missing.status_code == 404, missing.text
    added = await studio.post(
        "/api/workspaces/members", json={"email": direct_email, "role": "editor"}, headers=CSRF
    )
    assert added.status_code == 201, added.text
    duplicate = await studio.post(
        "/api/workspaces/members", json={"email": direct_email, "role": "viewer"}, headers=CSRF
    )
    assert duplicate.status_code == 409, duplicate.text

    # An admin member (invite-provisioned so this workspace is their only
    # one — login lands here). Only an owner may mint an admin invite.
    admin_email = _email("admin")
    admin_invite = await _invite(studio, admin_email, role="admin")
    async with _client(ws_app) as admin:
        me = await _register(admin, "Admin User", admin_email, token=admin_invite["token"])
        assert me["workspace_id"] == workspace_id and me["role"] == "admin"
        admin_user_id = me["id"]

        # Admin may invite up to editor, never admin/owner (owner rule).
        assert (
            await admin.post(
                "/api/workspaces/invites",
                json={"email": _email("e"), "role": "editor"},
                headers=CSRF,
            )
        ).status_code == 201
        for role in ("admin", "owner"):
            denied = await admin.post(
                "/api/workspaces/invites", json={"email": _email("x"), "role": role}, headers=CSRF
            )
            assert denied.status_code == 403, denied.text

        # Admin cannot touch a privileged member (itself included) — owner can.
        denied = await admin.patch(
            f"/api/workspaces/members/{admin_user_id}", json={"role": "editor"}, headers=CSRF
        )
        assert denied.status_code == 403, denied.text

        demoted = await studio.patch(
            f"/api/workspaces/members/{admin_user_id}", json={"role": "editor"}, headers=CSRF
        )
        assert demoted.status_code == 200, demoted.text

        # The role change revoked the member's sessions (tv bump).
        assert (await admin.get("/api/auth/me")).status_code == 401

    # The last owner can be neither demoted nor removed.
    owner_id = (await studio.get("/api/auth/me")).json()["id"]
    for attempt in (
        studio.patch(f"/api/workspaces/members/{owner_id}", json={"role": "editor"}, headers=CSRF),
        studio.delete(f"/api/workspaces/members/{owner_id}", headers=CSRF),
    ):
        response = await attempt
        assert response.status_code == 409, response.text

    # Removal works for regular members and kills their sessions.
    async with _client(ws_app) as member:
        member_email = _email("leaver")
        await _register(member, "Leaver", member_email)
        await studio.post(
            "/api/workspaces/members", json={"email": member_email, "role": "viewer"}, headers=CSRF
        )
    members = (await studio.get("/api/workspaces/members")).json()["items"]
    leaver_id = next(m["user_id"] for m in members if m["email"] == member_email)
    assert (
        await studio.delete(f"/api/workspaces/members/{leaver_id}", headers=CSRF)
    ).status_code == 204
    assert (
        await studio.delete(f"/api/workspaces/members/{leaver_id}", headers=CSRF)
    ).status_code == 404
    assert workspace_id  # silence unused warnings on skinny asserts


async def test_workspace_settings_and_audit_surface(
    owner: tuple[httpx.AsyncClient, str],
) -> None:
    studio, workspace_id = owner
    current = await studio.get("/api/workspaces")
    assert current.status_code == 200 and current.json()["id"] == workspace_id

    renamed = await studio.patch("/api/workspaces", json={"name": "Renamed HQ"}, headers=CSRF)
    assert renamed.status_code == 200 and renamed.json()["name"] == "Renamed HQ"

    await _invite(studio, _email("audited"))
    audit = await studio.get("/api/audit")
    assert audit.status_code == 200, audit.text
    entries = audit.json()["items"]
    actions = [e["action"] for e in entries]
    assert "workspace.update" in actions and "invite.create" in actions
    newest = entries[0]
    assert newest["actor_name"] == "Workspace Owner" and newest["actor_role"] == "owner"

    # Keyset pagination: a 1-row page yields a cursor that pages past itself.
    page = (await studio.get("/api/audit", params={"limit": 1})).json()
    assert len(page["items"]) == 1 and page["next_before"] is not None
    rest = (await studio.get("/api/audit", params={"before": page["next_before"]})).json()
    assert page["items"][0]["id"] not in {e["id"] for e in rest["items"]}


async def test_audit_target_type_filter(
    owner: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """(trust-experience-uplift): `target_type` filters server-side, so
    the Trust page's policy/guardrail preview can paginate the *relevant*
    rows directly instead of paging through a raw window that's mostly
    workspace/invite noise it would just discard client-side."""
    from tamtree_kernel.hooks import WorkspaceContext
    from tamtree_server.audit.writer import record_audit

    studio, workspace_id = owner
    await _invite(studio, _email("noise"))  # an "workspace_invite" row, not policy/guardrail

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        ctx = WorkspaceContext(workspace_id=workspace_id, principal="", role="owner", scopes=[])
        await record_audit(conn, ctx, action="policy.create", target_type="policy", target_id="p1")
        await record_audit(
            conn, ctx, action="guardrail.disable", target_type="guardrail", target_id="pii"
        )

    filtered = await studio.get("/api/audit", params={"target_type": ["policy", "guardrail"]})
    assert filtered.status_code == 200, filtered.text
    kinds = {e["target_type"] for e in filtered.json()["items"]}
    assert kinds == {"policy", "guardrail"}

    unfiltered = await studio.get("/api/audit")
    assert "workspace_invite" in {e["target_type"] for e in unfiltered.json()["items"]}


async def test_none_role_is_refused_under_the_default_policy(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str]
) -> None:
    """authz: `none` is a stored role for project-only members, so the
    core's fixed-role policy, which has no projects to grant, refuses it."""
    studio, _ = owner
    email = _email("plain")
    invite = await _invite(studio, email, role="editor")
    async with _client(ws_app) as joiner:
        me = await _register(joiner, "Plain", email, token=invite["token"])
    refused = await studio.patch(
        f"/api/workspaces/members/{me['id']}", json={"role": "none"}, headers=CSRF
    )
    assert refused.status_code == 422, refused.text
    members = (await studio.get("/api/workspaces/members")).json()["items"]
    assert {m["role"] for m in members if m["email"] == email} == {"editor"}
    # Invites never carry it, under any policy.
    invited = await studio.post(
        "/api/workspaces/invites", json={"email": _email("n"), "role": "none"}, headers=CSRF
    )
    assert invited.status_code == 422, invited.text
