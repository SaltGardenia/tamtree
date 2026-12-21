"""`tamtree db`: migrations, runtime-role provisioning, query stats."""

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass


MIGRATIONS_DIR = Path(__file__).parent.parent / "migrations"


def _db_upgrade() -> int:
    """Apply the packaged migrations, refusing to run against a forked history.

    Two branches that each add a migration from the same parent merge clean —
    the filenames differ — and only fail here, where alembic's own error names
    neither head nor the remedy. The boot preflight stays warn-only on multiple
    heads on purpose (a guard must not fail closed on its own uncertainty), so
    this is the place that says it out loud.
    """
    import sys

    from alembic import command
    from alembic.config import Config

    from tamtree_server.db.preflight import packaged_heads
    from tamtree_server.platform.settings import Settings

    heads = packaged_heads(MIGRATIONS_DIR)
    if heads is not None and len(heads) > 1:
        # Two files claiming the *same* revision id land here too: alembic only
        # warns about that and reports the id once per file, so `heads` comes
        # back like ("0085", "0085"). Different fault, different remedy — say
        # which one it is rather than telling someone to re-point a
        # down_revision that is already correct.
        duplicated = sorted({head for head in heads if heads.count(head) > 1})
        if duplicated:
            print(
                f"duplicate migration revision id(s): {', '.join(duplicated)}\n"
                "Two migration files declare the same `revision`, so the chain is "
                "ambiguous.\n"
                "Fix: give YOUR branch's migration a fresh id — `make migration "
                'm="slug"`\n'
                "     mints a Unix-timestamp one — and rerun.",
                file=sys.stderr,
            )
            return 1
        print(
            f"{len(heads)} migration heads: {', '.join(sorted(heads))}\n"
            "Two branches added migrations from the same parent revision.\n"
            "Fix (one line, in YOUR branch's migration — never the one already on main):\n"
            '  set  down_revision = "<the other head above>"  and rerun.',
            file=sys.stderr,
        )
        return 1
    # heads is None → the scripts cannot be read at all (duplicate revision ids,
    # a syntax error). Fall through and let alembic fail loudly on its own, as
    # it does today: for that case its message is the more useful one.

    database_url = Settings().database_url

    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(config, "head")
    # The default workspace is created here, as
    # the owner, so the serving processes never need the owner's credentials.
    import asyncio

    asyncio.run(_bootstrap_default_workspace(database_url))
    return 0


async def _bootstrap_default_workspace(database_url: str) -> None:
    from tamtree_server.db import create_engine, ensure_default_workspace

    engine = create_engine(database_url)
    try:
        await ensure_default_workspace(engine)
    finally:
        await engine.dispose()


def _db_upgrade_extension() -> int:
    """Run the installed application extension's migrations, if it has any,
    after the core's. They are a separate Alembic environment with a separate
    version table, so the core chain is the same with or without one."""
    import sys

    from tamtree_kernel.application import ApplicationExtensionError

    from tamtree_server.db.extension_migrations import ExtensionMigrationError, upgrade_extension
    from tamtree_server.workspaces.application import application_extension

    try:
        extension = application_extension()
        migrations = None if extension is None else extension.migrations()
        if extension is None or migrations is None:
            return 0
        from tamtree_server.platform.settings import Settings

        upgrade_extension(Settings().database_url, extension.name, migrations)
    except (ApplicationExtensionError, ExtensionMigrationError) as exc:
        print(
            f"{exc}\nThe core migrations were applied. "
            "`tamtree db upgrade --core-only` skips the extension's.",
            file=sys.stderr,
        )
        return 1
    return 0


# The non-owner runtime roles the migrations create. `provision-roles`
# only ever touches this allowlist, so a mistyped runtime URL can never grant a
# login to the owner or an arbitrary role.
_RUNTIME_ROLES = frozenset({"tamtree_app", "tamtree_engine", "tamtree_ai", "tamtree_threads"})


def _provision_roles() -> None:
    """Give the non-owner runtime roles a LOGIN + password so the
    api/worker can connect as them. The passwords are read from the runtime URLs
    themselves (one source of truth) and applied by the owner connection — the
    migrations create the roles NOLOGIN, this flips them to LOGIN in deployment.
    Idempotent; a no-op when a runtime URL is unset or points at the owner."""
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.engine import make_url

    from tamtree_server.db import create_engine
    from tamtree_server.db.scram import scram_sha_256_verifier
    from tamtree_server.platform.settings import Settings

    settings = Settings()
    admin = make_url(settings.database_url)
    wanted: dict[str, str] = {}
    for url in (
        settings.database_url_runtime,
        settings.engine_database_url,
        settings.threads_database_url,
    ):
        if not url:
            continue
        parsed = make_url(url)
        role, password = parsed.username, parsed.password
        if not role or role == admin.username or role not in _RUNTIME_ROLES:
            continue  # owner / unknown role → never provisioned here
        if password is None:
            raise SystemExit(f"runtime URL for role {role!r} has no password to set")
        wanted[role] = password

    async def _run() -> None:
        engine = create_engine(settings.database_url)
        try:
            async with engine.begin() as conn:
                for role, password in wanted.items():
                    # role is allowlisted (regex-safe). PASSWORD cannot be a
                    # bind parameter, so its literal is in the statement text,
                    # which Postgres may log: send a SCRAM verifier, never the
                    # password. A verifier is base64, `$` and `:`, no quote;
                    # its colons are escaped so text() does not read `:<key>`
                    # as a bind parameter.
                    verifier = scram_sha_256_verifier(password).replace(":", r"\:")
                    await conn.execute(text(f"ALTER ROLE {role} WITH LOGIN PASSWORD '{verifier}'"))
                    print(f"provisioned login for {role}")
        finally:
            await engine.dispose()

    if not wanted:
        print("no runtime roles to provision (runtime URLs unset or owner-only)")
        return
    asyncio.run(_run())


def _db_top_queries(limit: int, order_by: str) -> int:
    """`tamtree db top-queries`: the slowest statements, on the owner URL."""
    import asyncio
    import sys

    from tamtree_server.db import create_engine
    from tamtree_server.db.top_queries import OrderBy, TopQueriesUnavailable, top_queries
    from tamtree_server.platform.settings import Settings

    settings = Settings()
    ranking: OrderBy = "mean" if order_by == "mean" else "calls" if order_by == "calls" else "total"

    async def _run() -> int:
        engine = create_engine(settings.database_url)
        try:
            found = await top_queries(engine, limit=limit, order_by=ranking)
        except TopQueriesUnavailable as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        finally:
            await engine.dispose()
        header = f"{'calls':>10} {'total ms':>12} {'mean ms':>10} {'rows':>10} {'blks read':>10}"
        print(f"{header}  query")
        for q in found:
            print(
                f"{q.calls:>10} {q.total_ms:>12.1f} {q.mean_ms:>10.2f} {q.rows:>10}"
                f" {q.shared_blks_read:>10}  {q.query[:200]}"
            )
        return 0

    return asyncio.run(_run())


def add_parsers(subparsers: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    """`tamtree db`."""
    db = subparsers.add_parser("db", help="database operations")
    db_sub = db.add_subparsers(dest="db_command", required=True)
    db_upgrade = db_sub.add_parser("upgrade", help="apply Alembic migrations to head")
    db_upgrade.add_argument(
        "--core-only",
        action="store_true",
        help="skip the installed application extension's own migrations",
    )
    db_sub.add_parser(
        "provision-roles",
        help="give the non-owner runtime roles a LOGIN + password from the runtime URLs",
    )
    db_top = db_sub.add_parser(
        "top-queries",
        help="print the most expensive statements recorded by pg_stat_statements",
    )
    db_top.add_argument("--limit", type=int, default=20, help="how many statements to print")
    db_top.add_argument(
        "--order-by",
        choices=("total", "mean", "calls"),
        default="total",
        help="rank by total time, mean time or call count",
    )
