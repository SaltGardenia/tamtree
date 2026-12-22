"""Draft history: every write to
`flows.draft_definition` also records a `flow_draft_revisions` row, so an
autosave is never the only copy of a draft.

`record_draft_revision` is called by every draft writer **before** its
`UPDATE flows SET draft_definition`, on the same connection, so the revision
and the draft commit or roll back together, and a flow's first recorded write
can still read the draft it is about to replace (the `baseline`).

**Checkpoints.** An editor save updates the newest revision in place when that
revision is an `editor` one by the same author, was updated less than
`CHECKPOINT_WINDOW` ago, and the save removes nothing compared with it.
Otherwise it inserts. "Removes" (`removes_anything`) is a node, connection or
param key present before and absent after, a param list that got shorter, or
a non-empty param value emptied. Checked here rather than in the editor so
every client gets the same rule. The state *before* a removal is therefore
always its own revision, which is what makes an accidental clear recoverable.
Every other source always inserts.

**Retention** (settled 2026-10-23): every revision for `KEEP_ALL`, then the
last revision of each day up to `KEEP_DAILY`. The newest revision of a flow
is never pruned. Pruned on insert, per flow.
"""

import json
from datetime import timedelta
from typing import Any, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import uuid7

DraftSource = Literal[
    "editor", "restore", "rollback", "proposal", "push", "import", "baseline", "api"
]

CHECKPOINT_WINDOW = timedelta(minutes=5)
KEEP_ALL = timedelta(days=30)
KEEP_DAILY = timedelta(days=90)

_DRAFT_HISTORY_COLUMNS = (
    "id, workspace_id, flow_id, definition, source, author_id, summary, restored_from,"
    " created_at, updated_at"
)


# -- comparing definitions ------------------------------------------------------


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _value_removes(before: Any, after: Any) -> bool:
    """Whether `after` drops something `before` held: a key, list entries,
    or a non-empty value emptied. A changed non-empty value is an edit, not
    a removal."""
    if _is_empty(before):
        return False
    if _is_empty(after):
        return True
    if isinstance(before, dict) and isinstance(after, dict):
        return any(key not in after or _value_removes(before[key], after[key]) for key in before)
    if isinstance(before, list) and isinstance(after, list):
        if len(after) < len(before):
            return True
        return any(_value_removes(b, a) for b, a in zip(before, after, strict=False))
    return False


def _nodes(definition: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(node.get("id")): node for node in definition.get("nodes") or []}


def _connections(definition: dict[str, Any]) -> set[tuple[str, str, str, str]]:
    return {
        (
            str(c.get("from_node")),
            str(c.get("from_port", "main")),
            str(c.get("to_node")),
            str(c.get("to_port", "main")),
        )
        for c in definition.get("connections") or []
    }


def _param_removals(before: dict[str, Any], after: dict[str, Any]) -> int:
    """How many of `before`'s params `after` dropped or emptied (in part or whole)."""
    return sum(1 for key, value in before.items() if _value_removes(value, after.get(key)))


def removes_anything(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """The checkpoint rule's split condition: does `after` remove a node, a
    connection, or anything from a surviving node's params?"""
    before_nodes, after_nodes = _nodes(before), _nodes(after)
    if before_nodes.keys() - after_nodes.keys():
        return True
    if _connections(before) - _connections(after):
        return True
    return any(
        _param_removals(node.get("params") or {}, after_nodes[node_id].get("params") or {})
        for node_id, node in before_nodes.items()
    )


def summarize(before: dict[str, Any] | None, after: dict[str, Any]) -> dict[str, Any]:
    """What changed from `before` to `after`, as the Draft history list shows
    it ("Removed 2 fields from *seed*"). Steps are named by node id, which is
    the name the canvas shows. `before` is None for the first revision."""
    if before is None:
        return {"initial": True, "nodes": len(after.get("nodes") or [])}
    before_nodes, after_nodes = _nodes(before), _nodes(after)
    common = before_nodes.keys() & after_nodes.keys()
    params_removed = {
        node_id: count
        for node_id in sorted(common)
        if (
            count := _param_removals(
                before_nodes[node_id].get("params") or {},
                after_nodes[node_id].get("params") or {},
            )
        )
    }
    changed = sorted(
        node_id
        for node_id in common
        if {k: v for k, v in before_nodes[node_id].items() if k != "position"}
        != {k: v for k, v in after_nodes[node_id].items() if k != "position"}
    )
    before_edges, after_edges = _connections(before), _connections(after)
    summary: dict[str, Any] = {
        "nodes_added": sorted(after_nodes.keys() - before_nodes.keys()),
        "nodes_removed": sorted(before_nodes.keys() - after_nodes.keys()),
        "nodes_changed": changed,
        "connections_added": len(after_edges - before_edges),
        "connections_removed": len(before_edges - after_edges),
        "params_removed": params_removed,
    }
    return {key: value for key, value in summary.items() if value}


# -- recording -------------------------------------------------------------------


async def record_draft_revision(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    flow_id: str,
    definition: dict[str, Any],
    source: DraftSource,
    author_id: str | None = None,
    restored_from: str | None = None,
) -> str | None:
    """Record `definition` as the flow's newest draft revision; returns the
    revision id written, or None when the draft is unchanged.

    Call before the writer's `UPDATE flows SET draft_definition` on the same
    connection. Locks the flow row, so concurrent saves of one flow serialise
    their checkpoint decision."""
    # Writers dump with and without `mode="json"`; compare what jsonb stores.
    definition = json.loads(_json(definition))
    current = (
        await conn.execute(
            text("SELECT draft_definition FROM flows WHERE id = :id FOR UPDATE"),
            {"id": flow_id},
        )
    ).first()
    if current is None:  # RLS: a foreign workspace's flow reads as absent
        return None

    recent = (
        await conn.execute(
            text(
                f"SELECT {_DRAFT_HISTORY_COLUMNS},"
                " (updated_at > now() - make_interval(secs => :window)) AS open"
                " FROM flow_draft_revisions WHERE flow_id = :fid ORDER BY id DESC LIMIT 2"
            ),
            {"fid": flow_id, "window": CHECKPOINT_WINDOW.total_seconds()},
        )
    ).all()

    if not recent:
        baseline = current.draft_definition
        if baseline and not _is_empty(baseline.get("nodes")) and baseline != definition:
            await _insert(conn, workspace_id, flow_id, baseline, "baseline", None, None, None)
            recent = (
                await conn.execute(
                    text(
                        f"SELECT {_DRAFT_HISTORY_COLUMNS}, true AS open FROM flow_draft_revisions"
                        " WHERE flow_id = :fid ORDER BY id DESC LIMIT 1"
                    ),
                    {"fid": flow_id},
                )
            ).all()

    newest = recent[0] if recent else None
    if newest is not None and newest.definition == definition:
        return None  # nothing changed (an autosave after ⌘S, a push of the same repo)

    if (
        newest is not None
        and source == "editor"
        and newest.source == "editor"
        and author_id is not None
        and newest.author_id is not None
        and str(newest.author_id) == author_id
        and newest.open
        and not removes_anything(newest.definition, definition)
    ):
        predecessor = recent[1].definition if len(recent) > 1 else None
        await conn.execute(
            text(
                "UPDATE flow_draft_revisions SET definition = CAST(:definition AS jsonb),"
                " summary = CAST(:summary AS jsonb), updated_at = now()"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {
                "id": newest.id,
                "ws": workspace_id,
                "definition": _json(definition),
                "summary": _json(summarize(predecessor, definition)),
            },
        )
        return str(newest.id)

    revision_id = await _insert(
        conn,
        workspace_id,
        flow_id,
        definition,
        source,
        author_id,
        restored_from,
        summarize(newest.definition if newest is not None else None, definition),
    )
    await prune_draft_revisions(conn, workspace_id, flow_id)
    return revision_id


async def _insert(
    conn: AsyncConnection,
    workspace_id: str,
    flow_id: str,
    definition: dict[str, Any],
    source: DraftSource,
    author_id: str | None,
    restored_from: str | None,
    summary: dict[str, Any] | None,
) -> str:
    revision_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO flow_draft_revisions (id, workspace_id, flow_id, definition, source,"
            " author_id, summary, restored_from) VALUES (:id, :ws, :fid,"
            " CAST(:definition AS jsonb), :source, :author, CAST(:summary AS jsonb), :restored)"
        ),
        {
            "id": revision_id,
            "ws": workspace_id,
            "fid": flow_id,
            "definition": _json(definition),
            "source": source,
            "author": author_id,
            "summary": _json(summary if summary is not None else summarize(None, definition)),
            "restored": restored_from,
        },
    )
    return revision_id


async def prune_draft_revisions(conn: AsyncConnection, workspace_id: str, flow_id: str) -> int:
    """Apply retention to one flow; returns how many revisions went.

    Older than `KEEP_DAILY`: gone. Between `KEEP_ALL` and `KEEP_DAILY`: only
    the last revision of each (UTC) day stays. The newest revision always
    stays, however old."""
    result = await conn.execute(
        text(
            "DELETE FROM flow_draft_revisions d USING ("
            "  SELECT id, created_at,"
            "   row_number() OVER (PARTITION BY date_trunc('day', created_at AT TIME ZONE 'UTC')"
            "                      ORDER BY id DESC) AS day_rank,"
            "   row_number() OVER (ORDER BY id DESC) AS rank"
            "  FROM flow_draft_revisions WHERE flow_id = :fid AND workspace_id = :ws"
            " ) r"
            " WHERE d.id = r.id AND d.workspace_id = :ws AND r.rank > 1 AND ("
            "  r.created_at < now() - make_interval(days => :daily)"
            "  OR (r.created_at < now() - make_interval(days => :all) AND r.day_rank > 1))"
        ),
        {"fid": flow_id, "ws": workspace_id, "daily": KEEP_DAILY.days, "all": KEEP_ALL.days},
    )
    return result.rowcount or 0


def _json(value: Any) -> str:
    return json.dumps(value)


# -- The stale-save backstop ---------------------------------


async def check_draft_base(
    conn: AsyncConnection, flow_id: str, base_revision_id: str | None
) -> None:
    """409 `stale_draft` when `base_revision_id` — the draft revision a writer
    started from — is not the flow's newest. `None` means "I saw no
    revisions". Catches the writers the edit lock can't: a push, an import, an
    API save, or a tab that lost the lock, all record a revision of their own.

    One person's consecutive editor saves update their checkpoint in place
    (same id), so this never fires between a tab and itself. Takes the flow row
    `FOR UPDATE` first, the same lock the write's `record_draft_revision`
    takes, so the check and the write it guards cannot be split."""
    await conn.execute(text("SELECT id FROM flows WHERE id = :id FOR UPDATE"), {"id": flow_id})
    newest = (
        await conn.execute(
            text(
                "SELECT d.id, d.source, d.updated_at, u.display_name"
                " FROM flow_draft_revisions d LEFT JOIN users u ON u.id = d.author_id"
                " WHERE d.flow_id = :fid ORDER BY d.id DESC LIMIT 1"
            ),
            {"fid": flow_id},
        )
    ).first()
    newest_id = str(newest.id) if newest is not None else None
    if newest_id == base_revision_id:
        return
    from tamtree_server.v1.api import ApiError  # v1 imports this module

    raise ApiError(
        409,
        "stale_draft",
        "the draft changed since you opened it — review the change, or overwrite it",
        detail={
            "revision_id": newest_id,
            "source": newest.source if newest is not None else None,
            "changed_by": newest.display_name if newest is not None else None,
            "changed_at": newest.updated_at.isoformat() if newest is not None else None,
        },
    )
