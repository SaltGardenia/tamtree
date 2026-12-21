"""Alembic environment (async, asyncpg — stack)."""

import asyncio

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from tamtree_server.platform.settings import Settings

config = context.config

target_metadata = None


def _database_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return configured
    return Settings().database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def _lock_timeout() -> str:
    """How long a migration waits for a lock
    before it fails. Without it, a migration queued behind a long transaction
    on `runs` queues every writer behind itself, and a release stops run
    starts for as long as that takes. Failing fast is the better outage: the
    job retries, nothing else waits. `TAMTREE_MIGRATION_LOCK_TIMEOUT`, any
    Postgres interval; `0` turns it off."""
    return Settings().migration_lock_timeout


def _run_migrations(connection: Connection) -> None:
    # Session-level, before the migration transaction, so it covers every
    # statement in it (and `CREATE INDEX CONCURRENTLY` outside one).
    connection.exec_driver_sql(f"SET lock_timeout = '{_lock_timeout()}'")
    connection.commit()  # end the autobegun transaction; the session setting stays
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_database_url(), poolclass=pool.NullPool)
    async with engine.connect() as connection:
        await connection.run_sync(_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
