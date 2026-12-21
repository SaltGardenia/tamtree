"""Database guardrails: every runtime connection starts with a statement
timeout, an idle-in-transaction timeout and JIT off, and the slow-query
report says plainly when `pg_stat_statements` is not loaded."""

import ast
from pathlib import Path

import pytest
from sqlalchemy import text
from tamtree_server.db import create_engine
from tamtree_server.db.top_queries import TopQueriesUnavailable, top_queries
from tamtree_server.platform.settings import Settings

SERVER = Path(__file__).resolve().parents[1] / "tamtree_server"


def test_request_and_worker_settings_differ_only_in_statement_budget() -> None:
    settings = Settings.model_validate({})
    request = settings.db_session_settings()
    worker = settings.db_session_settings(worker=True)
    assert request == {
        "statement_timeout": "30s",
        "idle_in_transaction_session_timeout": "5min",
        "jit": "off",
    }
    assert worker == {**request, "statement_timeout": "5min"}


def test_guardrails_are_settings() -> None:
    settings = Settings.model_validate(
        {
            "TAMTREE_DB_STATEMENT_TIMEOUT": "0",
            "TAMTREE_WORKER_DB_STATEMENT_TIMEOUT": "10min",
            "TAMTREE_DB_IDLE_IN_TRANSACTION_TIMEOUT": "90s",
            "TAMTREE_DB_JIT": "true",
        }
    )
    assert settings.db_session_settings()["statement_timeout"] == "0"
    assert settings.db_session_settings(worker=True)["statement_timeout"] == "10min"
    assert settings.db_session_settings()["idle_in_transaction_session_timeout"] == "90s"
    assert settings.db_session_settings()["jit"] == "on"


def test_a_malformed_interval_is_refused() -> None:
    with pytest.raises(ValueError):
        Settings.model_validate({"TAMTREE_DB_STATEMENT_TIMEOUT": "30 seconds; DROP"})


def test_server_settings_need_asyncpg() -> None:
    with pytest.raises(ValueError, match="asyncpg"):
        create_engine("postgresql+psycopg://u:p@localhost/db", server_settings={"jit": "off"})


async def test_every_connection_starts_with_the_guardrails(admin_url: str) -> None:
    settings = Settings.model_validate({"TAMTREE_DB_STATEMENT_TIMEOUT": "12s"})
    engine = create_engine(admin_url, server_settings=settings.db_session_settings())
    try:
        async with engine.connect() as conn:
            got = (
                await conn.execute(
                    text(
                        "SELECT current_setting('statement_timeout'),"
                        " current_setting('idle_in_transaction_session_timeout'),"
                        " current_setting('jit')"
                    )
                )
            ).one()
        assert tuple(got) == ("12s", "5min", "off")
    finally:
        await engine.dispose()


async def test_a_statement_over_budget_is_cancelled(admin_url: str) -> None:
    engine = create_engine(admin_url, server_settings={"statement_timeout": "200ms"})
    try:
        async with engine.connect() as conn:
            with pytest.raises(Exception, match="statement timeout"):
                await conn.execute(text("SELECT pg_sleep(2)"))
    finally:
        await engine.dispose()


async def test_top_queries_explains_a_missing_preload(admin_url: str) -> None:
    # The test container is a stock Postgres: the module is not preloaded.
    engine = create_engine(admin_url)
    try:
        with pytest.raises(TopQueriesUnavailable, match="shared_preload_libraries"):
            await top_queries(engine)
    finally:
        await engine.dispose()


def _calls_spreading_db_pool(tree: ast.AST) -> list[ast.Call]:
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and getattr(node.func, "id", None) == "create_engine"):
            continue
        for kw in node.keywords:
            if (
                kw.arg is None
                and isinstance(kw.value, ast.Call)
                and getattr(kw.value.func, "attr", None) == "db_pool"
            ):
                found.append(node)
    return found


def test_every_serving_engine_carries_the_guardrails() -> None:
    """A serving engine is one built with the configured pool
    (`**settings.db_pool()`): the api, the webhook and the worker. Each must
    also pass `server_settings`, or that process runs without timeouts."""
    seen = 0
    for path in sorted(SERVER.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for call in _calls_spreading_db_pool(tree):
            seen += 1
            names = {kw.arg for kw in call.keywords}
            assert "server_settings" in names, f"{path.name}:{call.lineno} has no server_settings"
    assert seen >= 3
