"""Workspace-lifecycle accept suite: create a workspace, leave
one, and accept an invite while already signed in.

Invariants: create/leave re-mint the one session cookie; leave reuses the
last-owner guard and always revokes on the way out; the create
setting (not the caller's role) gates creation; and the signed-in
invite routes return the one uniform 410 for anything non-redeemable.
"""

import asyncio
import uuid

import httpx
import jwt as pyjwt
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps, generate_invite_token
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

JWT_SECRET = "workspace-lifecycle-test-secret-0"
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
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _email(tag: str) -> str:
    return f"life-{tag}-{uuid.uuid4().hex[:10]}@example.com"


async def _register(client: httpx.AsyncClient, tag: str) -> dict[str, str]:
    email = _email(tag)
    response = await client.post(
        "/api/auth/register",
        json={"name": f"User {tag}", "email": email, "password": "correct horse ok"},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    out: dict[str, str] = response.json()
    return out


def _claims(client: httpx.AsyncClient) -> dict[str, object]:
    token = client.cookies.get("tamtree_session")
    assert token is not None
    return pyjwt.decode(token, JWT_SECRET, algorithms=["HS256"])


async def _new_workspace(admin_engine: AsyncEngine, name: str) -> str:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": name, "slug": f"ws-{uuid.uuid4().hex[:8]}"},
        )
    return workspace_id


async def _add_member(admin_engine: AsyncEngine, ws: str, user_id: str, role: str) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, :role)"
            ),
            {"ws": ws, "user": user_id, "role": role},
        )


async def _make_invite(
    admin_engine: AsyncEngine, ws: str, email: str, *, role: str = "editor", expired: bool = False
) -> str:
    token, token_hash = generate_invite_token(ws)
    expires = "now() - interval '1 hour'" if expired else "now() + interval '1 day'"
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO workspace_invites (workspace_id, email, role, token_hash, expires_at)"
                f" VALUES (:ws, :email, :role, :hash, {expires})"
            ),
            {"ws": ws, "email": email, "role": role, "hash": token_hash},
        )
    return token


async def _workspace_ids(client: httpx.AsyncClient) -> set[str]:
    body = (await client.get("/api/auth/workspaces")).json()
    return {item["id"] for item in body["items"]}


# -- Create --------------------------------------------------------------


async def test_create_makes_caller_owner_and_switches(
    ws_app: FastAPI, app_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "create")
        created = await client.post("/api/workspaces", json={"name": "Side Project"}, headers=CSRF)
        assert created.status_code == 201, created.text
        body = created.json()
        assert body["workspace_name"] == "Side Project"
        assert body["role"] == "owner"
        assert body["workspace_id"] != me["workspace_id"]
        new_ws = body["workspace_id"]

        # The one session cookie now scopes to the new workspace.
        assert _claims(client)["ws"] == new_ws
        assert _claims(client)["role"] == "owner"
        # It is empty, and both workspaces are now memberships of the caller.
        assert (await client.get("/api/flows")).json()["items"] == []
        assert await _workspace_ids(client) == {me["workspace_id"], new_ws}

        # Audit workspace.create landed in the new workspace.
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": new_ws}
            )
            rows = (
                await conn.execute(
                    text(
                        "SELECT target_id, metadata FROM audit_log"
                        " WHERE action = 'workspace.create'"
                    )
                )
            ).all()
        assert len(rows) == 1
        assert str(rows[0].target_id) == new_ws
        assert rows[0].metadata["name"] == "Side Project"


async def test_create_disabled_by_setting(ws_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    # The handler falls back to Settings() when app.state has none (the test
    # app path), so the env flag is the gate.
    async with _client(ws_app) as client:
        await _register(client, "nocreate")
        # Flipped after signing up: with the flag off, register itself is
        # invite-only (covered in test_auth).
        monkeypatch.setenv("TAMTREE_ALLOW_WORKSPACE_CREATE", "false")
        blocked = await client.post("/api/workspaces", json={"name": "Nope"}, headers=CSRF)
        assert blocked.status_code == 403
        assert blocked.json()["error"]["code"] == "forbidden"
        # No workspace was created — the caller still has exactly one.
        assert len(await _workspace_ids(client)) == 1


@pytest.mark.parametrize("name", ["", "x" * 201])
async def test_create_name_validation(ws_app: FastAPI, name: str) -> None:
    async with _client(ws_app) as client:
        await _register(client, "badname")
        response = await client.post("/api/workspaces", json={"name": name}, headers=CSRF)
        assert response.status_code == 422


# -- Leave ---------------------------------------------------------------


async def test_leave_lands_in_the_next_workspace(
    ws_app: FastAPI, admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "leave")
        user_id, ws_a = me["id"], me["workspace_id"]
        ws_b = await _new_workspace(admin_engine, "Editable")
        await _add_member(admin_engine, ws_b, user_id, "editor")

        # Switch into B, capture that cookie, then leave B.
        await client.post("/api/auth/workspaces/switch", json={"workspace_id": ws_b}, headers=CSRF)
        b_cookie = client.cookies.get("tamtree_session")
        assert b_cookie is not None
        left = await client.post("/api/workspaces/leave", headers=CSRF)
        assert left.status_code == 200, left.text
        assert left.json()["workspace_id"] == ws_a  # landed back in A
        assert _claims(client)["ws"] == ws_a

        # No longer a member of B; the pre-leave B cookie is dead (tv bumped).
        assert await _workspace_ids(client) == {ws_a}
        async with _client(ws_app) as stale:
            stale.cookies.set("tamtree_session", b_cookie)
            assert (await stale.get("/api/auth/me")).status_code == 401

        # member.leave audit written in the workspace that was left.
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_b}
            )
            rows = (
                await conn.execute(
                    text("SELECT target_id FROM audit_log WHERE action = 'member.leave'")
                )
            ).all()
        assert [str(r.target_id) for r in rows] == [user_id]


async def test_leave_last_workspace_clears_cookie(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "leavelast")
        # A second owner joins A's only workspace, so the caller is no longer
        # the sole owner and may leave it — down to zero memberships.
        async with admin_engine.begin() as conn:
            second = (
                await conn.execute(
                    text(
                        "INSERT INTO users (email, password_hash, display_name)"
                        " VALUES (:email, 'x', 'Second') RETURNING id"
                    ),
                    {"email": _email("second")},
                )
            ).one()
        await _add_member(admin_engine, me["workspace_id"], str(second.id), "owner")

        left = await client.post("/api/workspaces/leave", headers=CSRF)
        assert left.status_code == 200, left.text
        assert left.json() == {"workspaces_remaining": 0}
        # Cookie cleared → the next request is unauthenticated.
        assert (await client.get("/api/auth/me")).status_code == 401


async def test_sole_owner_cannot_leave(ws_app: FastAPI) -> None:
    async with _client(ws_app) as client:
        await _register(client, "soleowner")
        blocked = await client.post("/api/workspaces/leave", headers=CSRF)
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "conflict"
        # Membership intact — still signed in, still a member.
        assert (await client.get("/api/auth/me")).status_code == 200


# -- Signed-in invite preview / accept -----------------------------------


async def test_preview_and_accept_happy_path(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "invitee")
        ws_b = await _new_workspace(admin_engine, "Team B")
        token = await _make_invite(admin_engine, ws_b, me["email"], role="editor")

        preview = await client.post(
            "/api/auth/invites/preview", json={"token": token}, headers=CSRF
        )
        assert preview.status_code == 200, preview.text
        assert preview.json() == {"workspace_name": "Team B", "role": "editor"}

        accepted = await client.post(
            "/api/auth/invites/accept", json={"token": token}, headers=CSRF
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["workspace_id"] == ws_b
        assert accepted.json()["role"] == "editor"
        assert _claims(client)["ws"] == ws_b  # switched into the joined workspace
        assert await _workspace_ids(client) == {me["workspace_id"], ws_b}


async def test_wrong_email_invite_is_410_on_both_routes(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        await _register(client, "wrongemail")
        ws_b = await _new_workspace(admin_engine, "Not Yours")
        token = await _make_invite(admin_engine, ws_b, _email("someone-else"))

        preview = await client.post(
            "/api/auth/invites/preview", json={"token": token}, headers=CSRF
        )
        accept = await client.post("/api/auth/invites/accept", json={"token": token}, headers=CSRF)
        assert preview.status_code == accept.status_code == 410
        assert preview.json()["error"]["code"] == "invite_invalid"


async def test_already_a_member_accept_still_switches(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "already")
        ws_b = await _new_workspace(admin_engine, "Existing")
        await _add_member(admin_engine, ws_b, me["id"], "editor")
        token = await _make_invite(admin_engine, ws_b, me["email"], role="admin")

        accepted = await client.post(
            "/api/auth/invites/accept", json={"token": token}, headers=CSRF
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["workspace_id"] == ws_b
        # ON CONFLICT DO NOTHING: the existing editor role is kept, not upgraded.
        assert accepted.json()["role"] == "editor"
        # The invite was still consumed — a second accept now 410s.
        again = await client.post("/api/auth/invites/accept", json={"token": token}, headers=CSRF)
        assert again.status_code == 410


async def test_enumeration_unknown_and_expired_are_identical(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "enum")
        ws_b = await _new_workspace(admin_engine, "Team")
        expired = await _make_invite(admin_engine, ws_b, me["email"], expired=True)
        # A well-formed token for the same workspace that was never issued.
        unknown, _ = generate_invite_token(ws_b)

        r_expired = await client.post(
            "/api/auth/invites/preview", json={"token": expired}, headers=CSRF
        )
        r_unknown = await client.post(
            "/api/auth/invites/preview", json={"token": unknown}, headers=CSRF
        )
        assert r_expired.status_code == r_unknown.status_code == 410
        assert r_expired.json() == r_unknown.json()  # byte-identical


# -- Delete --------------------------------------------------------------

# Representative spread across the FK graph (direct-to-workspaces + via-flow),
# proving the cascade actually fires; the inventory's FK introspection is the
# exhaustive guarantee that every tenant table cascades.
_CASCADE_TABLES = (
    "flows",
    "folders",
    "credentials",
    "api_keys",
    "conversations",
    "runs",
    "budgets",
    "workspace_memberships",
)


async def _create_ws(client: httpx.AsyncClient, name: str) -> str:
    created = await client.post("/api/workspaces", json={"name": name}, headers=CSRF)
    assert created.status_code == 201, created.text
    return str(created.json()["workspace_id"])


async def _seed_tenant_rows(admin_engine: AsyncEngine, ws: str, *, run_status: str) -> None:
    flow_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :w, 'Flow')"),
            {"id": flow_id, "w": ws},
        )
        await conn.execute(
            text("INSERT INTO folders (workspace_id, name) VALUES (:w, 'Folder')"), {"w": ws}
        )
        await conn.execute(
            text(
                "INSERT INTO credentials (workspace_id, name, type, data_enc)"
                " VALUES (:w, 'Cred', 'api_key', :enc)"
            ),
            {"w": ws, "enc": b"\x00"},
        )
        await conn.execute(
            text(
                "INSERT INTO api_keys (workspace_id, name, key_hash, prefix)"
                " VALUES (:w, 'Key', :h, :p)"
            ),
            {"w": ws, "h": b"\x00", "p": uuid.uuid4().hex[:8]},
        )
        await conn.execute(
            text("INSERT INTO conversations (workspace_id, flow_id) VALUES (:w, :f)"),
            {"w": ws, "f": flow_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (workspace_id, flow_id, trigger_type, status)"
                " VALUES (:w, :f, 'schedule', :s)"
            ),
            {"w": ws, "f": flow_id, "s": run_status},
        )
        await conn.execute(
            text("INSERT INTO budgets (workspace_id, monthly_limit_usd) VALUES (:w, 100)"),
            {"w": ws},
        )


async def _make_user(admin_engine: AsyncEngine, ws: str, role: str) -> str:
    """A real user, member of `ws` with `role`, whose last_workspace_id points
    at `ws` (so the delete's SET NULL is observable)."""
    async with admin_engine.begin() as conn:
        user = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name, last_workspace_id)"
                    " VALUES (:email, 'x', 'Member', :ws) RETURNING id"
                ),
                {"email": _email("member"), "ws": ws},
            )
        ).one()
    await _add_member(admin_engine, ws, str(user.id), role)
    return str(user.id)


async def test_delete_cascades_lands_and_audits(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "deleter")
        ws_a = me["workspace_id"]
        ws2 = await _create_ws(client, "Doomed")  # A is now owner of + switched into ws2
        member_id = await _make_user(admin_engine, ws2, "editor")
        await _seed_tenant_rows(admin_engine, ws2, run_status="succeeded")

        deleted = await client.request(
            "DELETE", "/api/workspaces", json={"confirm_name": "Doomed"}, headers=CSRF
        )
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["workspace_id"] == ws_a  # acting owner landed back in A
        assert _claims(client)["ws"] == ws_a

        async with admin_engine.connect() as conn:
            for table in _CASCADE_TABLES:
                n = (
                    (
                        await conn.execute(
                            text(f"SELECT count(*) AS n FROM {table} WHERE workspace_id = :w"),
                            {"w": ws2},
                        )
                    )
                    .one()
                    .n
                )
                assert n == 0, f"{table} not cascaded"
            assert (
                await conn.execute(
                    text("SELECT count(*) AS n FROM workspaces WHERE id = :w"), {"w": ws2}
                )
            ).one().n == 0
            # Instance-level audit row survives (NULL workspace, no cascade).
            audit = (
                await conn.execute(
                    text(
                        "SELECT actor_user_id, metadata FROM audit_log"
                        " WHERE action = 'workspace.delete' AND workspace_id IS NULL"
                        " AND target_id = :w"
                    ),
                    {"w": ws2},
                )
            ).all()
            assert len(audit) == 1
            assert str(audit[0].actor_user_id) == me["id"]
            assert audit[0].metadata["name"] == "Doomed"
            assert audit[0].metadata["member_count"] == 2  # A + the seeded editor
            assert audit[0].metadata["slug"].startswith("ws-")

            # Every member's session died (tv bumped) and their landing pointer
            # was nulled by the ON DELETE SET NULL cascade.
            member = (
                await conn.execute(
                    text("SELECT token_version, last_workspace_id FROM users WHERE id = :id"),
                    {"id": member_id},
                )
            ).one()
        assert member.token_version >= 1  # revoked
        assert member.last_workspace_id is None  # cascade SET NULL


async def test_delete_wrong_confirm_is_422(ws_app: FastAPI) -> None:
    async with _client(ws_app) as client:
        await _register(client, "wrongconfirm")
        ws2 = await _create_ws(client, "Keep Me")
        bad = await client.request(
            "DELETE", "/api/workspaces", json={"confirm_name": "keep me"}, headers=CSRF
        )
        assert bad.status_code == 422
        # Still a member of a live workspace.
        assert (await client.get("/api/auth/me")).json()["workspace_id"] == ws2


async def test_delete_refused_while_runs_live(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    async with _client(ws_app) as client:
        await _register(client, "busy")
        ws2 = await _create_ws(client, "Busy")
        await _seed_tenant_rows(admin_engine, ws2, run_status="running")  # a live run
        blocked = await client.request(
            "DELETE", "/api/workspaces", json={"confirm_name": "Busy"}, headers=CSRF
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "conflict"
        async with admin_engine.connect() as conn:
            assert (
                await conn.execute(
                    text("SELECT count(*) AS n FROM workspaces WHERE id = :w"), {"w": ws2}
                )
            ).one().n == 1  # not deleted


async def test_delete_requires_owner_not_admin(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    async with _client(ws_app) as client:
        me = await _register(client, "adminonly")
        # A workspace where the caller is only an admin (someone else owns it).
        ws2 = await _new_workspace(admin_engine, "Owned By Other")
        await _add_member(admin_engine, ws2, me["id"], "admin")
        owner_id = await _make_user(admin_engine, ws2, "owner")
        del owner_id
        await client.post("/api/auth/workspaces/switch", json={"workspace_id": ws2}, headers=CSRF)

        forbidden = await client.request(
            "DELETE", "/api/workspaces", json={"confirm_name": "Owned By Other"}, headers=CSRF
        )
        assert forbidden.status_code == 403
        async with admin_engine.connect() as conn:
            assert (
                await conn.execute(
                    text("SELECT count(*) AS n FROM workspaces WHERE id = :w"), {"w": ws2}
                )
            ).one().n == 1  # untouched


async def test_delete_serializes_with_run_admission_lock(
    ws_app: FastAPI, admin_engine: AsyncEngine
) -> None:
    """The delete takes the same runq:{ws} advisory lock as run admission, so a
    concurrent admission holding it blocks the delete until it commits (closing
    the check-then-delete race)."""
    async with _client(ws_app) as client:
        await _register(client, "race")
        ws2 = await _create_ws(client, "Race")

        holder = await admin_engine.connect()
        trans = await holder.begin()
        await holder.execute(
            text("SELECT pg_advisory_xact_lock(hashtext(:k))"), {"k": f"runq:{ws2}"}
        )
        try:
            delete_task = asyncio.ensure_future(
                client.request(
                    "DELETE", "/api/workspaces", json={"confirm_name": "Race"}, headers=CSRF
                )
            )
            await asyncio.sleep(0.4)
            assert not delete_task.done()  # blocked on the admission lock
            await trans.rollback()  # release the lock (admission finished)
            result = await asyncio.wait_for(delete_task, timeout=5)
            assert result.status_code == 200, result.text
        finally:
            await holder.close()  # rolls back the tx if still open
