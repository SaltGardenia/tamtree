"""Skills v1.1: has the repository this skill came from moved on?

`git ls-remote` and nothing else. One network call, no clone, no working tree —
cheap enough to run for every git-imported skill on a page load, which is what
makes the throttled check affordable at all.

Repo-level granularity, stated plainly because the UI has to be honest about it:
a moved HEAD means *the repository* changed, not necessarily this skill's file.
The file-level truth costs a clone, so it happens in the preview the user asks
for, not in the background check.

The https-only posture is re-checked here rather than trusted from import time.
The stored URL is data, and data that decides where the server makes a
network call gets checked at the point of use.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from urllib.parse import urlsplit, urlunsplit

from tamtree_kernel.git_auth import (
    GitAuthError,
    auth_failure_message,
    check_clone_host,
    clone_config_args,
    git_auth_env,
    looks_like_auth_failure,
    require_git_config_env_support,
)

from tamtree_server.platform.settings import Settings

__all__ = ["UPSTREAM_CHECK_TTL_HOURS", "UpstreamError", "ls_remote", "redact"]

#: How long a stored check stands before an unforced check re-runs it. Skills
#: are not a fast-moving dependency, and the page-load check would otherwise be
#: one network call per skill per visit.
UPSTREAM_CHECK_TTL_HOURS = 24

_TIMEOUT_S = 30.0


class UpstreamError(RuntimeError):
    """A check that failed for a reason worth showing the user."""


def redact(url: str) -> str:
    parts = urlsplit(url)
    if "@" in parts.netloc:
        parts = parts._replace(netloc=parts.netloc.rpartition("@")[2])
    return urlunsplit(parts)


async def ls_remote(
    url: str,
    ref: str = "",
    *,
    credential: Mapping[str, str] | None = None,
    allow_local_urls: bool = False,
    timeout_s: float = _TIMEOUT_S,
) -> str | None:
    """The commit a repository's HEAD (or a named branch/tag) points at.

    None when the remote answers but names nothing — a ref that no longer
    exists, which the caller reports as "unknown" rather than as an update.

    `credential` is the resolved secret behind a private repository's binding.
    This call never goes through the `SkillSource`, so it has to be authenticated
    on its own — a check-upstream that quietly stayed anonymous is precisely the
    bug that made private-repo skills report "could not reach" forever."""
    url = url.strip()
    if not url:
        raise UpstreamError("this skill has no repository recorded")
    if not url.startswith("https://") and not allow_local_urls:
        raise UpstreamError(f"only https:// repository URLs are allowed, got {redact(url)!r}")

    # `refs/tags/x^{}` has to be asked for by name. `ls-remote` matches every
    # pattern it is given against the ref names it would print, and the peeled
    # line is not among them unless its own pattern is passed — so asking only
    # for `refs/tags/x` gets the tag object and no chance to prefer the commit.
    refs = [f"refs/heads/{ref}", f"refs/tags/{ref}", f"refs/tags/{ref}^{{}}"] if ref else ["HEAD"]
    # In the environment, never argv: `git ls-remote -- <url>` puts every
    # character of its URL in a world-readable command line.
    env = os.environ | {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "true"}
    try:
        # The same network check and transport options as the clone —
        # this is the same editor-supplied URL, fetched from the same side.
        await check_clone_host(url, block_private=Settings().egress_block_private_effective())
        if credential is not None:
            await require_git_config_env_support()
        env |= git_auth_env(url, credential, environ=os.environ)
    except GitAuthError as error:
        raise UpstreamError(str(error)) from error
    try:
        process = await asyncio.create_subprocess_exec(
            "git",
            *clone_config_args(allow_local=allow_local_urls),
            "ls-remote",
            "--",
            url,
            *refs,
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as error:
        raise UpstreamError("git is not installed on this instance") from error
    try:
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout_s)
    except TimeoutError as error:
        process.kill()
        await process.wait()
        raise UpstreamError(f"checking {redact(url)} timed out after {timeout_s:.0f}s") from error
    if process.returncode != 0:
        message = stderr.decode("utf-8", errors="replace")
        detail = message.strip().splitlines()
        if looks_like_auth_failure(message):
            raise UpstreamError(
                auth_failure_message(
                    redact(url), had_credential=credential is not None, stderr=message
                )
                + (f": {detail[-1]}" if detail else "")
            )
        raise UpstreamError(
            f"could not reach {redact(url)}" + (f": {detail[-1]}" if detail else "")
        )
    # An annotated tag resolves to the tag object and `^{}` to the commit it
    # points at. The commit is what an import lands on and what the importer
    # stores, so the peeled line wins wherever both are present — otherwise a
    # skill imported at an annotated tag compares unequal to itself forever and
    # reads "update available" that no import can clear. A branch, `HEAD` and a
    # lightweight tag have no peeled line and fall through to the first answer.
    first: str | None = None
    for line in stdout.decode("utf-8", errors="replace").splitlines():
        sha, _, name = line.partition("\t")
        sha = sha.strip()
        if not sha:
            continue
        if name.strip().endswith("^{}"):
            return sha
        if first is None:
            first = sha
    return first
