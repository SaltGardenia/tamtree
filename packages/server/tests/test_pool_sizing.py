"""The pool is a setting, and the worker's
activity concurrency follows it unless set on its own."""

from tamtree_server.db import create_engine
from tamtree_server.platform.settings import Settings


def test_activity_concurrency_defaults_from_the_pool() -> None:
    assert Settings.model_validate({}).worker_activity_concurrency() == 30
    bigger = Settings.model_validate({"TAMTREE_DB_POOL_SIZE": 10, "TAMTREE_DB_MAX_OVERFLOW": 20})
    assert bigger.worker_activity_concurrency() == 60
    pinned = Settings.model_validate({"TAMTREE_WORKER_MAX_CONCURRENT_ACTIVITIES": 12})
    assert pinned.worker_activity_concurrency() == 12


async def test_the_engine_gets_the_configured_pool() -> None:
    settings = Settings.model_validate(
        {"TAMTREE_DB_POOL_SIZE": 7, "TAMTREE_DB_MAX_OVERFLOW": 3, "TAMTREE_DB_POOL_TIMEOUT_S": 4}
    )
    engine = create_engine("postgresql+asyncpg://u:p@localhost/db", **settings.db_pool())
    try:
        pool = engine.pool
        assert pool.size() == 7  # type: ignore[attr-defined]
        assert pool._max_overflow == 3  # type: ignore[attr-defined]
        assert pool._timeout == 4  # type: ignore[attr-defined]
    finally:
        await engine.dispose()
