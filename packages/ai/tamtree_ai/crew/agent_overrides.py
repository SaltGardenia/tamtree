"""A crew's override record, read as ids (lead agent authoring).

A crew that changes an agent keeps those changes in an override record: the
lead's `overrides` param, or the override keys on a member entry. The harness
reads the record over the agent's *resolved* content (`_apply_lead_overrides`,
`_inherit_from`, `_resolve_member_*` in `harness.py`). Two server features need
the same record read as *ids* instead:

- **Save as new agent** (`POST /api/agents/{id}/derive`) folds the record into
  the base agent's active version and writes the result as a new agent.
  `merge_override_ids` does that, by the harness's four rules:

  - a present key wins, even a blank one;
  - a non-empty `tool_ids` replaces the tools (`tools: []` alone is "none");
  - a non-empty `persona_id` replaces the persona;
  - `policy_ids` only add.

  `test_agent_overrides.py` builds a crew through the harness from (base +
  record) and from (derived agent, no record) and checks they match. That
  test is what keeps this function and the harness in step; if it can't be
  kept passing, merge ids in the harness instead of keeping two copies.

- **"Used by"** (`GET /api/agents/{id}/usage`) says which sections each crew
  changes. `overridden_sections` answers that, from `OVERRIDE_SECTIONS`.
  The editor reads the same grouping from
  `packages/frontend/src/editor/params/override-sections.json`; a server test
  compares the two.

No database here and no langchain: the server imports this from the API
role, which must stay light (memory-optimization).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "OVERRIDE_ID_KEYS",
    "OVERRIDE_SECTIONS",
    "AgentVersionIds",
    "OverrideNotSavable",
    "merge_override_ids",
    "overridden_sections",
]

#: Each section of the agent cards and the record keys that belong to it, in
#: the order the editor shows them. Keep in step with
#: `packages/frontend/src/editor/params/override-sections.json` (a test compares).
OVERRIDE_SECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("instructions", ("instructions",)),
    ("model", ("model_profile", "model_tier")),
    ("persona", ("persona", "persona_id")),
    ("policies", ("policies", "policy_ids")),
    ("skills", ("skills",)),
    ("tools", ("tools", "tool_ids")),
    ("builtin_tools", ("builtin_tools",)),
)

#: Keys that change nothing when empty: the harness only acts on a non-empty
#: `tool_ids`, `persona_id` or `policy_ids`. Every other key counts as soon as
#: it is present, a blank included.
OVERRIDE_ID_KEYS: frozenset[str] = frozenset({"tool_ids", "persona_id", "policy_ids"})


class OverrideNotSavable(ValueError):
    """The record holds something an agent version has no field for: inline
    persona or policy text, or inline tool specs or skill content from before
    the agent reference. The crew can keep running it; it can't be saved."""


@dataclass(frozen=True)
class AgentVersionIds:
    """The id-level fields of one agent version that a crew record can change.

    `model_profile` is the caller's own key for the profile. The server passes
    a profile **id**, so it must translate the record's `model_profile` (a
    profile *name*, the key the harness reads) before calling
    `merge_override_ids`.

    `tool_allow_autonomous` holds the tools whose approval gate is off for this
    agent. Memory, sub-agents and knowledge are not here: a crew record
    can't change them, so derive copies them from the base as they are."""

    instructions: str
    model_profile: str | None = None
    model_tier: str | None = None
    persona_id: str | None = None
    policy_ids: tuple[str, ...] = ()
    skill_version_ids: tuple[str, ...] = ()
    tool_ids: tuple[str, ...] = ()
    tool_allow_autonomous: frozenset[str] = frozenset()
    builtin_tools: tuple[Mapping[str, Any], ...] = field(default_factory=tuple)


def _present(record: Mapping[str, Any], key: str) -> bool:
    if key not in record:
        return False
    if key in OVERRIDE_ID_KEYS:
        return bool(record[key])
    return True


def overridden_sections(record: Mapping[str, Any]) -> list[str]:
    """The sections a crew record changes, in `OVERRIDE_SECTIONS` order.

    A section counts when any of its keys is present, as the editor's
    `facetIsOwn` reads it: presence for content keys (a blank instruction is
    an override), non-empty for the id keys."""
    return [
        section for section, keys in OVERRIDE_SECTIONS if any(_present(record, key) for key in keys)
    ]


def _str_or_none(value: object) -> str | None:
    return str(value) if value else None


def _str_ids(value: object, *, what: str) -> tuple[str, ...]:
    """A list of ids, refusing anything that isn't one (inline content)."""
    if value is None:
        return ()
    if not isinstance(value, (list, tuple)):
        raise OverrideNotSavable(f"{what} is not a list")
    ids: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise OverrideNotSavable(f"{what} holds inline content, not ids")
        if item not in ids:
            ids.append(item)
    return tuple(ids)


def merge_override_ids(base: AgentVersionIds, record: Mapping[str, Any]) -> AgentVersionIds:
    """`base` with a crew's override `record` applied, by the harness's rules.

    Keys outside the override set (`name`, `agent_id`, the editor's
    `override_base_versions` stamp, …) are ignored. Raises
    `OverrideNotSavable` when the record holds inline content."""
    instructions = (
        str(record.get("instructions") or "") if "instructions" in record else base.instructions
    )
    model_profile = (
        _str_or_none(record.get("model_profile"))
        if "model_profile" in record
        else base.model_profile
    )
    model_tier = (
        _str_or_none(record.get("model_tier")) if "model_tier" in record else base.model_tier
    )

    # Persona: `persona_id` wins when set; the content key on its own is only
    # savable as "no persona".
    persona_id = base.persona_id
    if record.get("persona_id"):
        persona_id = str(record["persona_id"])
    elif "persona" in record:
        if record.get("persona"):
            raise OverrideNotSavable("the persona is inline text, not a saved persona")
        persona_id = None

    # Policies only add. Inline policy text has no id to add.
    if record.get("policies"):
        raise OverrideNotSavable("the policies are inline text, not saved policies")
    added = _str_ids(record.get("policy_ids"), what="policy_ids")
    policy_ids = tuple(dict.fromkeys((*base.policy_ids, *added)))

    skill_version_ids = (
        _str_ids(record.get("skills"), what="skills")
        if "skills" in record
        else base.skill_version_ids
    )

    # Tools: a non-empty `tool_ids` replaces them; otherwise an explicit
    # `tools` (only `[]` is savable) means none. Tools resolved by id carry no
    # approval opt-out (`_TOOLS_BY_ID_SQL` has no `allow_autonomous`), so a
    # replaced set keeps none either; an inherited set keeps the base's.
    tool_ids = base.tool_ids
    tool_allow_autonomous = base.tool_allow_autonomous
    own_tool_ids = _str_ids(record.get("tool_ids"), what="tool_ids")
    if own_tool_ids:
        tool_ids, tool_allow_autonomous = own_tool_ids, frozenset()
    elif "tools" in record:
        if record.get("tools"):
            raise OverrideNotSavable("the tools are inline specs, not catalog tools")
        tool_ids, tool_allow_autonomous = (), frozenset()

    builtin_tools = base.builtin_tools
    if "builtin_tools" in record:
        raw: Sequence[Any] = record.get("builtin_tools") or []
        builtin_tools = tuple(entry for entry in raw if isinstance(entry, Mapping))

    return AgentVersionIds(
        instructions=instructions,
        model_profile=model_profile,
        model_tier=model_tier,
        persona_id=persona_id,
        policy_ids=policy_ids,
        skill_version_ids=skill_version_ids,
        tool_ids=tool_ids,
        tool_allow_autonomous=tool_allow_autonomous,
        builtin_tools=builtin_tools,
    )
