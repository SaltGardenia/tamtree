"""Characterization of every in-handler access rule.

Written against the code **before** the permission catalogue lands. It must
pass at the branch point and pass **unchanged** after each rule is replaced
with `authz.can` / `authz.require` — that is the proof the swap kept behaviour.
Only status codes and error codes are asserted, never message text (rewords
the 403 messages).

One test per rule site in the inventory ("In-handler
rules"):

- `workspace_api._require_owner_for` — only an owner adds, invites, promotes,
  demotes or removes at the privileged end of the ladder (admin/owner);
- `workspace_api.delete_workspace` — owner only;
- `policies_api` — mandatory policies need admin or owner (the route is editor);
- `templates_api` publish/unpublish — the publisher or an admin;
- `studio.take_over_flow_edit_lock` — an admin takes a live lock, an editor waits;
- `tools_api._require_role` and `PUT /api/templates/registry` — shadowed by the
  route matrix today (asserted so cannot loosen them by accident);
- `keys_api.create_key` — the mint-time ceiling;
- `/v1` — the `admin` key wildcard, and a key narrowed to its creator's role.

The `/v1/mcp` refusal of `admin` keys and the demotion of a non-admin key are
already characterized in `test_mcp_authoring.py` and are not repeated here.
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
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
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROLES = ("viewer", "editor", "admin", "owner")
_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)

_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "greet",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hi"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "greet"}],
    "nodes_in_order": ["start", "greet"],
}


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
        auth=AuthDeps(db=app_engine, jwt_secret="authz-parity-secret-0123456789abcd"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@dataclass
class Workspace:
    id: str
    name: str
    clients: dict[str, httpx.AsyncClient]
    user_ids: dict[str, str]
    app: FastAPI
    admin_engine: AsyncEngine

    async def add_user(self, role: str) -> tuple[str, str]:
        """A member who is not logged in: a target for member-management rules.
        Returns (user_id, email)."""
        email = f"parity-target-{uuid.uuid4().hex[:10]}@example.com"
        async with self.admin_engine.begin() as conn:
            user_id = str(
                (
                    await conn.execute(
                        text(
                            "INSERT INTO users (email, password_hash, display_name)"
                            " VALUES (:email, :hash, 'Target') RETURNING id"
                        ),
                        {"email": email, "hash": _HASHER.hash("target pass long")},
                    )
                ).scalar_one()
            )
            if role != "-":
                await conn.execute(
                    text(
                        "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                        " VALUES (:ws, :user, :role)"
                    ),
                    {"ws": self.id, "user": user_id, "role": role},
                )
        return user_id, email


@pytest.fixture
async def ws(ws_app: FastAPI, admin_engine: AsyncEngine) -> AsyncIterator[Workspace]:
    """One workspace with a logged-in client per role."""
    clients: dict[str, httpx.AsyncClient] = {}
    user_ids: dict[str, str] = {}
    owner = _client(ws_app)
    register = await owner.post(
        "/api/auth/register",
        json={
            "name": "Parity Owner",
            "email": f"parity-owner-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    workspace_id = str(register.json()["workspace_id"])
    clients["owner"] = owner
    user_ids["owner"] = str((await owner.get("/api/auth/me")).json()["id"])
    async with admin_engine.begin() as conn:
        name = str(
            (
                await conn.execute(
                    text("SELECT name FROM workspaces WHERE id = :ws"), {"ws": workspace_id}
                )
            ).scalar_one()
        )
    for role in ("viewer", "editor", "admin"):
        email = f"parity-{role}-{uuid.uuid4().hex[:10]}@example.com"
        password = f"{role} pass long enough"
        async with admin_engine.begin() as conn:
            user_id = str(
                (
                    await conn.execute(
                        text(
                            "INSERT INTO users (email, password_hash, display_name)"
                            " VALUES (:email, :hash, :name) RETURNING id"
                        ),
                        {"email": email, "hash": _HASHER.hash(password), "name": f"P {role}"},
                    )
                ).scalar_one()
            )
            await conn.execute(
                text(
                    "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                    " VALUES (:ws, :user, :role)"
                ),
                {"ws": workspace_id, "user": user_id, "role": role},
            )
        client = _client(ws_app)
        login = await client.post(
            "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
        )
        assert login.status_code == 200, login.text
        clients[role] = client
        user_ids[role] = user_id
    try:
        yield Workspace(workspace_id, name, clients, user_ids, ws_app, admin_engine)
    finally:
        for client in clients.values():
            await client.aclose()


def _code(response: httpx.Response) -> str | None:
    try:
        return str(response.json()["error"]["code"])
    except (ValueError, KeyError, TypeError):
        return None


def _forbidden(response: httpx.Response) -> bool:
    return response.status_code == 403 and _code(response) == "forbidden"


def _passed_authz(response: httpx.Response) -> bool:
    return response.status_code not in (401, 403)


# -- workspace_api: the privileged end of the ladder is owner-only -----------


async def test_only_an_owner_adds_a_member_at_admin_or_owner(ws: Workspace) -> None:
    for role, granted, allowed in [
        ("admin", "editor", True),
        ("admin", "admin", False),
        ("admin", "owner", False),
        ("owner", "admin", True),
        ("owner", "owner", True),
    ]:
        _, email = await ws.add_user("-")
        response = await ws.clients[role].post(
            "/api/workspaces/members", json={"email": email, "role": granted}, headers=CSRF
        )
        if allowed:
            assert response.status_code == 201, f"{role} adds {granted}: {response.text}"
        else:
            assert _forbidden(response), f"{role} adds {granted}: {response.text}"


async def test_only_an_owner_invites_at_admin_or_owner(ws: Workspace) -> None:
    for role, granted, allowed in [
        ("admin", "viewer", True),
        ("admin", "admin", False),
        ("admin", "owner", False),
        ("owner", "admin", True),
    ]:
        email = f"parity-invite-{uuid.uuid4().hex[:10]}@example.com"
        response = await ws.clients[role].post(
            "/api/workspaces/invites", json={"email": email, "role": granted}, headers=CSRF
        )
        if allowed:
            assert response.status_code == 201, f"{role} invites {granted}: {response.text}"
        else:
            assert _forbidden(response), f"{role} invites {granted}: {response.text}"


async def test_only_an_owner_changes_a_role_at_the_privileged_end(ws: Workspace) -> None:
    # (actor, target's current role, requested role, allowed). The rule reads
    # both the target's current role and the requested one.
    for role, current, requested, allowed in [
        ("admin", "viewer", "editor", True),
        ("admin", "editor", "viewer", True),
        ("admin", "editor", "admin", False),
        ("admin", "admin", "editor", False),
        ("admin", "owner", "editor", False),
        ("owner", "editor", "admin", True),
        ("owner", "admin", "viewer", True),
    ]:
        target, _ = await ws.add_user(current)
        response = await ws.clients[role].patch(
            f"/api/workspaces/members/{target}", json={"role": requested}, headers=CSRF
        )
        label = f"{role} moves {current} -> {requested}"
        if allowed:
            assert response.status_code == 200, f"{label}: {response.text}"
        else:
            assert _forbidden(response), f"{label}: {response.text}"


async def test_only_an_owner_removes_an_admin_or_owner(ws: Workspace) -> None:
    for role, current, allowed in [
        ("admin", "editor", True),
        ("admin", "viewer", True),
        ("admin", "admin", False),
        ("admin", "owner", False),
        ("owner", "admin", True),
    ]:
        target, _ = await ws.add_user(current)
        response = await ws.clients[role].delete(f"/api/workspaces/members/{target}", headers=CSRF)
        if allowed:
            assert response.status_code == 204, f"{role} removes {current}: {response.text}"
        else:
            assert _forbidden(response), f"{role} removes {current}: {response.text}"


async def test_member_routes_stay_admin_and_above(ws: Workspace) -> None:
    target, _ = await ws.add_user("viewer")
    for role in ("viewer", "editor"):
        client = ws.clients[role]
        assert _forbidden(await client.get("/api/workspaces/members"))
        assert _forbidden(
            await client.patch(
                f"/api/workspaces/members/{target}", json={"role": "editor"}, headers=CSRF
            )
        )


async def test_only_an_owner_deletes_the_workspace(ws: Workspace) -> None:
    body = {"confirm_name": f"not {ws.name}"}  # a wrong name: nothing is deleted
    for role in ("viewer", "editor", "admin"):
        response = await ws.clients[role].request(
            "DELETE", "/api/workspaces", json=body, headers=CSRF
        )
        assert _forbidden(response), f"{role}: {response.text}"
    response = await ws.clients["owner"].request(
        "DELETE", "/api/workspaces", json=body, headers=CSRF
    )
    assert _passed_authz(response), response.text
    assert response.status_code == 422, response.text


# -- policies_api: mandatory policies need admin or owner ---------------------


async def test_creating_a_mandatory_policy_needs_admin(ws: Workspace) -> None:
    for role in ROLES:
        client = ws.clients[role]
        advisory = await client.post(
            "/api/policies", json={"name": f"adv {role}", "enforcement": "advisory"}, headers=CSRF
        )
        mandatory = await client.post(
            "/api/policies", json={"name": f"man {role}", "enforcement": "mandatory"}, headers=CSRF
        )
        if role == "viewer":
            assert _forbidden(advisory) and _forbidden(mandatory)
        elif role == "editor":
            assert advisory.status_code == 201, advisory.text
            assert _forbidden(mandatory), mandatory.text
        else:
            assert advisory.status_code == 201, advisory.text
            assert mandatory.status_code == 201, mandatory.text


async def test_changing_or_deleting_a_mandatory_policy_needs_admin(ws: Workspace) -> None:
    async def policy(enforcement: str) -> str:
        created = await ws.clients["owner"].post(
            "/api/policies",
            json={"name": f"p {uuid.uuid4().hex[:6]}", "enforcement": enforcement},
            headers=CSRF,
        )
        assert created.status_code == 201, created.text
        return str(created.json()["id"])

    editor, admin = ws.clients["editor"], ws.clients["admin"]

    mandatory = await policy("mandatory")
    assert _forbidden(
        await editor.patch(f"/api/policies/{mandatory}", json={"content_md": "x"}, headers=CSRF)
    )
    assert _forbidden(
        await editor.patch(f"/api/policies/{mandatory}", json={"enabled": False}, headers=CSRF)
    )
    assert _forbidden(await editor.delete(f"/api/policies/{mandatory}", headers=CSRF))

    advisory = await policy("advisory")
    assert _forbidden(
        await editor.patch(
            f"/api/policies/{advisory}", json={"enforcement": "mandatory"}, headers=CSRF
        )
    )
    renamed = await editor.patch(f"/api/policies/{advisory}", json={"name": "ok"}, headers=CSRF)
    assert renamed.status_code == 200, renamed.text

    changed = await admin.patch(
        f"/api/policies/{mandatory}", json={"content_md": "y"}, headers=CSRF
    )
    assert changed.status_code == 200, changed.text
    deleted = await admin.delete(f"/api/policies/{mandatory}", headers=CSRF)
    assert deleted.status_code == 204, deleted.text


# -- templates_api: unpublishing another member's template needs admin --------


async def test_unpublishing_another_publishers_template_needs_admin(ws: Workspace) -> None:
    async def seed(published_by: str) -> str:
        async with ws.admin_engine.begin() as conn:
            slug = f"parity-{uuid.uuid4().hex[:8]}"
            return str(
                (
                    await conn.execute(
                        text(
                            "INSERT INTO templates (workspace_id, name, slug, version, manifest,"
                            " catalog, package_key, published_by)"
                            " VALUES (:ws, :name, :slug, '1.0.0', '{}'::jsonb, '{}'::jsonb,"
                            " :key, :by) RETURNING id"
                        ),
                        {
                            "ws": ws.id,
                            "name": slug,
                            "slug": slug,
                            "key": f"ws/{ws.id}/templates/{slug}.zip",
                            "by": published_by,
                        },
                    )
                ).scalar_one()
            )

    # Owner-published: an editor is refused, an admin may.
    theirs = await seed(ws.user_ids["owner"])
    refused = await ws.clients["editor"].delete(f"/api/templates/workspace/{theirs}", headers=CSRF)
    assert _forbidden(refused), refused.text
    assert _forbidden(
        await ws.clients["viewer"].delete(f"/api/templates/workspace/{theirs}", headers=CSRF)
    )
    removed = await ws.clients["admin"].delete(f"/api/templates/workspace/{theirs}", headers=CSRF)
    assert removed.status_code == 200, removed.text

    # The editor's own template: the editor may.
    own = await seed(ws.user_ids["editor"])
    mine = await ws.clients["editor"].delete(f"/api/templates/workspace/{own}", headers=CSRF)
    assert mine.status_code == 200, mine.text


# -- studio: taking over a live edit lock needs admin ------------------------


async def test_taking_over_a_live_edit_lock_needs_admin(ws: Workspace) -> None:
    owner = ws.clients["owner"]
    created = await owner.post(
        "/api/flows",
        json={"name": f"locked {uuid.uuid4().hex[:6]}", "definition": _DEFINITION},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]

    def tab(name: str) -> dict[str, str]:
        return {**CSRF, "X-Tamtree-Edit-Session": f"{name}-{uuid.uuid4().hex[:8]}"}

    held = await owner.post(f"/api/flows/{flow_id}/edit-lock", headers=tab("owner"))
    assert held.status_code == 200, held.text

    path = f"/api/flows/{flow_id}/edit-lock/take-over"
    assert _forbidden(await ws.clients["viewer"].post(path, headers=tab("viewer")))
    waits = await ws.clients["editor"].post(path, headers=tab("editor"))
    assert waits.status_code == 409 and _code(waits) == "conflict", waits.text
    took = await ws.clients["admin"].post(path, headers=tab("admin"))
    assert took.status_code == 200, took.text


# -- rules shadowed by the route matrix today --------------------------------


async def test_rules_shadowed_by_the_matrix_stay_shut(ws: Workspace) -> None:
    """`tools_api._require_role` and the registry PUT repeat (or are looser
    than) the matrix row, so today the matrix answers first. Replacing it must not open
    them."""
    tool, server = uuid.uuid4(), uuid.uuid4()
    calls: list[tuple[str, str, dict[str, Any] | None, str]] = [
        # (method, path, body, lowest role that passes authz)
        ("PATCH", f"/api/tools/{tool}", {}, "admin"),
        ("POST", f"/api/tools/{tool}/test", {}, "editor"),
        ("POST", "/api/mcp-servers", {}, "admin"),
        ("PATCH", f"/api/mcp-servers/{server}", {}, "admin"),
        ("PUT", "/api/templates/registry", {}, "admin"),
    ]
    for method, path, body, lowest in calls:
        for role in ROLES:
            response = await ws.clients[role].request(method, path, json=body, headers=CSRF)
            if ROLES.index(role) < ROLES.index(lowest):
                assert _forbidden(response), f"{method} {path} as {role}: {response.text}"
            else:
                assert _passed_authz(response), f"{method} {path} as {role}: {response.text}"


# -- keys: the mint-time ceiling and the /v1 wildcard -------------------------


async def _mint(client: httpx.AsyncClient, scopes: list[str]) -> httpx.Response:
    return await client.post("/api/keys", json={"name": "parity", "scopes": scopes}, headers=CSRF)


async def test_mint_ceiling(ws: Workspace) -> None:
    """Minting is admin-and-above in the matrix, and admin may put every scope
    (including `admin`) on a key, so today the in-handler ceiling never bites
    a real role. Characterized so the `authz.can` per scope keeps it so."""
    for role in ("viewer", "editor"):
        assert _forbidden(await _mint(ws.clients[role], ["read:runs"]))
    for role in ("admin", "owner"):
        for scopes in (["admin"], ["write:settings", "manage:keys"], ["read:runs"]):
            response = await _mint(ws.clients[role], scopes)
            assert response.status_code == 201, f"{role} mints {scopes}: {response.text}"


async def _set_role(ws: Workspace, user_id: str, role: str) -> None:
    async with ws.admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE workspace_memberships SET role = :r"
                " WHERE user_id = :u AND workspace_id = :w"
            ),
            {"r": role, "u": user_id, "w": ws.id},
        )


async def test_admin_key_wildcard_and_creator_narrowing(ws: Workspace) -> None:
    """An `admin` key passes every `/v1` scope declaration while its creator
    holds admin. Demote the creator to editor and the key loses the wildcard
    (and every admin-minimum scope) but keeps what an editor's key may hold."""
    minted = await _mint(ws.clients["admin"], ["admin", "run:flow", "write:settings"])
    assert minted.status_code == 201, minted.text
    bearer = {"Authorization": f"Bearer {minted.json()['key']}"}
    budget = {"monthly_limit_usd": 25}

    async with _client(ws.app) as v1:
        # The wildcard: `read:runs`, `read:workspace` and `write:settings` routes.
        assert (await v1.get("/v1/runs", headers=bearer)).status_code == 200
        assert (await v1.get("/v1/flows", headers=bearer)).status_code == 200
        assert (await v1.put("/v1/budgets", json=budget, headers=bearer)).status_code == 200

        await _set_role(ws, ws.user_ids["admin"], "editor")
        # Lost: the wildcard, so `read:runs` (not declared) and `write:settings`
        # (admin minimum) are refused.
        assert _forbidden(await v1.get("/v1/runs", headers=bearer))
        assert _forbidden(await v1.put("/v1/budgets", json=budget, headers=bearer))
        # Kept: `run:flow` (editor minimum) still passes the scope gate.
        run = await v1.post(f"/v1/flows/{uuid.uuid4()}/run", json={}, headers=bearer)
        assert _passed_authz(run), run.text


async def test_scoped_key_is_refused_outside_its_scopes(ws: Workspace) -> None:
    minted = await _mint(ws.clients["owner"], ["read:runs"])
    assert minted.status_code == 201, minted.text
    bearer = {"Authorization": f"Bearer {minted.json()['key']}"}
    async with _client(ws.app) as v1:
        assert (await v1.get("/v1/runs", headers=bearer)).status_code == 200
        assert _forbidden(await v1.get("/v1/flows", headers=bearer))
        assert _forbidden(await v1.post(f"/v1/flows/{uuid.uuid4()}/run", json={}, headers=bearer))
