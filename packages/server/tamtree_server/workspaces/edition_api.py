"""`GET /api/edition`: which edition this instance runs (`application.edition`).

Apart from `tamtree_server.workspaces.application` because it needs the session, and a
worker imports that module without the API's auth stack.
"""

from typing import Any

from fastapi import APIRouter

from tamtree_server.auth.session import WorkspaceDep
from tamtree_server.workspaces.application import edition

__all__ = ["edition_router"]

edition_router = APIRouter(prefix="/api")


@edition_router.get("/edition")
async def get_edition(_ctx: WorkspaceDep) -> dict[str, Any]:
    """Any signed-in member may ask; the editor uses it to show only what is
    installed. Outside the role matrix for the reason `/api/auth/me` is.

    Answers a plain object rather than declaring `EditionOut` as the response
    model: the `/v1` OpenAPI document shares its component list with this app,
    and a studio-only shape has no business in the published API contract."""
    return edition().model_dump()
