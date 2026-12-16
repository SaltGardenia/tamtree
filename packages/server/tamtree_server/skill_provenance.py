"""Skills v1.1: where a skill came from — `skill_source_refs` writes.

Shared by every path that creates a skill (`skills_api` create/import/update-
import, `template_io`'s template install) so the origin is recorded in one
place and in one shape. Provenance is deliberately *origin*, not last editor:
editing a git-imported skill in the UI does not make it an inline skill, so
`update_skill` never touches these rows.

A missing row reads as `kind='inline'` (migration 0086 does not backfill), so
nothing here is on a critical path — a skill without a ref row works exactly as
it did before, it just cannot offer update alerts.
"""

from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7

__all__ = [
    "CLIENT_SOURCE_KINDS",
    "SOURCE_KINDS",
    "SourceKind",
    "frontmatter_version",
    "redact_repo_url",
    "repo_directory",
    "upsert_source_ref",
]

SourceKind = Literal["inline", "git", "upload", "paste", "template", "generated"]

#: Every value of the `skill_source_kind` enum (migration 0086).
SOURCE_KINDS: tuple[SourceKind, ...] = (
    "inline",
    "git",
    "upload",
    "paste",
    "template",
    "generated",
)

#: The kinds a client may declare on `POST /api/skills`. `git` and `template`
#: are server-set only: they are trust cues ("this came from a repository"), and
#: a client that could forge one could forge the trust.
CLIENT_SOURCE_KINDS: tuple[SourceKind, ...] = ("inline", "upload", "paste", "generated")

# Lenient frontmatter read for keys the strict parser ignores. The strict
# parser (`tamtree_ai.skills.markdown`) stays exactly as it is — it defines what a valid
# SKILL.md *is*, and a `version:` line is not part of that contract; this only
# reads what happens to be there so the UI can show "v2.8.2 upstream".
_FRONTMATTER_VERSION = re.compile(r"^version\s*:\s*(.+?)\s*$", re.IGNORECASE)
_DELIMITER = "---"


def redact_repo_url(url: str) -> str:
    """Strip `token@` userinfo before a URL is stored or shown.

    Mirrors `tamtree_nodes.skills._redact`; duplicated rather than imported
    because the server must not import the nodes package (rule 3) and the
    rule is four lines."""
    parts = urlsplit(url.strip())
    if "@" in parts.netloc:
        parts = parts._replace(netloc=parts.netloc.rpartition("@")[2])
    return urlunsplit(parts)


def frontmatter_version(content_md: str) -> str | None:
    """A `version:` line from the frontmatter block, if the document has one.

    Skills in the wild carry their semver in prose (the humanizer repo puts
    v2.8.2 in its README and ships no git tags), so this is informational only
    — never a comparison key. Update detection keys on the commit SHA."""
    lines = content_md.splitlines()
    if not lines or lines[0].strip() != _DELIMITER:
        return None
    for line in lines[1:]:
        if line.strip() == _DELIMITER:
            break
        match = _FRONTMATTER_VERSION.match(line.strip())
        if match is not None:
            value = match.group(1).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                value = value[1:-1]
            return value.strip() or None
    return None


def repo_directory(config_path: str, document_relative_path: str) -> str:
    """The repo-relative **directory** holding one imported skill file.

    `config_path` is the subdirectory the import was scoped to (the `git`
    source's `path` config, `''` = repo root); `document_relative_path` is the
    file's path *within* that subdirectory, which is the tail of
    `SkillDocument.source_ref`.

    A directory rather than the file path itself, because this value is fed
    back to the source as `path` when checking for updates and the source
    scopes its walk to a directory. `''` means the repository root."""
    tail = document_relative_path.strip().strip("/")
    directory = tail.rpartition("/")[0]
    parts = [part for part in (config_path.strip().strip("/"), directory) if part]
    return "/".join(parts)


def relative_from_source_ref(source_ref: str | None) -> str:
    """The file path out of a `{url}@{ref}:{relative}` source ref."""
    if not source_ref:
        return ""
    return source_ref.rpartition(":")[2]


async def upsert_source_ref(
    conn: AsyncConnection,
    workspace_id: str,
    skill_id: str,
    *,
    kind: SourceKind,
    repo_url: str | None = None,
    repo_ref: str | None = None,
    repo_path: str | None = None,
    source_name: str | None = None,
    credential_id: str | None = None,
    imported_commit_sha: str | None = None,
    imported_frontmatter_version: str | None = None,
    upstream_state: str = "unknown",
    touch_checked_at: bool = False,
) -> None:
    """Record (or refresh) one skill's origin. One row per skill — a re-import
    updates the row in place rather than accumulating history, because
    provenance answers "where is this from *now*", and the version history
    already answers "what changed".

    `source_name` is the frontmatter name upstream calls this skill, kept apart
    from `skills.name` because the latter is editable: renaming a git-imported
    skill locally must not sever its link to the repository.

    `credential_id` binds a private repository's stored credential to the skill
    (migration 0088). It is an **id, never a secret** — the secret stays in the
    envelope-encrypted `credentials` table and is resolved at each fetch. NULL
    means a public repository, which is every path that existed before it."""
    await conn.execute(
        text(
            "INSERT INTO skill_source_refs"
            " (id, workspace_id, skill_id, kind, repo_url, repo_ref, repo_path,"
            "  source_name, credential_id, imported_commit_sha,"
            "  imported_frontmatter_version, upstream_state, last_checked_at)"
            " VALUES (:id, :ws, :skill_id, CAST(:kind AS skill_source_kind), :repo_url,"
            "  :repo_ref, :repo_path, :source_name, CAST(:credential_id AS uuid),"
            "  :commit, :fm_version,"
            "  CAST(:upstream_state AS skill_upstream_state),"
            "  CASE WHEN :touch THEN now() ELSE NULL END)"
            " ON CONFLICT (skill_id) DO UPDATE SET"
            "  kind = EXCLUDED.kind,"
            "  repo_url = EXCLUDED.repo_url,"
            "  repo_ref = EXCLUDED.repo_ref,"
            "  repo_path = EXCLUDED.repo_path,"
            "  source_name = EXCLUDED.source_name,"
            "  credential_id = EXCLUDED.credential_id,"
            "  imported_commit_sha = EXCLUDED.imported_commit_sha,"
            "  imported_frontmatter_version = EXCLUDED.imported_frontmatter_version,"
            "  upstream_state = EXCLUDED.upstream_state,"
            "  last_checked_at = EXCLUDED.last_checked_at,"
            "  updated_at = now()"
        ),
        {
            "id": str(uuid7()),
            "ws": workspace_id,
            "skill_id": skill_id,
            "kind": kind,
            "repo_url": repo_url,
            "repo_ref": repo_ref,
            "repo_path": repo_path,
            "source_name": source_name,
            "credential_id": credential_id or None,
            "commit": imported_commit_sha,
            "fm_version": imported_frontmatter_version,
            "upstream_state": upstream_state,
            "touch": touch_checked_at,
        },
    )
