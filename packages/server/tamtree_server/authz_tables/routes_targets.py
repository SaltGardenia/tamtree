"""Verified targets' routes and the permission each needs (`authz.ROUTE_TABLE`).

Every member may see the workspace's Targets (`read:workspace`); adding,
verifying, changing and removing one is an admin's (`write:targets`), since
a verified Target is what lets a step probe a host.
"""

from __future__ import annotations

TARGET_ROUTES: dict[tuple[str, str], str] = {
    ("GET", "/api/targets"): "read:workspace",
    ("POST", "/api/targets"): "write:targets",
    ("GET", "/api/targets/{target_id}"): "read:workspace",
    ("PATCH", "/api/targets/{target_id}"): "write:targets",
    ("DELETE", "/api/targets/{target_id}"): "write:targets",
    ("POST", "/api/targets/{target_id}/verify"): "write:targets",
}
