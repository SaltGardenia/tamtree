"""Shared attachment validators.

Generalizes the `_check_skill_attachments` idiom (v1.py): a referenced id
must exist in the caller's workspace and, where the referent has a readiness
state, be ready (skills `scan_status=clean`, tools `review_status=approved`).
Every check runs inside the caller's workspace-scoped transaction, so RLS
makes a foreign-workspace id invisible — it surfaces as 409 not-found, never
a cross-tenant leak or a 403. `agents_api` validates an Agent's attachment
set through these; `v1._check_skill_attachments` delegates its skill check
here too, so the scan-status rule lives in one place.
"""

import uuid
from collections.abc import Sequence
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.v1.api import ApiError

__all__ = [
    "check_knowledge_base_ids",
    "check_model_collection_slug",
    "check_model_profile_id",
    "check_persona_id",
    "check_policy_ids",
    "check_skill_versions",
    "check_tool_ids",
]


def _validate_uuids(ids: Sequence[str], label: str) -> None:
    for value in ids:
        try:
            uuid.UUID(value)
        except ValueError as error:
            raise ApiError(422, "validation_error", f"invalid {label} id {value!r}") from error


# Put into SQL as an identifier, so only these names type-check.
AttachTable = Literal["knowledge_bases", "policies", "personas", "model_profiles"]


async def _check_exist(
    conn: AsyncConnection, table: AttachTable, ids: Sequence[str], label: str
) -> None:
    """Every id in `ids` must resolve to a row visible in this workspace."""
    if not ids:
        return
    _validate_uuids(ids, label)
    rows = (
        await conn.execute(
            text(f"SELECT id FROM {table} WHERE id = ANY(CAST(:ids AS uuid[]))"),
            {"ids": list(ids)},
        )
    ).all()
    found = {str(row.id) for row in rows}
    for value in ids:
        if value not in found:
            raise ApiError(409, "conflict", f"{label} {value} not found")


async def check_skill_versions(conn: AsyncConnection, ids: Sequence[str]) -> None:
    """Pinned skill versions must exist and be `scan_status=clean` — pending
    blocks attach, quarantined rejects."""
    if not ids:
        return
    _validate_uuids(ids, "skill version")
    rows = (
        await conn.execute(
            text(
                "SELECT v.id, s.name, v.scan_status FROM skill_versions v"
                " JOIN skills s ON s.id = v.skill_id"
                " WHERE v.id = ANY(CAST(:ids AS uuid[]))"
            ),
            {"ids": list(ids)},
        )
    ).all()
    by_id = {str(row.id): row for row in rows}
    for version_id in ids:
        row = by_id.get(version_id)
        if row is None:
            raise ApiError(409, "conflict", f"skill version {version_id} not found")
        if row.scan_status != "clean":
            raise ApiError(
                409,
                "conflict",
                f"skill {row.name!r} is {row.scan_status} and cannot be attached"
                " until it scans clean",
            )


async def check_tool_ids(conn: AsyncConnection, ids: Sequence[str]) -> None:
    """Attached tools must exist and be `review_status=approved`."""
    if not ids:
        return
    _validate_uuids(ids, "tool")
    rows = (
        await conn.execute(
            text("SELECT id, name, review_status FROM tools WHERE id = ANY(CAST(:ids AS uuid[]))"),
            {"ids": list(ids)},
        )
    ).all()
    by_id = {str(row.id): row for row in rows}
    for tool_id in ids:
        row = by_id.get(tool_id)
        if row is None:
            raise ApiError(409, "conflict", f"tool {tool_id} not found")
        if row.review_status != "approved":
            raise ApiError(
                409,
                "conflict",
                f"tool {row.name!r} is {row.review_status} and cannot be attached"
                " until it is approved",
            )


async def check_knowledge_base_ids(conn: AsyncConnection, ids: Sequence[str]) -> None:
    await _check_exist(conn, "knowledge_bases", ids, "knowledge base")
    if not ids:
        return
    # A draft is not finished, and nothing may use it until it is.
    drafts = (
        await conn.execute(
            text(
                "SELECT name FROM knowledge_bases"
                " WHERE id = ANY(CAST(:ids AS uuid[])) AND status = 'draft'"
            ),
            {"ids": list(ids)},
        )
    ).all()
    if drafts:
        raise ApiError(
            409,
            "conflict",
            f"knowledge base {drafts[0].name!r} is a draft and cannot be attached"
            " until its setup is finished",
        )


async def check_policy_ids(conn: AsyncConnection, ids: Sequence[str]) -> None:
    await _check_exist(conn, "policies", ids, "policy")


async def check_persona_id(conn: AsyncConnection, persona_id: str | None) -> None:
    if persona_id:
        await _check_exist(conn, "personas", [persona_id], "persona")


async def check_model_profile_id(conn: AsyncConnection, model_profile_id: str | None) -> None:
    if model_profile_id:
        await _check_exist(conn, "model_profiles", [model_profile_id], "model profile")


async def check_model_collection_slug(conn: AsyncConnection, slug: str | None) -> None:
    """An agent may only name a collection that exists *and* has a member.

    Unlike every other check here the referent is a slug, not a uuid —
    `agent_versions.model_tier` stores the collection's stable identifier so
    that immutable version history keeps resolving after the collection row is
    gone (there is deliberately no FK). Hence 404 rather than the 409 the id
    checks raise: this is "no such collection", not "you attached something
    stale".

    Empty is rejected because an empty collection resolves to nothing and the
    runtime silently falls back to the workspace default — the agent would say
    it routes through this collection and demonstrably would not. Enforce at
    write, degrade at read: the *resolver* keeps that fallback on purpose, so a
    collection emptied later never hard-fails a running workflow.
    """
    if not slug:
        return
    row = (
        await conn.execute(
            text(
                "SELECT c.slug,"
                " (SELECT count(*) FROM model_collection_members m"
                "   WHERE m.collection_id = c.id) AS member_count"
                " FROM model_collections c WHERE c.slug = :slug"
            ),
            {"slug": slug},
        )
    ).first()
    if row is None:
        raise ApiError(404, "unknown_collection", f"no model collection named {slug!r}")
    if not row.member_count:
        raise ApiError(
            422,
            "empty_collection",
            f"the {slug!r} collection has no models in it — add one before routing through it",
        )
