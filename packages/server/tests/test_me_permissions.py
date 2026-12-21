"""The session tells the studio what it may do.

`MeOut.permissions` is the sorted list of permissions the caller holds, and
every response the studio writes into its session cache carries it (`/me`,
login, register, workspace create, switch, leave). With the core's role table
it equals `ROLE_PERMISSIONS[role]`, and `resource_scoped` is false.
"""

import uuid

from tamtree_server.auth.permissions import ROLE_PERMISSIONS

from .test_authz_inhandler_parity import CSRF, ROLES, Workspace, ws, ws_app  # noqa: F401


async def test_me_lists_the_role_tables_permissions(ws: Workspace) -> None:  # noqa: F811 (the imported fixture)
    for role in ROLES:
        me = (await ws.clients[role].get("/api/auth/me")).json()
        assert me["role"] == role
        assert me["permissions"] == sorted(ROLE_PERMISSIONS[role]), role
        assert me["resource_scoped"] is False


async def test_re_minted_sessions_carry_the_new_permissions(ws: Workspace) -> None:  # noqa: F811 (the imported fixture)
    """A workspace the editor creates makes them its owner: the response to
    the create, and to switching back, list the permissions of the role they
    now hold there, not the request's own."""
    editor = ws.clients["editor"]
    created = await editor.post(
        "/api/workspaces", json={"name": f"Own {uuid.uuid4().hex[:6]}"}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    assert created.json()["permissions"] == sorted(ROLE_PERMISSIONS["owner"])

    switched = await editor.post(
        "/api/auth/workspaces/switch", json={"workspace_id": ws.id}, headers=CSRF
    )
    assert switched.status_code == 200, switched.text
    assert switched.json()["role"] == "editor"
    assert switched.json()["permissions"] == sorted(ROLE_PERMISSIONS["editor"])
