import asyncio
import os
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
import tamtree_server
from alembic import command
from alembic.config import Config
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_server.db import create_engine
from tamtree_server.runs.partitions import PARTITIONED_TABLES
from testcontainers.postgres import PostgresContainer
from testcontainers.redis import RedisContainer

# Most tests sign up several strangers without invites, which an instance
# allows only for its first account by default. The closed default has its own
# tests (`test_signup_closed.py`), which set the setting explicitly.
os.environ.setdefault("TAMTREE_ALLOW_OPEN_SIGNUP", "true")
# A new workspace starts with gallery templates by default; most tests expect an
# empty one. `test_starter_workflows.py` turns them on.
os.environ.setdefault("TAMTREE_STARTER_WORKFLOWS", "")

MIGRATIONS_DIR = Path(tamtree_server.__file__).parent / "migrations"
APP_ROLE_PASSWORD = "app-test-password"  # test-container-only
ENGINE_ROLE_PASSWORD = "engine-test-password"  # test-container-only


class SpanRecorder:
    """An in-memory tracer bound straight to `telemetry._TRACER`.

    Deliberately not via `configure_telemetry`: OTel refuses to replace the
    process-global TracerProvider once set, so a fixture that went through the
    global would silently record into whichever provider won the race. Owning
    the provider here keeps the assertions about what the emission seams do —
    parentage, ids, status, attributes — rather than about global setup, which
    the exporter-seam tests cover on their own.
    """

    def __init__(self) -> None:
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        from tamtree_server.platform import telemetry

        self.exporter = InMemorySpanExporter()
        self.provider = TracerProvider(id_generator=cast(Any, telemetry._ForcedIdGenerator()))
        self.provider.add_span_processor(SimpleSpanProcessor(self.exporter))
        self.tracer = self.provider.get_tracer("tamtree.runs.test")

    def finished(self) -> Any:
        self.provider.force_flush()
        return self.exporter.get_finished_spans()


@pytest.fixture
def spans() -> Iterator[SpanRecorder]:
    """Capture whatever the telemetry seams emit, for the duration of one test.

    Shared by the span-hierarchy, guardrail-verdict and tool-call suites — all
    three assert against `_emit_span`'s output, and each standing up its own
    provider would be the same twenty lines three times.
    """
    from tamtree_server.platform import telemetry

    recorder = SpanRecorder()
    saved = telemetry._TRACER
    telemetry._TRACER = recorder.tracer
    yield recorder
    telemetry._TRACER = saved


@pytest.fixture(scope="session")
def pg_container() -> Iterator[PostgresContainer]:
    # pgvector image (not plain postgres): migration 0013 creates the `vector`
    # extension for agent-memory embeddings (knowledge is never stored here).
    with PostgresContainer(
        "pgvector/pgvector:pg16", username="test", password="test", dbname="test"
    ) as container:
        yield container


def _url(container: PostgresContainer, user: str, password: str) -> str:
    host = container.get_container_host_ip()
    port = container.get_exposed_port(5432)
    return f"postgresql+asyncpg://{user}:{password}@{host}:{port}/test"


@pytest.fixture(scope="session")
def admin_url(pg_container: PostgresContainer) -> str:
    return _url(pg_container, "test", "test")


@pytest.fixture(scope="session")
def migrated_db(pg_container: PostgresContainer, admin_url: str) -> str:
    """Run migration 0001 and give the tamtree_app role a login for tests."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", admin_url)
    command.upgrade(config, "head")

    async def enable_login() -> None:
        engine = create_engine(admin_url)
        async with engine.begin() as conn:
            await conn.execute(
                text(f"ALTER ROLE tamtree_app WITH LOGIN PASSWORD '{APP_ROLE_PASSWORD}'")
            )
            await _ensure_previous_month_partitions(conn)
        await engine.dispose()

    asyncio.run(enable_login())
    return admin_url


async def _ensure_previous_month_partitions(conn: AsyncConnection) -> None:
    """Give the test DB last month's partitions as well as this month's.

    The migrations create the current month and the next (`datetime.now(UTC)` at
    migration time), which is exactly right for production: every row is written
    with `created_at = now()`, so it always lands in a month that exists.

    Tests are different — several deliberately write *backdated* rows, because
    that is the only way to exercise a lookback window (the guardrail-drift
    suite needs events at a spread of ages). On any day but the first that stays
    inside the current month; on the 1st, `now - 30 minutes` is last month, and
    the insert hits `no partition of relation … found for row`. The suite then
    fails for one UTC day a month and passes again on the 2nd, which reads as
    flakiness and cost a real session's debugging on 2026-08-01.

    Fixing it here rather than in the migration keeps production honest: nothing
    there writes into the past, so nothing there should carry a partition for it.
    Uses the same `tamtree_ensure_partition` function the maintenance tick runs
    (migration 0059), so the partitions are shaped identically to real ones.
    """
    today = datetime.now(UTC)
    first_of_this_month = datetime(today.year, today.month, 1, tzinfo=UTC)
    previous = first_of_this_month - timedelta(days=1)
    start = datetime(previous.year, previous.month, 1, tzinfo=UTC)
    for table in PARTITIONED_TABLES:
        await conn.execute(
            text("SELECT tamtree_ensure_partition(:parent, :start, :end)"),
            {"parent": table, "start": start, "end": first_of_this_month},
        )


@pytest.fixture(scope="session")
def app_url(pg_container: PostgresContainer, migrated_db: str) -> str:
    """Connection URL for the non-owner, NOBYPASSRLS application role."""
    return _url(pg_container, "tamtree_app", APP_ROLE_PASSWORD)


@pytest.fixture
async def admin_engine(migrated_db: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(migrated_db)
    yield engine
    await engine.dispose()


@pytest.fixture
async def app_engine(app_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(app_url)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def engine_url(pg_container: PostgresContainer, migrated_db: str) -> str:
    """Login URL for the non-owner, NOBYPASSRLS tamtree_engine role."""

    async def enable_login() -> None:
        engine = create_engine(migrated_db)
        async with engine.begin() as conn:
            await conn.execute(
                text(f"ALTER ROLE tamtree_engine WITH LOGIN PASSWORD '{ENGINE_ROLE_PASSWORD}'")
            )
        await engine.dispose()

    asyncio.run(enable_login())
    return _url(pg_container, "tamtree_engine", ENGINE_ROLE_PASSWORD)


@pytest.fixture
async def engine_role_engine(engine_url: str) -> AsyncIterator[AsyncEngine]:
    engine = create_engine(engine_url)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def qdrant_container() -> Iterator[str]:
    """Qdrant server URL for the vector-store conformance suite.

    Resolved lazily (via `request.getfixturevalue`) only by qdrant-param runs,
    so a pgvector-only run never starts this container. The image tag matches
    the pinned qdrant-client so the client's startup version-compatibility
    check stays quiet.
    """
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    container = (
        DockerContainer("qdrant/qdrant:v1.18.0")
        .with_exposed_ports(6333)
        .waiting_for(LogMessageWaitStrategy("Qdrant HTTP listening"))
    )
    container.start()
    try:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(6333)
        yield f"http://{host}:{port}"
    finally:
        container.stop()


@pytest.fixture(scope="session")
def redis_container() -> Iterator[RedisContainer]:
    with RedisContainer("redis:7-alpine") as container:
        yield container


@pytest.fixture
async def redis_client(redis_container: RedisContainer) -> AsyncIterator[Redis]:
    client: Redis = Redis(
        host=redis_container.get_container_host_ip(),
        port=int(redis_container.get_exposed_port(6379)),
    )
    yield client
    await client.aclose()
