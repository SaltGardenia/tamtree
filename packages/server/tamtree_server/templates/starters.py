"""Starter workflows: gallery templates a new workspace begins with.

A workspace created by sign-up or `POST /api/workspaces` gets the gallery
templates named in `TAMTREE_STARTER_WORKFLOWS` (comma-separated; empty turns
this off). Each goes through `import_template`, exactly as a click on Templates
does, so it is an ordinary managed install: it records its base, offers the
gallery's updates (`templates/updates.py`) and can be deleted.

Consent is never assumed: a starter whose grants summary is not empty is
refused by the import's consent gate and skipped. So is one that fails for any
other reason. A starter is a convenience, so it never fails the sign-up.
"""

from __future__ import annotations

import logging

from fastapi import Request
from tamtree_kernel.hooks import WorkspaceContext

from tamtree_server.platform.deps import base_deps
from tamtree_server.platform.settings import Settings

logger = logging.getLogger(__name__)


def starter_names(settings: Settings) -> list[str]:
    """The defaults are a first look at the canvas, a deterministic router and
    a one-agent crew: none needs a credential or reaches the network."""
    return [name.strip() for name in settings.starter_workflows.split(",") if name.strip()]


async def seed_starter_workflows(request: Request, workspace_id: str, user_id: str) -> list[str]:
    """Install the starters into a workspace just created and committed, as its
    owner. Returns the install ids that succeeded."""
    settings: Settings = getattr(request.app.state, "settings", None) or Settings()
    names = starter_names(settings)
    if not names:
        return []
    from tamtree_server.templates.api import ImportRequest, import_template

    ctx = WorkspaceContext(
        workspace_id=workspace_id, principal=f"user:{user_id}", role="owner", scopes=[]
    )
    installed: list[str] = []
    for name in names:
        try:
            result = await import_template(
                ImportRequest(gallery=name), request, ctx, base_deps(request)
            )
        except Exception:
            logger.warning("starter workflow %r was not installed", name, exc_info=True)
            continue
        installed.append(result.install_id)
    return installed
