"""The frontend tests' copy of the role table
(`packages/frontend/src/test/permissions.ts`) equals `ROLE_PERMISSIONS`.

Frontend session fixtures stub `/api/auth/me` with the permissions the server
would send; if a role gains or loses a permission here and not there, those
tests would pass against a role that no longer exists.
"""

import re
from pathlib import Path

from tamtree_server.auth.permissions import FIXED_ROLES, ROLE_PERMISSIONS

FIXTURE = Path(__file__).resolve().parents[2] / "frontend" / "src" / "test" / "permissions.ts"


def _lists() -> dict[str, list[str]]:
    source = FIXTURE.read_text()
    return {
        name: re.findall(r"'([^']+)'", body)
        for name, body in re.findall(r"const (\w+) = \[(.*?)\];", source, flags=re.S)
    }


def test_the_frontend_role_fixture_matches_the_server() -> None:
    lists = _lists()
    viewer = lists["VIEWER"]
    editor = viewer + lists["EDITOR_ADDS"]
    admin = editor + lists["ADMIN_ADDS"]
    owner = admin + lists["OWNER_ADDS"]
    fixture = {"viewer": viewer, "editor": editor, "admin": admin, "owner": owner}
    for role in FIXED_ROLES:
        assert len(fixture[role]) == len(set(fixture[role])), role
        assert set(fixture[role]) == set(ROLE_PERMISSIONS[role]), role
