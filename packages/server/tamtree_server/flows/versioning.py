"""The one place a versioned resource allocates its next version number.

Agents, skills, personas and policies keep immutable version rows under a
parent row. Saving one reads the current version as a base, merges the
request onto it, and inserts `max(version) + 1`. Without a lock, two
overlapping saves either compute the same number (the second fails on the
unique key) or, staggered, the later one is built from a stale base and
silently reverts the earlier one.

So a save:

1. `lock_parent` first, before it reads the base: a second save waits here
   until the first commits, then reads the first's version as its base;
2. optionally `require_version`: the caller's `expected_version` (the version
   its form was loaded from) must still be current, or 409. That is what
   stops a full-form save from reverting a change it never saw;
3. `next_version` for the number, under that lock.

`tests/test_version_allocation.py` fails if `MAX(version)` is
used to allocate a number anywhere else.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.platform.api_errors import ApiError

__all__ = ["VERSIONED", "lock_parent", "next_version", "require_version"]

#: parent table -> (version table, parent column). Table names are never
#: taken from a request: an entry here is the allow-list.
VERSIONED: dict[str, tuple[str, str]] = {
    "agents": ("agent_versions", "agent_id"),
    "skills": ("skill_versions", "skill_id"),
    "personas": ("persona_versions", "persona_id"),
    "policies": ("policy_versions", "policy_id"),
}


def _tables(parent: str) -> tuple[str, str]:
    try:
        return VERSIONED[parent]
    except KeyError:
        raise ValueError(f"{parent} is not a versioned resource") from None


async def lock_parent(conn: AsyncConnection, parent: str, parent_id: str) -> bool:
    """Lock the parent row for the rest of the transaction. False when it
    does not exist (or RLS hides it)."""
    _tables(parent)
    row = (
        await conn.execute(
            text(f"SELECT 1 FROM {parent} WHERE id = :id FOR UPDATE"), {"id": parent_id}
        )
    ).first()
    return row is not None


def require_version(
    expected: int | None, current: int | None, *, resource: str = "resource"
) -> None:
    """409 when the caller loaded `expected` and the current version has
    moved on. `expected is None` means the caller did not ask (an API client
    that predates the field), and the save goes ahead as before."""
    if expected is None or current is None or expected == current:
        return
    raise ApiError(
        409,
        "conflict",
        f"this {resource} was changed since you loaded it (you edited version {expected},"
        f" the current one is {current}); reload to see the change, then save again",
    )


async def next_version(conn: AsyncConnection, parent: str, parent_id: str) -> int:
    """The next version number for `parent_id`. Call after `lock_parent` in
    the same transaction, so no other save can take the same number."""
    table, column = _tables(parent)
    value = (
        await conn.execute(
            text(f"SELECT COALESCE(MAX(version), 0) + 1 FROM {table} WHERE {column} = :id"),
            {"id": parent_id},
        )
    ).scalar_one()
    return int(value)
