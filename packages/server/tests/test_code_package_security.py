"""ST-5 and ST-10: the package cache's install-time and reuse-time integrity.

These drive the *real* installer (`PgCodePackageStore._build`) but against a
local `--find-links` directory with the index disabled, so they exercise the
production flags — `--only-binary :all:`, `--require-hashes` — deterministically
and with no network. A live-registry variant would prove the same controls more
slowly and flakily; the security property is that uv *refuses*, and that is what
these pin.

ST-5: a wrong hash and an sdist-only package both refuse to install, and
the author sees a sanitized sentence, not uv's output.
ST-10: a cache entry is trusted on reuse only if its completion sentinel
records exactly the closure key it was built for; a missing or tampered sentinel
forces a rebuild.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import tarfile
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_nodes.packages import PackageUnavailable
from tamtree_server.code.package_store import PgCodePackageStore, _cache_key, _sentinel_ok

pytestmark = pytest.mark.code_security


def _wheel(links: Path, name: str, version: str) -> str:
    """Write a minimal but real wheel into `links`; return its sha256."""
    distinfo = f"{name}-{version}.dist-info"
    path = links / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(f"{name}/__init__.py", "VALUE = 'from the wheel'\n")
        z.writestr(
            f"{distinfo}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )
        z.writestr(
            f"{distinfo}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        z.writestr(f"{distinfo}/RECORD", "")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sdist(links: Path, name: str, version: str) -> str:
    """Write an sdist (no wheel alongside it) into `links`; return its sha256."""
    path = links / f"{name}-{version}.tar.gz"
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        data = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n".encode()
        info = tarfile.TarInfo(f"{name}-{version}/PKG-INFO")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    path.write_bytes(gzip.compress(raw.getvalue()))
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def offline_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A `--find-links` directory with the real index switched off, so uv can
    only see what this test put there — no network, fully reproducible."""
    links = tmp_path / "links"
    links.mkdir()
    monkeypatch.setenv("UV_NO_INDEX", "1")
    monkeypatch.setenv("UV_FIND_LINKS", str(links))
    yield links


@pytest.fixture
def store() -> PgCodePackageStore:
    # `_build` and the sentinel helpers never touch the database; the engine is
    # only used by the lockfile lookup, which these tests bypass.
    return PgCodePackageStore(cast(AsyncEngine, None))


# --- ST-5: refusals at install time -------------------------------------------


async def test_st_5_a_wheel_with_the_wrong_hash_refuses_to_install(
    store: PgCodePackageStore, offline_index: Path, tmp_path: Path
) -> None:
    _wheel(offline_index, "demopkg", "1.0")
    resolved: list[dict[str, Any]] = [
        {"name": "demopkg", "version": "1.0", "hashes": ["sha256:" + "0" * 64]}
    ]
    target = tmp_path / "cache" / _cache_key(resolved)
    with pytest.raises(PackageUnavailable) as excinfo:
        await store._build("python", resolved, target, _cache_key(resolved))
    # The author sees a plain sentence, never uv's Expected/Computed dump.
    assert "couldn't be installed" in str(excinfo.value)
    assert "sha256" not in str(excinfo.value)
    assert not target.exists()  # a failed install leaves nothing behind


async def test_st_5_an_sdist_only_package_refuses_to_install(
    store: PgCodePackageStore, offline_index: Path, tmp_path: Path
) -> None:
    # Only an sdist is published — no wheel. `--only-binary :all:` must
    # refuse rather than build from source, since building runs arbitrary code.
    sdist_hash = _sdist(offline_index, "sourceonly", "2.0")
    resolved: list[dict[str, Any]] = [
        {"name": "sourceonly", "version": "2.0", "hashes": ["sha256:" + sdist_hash]}
    ]
    target = tmp_path / "cache" / _cache_key(resolved)
    with pytest.raises(PackageUnavailable) as excinfo:
        await store._build("python", resolved, target, _cache_key(resolved))
    assert "couldn't be installed" in str(excinfo.value)
    assert not target.exists()


async def test_st_5_a_correct_hash_installs_so_the_refusals_prove_something(
    store: PgCodePackageStore, offline_index: Path, tmp_path: Path
) -> None:
    # The control has to *allow* the good case, or "refuse everything" would
    # pass the two tests above.
    good_hash = _wheel(offline_index, "demopkg", "1.0")
    resolved: list[dict[str, Any]] = [
        {"name": "demopkg", "version": "1.0", "hashes": ["sha256:" + good_hash]}
    ]
    key = _cache_key(resolved)
    target = tmp_path / "cache" / key
    await store._build("python", resolved, target, key)
    assert (target / "site-packages" / "demopkg" / "__init__.py").exists()


# --- ST-10: reuse trusts only a matching sentinel -----------------------------


def test_st_10_a_matching_sentinel_is_trusted(tmp_path: Path) -> None:
    (tmp_path / ".complete").write_text("the-key")
    assert _sentinel_ok(tmp_path, "the-key") is True


def test_st_10_a_missing_sentinel_forces_a_rebuild(tmp_path: Path) -> None:
    # A killed or partial build leaves no sentinel; it must never be reused.
    assert _sentinel_ok(tmp_path, "the-key") is False


def test_st_10_a_tampered_sentinel_forces_a_rebuild(tmp_path: Path) -> None:
    # A directory whose sentinel records a different closure — a swapped or
    # poisoned entry — is not this closure and must be rebuilt, not served.
    (tmp_path / ".complete").write_text("a-different-key")
    assert _sentinel_ok(tmp_path, "the-key") is False


async def test_st_10_a_built_entry_records_its_own_key(
    store: PgCodePackageStore, offline_index: Path, tmp_path: Path
) -> None:
    # Close the loop: a real build writes a sentinel the reuse check accepts,
    # and it is written with the closure key, not left empty.
    good_hash = _wheel(offline_index, "demopkg", "1.0")
    resolved: list[dict[str, Any]] = [
        {"name": "demopkg", "version": "1.0", "hashes": ["sha256:" + good_hash]}
    ]
    key = _cache_key(resolved)
    target = tmp_path / "cache" / key
    await store._build("python", resolved, target, key)
    assert (target / ".complete").read_text() == key
    assert _sentinel_ok(target, key) is True


# --- Install telemetry ---------------------------------------------------


def _cache_count(language: str, result: str) -> float:
    from tamtree_server.platform.telemetry import _PKG_CACHE

    return float(_PKG_CACHE.labels(language=language, result=result)._value.get())


async def test_install_telemetry_counts_a_miss_then_a_hit(
    store: PgCodePackageStore, offline_index: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The cache-hit-rate signal asked for: the first `ensure` builds (miss),
    # a second serves warm (hit). Drive `ensure` with the DB lookup stubbed, so
    # this exercises the real hit/miss branch without a Postgres row.
    good_hash = _wheel(offline_index, "demopkg", "1.0")
    resolved: list[dict[str, Any]] = [
        {"name": "demopkg", "version": "1.0", "hashes": ["sha256:" + good_hash]}
    ]

    async def _fake_lockfile(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return resolved

    monkeypatch.setattr(store, "_lockfile", _fake_lockfile)
    monkeypatch.setattr("tamtree_server.code.package_store._cache_root", lambda: tmp_path / "cache")

    before_miss = _cache_count("python", "miss")
    before_hit = _cache_count("python", "hit")

    await store.ensure(workspace_id="ws", language="python", set_hash="h")
    assert _cache_count("python", "miss") == before_miss + 1
    assert _cache_count("python", "hit") == before_hit  # first call built

    await store.ensure(workspace_id="ws", language="python", set_hash="h")
    assert _cache_count("python", "hit") == before_hit + 1  # second served warm
