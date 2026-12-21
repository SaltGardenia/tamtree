"""Model collections (`/api/model-collections`) — phase C of.

A collection is a named, ordered list of model profiles. Its `slug` is the
stable identifier every other surface stores — `agent_versions.model_tier` and
opaque flow-JSON params both hold it — so the slug is generated once at create
and never changes; `name` is the editable label.

**Order is the whole contract.** `position` is both the cascade order and the
default: position 0 *is* the collection's default model. There is no
second "is_default" column to drift out of sync, and `PUT /{id}/members` — a
delete-and-reinsert of the whole ordered list in one transaction — is the only
write that sets it. "Make default" in the UI is "move to position 0".

Two collections are **builtin** (`composer`, `embedding`): predefined, not
deletable, and addressed by kind rather than by slug so the resolver can ask
for them without the workspace having named anything. They are ensured lazily
(`_ensure_builtins`) rather than seeded at workspace creation, because there
are three workspace-creation sites today and a fourth will be added eventually;
one lazy choke point cannot be forgotten. The resolver treats an absent builtin
as an empty collection, so a workspace that never opens this page still runs.

Membership is constrained to the collection's modality (422
`modality_mismatch`). Without that a chat profile lands in the Embedding
collection and reproduces the exact bug this feature exists to fix.

This module deliberately imports nothing from `models_api` — that module pulls
in `tamtree_ai` and is registered conditionally in `app.py`; collections must
mount unconditionally, so the modality tuple is repeated here.
"""

import re
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["model_collections_router"]

model_collections_router = APIRouter(
    prefix="/api/model-collections", dependencies=[Depends(require_workspace)]
)

#: What a collection is for. Mirrors `models_api.MODALITIES` and migration
#: 0076's CHECK; kept as a literal rather than imported (see module docstring).
MODALITIES = ("chat", "embedding", "rerank")
_MODALITY_PATTERN = f"^({'|'.join(MODALITIES)})$"

#: The predefined collections, in list order, with the copy a fresh workspace
#: sees. `builtin` and `slug` are the same string on purpose: the resolver asks
#: by kind, every stored reference asks by slug, and one row answers both.
BUILTINS: tuple[tuple[str, str, str, str], ...] = (
    ("composer", "Composer", "The model the workflow composer thinks with.", "chat"),
    (
        "embedding",
        "Embedding",
        "The model that turns text into vectors for knowledge search and memory recall.",
        "embedding",
    ),
)

#: Slugs no collection may hold. `composer`/`embedding` belong to the
#: builtins; the rest are literal Select values in the pickers — a collection
#: slugged `default` would collide with `ModelPickerControl`'s sentinel and be
#: unselectable. `fast`/`balanced`/`deep` are **not** reserved: the migration
#: created them as ordinary collections holding exactly those slugs.
RESERVED_SLUGS = frozenset({"composer", "embedding", "default", "none", "new", "__none__"})

_SLUG_MAX = 64
_NON_SLUG = re.compile(r"[^a-z0-9]+")


def _check_uuid(value: str, what: str) -> None:
    try:
        uuid.UUID(value)
    except ValueError as error:
        raise ApiError(422, "validation_error", f"invalid {what}") from error


# -- schemas ------------------------------------------------------------------


class ModelCollectionMemberOut(BaseModel):
    """A member, flattened with the profile fields the picker rows show.
    `position` 0 is the collection's default."""

    profile_id: str
    name: str
    provider: str
    model: str
    modality: str
    position: int


class ModelCollectionOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str
    #: `composer` | `embedding` for the two predefined collections, else None.
    #: Non-None means the row and its slug are permanent.
    builtin: str | None
    modality: str
    members: list[ModelCollectionMemberOut]
    #: Agents whose **active** version names this collection. Flow steps that
    #: reference it cannot be counted — a flow definition is opaque JSON — so
    #: the delete-confirm copy says so rather than implying this is the total.
    used_by_agents: int
    created_at: datetime
    updated_at: datetime


class ModelCollectionPage(BaseModel):
    items: list[ModelCollectionOut]


class ModelCollectionCreate(BaseModel):
    """No `slug`: it is derived from `name` and then frozen."""

    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    modality: str = Field(default="chat", pattern=_MODALITY_PATTERN)


class ModelCollectionUpdate(BaseModel):
    """`slug` and `modality` are absent by design: stored references key
    off the slug, and a modality flip would strand every existing member."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)


class ModelCollectionMembersIn(BaseModel):
    """The whole ordered list, not a delta — index *is* `position`."""

    profile_ids: list[str]


# -- reads --------------------------------------------------------------------

_COLLECTION_SELECT = (
    "SELECT c.id, c.slug, c.name, c.description, c.builtin, c.modality,"
    " c.created_at, c.updated_at,"
    " (SELECT count(*) FROM agents a"
    "   JOIN agent_versions v ON v.id = a.active_version_id"
    "  WHERE a.workspace_id = c.workspace_id AND v.model_tier = c.slug) AS used_by_agents"
    " FROM model_collections c"
)

_MEMBER_SELECT = (
    "SELECT m.collection_id, m.profile_id, m.position,"
    " p.name, p.provider, p.model, p.modality"
    " FROM model_collection_members m"
    " JOIN model_profiles p ON p.id = m.profile_id"
    " WHERE m.collection_id = ANY(CAST(:ids AS uuid[]))"
    " ORDER BY m.position"
)


async def _members_by_collection(
    conn: AsyncConnection, collection_ids: list[str]
) -> dict[str, list[ModelCollectionMemberOut]]:
    """Members for many collections in one round trip, so the list endpoint
    does not fan out N+1 queries across a workspace's collections."""
    if not collection_ids:
        return {}
    rows = (await conn.execute(text(_MEMBER_SELECT), {"ids": collection_ids})).all()
    grouped: dict[str, list[ModelCollectionMemberOut]] = {}
    for row in rows:
        grouped.setdefault(str(row.collection_id), []).append(
            ModelCollectionMemberOut(
                profile_id=str(row.profile_id),
                name=str(row.name),
                provider=str(row.provider),
                model=str(row.model),
                modality=str(row.modality or "chat"),
                position=int(row.position),
            )
        )
    return grouped


def _collection_out(row: Any, members: list[ModelCollectionMemberOut]) -> ModelCollectionOut:
    return ModelCollectionOut(
        id=str(row.id),
        slug=str(row.slug),
        name=str(row.name),
        description=str(row.description or ""),
        builtin=str(row.builtin) if row.builtin else None,
        modality=str(row.modality or "chat"),
        members=members,
        used_by_agents=int(row.used_by_agents or 0),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


async def _fetch_one(
    conn: AsyncConnection, workspace_id: str, collection_id: str
) -> ModelCollectionOut:
    _check_uuid(collection_id, "collection id")
    row = (
        await conn.execute(
            text(f"{_COLLECTION_SELECT} WHERE c.id = :id AND c.workspace_id = :ws"),
            {"id": collection_id, "ws": workspace_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"model collection {collection_id} not found")
    members = await _members_by_collection(conn, [str(row.id)])
    return _collection_out(row, members.get(str(row.id), []))


# -- builtins + slugs ---------------------------------------------------------


async def _ensure_builtins(conn: AsyncConnection, workspace_id: str) -> None:
    """Create the predefined collections for this workspace if they are absent.

    Idempotent and race-safe. The conflict target is `(workspace_id, slug)`
    rather than the partial `(workspace_id, builtin)` index because it is the
    stricter of the two: a builtin row always carries its kind *as* its slug,
    so slug conflict catches both the "already seeded" case and the (currently
    impossible, since these slugs are reserved) case of an ordinary collection
    squatting on the name.
    """
    for builtin, name, description, modality in BUILTINS:
        await conn.execute(
            text(
                "INSERT INTO model_collections"
                " (workspace_id, slug, name, description, builtin, modality)"
                " VALUES (:ws, :slug, :name, :description, :builtin, :modality)"
                " ON CONFLICT (workspace_id, slug) DO NOTHING"
            ),
            {
                "ws": workspace_id,
                "slug": builtin,
                "name": name,
                "description": description,
                "builtin": builtin,
                "modality": modality,
            },
        )


def _slugify(name: str) -> str:
    """`name` → the slug shape the table's CHECK accepts: lowercase, alnum runs
    joined by `-`, trimmed, capped.

    The CHECK is `^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$` — it needs a first *and* a
    last character, so a one-character result is not merely ugly, it fails the
    constraint. A name of "A" keeps its letter and gains a suffix rather than
    being flattened to a generic slug, so two such names stay distinguishable.
    A name with nothing slug-able in it at all (pure punctuation, or a
    non-Latin script) has nothing to keep, and falls back whole.
    """
    slug = _NON_SLUG.sub("-", name.strip().lower()).strip("-")[:_SLUG_MAX].strip("-")
    if not slug:
        return "collection"
    return slug if len(slug) > 1 else f"{slug}-collection"


async def _unique_slug(conn: AsyncConnection, workspace_id: str, name: str) -> str:
    """A free slug for `name`, suffixing `-2`, `-3`, … past anything taken.

    A reserved slug counts as taken rather than as a validation error: the user
    named the collection, not the slug, and refusing the name "Default" with a
    422 about an identifier they never typed is a puzzle, not a message. The
    invariant protects — no collection *holds* a reserved slug — is kept
    either way.
    """
    base = _slugify(name)
    taken = {
        str(row.slug)
        for row in (
            await conn.execute(
                text("SELECT slug FROM model_collections WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).all()
    } | RESERVED_SLUGS
    if base not in taken:
        return base
    # Truncate the stem so stem + suffix still fits the CHECK's 64 chars.
    for suffix in range(2, 1000):
        tail = f"-{suffix}"
        candidate = f"{base[: _SLUG_MAX - len(tail)].rstrip('-')}{tail}"
        if candidate not in taken:
            return candidate
    raise ApiError(409, "conflict", "could not derive a free slug — rename the collection")


# -- routes -------------------------------------------------------------------


@model_collections_router.get("")
async def list_collections(ctx: WorkspaceDep, deps: DepsDep) -> ModelCollectionPage:
    """Every collection with its members inlined in `position` order.

    Builtins are ensured here as well as on writes: this is the first call the
    Model collections page makes, so a workspace created after the backfill
    migration sees Composer and Embedding the moment it looks, without a write.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        await _ensure_builtins(conn, ctx.workspace_id)
        rows = (
            await conn.execute(
                text(
                    f"{_COLLECTION_SELECT} WHERE c.workspace_id = :ws"
                    " ORDER BY c.builtin NULLS LAST, c.name"
                ),
                {"ws": ctx.workspace_id},
            )
        ).all()
        members = await _members_by_collection(conn, [str(row.id) for row in rows])
    return ModelCollectionPage(
        items=[_collection_out(row, members.get(str(row.id), [])) for row in rows]
    )


@model_collections_router.post("", status_code=201)
async def create_collection(
    body: ModelCollectionCreate, ctx: WorkspaceDep, deps: DepsDep
) -> ModelCollectionOut:
    """Create an ordinary (deletable) collection. It starts empty, and an empty
    collection cannot be selected anywhere until it has a member."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _ensure_builtins(conn, ctx.workspace_id)
        slug = await _unique_slug(conn, ctx.workspace_id, body.name)
        row = (
            await conn.execute(
                text(
                    "INSERT INTO model_collections"
                    " (workspace_id, slug, name, description, modality)"
                    " VALUES (:ws, :slug, :name, :description, :modality)"
                    " RETURNING id"
                ),
                {
                    "ws": ctx.workspace_id,
                    "slug": slug,
                    "name": body.name,
                    "description": body.description,
                    "modality": body.modality,
                },
            )
        ).first()
        assert row is not None
        return await _fetch_one(conn, ctx.workspace_id, str(row.id))


@model_collections_router.patch("/{collection_id}")
async def update_collection(
    collection_id: str, body: ModelCollectionUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> ModelCollectionOut:
    """Label edits only. Builtins are renameable — what makes them builtin is
    that they cannot be deleted and their slug is spoken for, not that their
    wording is frozen."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _ensure_builtins(conn, ctx.workspace_id)
        await _fetch_one(conn, ctx.workspace_id, collection_id)
        await conn.execute(
            text(
                "UPDATE model_collections SET"
                " name = COALESCE(:name, name),"
                " description = COALESCE(:description, description),"
                " updated_at = now()"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {
                "name": body.name,
                "description": body.description,
                "id": collection_id,
                "ws": ctx.workspace_id,
            },
        )
        return await _fetch_one(conn, ctx.workspace_id, collection_id)


@model_collections_router.delete("/{collection_id}", status_code=204)
async def delete_collection(
    collection_id: str, ctx: WorkspaceDep, deps: DepsDep, force: bool = False
) -> Response:
    """Delete an ordinary collection. Members cascade.

    Refuses while an agent's active version names it, listing which — and
    `?force=true` overrides, because the runtime already tolerates an
    unresolvable slug by falling back to the workspace default, so this is a
    warning about configuration the user may well intend to abandon, not a
    corruption risk. Builtins refuse unconditionally: `force` cannot delete
    what the resolver addresses by kind.
    """
    async with _tx(deps, ctx.workspace_id) as conn:
        collection = await _fetch_one(conn, ctx.workspace_id, collection_id)
        if collection.builtin is not None:
            raise ApiError(
                409,
                "builtin_collection",
                f"{collection.name} is a predefined collection and cannot be deleted."
                " Empty it instead if you do not want it used.",
            )
        if not force:
            in_use = (
                await conn.execute(
                    text(
                        "SELECT a.name FROM agents a"
                        " JOIN agent_versions v ON v.id = a.active_version_id"
                        " WHERE a.workspace_id = :ws AND v.model_tier = :slug"
                        " ORDER BY a.name"
                    ),
                    {"ws": ctx.workspace_id, "slug": collection.slug},
                )
            ).all()
            if in_use:
                names = ", ".join(str(row.name) for row in in_use)
                raise ApiError(
                    409,
                    "collection_in_use",
                    f"{collection.name} is used by {names}."
                    " Workflow steps may reference it too — those cannot be counted."
                    " Deleting it makes them fall back to the workspace default.",
                )
        await conn.execute(
            text("DELETE FROM model_collections WHERE id = :id AND workspace_id = :ws"),
            {"id": collection_id, "ws": ctx.workspace_id},
        )
    return Response(status_code=204)


@model_collections_router.put("/{collection_id}/members")
async def set_members(
    collection_id: str, body: ModelCollectionMembersIn, ctx: WorkspaceDep, deps: DepsDep
) -> ModelCollectionOut:
    """Replace the collection's ordered membership. Index is `position`, so
    element 0 becomes the default — "Make default" and "Move up" are the same
    write, which is why there is no separate endpoint for either.

    Every profile must belong to the workspace and match the collection's
    modality. Positions stay dense by construction: the whole list is deleted
    and reinserted in one transaction, so no reader has to defend against a
    hole where position 0 should be.
    """
    for profile_id in body.profile_ids:
        _check_uuid(profile_id, "profile id")
    # dict.fromkeys keeps first-seen order while collapsing a repeat — the
    # membership PK is (collection_id, profile_id), so one profile cannot hold
    # two positions, and silently deduping beats a 422 the UI can't act on.
    profile_ids = list(dict.fromkeys(body.profile_ids))

    async with _tx(deps, ctx.workspace_id) as conn:
        await _ensure_builtins(conn, ctx.workspace_id)
        collection = await _fetch_one(conn, ctx.workspace_id, collection_id)
        if profile_ids:
            found = {
                str(row.id): str(row.modality or "chat")
                for row in (
                    await conn.execute(
                        text(
                            "SELECT id, modality FROM model_profiles"
                            " WHERE workspace_id = :ws AND id = ANY(CAST(:ids AS uuid[]))"
                        ),
                        {"ws": ctx.workspace_id, "ids": profile_ids},
                    )
                ).all()
            }
            missing = [pid for pid in profile_ids if pid not in found]
            if missing:
                raise ApiError(
                    422, "unknown_profile", f"no such model profile(s): {', '.join(missing)}"
                )
            mismatched = [pid for pid in profile_ids if found[pid] != collection.modality]
            if mismatched:
                raise ApiError(
                    422,
                    "modality_mismatch",
                    f"{collection.name} holds {collection.modality} models —"
                    f" {len(mismatched)} of the models selected are not {collection.modality}.",
                )
        await conn.execute(
            text(
                "DELETE FROM model_collection_members"
                " WHERE collection_id = :cid AND workspace_id = :ws"
            ),
            {"cid": collection_id, "ws": ctx.workspace_id},
        )
        for position, profile_id in enumerate(profile_ids):
            await conn.execute(
                text(
                    "INSERT INTO model_collection_members"
                    " (collection_id, profile_id, workspace_id, position)"
                    " VALUES (:cid, :pid, :ws, :pos)"
                ),
                {
                    "cid": collection_id,
                    "pid": profile_id,
                    "ws": ctx.workspace_id,
                    "pos": position,
                },
            )
        await conn.execute(
            text(
                "UPDATE model_collections SET updated_at = now()"
                " WHERE id = :cid AND workspace_id = :ws"
            ),
            {"cid": collection_id, "ws": ctx.workspace_id},
        )
        return await _fetch_one(conn, ctx.workspace_id, collection_id)
