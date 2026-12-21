"""Pin the agent versions a published flow runs.

A crew's lead, each member's base agent and each pipeline Agent step name an
agent by `agent_id`, and used to resolve its *active* version on every run. An
agent save activates at once, so a published flow changed behaviour without
being published, and "live v3" did not say what ran.

Publish now stamps `agent_version_id` beside every `agent_id` in the version
snapshot — the lead node's params, each `members[]` entry, each Agent step —
and the resolver reads that version when it is there. The rule is the one
pinned data already follows the other way round: the draft never carries pins,
so the draft and the crew's Try it chat follow the agent's latest version, and
the next Publish picks it up.

- `stamp_pins` is pure: a definition dict and the versions to pin, in and out.
- `pin_agent_versions` reads the active versions and stamps them (Publish).
- `strip_agent_pins` is for every path that copies a version into the draft.
- `agent_pins` reads them back, for the editor's drift notice.

A flow version published before this has no pins and keeps following the
active version, exactly as before.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import FlowDefinition

__all__ = [
    "PIN_PARAM",
    "agent_pins",
    "pin_agent_versions",
    "stamp_pins",
    "strip_agent_pins",
]

#: Beside `agent_id`, on a node's params or a member entry.
PIN_PARAM = "agent_version_id"

_MEMBERS = "members"


def _agent_id(holder: dict[str, Any]) -> str | None:
    """A literal agent id, or None. An expression (`{{ … }}`) is not pinned:
    which agent it names is only known per item at run time."""
    value = holder.get("agent_id")
    if not isinstance(value, str) or not value.strip() or "{{" in value:
        return None
    return value.strip()


def _holders(definition: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Every place an `agent_id` can sit, with a stable key: `node` for a
    node's own params, `node#members[i]` for a member entry."""
    found: list[tuple[str, dict[str, Any]]] = []
    for node in definition.get("nodes") or []:
        params = node.get("params")
        if not isinstance(params, dict):
            continue
        node_id = str(node.get("id"))
        if "agent_id" in params:
            found.append((node_id, params))
        members = params.get(_MEMBERS)
        if isinstance(members, list):
            for index, member in enumerate(members):
                if isinstance(member, dict) and "agent_id" in member:
                    found.append((f"{node_id}#members[{index}]", member))
    return found


def agent_pins(definition: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """`{key: (agent_id, version_id)}` for every pinned reference."""
    pins: dict[str, tuple[str, str]] = {}
    for key, holder in _holders(definition):
        agent_id = _agent_id(holder)
        version = holder.get(PIN_PARAM)
        if agent_id and isinstance(version, str) and version:
            pins[key] = (agent_id, version)
    return pins


def stamp_pins(
    definition: dict[str, Any],
    active: dict[str, str],
    *,
    keep: dict[str, tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """A copy of `definition` with `agent_version_id` beside each literal
    `agent_id`.

    `active` maps agent id → its active version id. `keep` (a rollback) wins
    over it for a reference that names the same agent at the same place, so the
    version brought back runs the agent versions it ran before. A reference
    with neither is left unpinned — an agent with no published version fails
    at run time as it always has. Any pin already present is replaced: a draft
    never decides what is pinned."""
    stamped: dict[str, Any] = _copy(definition)
    for key, holder in _holders(stamped):
        holder.pop(PIN_PARAM, None)
        agent_id = _agent_id(holder)
        if agent_id is None:
            continue
        kept = (keep or {}).get(key)
        if kept and kept[0] == agent_id:
            holder[PIN_PARAM] = kept[1]
        elif agent_id in active:
            holder[PIN_PARAM] = active[agent_id]
    return stamped


def strip_agent_pins(definition: FlowDefinition) -> FlowDefinition:
    """The definition without pins — what a draft may hold."""
    raw = definition.model_dump(mode="json", by_alias=True)
    if not any(PIN_PARAM in holder for _, holder in _holders(raw)):
        return definition
    stripped = _copy(raw)
    for _, holder in _holders(stripped):
        holder.pop(PIN_PARAM, None)
    return FlowDefinition.model_validate(stripped)


async def pin_agent_versions(
    conn: AsyncConnection,
    workspace_id: str,
    definition: FlowDefinition,
    *,
    keep_from: FlowDefinition | None = None,
) -> FlowDefinition:
    """`definition` with every literal agent reference pinned to that agent's
    active version now (Publish), or to `keep_from`'s pin for the same
    reference (rollback)."""
    raw = definition.model_dump(mode="json", by_alias=True)
    wanted = sorted({aid for _, h in _holders(raw) if (aid := _agent_id(h)) and _is_uuid(aid)})
    active: dict[str, str] = {}
    if wanted:
        rows = await conn.execute(
            text(
                "SELECT id, active_version_id FROM agents"
                " WHERE workspace_id = :ws AND id = ANY(CAST(:ids AS uuid[]))"
                " AND active_version_id IS NOT NULL"
            ),
            {"ws": workspace_id, "ids": wanted},
        )
        active = {str(row.id): str(row.active_version_id) for row in rows}
    keep = agent_pins(keep_from.model_dump(mode="json", by_alias=True)) if keep_from else None
    return FlowDefinition.model_validate(stamp_pins(raw, active, keep=keep))


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except ValueError:
        return False
    return True


def _copy(value: Any) -> Any:
    """A deep copy of plain JSON data (cheaper and stricter than `deepcopy`)."""
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy(item) for item in value]
    return value
