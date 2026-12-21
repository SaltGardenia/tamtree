"""Who may see a run of a generated flow.

A run of a member's Ask flow is their conversation with Ask: what they asked
and what it read for them. It is visible to that member and to whoever may
read the audit log (`read:audit`, admins by default), and to no one else, on
every surface that lists or opens runs: the Runs page, search, `/v1` and MCP.

- A listing scopes its runs with `run_filter` (the caller's projects, then
  this rule), never `flow_filter(..., "read:runs", ...)` alone.
- A route that names a run (`{run_id}`) is refused by `guard.check_route`,
  which asks `may_see_run`.

`test_system_flow_guard.py` hits every `{run_id}` route as another member and
lists every run listing, so a new one cannot skip the rule.
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tamtree_server.auth.authz import Authz

#: Held workspace-wide, it shows every member's Ask runs.
ALL_RUNS_PERMISSION = "read:audit"


def sees_every_run(authz: Authz | None, principal: str | None) -> bool:
    """`authz` is `None` only in `/v1` injected mode (no key auth, so no
    principal to limit), where every run is visible."""
    if authz is None:
        return principal is None
    return authz.wide(ALL_RUNS_PERMISSION)


def member_id(principal: str | None) -> str | None:
    """The member behind `principal` (`user:<uuid>`); `None` for a key or no one."""
    if principal is None or not principal.startswith("user:"):
        return None
    try:
        return str(uuid.UUID(principal.removeprefix("user:")))
    except ValueError:
        return None


def visible_runs_sql(authz: Authz | None, flow_col: str) -> tuple[str, dict[str, object]]:
    """The condition, over a run's flow id column, that hides another member's
    Ask runs. `TRUE` for a caller who sees every run."""
    principal = authz.ctx.principal if authz is not None else None
    if sees_every_run(authz, principal):
        return "TRUE", {}
    return (
        "NOT EXISTS (SELECT 1 FROM flows sys_f WHERE sys_f.id = "
        f"{flow_col} AND sys_f.owner_kind IS NOT NULL AND NOT EXISTS (SELECT 1 FROM"
        " assistants sys_a WHERE sys_a.flow_id = sys_f.id"
        " AND sys_a.user_id = CAST(:sys_viewer AS uuid)))",
        {"sys_viewer": member_id(principal)},
    )


def may_see_run(
    authz: Authz | None, principal: str | None, owner_kind: str | None, owner_id: str | None
) -> bool:
    """Whether the caller may open one run, given its flow's `owner_kind` and
    the member whose assistant that flow is (`owner_id`)."""
    if owner_kind is None or sees_every_run(authz, principal):
        return True
    viewer = member_id(principal)
    return viewer is not None and viewer == owner_id


def run_filter(authz: Authz | None, flow_col: str) -> tuple[str, dict[str, object]]:
    """A run listing's access condition: the projects the caller may read runs
    in (`authz.flow_filter`), without another member's Ask runs."""
    from tamtree_server.auth.authz import flow_filter  # authz imports this package

    scope, params = flow_filter(authz, "read:runs", flow_col)
    mine, mine_params = visible_runs_sql(authz, flow_col)
    return f"({scope}) AND {mine}", params | mine_params
