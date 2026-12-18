"""SKILL.md format: YAML frontmatter (`name`, `description`)
plus a markdown body — the prompt module composed at slot ④.

The full document (frontmatter included) is what `skill_versions.content_md`
stores; prompt assembly injects only the body. The frontmatter subset is
deliberately tiny — two scalar string fields — so it is parsed with a
strict line parser instead of a YAML dependency; unknown keys are ignored
for forward compatibility (Git-synced SKILL.md files may carry more).
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

__all__ = [
    "NAME_MAX_LENGTH",
    "ParsedSkill",
    "SkillMarkdownError",
    "parse_skill_markdown",
    "skill_bodies",
]

_DELIMITER = "---"
_KEY_VALUE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)\s*:\s*(.*)$")

#: Mirrored by `NAME_MAX_LENGTH` in the frontend's `lib/skillmd.ts`, so a name
#: the server will refuse is caught in the dialog rather than at the round trip.
NAME_MAX_LENGTH = 200


class SkillMarkdownError(ValueError):
    """The document is not a valid SKILL.md."""


class ParsedSkill(BaseModel):
    name: str = Field(min_length=1, max_length=NAME_MAX_LENGTH)
    description: str = ""
    body: str = ""


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_skill_markdown(content_md: str) -> ParsedSkill:
    """Parse one SKILL.md document. Raises `SkillMarkdownError` when the
    frontmatter block is missing/unterminated, or `name` is absent or too long.

    Every bound `ParsedSkill` declares is checked here first, and the callers
    rely on that: they catch `SkillMarkdownError` alone, and a bare pydantic
    `ValidationError` escaping this function is a 500 on the API and an aborted
    walk in the upstream refetch."""
    lines = content_md.splitlines()
    if not lines or lines[0].strip() != _DELIMITER:
        raise SkillMarkdownError(
            "SKILL.md must start with a '---' frontmatter block declaring 'name'"
        )
    fields: dict[str, str] = {}
    body_start: int | None = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == _DELIMITER:
            body_start = index + 1
            break
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _KEY_VALUE.match(line.strip())
        if match is None:
            raise SkillMarkdownError(f"frontmatter line {index + 1} is not a 'key: value' pair")
        fields[match.group(1).lower()] = _unquote(match.group(2))
    if body_start is None:
        raise SkillMarkdownError("frontmatter block is not terminated by '---'")
    name = fields.get("name", "").strip()
    if not name:
        raise SkillMarkdownError("frontmatter must declare a non-empty 'name'")
    if len(name) > NAME_MAX_LENGTH:
        raise SkillMarkdownError(
            f"'name' is {len(name)} characters; the limit is {NAME_MAX_LENGTH}"
        )
    return ParsedSkill(
        name=name,
        description=fields.get("description", "").strip(),
        body="\n".join(lines[body_start:]).strip(),
    )


def skill_bodies(skill_version_ids: list[str], versions: list[dict[str, Any]]) -> list[str]:
    """Slot-④ bodies for the pinned versions, in attachment order —
    shared by the crew harness and the pipeline Agent step, so both ends
    compose the same prompt from the same pins.

    `versions` are the rows a `SkillStore`/`ctx.skill_versions` returned, in
    whatever order the store yielded them. Non-clean content never reaches a
    prompt: the CRUD layer already rejects attaching it (409), so a non-clean
    row here means the scan flipped after pinning — fail loudly instead of
    injecting the content."""
    if not skill_version_ids:
        return []
    by_id = {str(version["id"]): version for version in versions}
    bodies: list[str] = []
    for version_id in skill_version_ids:
        version = by_id.get(version_id)
        if version is None:
            raise ValueError(f"skill version {version_id!r} not found")
        if version.get("scan_status") != "clean":
            name = str(version.get("name") or version_id)
            status = str(version.get("scan_status"))
            raise ValueError(f"skill {name!r} is {status}, not clean — refusing to attach")
        bodies.append(parse_skill_markdown(str(version["content_md"])).body)
    return bodies
