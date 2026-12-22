"""Every `text()` statement fixed in the source prepares against the schema.

`scripts/constant_sql.py` collects them; each is prepared (Parse + Describe,
never executed) on a freshly migrated database, which resolves every table,
column, function and cast. A misspelled column fails here instead of at the
first request that runs the query.
"""

import asyncio
import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "constant_sql.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("constant_sql", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


async def _prepare_all(url: str, statements: list[Any]) -> list[str]:
    """Prepare each statement on the asyncpg connection itself: Parse and
    Describe resolve every name and type, and nothing is executed."""
    failures: list[str] = []
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            raw = await conn.get_raw_connection()
            driver = raw.driver_connection
            assert driver is not None
            for statement in statements:
                sql, _ = statement.numbered()
                try:
                    await driver.prepare(sql)
                except Exception as error:  # asyncpg's PostgresError family
                    failures.append(
                        f"{statement.path}:{statement.line}: {type(error).__name__}: {error}"
                    )
    finally:
        await engine.dispose()
    return failures


@pytest.mark.timeout(300)
def test_constant_sql_prepares_against_the_migrated_schema(migrated_db: str) -> None:
    constant_sql = _load()
    root = SCRIPT.parents[1]
    cwd = Path.cwd()
    try:
        os.chdir(root)
        resolved, _ = constant_sql.collect()
    finally:
        os.chdir(cwd)
    statements = [s for s in resolved if s.preparable]
    assert len(statements) > 1000, "the collector stopped finding statements"
    # A control: a wrong column must fail, or the check proves nothing.
    wrong = constant_sql.Statement("control", 0, "SELECT no_such_column FROM runs WHERE id = :id")
    assert asyncio.run(_prepare_all(migrated_db, [wrong])), "prepare no longer checks columns"
    failures = asyncio.run(_prepare_all(migrated_db, statements))
    assert not failures, f"{len(failures)} statements do not prepare:\n" + "\n".join(failures)
