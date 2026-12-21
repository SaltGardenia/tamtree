"""Test-only authorization policies for phase 2 of the authz framework.

`OneProjectPolicy` is the smallest resource-scoped policy: one named user holds
an editor's project-kind permissions on one project and nothing workspace-wide;
everyone else gets the fixed-role table. The user and project are set after the
app is built (the user does not exist until they register).
"""

from tamtree_kernel.hooks import Grants
from tamtree_server.auth.permissions import CATALOGUE, ROLE_PERMISSIONS

#: What a project editor holds on their project.
EDITOR_PROJECT_PERMISSIONS = frozenset(
    name for name in ROLE_PERMISSIONS["editor"] if CATALOGUE[name].kind == "project"
)


class OneProjectPolicy:
    resource_scoped = True

    def __init__(self) -> None:
        self.user_id: str | None = None
        self.project_id: str | None = None

    async def grants(self, workspace_id: str, user_id: str, role: str | None) -> Grants:
        if user_id == self.user_id and self.project_id is not None:
            return Grants(
                workspace=frozenset(),
                by_project={self.project_id: EDITOR_PROJECT_PERMISSIONS},
            )
        return Grants(workspace=ROLE_PERMISSIONS.get(role or "", frozenset()))
