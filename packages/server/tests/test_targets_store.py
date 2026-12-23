"""The `targets` table (migration 1796400000): RLS, the engine role's grants,
and the daily re-check against the real schema."""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.targets.rules import TargetKind
from tamtree_engine.targets.store import (
    find_covering_target,
    insert_target,
    list_targets,
    recheck_verified,
)
from tamtree_engine.targets.verify import VerifyResult

NOW = datetime(2026, 12, 23, tzinfo=UTC)


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    slug = f"targets-{ws[:8]}"
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": slug},
        )
    return ws


@asynccontextmanager
async def _scoped(engine: AsyncEngine, ws: str) -> AsyncIterator[AsyncConnection]:
    async with engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        yield conn


async def _add(
    engine: AsyncEngine,
    ws: str,
    value: str,
    *,
    kind: TargetKind = "domain",
    state: str = "verified",
) -> str:
    async with _scoped(engine, ws) as conn:
        row = await insert_target(
            conn,
            workspace_id=ws,
            kind=kind,
            value=value,
            method="dns",
            include_subdomains=False,
            token="tok",
            created_by=None,
        )
        assert row is not None
        await conn.execute(
            text("UPDATE targets SET state = :state WHERE id = CAST(:id AS uuid)"),
            {"state": state, "id": row.id},
        )
        return row.id


async def test_rls_keeps_workspaces_apart(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    a, b = await _workspace(admin_engine), await _workspace(admin_engine)
    await _add(app_engine, a, "a.example.com")
    await _add(app_engine, b, "b.example.com")
    async with _scoped(app_engine, a) as conn:
        assert [t.value for t in await list_targets(conn)] == ["a.example.com"]
        assert await find_covering_target(conn, "https://b.example.com/") is None
    async with app_engine.begin() as conn:  # no workspace set: nothing visible
        assert (await conn.execute(text("SELECT count(*) FROM targets"))).scalar() == 0


async def test_duplicate_is_not_inserted(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _add(app_engine, ws, "dup.example.com")
    async with _scoped(app_engine, ws) as conn:
        again = await insert_target(
            conn,
            workspace_id=ws,
            kind="domain",
            value="dup.example.com",
            method="http",
            include_subdomains=False,
            token="t2",
            created_by=None,
        )
    assert again is None


async def test_subdomains_need_dns_on_a_domain(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    with pytest.raises(IntegrityError):
        async with _scoped(app_engine, ws) as conn:
            await insert_target(
                conn,
                workspace_id=ws,
                kind="domain",
                value="subs.example.com",
                method="http",
                include_subdomains=True,
                token="t",
                created_by=None,
            )


async def test_only_verified_targets_cover(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    await _add(app_engine, ws, "pending.example.com", state="pending")
    await _add(app_engine, ws, "lapsed.example.com", state="lapsed")
    await _add(app_engine, ws, "https://ok.example.com/app", kind="url")
    async with _scoped(app_engine, ws) as conn:
        assert await find_covering_target(conn, "pending.example.com") is None
        assert await find_covering_target(conn, "https://lapsed.example.com/") is None
        found = await find_covering_target(conn, "https://ok.example.com/app/x")
        assert found is not None and found.value == "https://ok.example.com/app"


async def test_engine_role_updates_only_check_columns(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    target = await _add(app_engine, ws, "grants.example.com")
    async with _scoped(engine_role_engine, ws) as conn:
        await conn.execute(
            text(
                "UPDATE targets SET failures = 1, last_checked_at = now()"
                " WHERE id = CAST(:id AS uuid)"
            ),
            {"id": target},
        )
    for statement in (
        "UPDATE targets SET intrusive = true WHERE id = CAST(:id AS uuid)",
        "UPDATE targets SET token = 'stolen' WHERE id = CAST(:id AS uuid)",
        "DELETE FROM targets WHERE id = CAST(:id AS uuid)",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with _scoped(engine_role_engine, ws) as conn:
                await conn.execute(text(statement), {"id": target})


async def test_recheck_lapses_after_two_failures(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    good = await _add(app_engine, ws, "good.example.com")
    gone = await _add(app_engine, ws, "gone.example.com")
    pending = await _add(app_engine, ws, "pend.example.com", state="pending")

    class Fake:
        method = "dns"

        def __init__(self) -> None:
            self.seen: list[str] = []

        async def verify(self, kind: str, value: str, token: str) -> VerifyResult:
            self.seen.append(value)
            if value == "good.example.com":
                return VerifyResult(True)
            return VerifyResult(False, "record gone")

    fake = Fake()

    @asynccontextmanager
    async def connect() -> AsyncIterator[AsyncConnection]:
        async with engine_role_engine.begin() as conn:
            yield conn

    async def states() -> dict[str, tuple[str, int]]:
        async with _scoped(app_engine, ws) as conn:
            rows = await conn.execute(text("SELECT id::text, state, failures FROM targets"))
            return {row[0]: (row[1], row[2]) for row in rows}

    await recheck_verified(connect, {"dns": fake}, now=NOW)  # type: ignore[dict-item]
    first = await states()
    assert first[good] == ("verified", 0)
    assert first[gone] == ("verified", 1)
    assert first[pending] == ("pending", 0)
    assert "pend.example.com" not in fake.seen

    await recheck_verified(connect, {"dns": fake}, now=NOW)  # type: ignore[dict-item]
    second = await states()
    assert second[gone] == ("lapsed", 2)
    assert second[good] == ("verified", 0)


async def test_recheck_checks_each_target_once_even_without_rls(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    """The owner role bypasses RLS: scoping by `app.workspace_id` alone would
    hand every workspace's Targets to each workspace's pass."""
    first, second = await _workspace(admin_engine), await _workspace(admin_engine)
    await _add(app_engine, first, f"once-{first[:8]}.example.com")
    await _add(app_engine, second, f"once-{second[:8]}.example.com")
    seen: list[str] = []

    class Counting:
        method = "dns"

        async def verify(self, kind: str, value: str, token: str) -> VerifyResult:
            seen.append(value)
            return VerifyResult(True)

    @asynccontextmanager
    async def connect() -> AsyncIterator[AsyncConnection]:
        async with admin_engine.begin() as conn:
            yield conn

    await recheck_verified(connect, {"dns": Counting()}, now=NOW)  # type: ignore[dict-item]
    for ws in (first, second):
        assert seen.count(f"once-{ws[:8]}.example.com") == 1
