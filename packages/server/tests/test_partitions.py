"""The partition-maintenance tick, against the real tables.

Every assertion here runs on the worker's `tamtree_engine` login — the one the
`PartitionMaintenanceWorkflow` activity actually holds — because the whole
point of migration 0059 is that a non-owner can create these partitions and
nothing else.
"""

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.runs.partitions import PARTITIONED_TABLES, PgPartitionMaintainer, month_windows

# Far enough ahead that no migration and no other test has pre-created these
# months, so "created" counts are exactly this test's work.
FUTURE = datetime(2099, 11, 14, 9, 30, tzinfo=UTC)
# The tick covers the current month plus the lookahead, so 2099-11 → 2100-01
# (deliberately across the year boundary).
EXPECTED_SUFFIXES = ("209911", "209912", "210001")


@pytest.fixture
async def workspace_id(admin_engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": workspace_id, "slug": f"partitions-{workspace_id[:8]}"},
        )
    return workspace_id


@pytest.fixture
async def drop_future_partitions(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """The DB is session-scoped, so hand back the schema this test found — and
    start from it too, so each test's `created` count is its own work."""

    async def _drop() -> None:
        async with admin_engine.begin() as conn:
            for suffix in EXPECTED_SUFFIXES:
                for table in PARTITIONED_TABLES:
                    await conn.execute(text(f"DROP TABLE IF EXISTS {table}_{suffix}"))

    await _drop()
    yield
    await _drop()


def test_month_windows_roll_the_year() -> None:
    windows = month_windows(datetime(2026, 11, 30, 23, 59, tzinfo=UTC), months_ahead=2)
    assert windows == [
        (datetime(2026, 11, 1, tzinfo=UTC), datetime(2026, 12, 1, tzinfo=UTC)),
        (datetime(2026, 12, 1, tzinfo=UTC), datetime(2027, 1, 1, tzinfo=UTC)),
        (datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC)),
    ]


async def test_tick_creates_the_lookahead_months_then_is_a_no_op(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    drop_future_partitions: None,
) -> None:
    maintainer = PgPartitionMaintainer(engine_role_engine)

    created = await maintainer.ensure_partitions(now=FUTURE, months_ahead=2)
    assert created == len(EXPECTED_SUFFIXES) * len(PARTITIONED_TABLES)

    expected = {f"{table}_{suffix}" for suffix in EXPECTED_SUFFIXES for table in PARTITIONED_TABLES}
    async with admin_engine.begin() as conn:
        attached = {
            row.child
            for row in (
                await conn.execute(
                    text(
                        "SELECT child.relname AS child FROM pg_inherits"
                        " JOIN pg_class child ON child.oid = pg_inherits.inhrelid"
                        " JOIN pg_class parent ON parent.oid = pg_inherits.inhparent"
                        " WHERE parent.relname = ANY(:parents)"
                    ),
                    {"parents": list(PARTITIONED_TABLES)},
                )
            ).all()
        }
    # Attached to the right parents, not merely existing as loose tables.
    assert expected <= attached

    # The steady-state day: every month already there, nothing to do.
    assert await maintainer.ensure_partitions(now=FUTURE, months_ahead=2) == 0


async def test_a_created_partition_accepts_the_row_that_needed_it(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    workspace_id: str,
    drop_future_partitions: None,
) -> None:
    """The failure this whole task exists to prevent: an insert whose month has
    no partition is rejected outright by Postgres."""
    when = datetime(2099, 11, 20, tzinfo=UTC)
    insert = text(
        "INSERT INTO guardrail_events"
        " (workspace_id, detector, direction, tier, action, created_at)"
        " VALUES (:ws, 'pii', 'out', 'inline', 'flag', :when)"
    )
    async with admin_engine.begin() as conn:
        # Postgres reports the missing partition as a check violation on the
        # partition key — an insert, not a schema error.
        with pytest.raises(IntegrityError, match="no partition of relation"):
            await conn.execute(insert, {"ws": workspace_id, "when": when})

    await PgPartitionMaintainer(engine_role_engine).ensure_partitions(now=FUTURE, months_ahead=2)

    async with admin_engine.begin() as conn:
        await conn.execute(insert, {"ws": workspace_id, "when": when})
        landed = await conn.scalar(
            text(
                "SELECT count(*) FROM guardrail_events"
                " WHERE workspace_id = :ws AND created_at >= :when"
            ),
            {"ws": workspace_id, "when": when},
        )
    assert landed == 1


async def test_the_migration_leaves_no_gap_before_the_first_tick(
    admin_engine: AsyncEngine,
) -> None:
    """0059 catches the database up as it installs the function, so an
    installation upgrading long after its tables were created is not one
    insert from a failure until the first scheduled tick."""
    now = datetime.now(UTC)
    expected = {
        f"{table}_{start:%Y%m}"
        for start, _ in month_windows(now, months_ahead=2)
        for table in PARTITIONED_TABLES
    }
    async with admin_engine.begin() as conn:
        present = {
            row.relname
            for row in (
                await conn.execute(
                    text("SELECT relname FROM pg_class WHERE relname = ANY(:names)"),
                    {"names": sorted(expected)},
                )
            ).all()
        }
    assert present == expected


async def test_the_function_only_serves_the_partitioned_tables(
    engine_role_engine: AsyncEngine,
) -> None:
    """EXECUTE on a SECURITY DEFINER function is the owner's privilege on loan:
    the allowlist is what keeps it from becoming "create any table"."""
    async with engine_role_engine.begin() as conn:
        # `invalid_parameter_value` has no SQLAlchemy-specific class; the
        # message is the contract, and it names the rejected relation.
        with pytest.raises(DBAPIError, match="not a partitioned tamtree table"):
            await conn.execute(
                text("SELECT tamtree_ensure_partition('workspaces', :start, :end)"),
                {
                    "start": datetime(2099, 11, 1, tzinfo=UTC),
                    "end": datetime(2099, 12, 1, tzinfo=UTC),
                },
            )


async def test_the_worker_role_cannot_create_a_partition_directly(
    engine_role_engine: AsyncEngine,
) -> None:
    """Why the function exists at all — `CREATE TABLE ... PARTITION OF` needs
    ownership of the parent, and the worker is deliberately a non-owner.
    If this ever passes, the role has been over-granted."""
    async with engine_role_engine.begin() as conn:
        with pytest.raises(ProgrammingError, match=r"permission denied|must be owner"):
            await conn.execute(
                text(
                    "CREATE TABLE guardrail_events_209911 PARTITION OF guardrail_events"
                    " FOR VALUES FROM ('2099-11-01T00:00:00+00') TO ('2099-12-01T00:00:00+00')"
                )
            )
