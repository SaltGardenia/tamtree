"""`PgCodePackageGateway`: the server side of `CodePackageResolveWorkflow`.

Resolution is the **one** step in the Code-node package story that talks to a
registry. It turns a declared spec into a lockfile — exact version plus
the registry's own content hash for each package — and writes it back to
`code_package_sets`. Install then reproduces those exact bytes offline,
and execution never has network at all.

Two rules this module exists to enforce, both:

- **Wheels only, for Python.** An sdist runs `setup.py` at *install* time, which
  would put arbitrary package code on the worker outside the sandbox. A package
  with no wheel for our platform is refused here, at resolve time, with a
  plain-language reason — not discovered halfway through an install.
- **A version is locked once.** A blank version means "newest at the moment you
  added it", resolved once and then recorded. Reruns install the recorded hash.
"""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.models import CodePackageResolveResult
from tamtree_plugin_sdk.http_client import SafeHttpClient

from tamtree_server.db.tenant import set_tenant

__all__ = ["PgCodePackageGateway", "ResolutionError"]

PYPI_HOST = "pypi.org"
NPM_HOST = "registry.npmjs.org"

#: Registry egress only. Resolution runs in the worker, not the sandbox, but it
#: still gets the narrowest allowlist that does the job — a compromised registry
#: response should not become a pivot to anything else. (Python resolution goes
#: through `uv`, which talks to PyPI itself.)
_REGISTRY_HOSTS = [PYPI_HOST, NPM_HOST]

#: A resolve is a handful of registry round-trips; a minute is generous.
_COMPILE_TIMEOUT_S = 60.0

_PINNED = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\]+)")
_HASH = re.compile(r"--hash=(sha256:[0-9a-f]{64})")

_TIMEOUT_S = 20.0


class ResolutionError(Exception):
    """A package could not be locked. The message is shown to the flow author."""


class PgCodePackageGateway:
    """Postgres-backed `CodePackageGateway` (rule 4: the registry client
    lives here, never in the engine)."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine

    async def resolve(self, workspace_id: str, package_set_id: str) -> CodePackageResolveResult:
        row = await self._load(workspace_id, package_set_id)
        if row is None:
            # Deleted before the job ran — not an error, just nothing to do.
            return CodePackageResolveResult(package_set_id=package_set_id, skipped=True)
        language, spec = str(row["language"]), list(row["spec"])
        try:
            resolved = await self._resolve_all(language, spec)
        except ResolutionError as error:
            await self.mark_failed(workspace_id, package_set_id, error=str(error))
            return CodePackageResolveResult(package_set_id=package_set_id, status="failed")

        await self._write(
            workspace_id,
            package_set_id,
            status="ready",
            resolved=resolved,
            error=None,
        )
        return CodePackageResolveResult(
            package_set_id=package_set_id, status="ready", resolved=len(resolved)
        )

    async def mark_failed(self, workspace_id: str, package_set_id: str, *, error: str) -> None:
        await self._write(
            workspace_id, package_set_id, status="failed", resolved=None, error=error[:500]
        )

    # --- registry queries --------------------------------------------------

    async def _resolve_all(self, language: str, spec: list[Any]) -> list[dict[str, Any]]:
        if language == "python":
            return await self._resolve_python(spec)
        async with SafeHttpClient(egress_allowlist=[NPM_HOST], timeout=_TIMEOUT_S) as client:
            return [await self._resolve_npm(client, str(e["name"]), e.get("version")) for e in spec]

    async def _resolve_python(self, spec: list[Any]) -> list[dict[str, Any]]:
        """Resolve the declared packages into a full, hash-pinned closure.

        `uv pip compile` rather than the PyPI JSON API, because a lockfile has to
        include **transitive** dependencies: resolving only what the author typed
        installs a package that cannot import (found end-to-end — `python-slugify`
        needs `text_unidecode`). Hand-rolling dependency resolution over registry
        metadata means reimplementing markers, extras and conflict resolution, so
        this delegates to the resolver already in the toolchain and keeps its
        output — exact versions plus hashes for every package in the closure.

        `--only-binary :all:` is applied here, at resolve time, so "this package
        needs compiling" is a clear message rather than a mid-install failure
        (an sdist would execute `setup.py` during install).
        """
        requirements = "\n".join(
            f"{e['name']}=={e['version']}" if e.get("version") else str(e["name"]) for e in spec
        )
        with tempfile.TemporaryDirectory(prefix="tamtree-resolve-") as tmp:
            source = Path(tmp) / "requirements.in"
            source.write_text(requirements + "\n")
            stdout = await _run_uv_compile(source)
        return _parse_compiled(stdout)

    async def _resolve_npm(
        self, client: SafeHttpClient, name: str, version: str | None
    ) -> dict[str, Any]:
        url = f"https://{NPM_HOST}/{name}/{version or 'latest'}"
        payload = await self._get_json(client, url, name)
        locked = str(payload.get("version") or "")
        if not locked:
            raise ResolutionError(f"{name}: couldn't work out which version to use")
        dist = payload.get("dist") or {}
        integrity = dist.get("integrity") or dist.get("shasum")
        if not integrity:
            raise ResolutionError(f"{name} {locked}: the registry didn't publish a checksum")
        return {"name": name, "version": locked, "hashes": [str(integrity)]}

    async def _get_json(self, client: SafeHttpClient, url: str, name: str) -> dict[str, Any]:
        try:
            response = await client.request("GET", url)
        except Exception as error:  # network, DNS, egress refusal
            raise ResolutionError(f"{name}: couldn't reach the package registry") from error
        if response.status_code == 404:
            # By far the most common failure, and the one most likely to be a
            # typo — say so rather than reporting a bare 404.
            raise ResolutionError(f"{name}: no such package (or no such version)")
        if response.status_code >= 400:
            raise ResolutionError(f"{name}: the package registry returned an error")
        try:
            payload = response.json()
        except ValueError as error:
            raise ResolutionError(
                f"{name}: the package registry sent something unreadable"
            ) from error
        if not isinstance(payload, dict):
            raise ResolutionError(f"{name}: the package registry sent something unreadable")
        return payload

    # --- persistence -------------------------------------------------------

    async def _load(self, workspace_id: str, package_set_id: str) -> dict[str, Any] | None:
        async with self._engine.begin() as conn:
            await _scope(conn, workspace_id)
            row = (
                await conn.execute(
                    text("SELECT language, spec FROM code_package_sets WHERE id = :id"),
                    {"id": package_set_id},
                )
            ).first()
        return None if row is None else {"language": row.language, "spec": row.spec}

    async def _write(
        self,
        workspace_id: str,
        package_set_id: str,
        *,
        status: str,
        resolved: list[dict[str, Any]] | None,
        error: str | None,
    ) -> None:
        async with self._engine.begin() as conn:
            await _scope(conn, workspace_id)
            await conn.execute(
                text(
                    "UPDATE code_package_sets SET status = :status,"
                    " resolved = CAST(:resolved AS jsonb), error = :error, updated_at = now()"
                    " WHERE id = :id"
                ),
                {
                    "id": package_set_id,
                    "status": status,
                    "resolved": None if resolved is None else json.dumps(resolved),
                    "error": error,
                },
            )


async def _scope(conn: Any, workspace_id: str) -> None:
    """RLS scope for the worker's own connection — the set belongs to a tenant
    even though the worker is not acting as one."""
    await set_tenant(conn, workspace_id)


async def _run_uv_compile(source: Path) -> str:
    """Run `uv pip compile` over the declared requirements.

    `--no-config` and a cwd inside the scratch directory keep this from picking
    up Tamtree's own `pyproject.toml`: run from the repo root, uv resolves the
    whole workspace instead of these few packages and blows the timeout.
    """
    process = await asyncio.create_subprocess_exec(
        "uv",
        "pip",
        "compile",
        source.name,
        "--no-config",
        "--generate-hashes",
        "--only-binary",
        ":all:",
        "-o",
        "-",
        cwd=str(source.parent),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=_COMPILE_TIMEOUT_S)
    except TimeoutError:
        process.kill()
        await process.communicate()
        raise ResolutionError("looking up these packages took too long") from None
    if process.returncode != 0:
        detail = stderr.decode(errors="replace").strip().splitlines()
        # uv's own message names the package and the reason (no matching version,
        # no wheel, conflicting pins), which is more useful than anything we
        # could paraphrase.
        raise ResolutionError(detail[-1].strip() if detail else "couldn't resolve these packages")
    return stdout.decode(errors="replace")


def _parse_compiled(output: str) -> list[dict[str, Any]]:
    """Turn `uv pip compile --generate-hashes` output into the lockfile.

    Keeps **every** hash uv lists for a package, not just the first. A package
    publishes one wheel per platform, so a single recorded hash would only
    install on the platform that happened to resolve it — a lockfile made on a
    developer's Mac would fail on a Linux worker. Install accepts any of the
    recorded hashes, which is what makes the row portable.
    """
    locked: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            continue
        pinned = _PINNED.match(stripped)
        if pinned:
            current = {"name": pinned.group(1), "version": pinned.group(2), "hashes": []}
            locked.append(current)
        found = _HASH.search(stripped)
        if found and current is not None:
            current["hashes"].append(found.group(1))
    incomplete = [entry["name"] for entry in locked if not entry["hashes"]]
    if incomplete:
        raise ResolutionError(f"{', '.join(incomplete)}: the registry didn't publish a checksum")
    if not locked:
        raise ResolutionError("couldn't resolve these packages")
    return locked
