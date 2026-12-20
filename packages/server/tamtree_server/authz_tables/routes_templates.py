"""Managed-template update routes and the permission each needs
(`authz.ROUTE_TABLE`; `templates/updates.py`)."""

from __future__ import annotations

TEMPLATE_UPDATE_ROUTES: dict[tuple[str, str], str] = {
    # Reads provenance and the gallery: what any member can already see.
    ("GET", "/api/flows/{flow_id}/template-update"): "read:workspace",
    ("GET", "/api/templates/updates"): "read:workspace",
    # Take / copy re-import the package, as `POST /api/templates/import` does.
    ("POST", "/api/flows/{flow_id}/template-update"): "write:templates",
    ("POST", "/api/templates/updates/apply"): "write:templates",
    # Turns on publishing updates without a person: what publishing needs.
    ("PUT", "/api/templates/installs/{install_id}/auto-update"): "write:flows",
}

#: Lists every managed flow in the workspace: a member reading some projects
#: only is refused (`authz.WIDE_ROUTES`). Apply needs `write:templates`, which
#: is held on the whole workspace or not at all.
TEMPLATE_UPDATE_WIDE: frozenset[tuple[str, str]] = frozenset({("GET", "/api/templates/updates")})
