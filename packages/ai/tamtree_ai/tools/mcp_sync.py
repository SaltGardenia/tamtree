"""Sync MCP server tool catalogs into the workspace `tools` table."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.ids import uuid7

from tamtree_ai.tools.mcp_client import list_remote_tools, tool_snapshot

__all__ = ["sync_mcp_server"]


def _snapshots_equal(left: dict[str, Any], right: dict[str, Any]) -> bool:
    """`left` is the stored `approved_snapshot`, `right` a freshly-built one.

    Tolerant of exactly one shape difference: a stored snapshot from before
    annotations existed has no `annotations` key at all. That must compare
    equal to a fresh snapshot whose `annotations` is empty — otherwise adding
    the key flips every already-synced tool to `pending_review` on the next
    sync (a self-inflicted outage across the whole workspace's MCP tools).
    A stored `{}` still mismatches a fresh non-empty `annotations`, same as
    any other genuine content change.
    """
    if "annotations" not in left:
        left = {**left, "annotations": {}}
    return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)


async def sync_mcp_server(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    server_id: str,
    url: str,
    http_client: Any | None = None,
    headers: dict[str, str] | None = None,
    block_private: bool = True,
) -> dict[str, Any]:
    """Pull remote tools, upsert rows, flag drift for re-approval. `headers`
    carries the server's resolved auth (Bearer / API-key) for private servers."""
    remote = await list_remote_tools(
        url, http_client=http_client, headers=headers, block_private=block_private
    )
    created = 0
    updated = 0
    pending = 0

    for remote_tool in remote:
        name = str(remote_tool["name"])
        existing = (
            (
                await conn.execute(
                    text(
                        "SELECT id, approved_snapshot, review_status FROM tools"
                        " WHERE workspace_id = :workspace_id"
                        " AND mcp_server_id = :server_id AND mcp_tool_name = :name"
                    ),
                    {"workspace_id": workspace_id, "server_id": server_id, "name": name},
                )
            )
            .mappings()
            .first()
        )

        snapshot = tool_snapshot(_RemoteToolAdapter(remote_tool))
        review_status = "approved"
        if existing is not None:
            prior = existing["approved_snapshot"]
            if isinstance(prior, str):
                prior = json.loads(prior)
            if isinstance(prior, dict) and not _snapshots_equal(prior, snapshot):
                review_status = "pending_review"
                pending += 1
            await conn.execute(
                text(
                    "UPDATE tools SET name = :name, description = :description,"
                    " input_schema = CAST(:schema AS jsonb), endpoint = :endpoint,"
                    " annotations = CAST(:annotations AS jsonb),"
                    " review_status = CAST(:review AS tool_review_status),"
                    " updated_at = now()"
                    " WHERE id = :id"
                ),
                {
                    "id": str(existing["id"]),
                    "name": name,
                    "description": str(remote_tool.get("description") or ""),
                    "schema": json.dumps(remote_tool.get("inputSchema") or {}),
                    "endpoint": url,
                    "annotations": json.dumps(snapshot["annotations"]),
                    "review": review_status,
                },
            )
            updated += 1
            continue

        tool_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO tools ("
                " id, workspace_id, name, description, kind, mcp_server_id,"
                " mcp_tool_name, side_effecting, endpoint, entrypoint,"
                " input_schema, annotations, approved_snapshot, review_status"
                ") VALUES ("
                " :id, :workspace_id, :name, :description, 'mcp_external', :server_id,"
                " :mcp_tool_name, true, :endpoint, :entrypoint,"
                " CAST(:schema AS jsonb), CAST(:annotations AS jsonb),"
                " CAST(:snapshot AS jsonb), 'approved'"
                ")"
            ),
            {
                "id": tool_id,
                "workspace_id": workspace_id,
                "name": name,
                "description": str(remote_tool.get("description") or ""),
                "server_id": server_id,
                "mcp_tool_name": name,
                "endpoint": url,
                "entrypoint": name,
                "schema": json.dumps(remote_tool.get("inputSchema") or {}),
                "annotations": json.dumps(snapshot["annotations"]),
                "snapshot": json.dumps(snapshot),
            },
        )
        created += 1

    await conn.execute(
        text(
            "UPDATE mcp_servers SET status = 'healthy', last_sync_at = now(),"
            " last_error = NULL, updated_at = now()"
            " WHERE id = :id AND workspace_id = :workspace_id"
        ),
        {"id": server_id, "workspace_id": workspace_id},
    )
    if pending:
        await conn.execute(
            text(
                "UPDATE mcp_servers SET status = 'pending_review', updated_at = now()"
                " WHERE id = :id AND workspace_id = :workspace_id"
            ),
            {"id": server_id, "workspace_id": workspace_id},
        )

    return {"created": created, "updated": updated, "pending_review": pending, "total": len(remote)}


class _RemoteToolAdapter:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.name = payload.get("name")
        self.description = payload.get("description")
        self.inputSchema = payload.get("inputSchema")
        self.annotations = payload.get("annotations")
