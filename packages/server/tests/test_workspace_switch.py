"""Workspace-selection accept suite: the last-used landing rule,
the membership list (`GET /api/auth/workspaces`), and the session re-mint
(`POST /api/auth/workspaces/switch`).

Invariants under test: switching re-mints the one session cookie into the
target workspace; the list/switch reads are RLS-scoped to the caller;
non-membership is a uniform 404 whether the workspace exists or not
(enumeration resistance); the switch audit row lands in the target
workspace; and `token_version` is re-read on the re-mint so a concurrent
revocation wins.
"""

import uuid

import httpx
import jwt as pyjwt
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

JWT_SECRET = "workspace-switch-test-secret-0123"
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
        auth=AuthDeps(db=app_engine, jwt_secret=JWT_SECRET),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


def _email(tag: str) -> str:
    return f"switch-{tag}-{uuid.uuid4().hex[:10]}@example.com"


async def _register(client: httpx.AsyncClient, tag: str) -> dict[str, str]:
    response = await client.post(
        "/api/auth/register",
        json={"name": f"User {tag}", "email": _email(tag), "password": "correct horse ok"},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    out: dict[str, str] = response.json()
    return out


async def _login(client: httpx.AsyncClient, email: str) -> httpx.Response:
    client.cookies.clear()
    return await client.post(
        "/api/auth/login", json={"email": email, "password": "correct horse ok"}, headers=CSRF
    )


async def _add_workspace(
    admin_engine: AsyncEngine, user_id: str, name: str, role: str = "owner"
) -> str:
    """Create a workspace and drop `user_id` into it with `role` (bypassing the
    app-role RLS/DML boundaries — the test harness owns the DB)."""
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": name, "slug": f"ws-{uuid.uuid4().hex[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, :role)"
            ),
            {"ws": workspace_id, "user": user_id, "role": role},
        )
    return workspace_id


def _session_claims(client: httpx.AsyncClient) -> dict[str, object]:
    token = client.cookies.get("tamtree_session")
    assert token is not None
    return pyjwt.decode(token, JWT_SECRET, algorithms=["HS256"])


async def _last_workspace_id(admin_engine: AsyncEngine, user_id: str) -> str | None:
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT last_workspace_id FROM users WHERE id = :id"), {"id": user_id}
            )
        ).one()
    return str(row.last_workspace_id) if row.last_workspace_id else None


# -- The last-used landing rule -------------------------------------------


async def test_login_lands_in_last_used_then_falls_back(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "landing")
        user_id, ws_a = me["id"], me["workspace_id"]
        ws_b = await _add_workspace(admin_engine, user_id, "Second", role="editor")

        # A is older + last-used → login lands A.
        landed = await _login(client, me["email"])
        assert landed.status_code == 200
        assert landed.json()["workspace_id"] == ws_a

        # Switch to B, then a fresh login honors last-used = B (not oldest A).
        switched = await client.post(
            "/api/auth/workspaces/switch", json={"workspace_id": ws_b}, headers=CSRF
        )
        assert switched.status_code == 200, switched.text
        assert (await _login(client, me["email"])).json()["workspace_id"] == ws_b
        assert await _last_workspace_id(admin_engine, user_id) == ws_b

        # Remove the B membership → login silently falls back to oldest A.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "DELETE FROM workspace_memberships WHERE user_id = :user AND workspace_id = :ws"
                ),
                {"user": user_id, "ws": ws_b},
            )
        assert (await _login(client, me["email"])).json()["workspace_id"] == ws_a


async def test_register_sets_last_workspace(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "reg")
        assert await _last_workspace_id(admin_engine, me["id"]) == me["workspace_id"]


# -- The membership list --------------------------------------------------


async def test_list_returns_all_memberships_with_roles(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "list")
        ws_b = await _add_workspace(admin_engine, me["id"], "Beta", role="viewer")

        listed = await client.get("/api/auth/workspaces")
        assert listed.status_code == 200, listed.text
        body = listed.json()
        assert body["current_workspace_id"] == me["workspace_id"]
        by_id = {item["id"]: item for item in body["items"]}
        assert by_id[me["workspace_id"]]["role"] == "owner"
        assert by_id[ws_b]["role"] == "viewer"
        assert ws_b in by_id and me["workspace_id"] in by_id


async def test_list_single_membership(ws_app: FastAPI) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "single")
        body = (await client.get("/api/auth/workspaces")).json()
        assert [item["id"] for item in body["items"]] == [me["workspace_id"]]


async def test_list_is_rls_scoped_to_the_caller(ws_app: FastAPI) -> None:
    """User X's list never contains user Y's memberships."""
    async with _client(ws_app) as cx, _client(ws_app) as cy:
        x = await _register(cx, "x")
        y = await _register(cy, "y")
        x_ids = {item["id"] for item in (await cx.get("/api/auth/workspaces")).json()["items"]}
        y_ids = {item["id"] for item in (await cy.get("/api/auth/workspaces")).json()["items"]}
        assert x_ids == {x["workspace_id"]}
        assert y_ids == {y["workspace_id"]}
        assert x_ids.isdisjoint(y_ids)


async def test_list_requires_a_session(ws_app: FastAPI) -> None:
    async with _client(ws_app) as client:
        assert (await client.get("/api/auth/workspaces")).status_code == 401


# -- The switch re-mint ---------------------------------------------------


async def test_switch_remints_session_and_audits_in_target(
    ws_app: FastAPI, admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "switch")
        user_id, ws_a = me["id"], me["workspace_id"]
        ws_b = await _add_workspace(admin_engine, user_id, "Target", role="editor")

        before = _session_claims(client)
        assert before["ws"] == ws_a and before["role"] == "owner"

        switched = await client.post(
            "/api/auth/workspaces/switch", json={"workspace_id": ws_b}, headers=CSRF
        )
        assert switched.status_code == 200, switched.text
        body = switched.json()
        assert body["workspace_id"] == ws_b
        assert body["role"] == "editor"
        assert body["id"] == user_id  # same user

        after = _session_claims(client)
        assert after["sub"] == before["sub"]  # same session subject
        assert after["ws"] == ws_b
        assert after["role"] == "editor"

        # The audit row lives in the target workspace, with from = A.
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_b}
            )
            rows = (
                await conn.execute(
                    text(
                        "SELECT actor_user_id, target_id, metadata FROM audit_log"
                        " WHERE action = 'auth.workspace_switch'"
                    )
                )
            ).all()
        assert len(rows) == 1
        assert str(rows[0].actor_user_id) == user_id
        assert str(rows[0].target_id) == ws_b
        assert rows[0].metadata["from"] == ws_a


async def test_switch_denials(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "deny")

        # A workspace the caller is not a member of → 404.
        other = str(uuid.uuid4())
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'Other', :slug)"),
                {"id": other, "slug": f"ws-{uuid.uuid4().hex[:8]}"},
            )
        non_member = await client.post(
            "/api/auth/workspaces/switch", json={"workspace_id": other}, headers=CSRF
        )
        assert non_member.status_code == 404

        # A nonexistent workspace id returns a byte-identical 404 body.
        missing = await client.post(
            "/api/auth/workspaces/switch",
            json={"workspace_id": str(uuid.uuid4())},
            headers=CSRF,
        )
        assert missing.status_code == 404
        assert missing.json() == non_member.json()

        # A malformed uuid is the standard 422; caller is unchanged in A.
        malformed = await client.post(
            "/api/auth/workspaces/switch", json={"workspace_id": "not-a-uuid"}, headers=CSRF
        )
        assert malformed.status_code == 422
        assert _session_claims(client)["ws"] == me["workspace_id"]


async def test_switch_requires_a_session(ws_app: FastAPI) -> None:
    async with _client(ws_app) as client:
        response = await client.post(
            "/api/auth/workspaces/switch",
            json={"workspace_id": str(uuid.uuid4())},
            headers=CSRF,
        )
        assert response.status_code == 401


async def test_switch_after_membership_vanishes_is_404_but_cookie_lives(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """A plain membership deletion (no tv bump) makes a re-switch 404, but the
    already-minted cookie stays valid until a tv bump — the JWT `ws` claim is
    authority until expiry/revocation."""
    async with _client(ws_app) as client:
        me = await _register(client, "vanish")
        user_id = me["id"]
        ws_b = await _add_workspace(admin_engine, user_id, "Doomed", role="editor")
        assert (
            await client.post(
                "/api/auth/workspaces/switch", json={"workspace_id": ws_b}, headers=CSRF
            )
        ).status_code == 200

        async with admin_engine.begin() as conn:  # membership vanishes, tv untouched
            await conn.execute(
                text(
                    "DELETE FROM workspace_memberships WHERE user_id = :user AND workspace_id = :ws"
                ),
                {"user": user_id, "ws": ws_b},
            )
        # The cookie (minted for B) is still honored — /me stays 200.
        assert (await client.get("/api/auth/me")).status_code == 200
        # But a fresh switch to B now fails: not a member.
        assert (
            await client.post(
                "/api/auth/workspaces/switch", json={"workspace_id": ws_b}, headers=CSRF
            )
        ).status_code == 404


async def test_token_version_bump_kills_session_after_switch(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """The admin-removal path (remove_member → `_revoke_sessions` tv bump)
    revokes the session everywhere, including a cookie minted by a switch."""
    async with _client(ws_app) as client:
        me = await _register(client, "revoke")
        ws_b = await _add_workspace(admin_engine, me["id"], "Revoked", role="editor")
        assert (
            await client.post(
                "/api/auth/workspaces/switch", json={"workspace_id": ws_b}, headers=CSRF
            )
        ).status_code == 200

        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE users SET token_version = token_version + 1 WHERE id = :id"),
                {"id": me["id"]},
            )
        assert (await client.get("/api/auth/me")).status_code == 401


# -- Isolation: no data bleeds across a switch -----------------------------


async def test_data_is_isolated_across_a_switch(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "iso")
        user_id, ws_a = me["id"], me["workspace_id"]
        ws_b = await _add_workspace(admin_engine, user_id, "Empty", role="owner")

        async with admin_engine.begin() as conn:  # a flow in A only
            await conn.execute(
                text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'Only in A')"),
                {"id": str(uuid.uuid4()), "ws": ws_a},
            )

        assert len((await client.get("/api/flows")).json()["items"]) == 1
        await client.post("/api/auth/workspaces/switch", json={"workspace_id": ws_b}, headers=CSRF)
        assert (await client.get("/api/flows")).json()["items"] == []
        await client.post("/api/auth/workspaces/switch", json={"workspace_id": ws_a}, headers=CSRF)
        assert len((await client.get("/api/flows")).json()["items"]) == 1


# -- An invite login still lands in the inviting workspace ----------------


async def test_invite_login_lands_in_inviting_workspace(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    from tamtree_server.auth.session import generate_invite_token

    async with _client(ws_app) as client:
        me = await _register(client, "invitee")  # owns workspace A
        user_id, ws_a = me["id"], me["workspace_id"]

        # A separate workspace B invites this existing account.
        ws_b = str(uuid.uuid4())
        token, token_hash = generate_invite_token(ws_b)
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'Inviter', :slug)"),
                {"id": ws_b, "slug": f"ws-{uuid.uuid4().hex[:8]}"},
            )
            await conn.execute(
                text(
                    "INSERT INTO workspace_invites"
                    " (workspace_id, email, role, token_hash, expires_at)"
                    " VALUES (:ws, :email, 'editor', :hash, now() + interval '1 day')"
                ),
                {"ws": ws_b, "email": me["email"], "hash": token_hash},
            )

        client.cookies.clear()
        joined = await client.post(
            "/api/auth/login",
            json={"email": me["email"], "password": "correct horse ok", "invite_token": token},
            headers=CSRF,
        )
        assert joined.status_code == 200, joined.text
        assert joined.json()["workspace_id"] == ws_b  # landed in the inviting workspace
        assert await _last_workspace_id(admin_engine, user_id) == ws_b

        # And it stuck: a plain re-login now lands B (last-used), not oldest A.
        assert (await _login(client, me["email"])).json()["workspace_id"] == ws_b
        assert ws_a != ws_b
