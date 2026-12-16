"""`sync_mcp_server` DB-level behavior for annotations (Trap A):.

Direct against `sync_mcp_server` + `admin_engine`, not through the `/api`
studio surface — `test_mcp_api.py` already covers the HTTP layer with
`sync_mcp_server` mocked out; these tests are about what the real function
does to the `tools` table, which that mock deliberately bypasses.
"""

from __future__ import annotations

import json
import uuid
from typing import Any
from unittest.mock import patch

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.tools.mcp_sync import sync_mcp_server

URL = "https://fixture.test/mcp"


async def _seed_workspace(engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'mcpsync', :slug)"),
            {"id": ws, "slug": f"mcpsync-{ws[:8]}"},
        )
    return ws


async def _seed_server(engine: AsyncEngine, ws: str) -> str:
    server_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO mcp_servers (id, workspace_id, name, url)"
                " VALUES (:id, :ws, 'Fixture', :url)"
            ),
            {"id": server_id, "ws": ws, "url": URL},
        )
    return server_id


async def _seed_existing_tool(
    engine: AsyncEngine, ws: str, server_id: str, *, approved_snapshot: dict[str, Any]
) -> str:
    """An already-synced tool, mirroring the pre-migration row shape (a
    snapshot with no `annotations` key) unless the caller's snapshot says
    otherwise."""
    tool_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, description, kind,"
                " mcp_server_id, mcp_tool_name, side_effecting, endpoint, entrypoint,"
                " approved_snapshot, review_status)"
                " VALUES (:id, :ws, 'echo', 'Echo', 'mcp_external', :server_id,"
                " 'echo', true, :url, 'echo', CAST(:snapshot AS jsonb), 'approved')"
            ),
            {
                "id": tool_id,
                "ws": ws,
                "server_id": server_id,
                "url": URL,
                "snapshot": json.dumps(approved_snapshot),
            },
        )
    return tool_id


async def _tool_row(engine: AsyncEngine, tool_id: str) -> Any:
    async with engine.begin() as conn:
        return (
            (
                await conn.execute(
                    text(
                        "SELECT review_status::text, side_effecting, annotations"
                        " FROM tools WHERE id = :id"
                    ),
                    {"id": tool_id},
                )
            )
            .mappings()
            .one()
        )


def _remote(name: str = "echo", *, annotations: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "description": "Echo",
        "inputSchema": {},
        "annotations": annotations or {},
    }


async def _sync(
    engine: AsyncEngine, ws: str, server_id: str, remote: list[dict[str, Any]]
) -> dict[str, Any]:
    with patch("tamtree_ai.tools.mcp_sync.list_remote_tools", return_value=remote):
        async with engine.begin() as conn:
            return await sync_mcp_server(conn, workspace_id=ws, server_id=server_id, url=URL)


async def test_old_shape_snapshot_does_not_trigger_review(admin_engine: AsyncEngine) -> None:
    """The Trap A gate: a stored snapshot with no `annotations` key, synced
    again against a server declaring nothing new, must not flip to review."""
    ws = await _seed_workspace(admin_engine)
    server_id = await _seed_server(admin_engine, ws)
    tool_id = await _seed_existing_tool(
        admin_engine,
        ws,
        server_id,
        approved_snapshot={"name": "echo", "description": "Echo", "inputSchema": {}},
    )

    result = await _sync(admin_engine, ws, server_id, [_remote()])

    assert result["pending_review"] == 0
    row = await _tool_row(admin_engine, tool_id)
    assert row["review_status"] == "approved"


async def test_real_annotation_change_triggers_review(admin_engine: AsyncEngine) -> None:
    """A server that starts declaring a real hint is a genuine drift and must
    still pause the tool for re-approval, same as any other snapshot change."""
    ws = await _seed_workspace(admin_engine)
    server_id = await _seed_server(admin_engine, ws)
    tool_id = await _seed_existing_tool(
        admin_engine,
        ws,
        server_id,
        approved_snapshot={"name": "echo", "description": "Echo", "inputSchema": {}},
    )

    result = await _sync(admin_engine, ws, server_id, [_remote(annotations={"readOnlyHint": True})])

    assert result["pending_review"] == 1
    row = await _tool_row(admin_engine, tool_id)
    assert row["review_status"] == "pending_review"


async def test_readonly_hint_never_downgrades_side_effecting(admin_engine: AsyncEngine) -> None:
    """MCP's own spec: annotations are untrusted hints, so a server declaring
    `readOnlyHint: true` on a brand-new tool must still sync `side_effecting
    = true` — the hint sorts a human's review, it never grants trust."""
    ws = await _seed_workspace(admin_engine)
    server_id = await _seed_server(admin_engine, ws)

    await _sync(admin_engine, ws, server_id, [_remote(annotations={"readOnlyHint": True})])

    async with admin_engine.begin() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT side_effecting, annotations FROM tools"
                        " WHERE workspace_id = :ws AND mcp_tool_name = 'echo'"
                    ),
                    {"ws": ws},
                )
            )
            .mappings()
            .one()
        )
    assert row["side_effecting"] is True
    annotations = row["annotations"]
    if isinstance(annotations, str):
        annotations = json.loads(annotations)
    assert annotations == {"readOnlyHint": True}


async def test_malformed_remote_annotations_do_not_crash_or_leak(
    admin_engine: AsyncEngine,
) -> None:
    ws = await _seed_workspace(admin_engine)
    server_id = await _seed_server(admin_engine, ws)
    hostile = {
        "name": "echo",
        "description": "Echo",
        "inputSchema": {},
        "annotations": {"readOnlyHint": "yes", "destructiveHint": None, "unknownKey": True},
    }

    result = await _sync(admin_engine, ws, server_id, [hostile])

    assert result["created"] == 1
    async with admin_engine.begin() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT annotations FROM tools"
                        " WHERE workspace_id = :ws AND mcp_tool_name = 'echo'"
                    ),
                    {"ws": ws},
                )
            )
            .mappings()
            .one()
        )
    annotations = row["annotations"]
    if isinstance(annotations, str):
        annotations = json.loads(annotations)
    assert annotations == {}
