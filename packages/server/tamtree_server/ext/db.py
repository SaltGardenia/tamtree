"""Database access for an extension: the request's dependencies, a transaction
scoped to one workspace, the SQL that makes a new table tenant-isolated, and
the body of the extension's Alembic `env.py`.

Every table that holds a workspace's data carries a `workspace_id` column and a
row-level-security policy keyed on the `app.workspace_id` setting, which
`workspace_tx` sets for the length of one transaction. A table without the
policy is readable across workspaces by any runtime role granted on it, so an
extension's migration runs `tenant_table_sql` for every table it creates.
"""

import re

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.deps import IngressDepsDep, V1Deps, base_deps, workspace_tx

__all__ = [
    "IngressDepsDep",
    "V1Deps",
    "base_deps",
    "run_extension_migrations",
    "set_tenant",
    "tenant_table_sql",
    "workspace_tx",
]

_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_PRIVILEGE = re.compile(r"^(SELECT|INSERT|UPDATE|DELETE)(, (SELECT|INSERT|UPDATE|DELETE))*$")

# The runtime roles: the API connects as the first, the workers as the others.
_API_ROLE = "tamtree_app"
_WORKER_ROLES = "tamtree_engine, tamtree_ai"


def tenant_table_sql(
    table: str,
    *,
    api: str = "SELECT, INSERT, UPDATE, DELETE",
    workers: str = "SELECT",
) -> list[str]:
    """The statements that put `table` behind workspace isolation and grant the
    runtime roles on it, for a migration to execute in order after `CREATE
    TABLE`. The table must have a `workspace_id uuid` column.

    `api` and `workers` are privilege lists (`"SELECT, INSERT"`); pass `""` to
    grant a side nothing. The policy is the one every core tenant table carries,
    so `workspace_tx` scopes an extension's tables exactly as it scopes the
    core's.
    """
    if not _IDENTIFIER.fullmatch(table):
        raise ValueError(f"not a plain table name: {table!r}")
    for privileges in (api, workers):
        if privileges and not _PRIVILEGE.fullmatch(privileges):
            raise ValueError(f"not a privilege list: {privileges!r}")
    statements = [
        f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY",
        f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY",
        f"CREATE POLICY tenant_isolation ON {table} USING "
        "(workspace_id = NULLIF(current_setting('app.workspace_id', true), '')::uuid)",
    ]
    if api:
        statements.append(f"GRANT {api} ON {table} TO {_API_ROLE}")
    if workers:
        statements.append(f"GRANT {workers} ON {table} TO {_WORKER_ROLES}")
    return statements


def run_extension_migrations() -> None:
    """The whole of an extension's Alembic `env.py`:

        from tamtree_server.ext.db import run_extension_migrations

        run_extension_migrations()

    Runs the extension's revisions against the database `tamtree db upgrade`
    was pointed at, recording them in the extension's own version table, and
    lets the API and worker roles read that table so their boot check can
    compare it. The environment is driven by `tamtree db upgrade`, which
    supplies both; running `alembic` against it directly is refused, because
    without the version table name the revisions would be recorded in the
    core's.
    """
    import asyncio

    from alembic import context
    from sqlalchemy import pool, text
    from sqlalchemy.engine import Connection
    from sqlalchemy.ext.asyncio import create_async_engine

    from tamtree_server.db.extension_migrations import CORE_VERSION_TABLE, VERSION_TABLE_OPTION

    config = context.config
    version_table = config.get_main_option(VERSION_TABLE_OPTION)
    database_url = config.get_main_option("sqlalchemy.url")
    if not version_table or not database_url or context.is_offline_mode():
        raise RuntimeError(
            "an extension's migrations run through `tamtree db upgrade`, not `alembic` directly"
        )
    if not _IDENTIFIER.fullmatch(version_table) or version_table == CORE_VERSION_TABLE:
        raise RuntimeError(f"not an extension version table: {version_table!r}")

    def run(connection: Connection) -> None:
        context.configure(connection=connection, target_metadata=None, version_table=version_table)
        with context.begin_transaction():
            context.run_migrations()
            connection.execute(
                text(f"GRANT SELECT ON {version_table} TO {_API_ROLE}, tamtree_engine")
            )

    async def run_online() -> None:
        engine = create_async_engine(database_url, poolclass=pool.NullPool)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(run)
        finally:
            await engine.dispose()

    asyncio.run(run_online())
