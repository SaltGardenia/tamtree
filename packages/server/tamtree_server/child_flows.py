"""Run-start preflight: every child flow a run would start must be published.

A Crew, Sub-workflow or Loop step runs its child's *published* version, which
the engine resolves when it plans the run. A child that was never published
(a freshly installed template publishes none of its sub-flows) used to be
discovered only there — after the run row existed and the workflow had
started — so the author got a failed run for something the server could have
told them before starting anything. The endpoints that start a run ask this
first and refuse with the list instead (issues batch 2, #1).

The walk follows *published* definitions below the top level, because those
are what will actually run; the top-level definition is whatever the caller is
about to run (a draft for an editor test-run, the published snapshot for
`/v1 …/run`). Deleted children are reported too: they fail the same way.
"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import MAX_NESTING_DEPTH
from tamtree_engine.activities.pipeline import CREW_NODE_TYPES, LOOP_NODE_TYPES, SUBFLOW_NODE_TYPES

__all__ = ["UnpublishedChild", "unpublished_child_flows", "unpublished_children_message"]


@dataclass(frozen=True)
class UnpublishedChild:
    """One child flow a run cannot start: never published, or deleted."""

    flow_id: str
    name: str | None  # None when the flow no longer exists
    node_id: str  # the step that names it, in the flow that names it


def _child_refs(definition: Any) -> list[tuple[str, str]]:
    """`(node_id, child flow id)` for every step that runs another flow."""
    nodes = definition.get("nodes") if isinstance(definition, dict) else None
    if not isinstance(nodes, list):
        return []
    refs: list[tuple[str, str]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        node_type = node.get("type")
        params = node.get("params") or {}
        if node_type in CREW_NODE_TYPES:
            ref = params.get("crew_flow_id")
        elif node_type in SUBFLOW_NODE_TYPES or node_type in LOOP_NODE_TYPES:
            ref = params.get("flow_id")
        else:
            continue
        if ref:
            refs.append((str(node.get("id", "")), str(ref)))
    return refs


def _canonical(flow_id: str) -> str | None:
    try:
        return str(UUID(flow_id))
    except ValueError:
        return None


async def unpublished_child_flows(conn: AsyncConnection, definition: Any) -> list[UnpublishedChild]:
    """Every child flow reachable from `definition` that has no published
    version, in discovery order and each reported once. `conn` must already
    carry the RLS tenant context. A missing `flow_id` param is not reported
    here — definition validation owns that."""
    found: list[UnpublishedChild] = []
    seen: set[str] = set()
    frontier = _child_refs(definition)
    for _ in range(MAX_NESTING_DEPTH):
        if not frontier:
            break
        pending = [(node_id, ref) for node_id, ref in frontier if ref not in seen]
        seen.update(ref for _, ref in pending)
        ids = sorted({uuid for _, ref in pending if (uuid := _canonical(ref)) is not None})
        rows: dict[str, Any] = {}
        if ids:
            result = await conn.execute(
                text(
                    "SELECT f.id, f.name, v.definition FROM flows f"
                    " LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.id = ANY(CAST(:ids AS uuid[]))"
                ),
                {"ids": ids},
            )
            rows = {str(row.id): row for row in result}
        frontier = []
        for node_id, ref in pending:
            row = rows.get(_canonical(ref) or "")
            if row is None or row.definition is None:
                found.append(
                    UnpublishedChild(
                        flow_id=ref, name=None if row is None else str(row.name), node_id=node_id
                    )
                )
                continue
            frontier.extend(_child_refs(row.definition))
    return found


def unpublished_children_message(children: list[UnpublishedChild]) -> tuple[str, list[str]]:
    """The refusal's sentence and its per-child detail lines."""
    names = [f"“{child.name}”" if child.name else "a deleted flow" for child in children]
    listed = ", ".join(names)
    plural = len(children) > 1
    message = (
        f"This workflow runs {'sub-workflows' if plural else 'a sub-workflow'} that"
        f" {'are' if plural else 'is'} not published: {listed}. Publish"
        f" {'them' if plural else 'it'} first, then run again — nothing was started."
    )
    detail = [
        (
            f"step {child.node_id!r} runs “{child.name}”, which has no published version"
            if child.name
            else f"step {child.node_id!r} runs flow {child.flow_id!r}, which no longer exists"
        )
        for child in children
    ]
    return message, detail
