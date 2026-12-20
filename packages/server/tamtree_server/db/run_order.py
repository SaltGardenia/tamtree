"""The executions list's default order, for `studio.runs_page_sql`."""


def by_run_id(direction: str) -> str:
    """The executions list's default order. `workspace_id` is pinned by
    equality, so leading with it changes nothing in the result; it is there
    so the order is `runs_workspace_id_id_idx`'s and only that index serves it
    without a sort. Ordered by `id` alone, the planner prefers walking the
    primary key and filtering by workspace — fine for a busy tenant, and for
    a quiet one with old history a walk through every newer run of every
    other tenant."""
    return f" ORDER BY r.workspace_id {direction}, r.id {direction} LIMIT :limit"
