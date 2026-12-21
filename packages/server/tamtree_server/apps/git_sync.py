"""The git-sync kind: an App whose source of truth is a repository (batch 6).

Three publish routes, one door — `tamtree publish` from a laptop, the customer's
own CI running `tamtree/publish-action`, and this: a repository the App is bound
to, cloned here and published through the same `publish_version()` the other two
reach. What differs is only where the bytes come from, which is the whole point
of the binding columns on `apps`.

**Why a clone and not a tarball API.** A tarball endpoint is per-forge — GitHub's
is not GitLab's is not a self-hosted Gitea's — and the binding is `https://` plus
a ref, which every one of them speaks. `git clone --depth 1 --single-branch` over
that URL is the one implementation that works for all of them, and it is the same
call the skill importer already makes for the same reason.

**The secret never reaches git's command line.** A `token@host` URL puts the
credential in `argv`, and `/proc/*/cmdline` is world-readable — so authentication
goes through `GIT_CONFIG_*` in the environment (`tamtree_kernel.git_auth`), the same
mechanism, with the same host allowlist gate, that the skills import uses. A
repository host not on that list does not get handed a workspace's credential,
whatever the URL says.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from tamtree_kernel.git_auth import (
    GitAuthError,
    check_clone_host,
    clone_config_args,
    credential_host_allowed,
    git_auth_env,
    require_git_config_env_support,
    url_carries_userinfo,
)

from tamtree_server.platform.settings import Settings

__all__ = [
    "ALLOW_LOCAL_URLS_ENV",
    "MANIFEST_NAMES",
    "MAX_CONTEXT_BYTES",
    "MAX_CONTEXT_FILES",
    "MAX_CONTEXT_FILE_BYTES",
    "AppSource",
    "GitSyncError",
    "fetch_app_source",
]

#: What a git-bound App's manifest is called, in the order they are looked for.
#: One name would be enough; the second exists because half the world writes
#: `.yml` and being told "no manifest found" while looking straight at one is a
#: bad first five minutes.
MANIFEST_NAMES = ("tamtree.yaml", "tamtree.yml")

#: Bounds on a *cloned* tree, deliberately larger than the upload route's: an
#: upload is held in the API process's memory to be hashed, while this is
#: streamed to disk by git first. They are still bounds — a repository with a
#: vendored dataset in it is not a build context, and finding that out at build
#: time costs a cluster job rather than a sentence.
MAX_CONTEXT_FILES = 2000
MAX_CONTEXT_FILE_BYTES = 8 * 1024 * 1024
MAX_CONTEXT_BYTES = 64 * 1024 * 1024

#: A shallow clone of one branch. Long enough for a big repository on a slow
#: link, short enough that a wedged fetch fails rather than holding a request.
CLONE_TIMEOUT_S = 120.0

#: Never part of a build context: the history is not the source, and it is
#: usually most of the bytes.
_SKIP_DIRS = frozenset({".git"})


#: The dev escape hatch, spelled and gated exactly as the skill importer's
#: (`tamtree_nodes.skills._allow_local_from_env`) — one flag for "this instance
#: may fetch from a path on disk", not two that could drift into disagreeing.
ALLOW_LOCAL_URLS_ENV = "TAMTREE_DEV_SKILL_SOURCE_ALLOW_LOCAL_URLS"


def _allow_local_urls() -> bool:
    """Whether a non-https repository (a fixture on disk) may be cloned.

    Off by default, and a truthy value under `TAMTREE_ENV=prod` raises rather
    than being ignored: an operator who set it meant something by it, and
    quietly keeping the strict guard would hide a misconfiguration cares
    about.
    """
    if os.environ.get(ALLOW_LOCAL_URLS_ENV, "").strip().lower() not in {"1", "true", "yes"}:
        return False
    if os.environ.get("TAMTREE_ENV", "dev").strip().lower() == "prod":
        raise GitSyncError(
            f"{ALLOW_LOCAL_URLS_ENV} is dev-only and must not be set in production "
            ": a server-side fetch must not reach local paths"
        )
    return True


class GitSyncError(Exception):
    """A binding that could not be turned into a publishable tree. Every message
    is meant to be read by the person who bound the App, so it names the ref,
    the path or the manifest — never a git subprocess's stderr verbatim, which
    can carry the URL a credential was tried against."""


@dataclass(frozen=True, slots=True)
class AppSource:
    """The tree, plus where it came from — the three things a publish needs."""

    files: dict[str, bytes]
    #: The commit this tree was read at, recorded as the version's `source_ref`.
    #: A branch name would not survive being asked "which code is v3", which is
    #: the question this column exists to answer.
    commit: str
    manifest: dict[str, Any]


async def fetch_app_source(
    *,
    repo_url: str,
    ref: str,
    path: str | None = None,
    credential: Mapping[str, str] | None = None,
) -> AppSource:
    """Clone `repo_url` at `ref`, and return the App's tree, commit and manifest.

    The clone is shallow and single-branch, and the checkout is deleted before
    this returns whatever happens — a build context is tenant code, and leaving
    it on the API box afterwards would be both a disk leak and a place for the
    next request to find someone else's source.
    """
    if not repo_url.startswith("https://") and not _allow_local_urls():
        raise GitSyncError("an App's repository URL must be https://")
    if url_carries_userinfo(repo_url):
        raise GitSyncError(
            "this repository URL carries a credential in the URL itself — bind a "
            "stored credential instead. A URL like that puts the secret in git's "
            "command line, which is world-readable"
        )
    if credential is not None and not credential_host_allowed(
        repo_url, Settings().skill_credential_hosts_effective()
    ):
        raise GitSyncError(
            "this repository's host is not on the list of hosts allowed to receive "
            "a stored credential — sync it without one, or ask an operator to add "
            "the host"
        )

    clone_dir = Path(tempfile.mkdtemp(prefix="tamtree-app-git-"))
    try:
        await _clone(repo_url, ref, clone_dir, credential=credential)
        commit = await _head_sha(clone_dir)
        root = (clone_dir / path).resolve() if path else clone_dir.resolve()
        if not root.is_relative_to(clone_dir.resolve()):
            raise GitSyncError(f"the App's path must stay inside the repository: {path!r}")
        if not root.is_dir():
            raise GitSyncError(f"the repository has no directory {path!r} at {ref}")
        files = await asyncio.to_thread(_collect, root)
        return AppSource(files=files, commit=commit, manifest=_manifest(files, ref=ref))
    finally:
        await asyncio.to_thread(shutil.rmtree, clone_dir, ignore_errors=True)


def _manifest(files: Mapping[str, bytes], *, ref: str) -> dict[str, Any]:
    for name in MANIFEST_NAMES:
        raw = files.get(name)
        if raw is None:
            continue
        try:
            loaded = yaml.safe_load(raw.decode())
        except (UnicodeDecodeError, yaml.YAMLError) as error:
            raise GitSyncError(f"{name} is not valid YAML: {error}") from error
        if not isinstance(loaded, dict):
            raise GitSyncError(f"{name} must be a mapping of manifest keys")
        return loaded
    raise GitSyncError(
        f"no {MANIFEST_NAMES[0]} at the App's path in {ref} — that file is what "
        "declares the entrypoints, the language and the packages"
    )


def _collect(root: Path) -> dict[str, bytes]:
    """The tree under `root`, as repo-relative path → bytes.

    Symlinks are skipped rather than followed: a link out of the checkout is how
    a repository asks a builder to package `/etc/…`, and there is no legitimate
    App that needs one to be resolved here.
    """
    files: dict[str, bytes] = {}
    total = 0
    for current, dirs, names in os.walk(root):
        dirs[:] = sorted(
            d for d in dirs if d not in _SKIP_DIRS and not Path(current, d).is_symlink()
        )
        for name in sorted(names):
            full = Path(current, name)
            if full.is_symlink():
                continue
            relative = full.relative_to(root).as_posix()
            size = full.stat().st_size
            if size > MAX_CONTEXT_FILE_BYTES:
                raise GitSyncError(
                    f"{relative} is larger than {MAX_CONTEXT_FILE_BYTES} bytes — an App is "
                    "code, not a data set"
                )
            total += size
            if total > MAX_CONTEXT_BYTES:
                raise GitSyncError(
                    f"this tree is larger than {MAX_CONTEXT_BYTES} bytes — narrow the App's "
                    "path to the directory its code is in"
                )
            if len(files) >= MAX_CONTEXT_FILES:
                raise GitSyncError(
                    f"this tree has more than {MAX_CONTEXT_FILES} files — narrow the App's "
                    "path to the directory its code is in"
                )
            files[relative] = full.read_bytes()
    if not files:
        raise GitSyncError("there are no files at the App's path")
    return files


async def _clone(
    url: str, ref: str, dest: Path, *, credential: Mapping[str, str] | None = None
) -> None:
    # A non-https URL only gets this far under the dev local-URL flag.
    argv = ["git", *clone_config_args(allow_local=not url.startswith("https://")), "clone"]
    argv += ["--depth", "1", "--single-branch", "--no-tags", "--quiet"]
    if ref:
        argv += ["--branch", ref]
    argv += ["--", url, str(dest)]
    env = os.environ | {
        # Nothing to prompt for — the credential is supplied — so a 401 must
        # fail rather than hang a request holding a database transaction open.
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "true",
    }
    try:
        # An admin binds the URL and an editor triggers the clone, from
        # the API process — so where it resolves is checked, not just its scheme.
        await check_clone_host(url, block_private=Settings().egress_block_private_effective())
        if credential is not None:
            await require_git_config_env_support()
        env |= git_auth_env(url, credential, environ=os.environ)
    except GitAuthError as error:
        raise GitSyncError(str(error)) from error
    try:
        process = await asyncio.create_subprocess_exec(
            *argv,
            env=env,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as error:
        raise GitSyncError("git is not installed on this instance") from error
    try:
        _, stderr = await asyncio.wait_for(process.communicate(), timeout=CLONE_TIMEOUT_S)
    except TimeoutError as error:
        process.kill()
        await process.wait()
        raise GitSyncError(
            f"cloning the repository timed out after {CLONE_TIMEOUT_S:.0f}s"
        ) from error
    if process.returncode != 0:
        # git's stderr can echo the URL it authenticated against, so the ref is
        # the only detail passed on. Whether the ref is wrong or the credential
        # is, the fix starts in the same place.
        raise GitSyncError(
            f"could not clone the repository at {ref!r} — check the ref, and the "
            "credential if it is private"
        )
    _ = stderr


async def _head_sha(clone_dir: Path) -> str:
    process = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(clone_dir),
        "rev-parse",
        "HEAD",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    stdout, _ = await process.communicate()
    if process.returncode != 0:
        raise GitSyncError("the clone has no commit to publish")
    return stdout.decode().strip()
