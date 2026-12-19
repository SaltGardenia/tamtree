"""The base a gallery install wrote, kept so an update can be offered
(migration `1796200000`, `templates/updates.py`).

For each flow a gallery install created or updated, the install keeps the
draft as written (`base_definition`), the package's own flow spec
(`base_spec`) and the draft's hash (`base_hash`). A copy is "edited" when its
current draft's hash differs. Hashing happens in SQL on jsonb's canonical text
form, so a draft read back and re-saved unchanged still matches.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

#: SQL for the hash of a jsonb column or expression.
HASH_SQL = "encode(sha256(convert_to(CAST({} AS text), 'UTF8')), 'hex')"


async def record_flow_bases(
    conn: AsyncConnection, install_id: str, gallery: str | None, package: Any
) -> None:
    """Record the base of every flow a gallery install (`gallery`: its slug)
    wrote. Other sources stay origin-only (`0089`), so they offer no update."""
    if gallery is None:
        return
    flow_specs = {flow.metadata.name: flow.spec for flow in package.by_kind("Flow")}
    rows = (
        await conn.execute(
            text(
                "SELECT id, slug FROM template_install_resources WHERE install_id = :install"
                " AND kind = 'Flow' AND disposition IN ('created', 'updated')"
            ),
            {"install": install_id},
        )
    ).all()
    for row in rows:
        await conn.execute(
            text(
                "UPDATE template_install_resources r SET base_definition = f.draft_definition,"
                f" base_hash = {HASH_SQL.format('f.draft_definition')},"
                " base_spec = CAST(:spec AS jsonb)"
                " FROM flows f WHERE r.id = :id AND f.id = r.resource_id"
            ),
            {"id": row.id, "spec": json.dumps(flow_specs.get(str(row.slug), {}))},
        )


def step_changes(
    before: dict[str, Any] | None, after: dict[str, Any] | None
) -> dict[str, list[str]]:
    """What changed between two flow definitions, step by step: added,
    removed and changed steps by name. A step moved on the canvas is not a
    change."""

    def steps(definition: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
        nodes = (definition or {}).get("nodes") or []
        return {
            str(n.get("id")): {k: v for k, v in n.items() if k != "position"}
            for n in nodes
            if isinstance(n, dict)
        }

    def label(node: dict[str, Any], node_id: str) -> str:
        return str(node.get("name") or node_id)

    old, new = steps(before), steps(after)
    return {
        "added": sorted(label(new[i], i) for i in new.keys() - old.keys()),
        "removed": sorted(label(old[i], i) for i in old.keys() - new.keys()),
        "changed": sorted(label(new[i], i) for i in new.keys() & old.keys() if new[i] != old[i]),
    }
