"""The module-level caches are bounded, and
settings are not rebuilt on every request."""

import pytest
from tamtree_server.platform.bounded_cache import BoundedTTLCache
from tamtree_server.platform.settings import current_settings


def test_least_recently_used_goes_first() -> None:
    cache: BoundedTTLCache[str, int] = BoundedTTLCache(2, clock=None)
    cache["a"] = (10.0, 1)
    cache["b"] = (10.0, 2)
    assert cache.get("a") == (10.0, 1)  # touch a: b is now the oldest
    cache["c"] = (10.0, 3)
    assert "b" not in cache and len(cache) == 2


def test_an_insert_sweeps_what_has_expired() -> None:
    now = [100.0]
    cache: BoundedTTLCache[str, int] = BoundedTTLCache(10, clock=lambda: now[0])
    cache["old"] = (101.0, 1)
    now[0] = 102.0
    cache["new"] = (200.0, 2)
    assert "old" not in cache and "new" in cache


def test_distinct_requests_no_longer_grow_without_end() -> None:
    cache: BoundedTTLCache[str, int] = BoundedTTLCache(64)
    for n in range(10_000):
        cache[f"body-{n}"] = (1e12, n)
    assert len(cache) == 64


def test_settings_are_reused_until_the_environment_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = current_settings()
    assert current_settings() is first
    monkeypatch.setenv("TAMTREE_DEFAULT_MAX_CONCURRENT_RUNS", "7")
    changed = current_settings()
    assert changed is not first
