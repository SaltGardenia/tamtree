"""`PgCodePackageStore`: build and serve Code-node package caches.

The install half, and the place the "install ≠ execute" rule is made
real. Install happens **here**, in the worker, with network to the registry and a
timeout; execution happens in the sandbox with no network at all and the
cache mounted read-only. Nothing in this module runs user code, and nothing in
the sandbox runs anything from this module.

Cache entries are keyed by `set_hash`, so:

- a rerun of an unchanged step is a directory-exists check, not an install;
- a changed version is a different key and therefore a different directory, and
  the old one keeps working for flow versions pinned to it;
- entries can be shared across workspaces because everything in them is
  hash-verified against the public registry — the cache never holds anything a
  tenant authored.

Failure is always a plain sentence naming which of the three things went wrong:
the set is still resolving, resolution failed, or the install itself failed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_nodes.packages import PackagePaths, PackageUnavailable

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.telemetry import record_package_cache

__all__ = ["PgCodePackageStore", "cached_paths"]

logger = logging.getLogger(__name__)

#: Caps, env-overridable (pattern).
_INSTALL_TIMEOUT_S = int(os.environ.get("TAMTREE_CODE_INSTALL_TIMEOUT_S", "60"))
_SET_MAX_MB = int(os.environ.get("TAMTREE_CODE_PKG_SET_MAX_MB", "250"))


def _cache_root() -> Path:
    return Path(
        os.environ.get("TAMTREE_PKG_CACHE") or (Path(tempfile.gettempdir()) / "tamtree-packages")
    )


class PgCodePackageStore:
    """Postgres-backed `PackageProvider` (the seam declared in
    `tamtree_nodes.packages`)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        # One build at a time per key. Two runs starting together on the same
        # cold set would otherwise install into the same directory at once.
        self._locks: dict[str, asyncio.Lock] = {}

    async def ensure(self, *, workspace_id: str, language: str, set_hash: str) -> PackagePaths:
        key = await self.ensure_entry(
            workspace_id=workspace_id, language=language, set_hash=set_hash
        )
        return cached_paths(language, key)

    async def ensure_entry(self, *, workspace_id: str, language: str, set_hash: str) -> str:
        """Build the cache entry if missing and return its content key.

        The code executor's half of `ensure`:
        the app builds, because building needs the database and the package
        index, and sends the key; the executor, which has neither, resolves
        the same entry on the shared cache volume with `cached_paths`."""
        resolved = await self._lockfile(workspace_id, language, set_hash)
        # Keyed on the *resolved* lockfile, not the declared spec. The
        # declaration identifies the database row; the directory holds whatever
        # the resolver produced, and those are not the same thing — a resolver
        # improvement that adds a transitive dependency must not be served from
        # the entry built before it (found end-to-end: a stale directory with a
        # missing dependency looked complete).
        key = _cache_key(resolved)
        target = _cache_root() / language / key

        lock = self._locks.setdefault(key, asyncio.Lock())
        async with lock:
            # The `.complete` sentinel is the integrity gate (ST-10). It
            # records the closure key it was built for; an entry is trusted only
            # when the sentinel is present *and* records exactly this key. A
            # missing sentinel (a killed or partial build) or one recording a
            # different key (a poisoned or swapped directory) forces a rebuild
            # rather than serving whatever is on disk. Byte-level tampering under
            # a valid sentinel is out of scope for the shared cache — only our
            # installer writes it, from hash-verified artifacts, and the
            #  pod runtime mounts it read-only to keep it that way.
            if _sentinel_ok(target, key):
                record_package_cache(language, "hit")  # served warm
            else:
                started = time.monotonic()
                try:
                    await self._build(language, resolved, target, key)
                except Exception:
                    record_package_cache(language, "failed")
                    raise
                record_package_cache(language, "miss", time.monotonic() - started)
        return key

    # --- the lockfile ------------------------------------------------------

    async def _lockfile(
        self, workspace_id: str, language: str, set_hash: str
    ) -> list[dict[str, Any]]:
        async with self._engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            row = (
                await conn.execute(
                    text(
                        "SELECT status, resolved, error FROM code_package_sets"
                        " WHERE language = :language AND set_hash = :hash"
                    ),
                    {"language": language, "hash": set_hash},
                )
            ).first()

        if row is None:
            # The step declares packages the workspace has no record of — almost
            # always an unsaved edit, so say that rather than "not found".
            raise PackageUnavailable(
                "this step's packages haven't been set up yet — save the workflow first"
            )
        if row.status == "resolving":
            raise PackageUnavailable(
                "this step's packages are still being set up — try again in a moment"
            )
        if row.status != "ready":
            raise PackageUnavailable(f"this step's packages couldn't be set up: {row.error}")
        return list(row.resolved or [])

    # --- building ----------------------------------------------------------

    async def _build(
        self, language: str, resolved: list[dict[str, Any]], target: Path, key: str
    ) -> None:
        # Build into a scratch directory and move it into place, so a killed or
        # failed install can never leave a half-populated cache entry that the
        # next run mistakes for complete.
        staging = Path(f"{target}.building-{os.getpid()}")
        shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        try:
            if language == "python":
                await self._install_python(resolved, staging)
            else:
                await self._install_npm(resolved, staging)
            _check_size(staging)
            # The sentinel records the closure key, written last (ST-10): the
            # entry is trusted on reuse only if this file exists and matches.
            (staging / ".complete").write_text(key)
            shutil.rmtree(target, ignore_errors=True)
            staging.replace(target)
        except PackageUnavailable:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        except Exception as error:
            shutil.rmtree(staging, ignore_errors=True)
            logger.warning("package install failed for %s: %s", target.name, error)
            raise PackageUnavailable(
                "this step's packages couldn't be installed — check the versions and "
                "try saving the step again"
            ) from error

    async def _install_python(self, resolved: list[dict[str, Any]], staging: Path) -> None:
        # `--only-binary :all:` is the load-bearing flag: wheels never run
        # code at install time, sdists do. `--no-deps` keeps the closure exactly
        # what was locked — a transitive dependency resolved at install time
        # would be code nobody verified a hash for.
        # Every recorded hash is offered: a package publishes one wheel per
        # platform, and install must accept whichever this worker needs.
        requirements = staging / "requirements.txt"
        requirements.write_text(
            "\n".join(
                " ".join(
                    [f"{entry['name']}=={entry['version']}"]
                    + [f"--hash={h}" for h in entry.get("hashes", [])]
                )
                for entry in resolved
            )
        )
        await _run_install(
            [
                "uv",
                "pip",
                "install",
                "--target",
                str(staging / "site-packages"),
                "--only-binary",
                ":all:",
                "--no-deps",
                "--require-hashes",
                "--requirement",
                str(requirements),
            ]
        )

    async def _install_npm(self, resolved: list[dict[str, Any]], staging: Path) -> None:
        # `deno cache` populates DENO_DIR only; lifecycle scripts are never run
        # (we never pass --allow-scripts), which is the npm half.
        specifiers = [f"npm:{entry['name']}@{entry['version']}" for entry in resolved]
        entry_file = staging / "entry.js"
        entry_file.write_text("\n".join(f"import {json.dumps(s)};" for s in specifiers))
        await _run_install(
            ["deno", "cache", "--node-modules-dir=none", str(entry_file)],
            env={"DENO_DIR": str(staging)},
        )


async def _run_install(argv: list[str], *, env: dict[str, str] | None = None) -> None:
    """Run one install command with the registry timeout.

    Deliberately *not* run through the sandbox: this is the trusted
    installer, and it needs the network the sandbox exists to deny. What keeps it
    honest is that it only ever runs these fixed argv shapes over a hash-verified
    lockfile — never anything a tenant wrote."""
    process = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, **(env or {})},
    )
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=_INSTALL_TIMEOUT_S)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise PackageUnavailable(
            f"installing this step's packages took longer than {_INSTALL_TIMEOUT_S}s"
        ) from None
    if process.returncode != 0:
        detail = stderr.decode(errors="replace").strip().splitlines()
        raise RuntimeError(detail[-1] if detail else "install failed")


def _check_size(staging: Path) -> None:
    total = sum(f.stat().st_size for f in staging.rglob("*") if f.is_file())
    if total > _SET_MAX_MB * 1024 * 1024:
        raise PackageUnavailable(
            f"this step's packages come to more than {_SET_MAX_MB} MB — use fewer or smaller ones"
        )


def cached_paths(language: str, key: str) -> PackagePaths:
    """The paths of a built, trusted cache entry, or `PackageUnavailable`.

    Pure filesystem: no database, no build. The app calls it right after
    building; the code executor calls it with a key the app sent, against the
    same cache mounted read-only, so the sentinel check is repeated there
    rather than taken on trust."""
    if language not in ("python", "javascript") or not key.isalnum():
        raise PackageUnavailable("this step's packages could not be found")
    target = _cache_root() / language / key
    if not _sentinel_ok(target, key):
        raise PackageUnavailable(
            "this step's packages are not in the shared package cache — "
            "check that the app and the code executor mount the same TAMTREE_PKG_CACHE"
        )
    if language == "python":
        site = _site_packages(target)
        if site is None:
            raise PackageUnavailable(
                "this step's packages are installed but unreadable — try saving "
                "the step again to rebuild them"
            )
        return PackagePaths(python_path=str(site), read_roots=(str(target),))
    return PackagePaths(deno_dir=str(target), read_roots=(str(target),))


def _sentinel_ok(target: Path, key: str) -> bool:
    """True only if `target` holds a completion sentinel recording exactly this
    closure key (ST-10). Missing, unreadable, or mismatched all read as "not a
    trustworthy entry" and force a rebuild — never an exception."""
    try:
        return (target / ".complete").read_text().strip() == key
    except OSError:
        return False


def _cache_key(resolved: list[dict[str, Any]]) -> str:
    """Content address for a built cache entry: the exact closure it holds."""
    payload = json.dumps(
        sorted((str(e["name"]), str(e["version"]), sorted(e.get("hashes", []))) for e in resolved),
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def _site_packages(target: Path) -> Path | None:
    site = target / "site-packages"
    return site if site.is_dir() else None
