"""authz: `GET /api/authz/roles`, the fixed-role reference behind the
studio's "Compare roles" dialog. It must say exactly what the role table
grants, so the dialog cannot drift from what the routes enforce."""

from tamtree_server.auth.permissions import CATALOGUE, FIXED_ROLES, ROLE_PERMISSIONS

from .test_authz_inhandler_parity import ROLES, Workspace, ws, ws_app  # noqa: F401


async def test_every_member_reads_the_role_table(ws: Workspace) -> None:  # noqa: F811 (the imported fixture)
    bodies = []
    for role in ROLES:
        response = await ws.clients[role].get("/api/authz/roles")
        assert response.status_code == 200, (role, response.text)
        bodies.append(response.json())
    # It describes the role table, not the caller: the same for everyone.
    assert all(body == bodies[0] for body in bodies)

    body = bodies[0]
    assert body["roles"] == list(FIXED_ROLES) == ["viewer", "editor", "admin", "owner"]
    assert [p["name"] for p in body["permissions"]] == list(CATALOGUE)
    for entry in body["permissions"]:
        perm = CATALOGUE[entry["name"]]
        assert (entry["area"], entry["description"]) == (perm.area, perm.description)
        assert entry["roles"] == [r for r in FIXED_ROLES if entry["name"] in ROLE_PERMISSIONS[r]]
