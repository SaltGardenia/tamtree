"""Resolver tests for model collections — the precedence table, the non-chat
no-cascade rule, membership cascading on profile delete, RLS, and grants.

`PostgresModelResolver.resolve_route` is the one function every AI call goes
through, so each branch of its precedence gets a test rather than a shared
happy path.
"""

import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.models.resolver import PostgresModelResolver

ROOT_KEY = b"0123456789abcdef0123456789abcdef"


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
async def workspace(admin_engine: AsyncEngine) -> AsyncIterator[str]:
    """A bare workspace. Written with the owner engine so the fixtures do not
    depend on the API surface under test."""
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": "Collections WS", "slug": f"cw-{uuid.uuid4().hex[:8]}"},
        )
    yield workspace_id


async def _profile(
    admin_engine: AsyncEngine,
    workspace_id: str,
    name: str,
    *,
    modality: str = "chat",
    is_default: bool = False,
) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text(
                        "INSERT INTO model_profiles"
                        " (workspace_id, name, provider, model, modality, is_default)"
                        " VALUES (:ws, :name, 'fake', 'fakemodel', :modality, :is_default)"
                        " RETURNING id"
                    ),
                    {
                        "ws": workspace_id,
                        "name": name,
                        "modality": modality,
                        "is_default": is_default,
                    },
                )
            ).scalar_one()
        )


async def _collection(
    admin_engine: AsyncEngine,
    workspace_id: str,
    slug: str,
    profile_ids: list[str],
    *,
    modality: str = "chat",
    builtin: str | None = None,
) -> str:
    async with admin_engine.begin() as conn:
        collection_id = str(
            (
                await conn.execute(
                    text(
                        "INSERT INTO model_collections"
                        " (workspace_id, slug, name, modality, builtin)"
                        " VALUES (:ws, :slug, :name, :modality, :builtin) RETURNING id"
                    ),
                    {
                        "ws": workspace_id,
                        "slug": slug,
                        "name": slug.capitalize(),
                        "modality": modality,
                        "builtin": builtin,
                    },
                )
            ).scalar_one()
        )
        for position, profile_id in enumerate(profile_ids):
            await conn.execute(
                text(
                    "INSERT INTO model_collection_members"
                    " (collection_id, profile_id, workspace_id, position)"
                    " VALUES (:cid, :pid, :ws, :pos)"
                ),
                {"cid": collection_id, "pid": profile_id, "ws": workspace_id, "pos": position},
            )
    return collection_id


def _names(profiles: list[dict[str, object]]) -> list[str]:
    return [str(profile["name"]) for profile in profiles]


# --- precedence ------------------------------------------------------------


async def test_pin_wins_over_collection_and_never_falls_back(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """Step 1: an explicit profile name is a cascade of length one. It beats a
    collection, and — the part that matters — a pin that does not resolve
    returns empty rather than quietly substituting the default."""
    await _profile(admin_engine, workspace, "pinned")
    fallback = await _profile(admin_engine, workspace, "fallback", is_default=True)
    await _collection(admin_engine, workspace, "fast", [fallback])
    resolver = PostgresModelResolver(app_engine, crypto)

    pinned = await resolver.resolve_route(workspace, tier="fast", profile_name="pinned")
    assert _names(pinned) == ["pinned"]

    missing = await resolver.resolve_route(workspace, profile_name="ghost")
    assert missing == []


async def test_chat_collection_cascades_in_position_order(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """Step 2: a chat collection yields every member, head first. Position 0 is
    the collection default and also the first cascade candidate."""
    first = await _profile(admin_engine, workspace, "first")
    second = await _profile(admin_engine, workspace, "second")
    third = await _profile(admin_engine, workspace, "third")
    await _collection(admin_engine, workspace, "balanced", [first, second, third])
    resolver = PostgresModelResolver(app_engine, crypto)

    assert _names(await resolver.resolve_route(workspace, tier="balanced")) == [
        "first",
        "second",
        "third",
    ]


async def test_non_chat_collection_yields_head_only(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """Embeddings cannot fail over — a second embedding model writes vectors
    into an unrelated space, and the query side has no drift guard to notice. So
    a non-chat collection resolves to its head and stops, even with spares."""
    head = await _profile(admin_engine, workspace, "embed-head", modality="embedding")
    spare = await _profile(admin_engine, workspace, "embed-spare", modality="embedding")
    await _collection(
        admin_engine,
        workspace,
        "embedding",
        [head, spare],
        modality="embedding",
        builtin="embedding",
    )
    resolver = PostgresModelResolver(app_engine, crypto)

    assert _names(await resolver.resolve_route(workspace, tier="embedding")) == ["embed-head"]


async def test_unknown_slug_and_empty_collection_fall_through_to_default(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """Step 3, both ways in. A deleted collection leaves a dangling slug on
    every agent version and flow that named it, and an empty collection is the
    state a user passes through while filling one — neither may fail a run."""
    await _profile(admin_engine, workspace, "wsdefault", is_default=True)
    await _collection(admin_engine, workspace, "empty", [])
    resolver = PostgresModelResolver(app_engine, crypto)

    assert _names(await resolver.resolve_route(workspace, tier="deleted-slug")) == ["wsdefault"]
    assert _names(await resolver.resolve_route(workspace, tier="empty")) == ["wsdefault"]
    assert _names(await resolver.resolve_route(workspace)) == ["wsdefault"]


async def test_no_default_yields_empty_rather_than_raising(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """A workspace with no default at all is a real state (every profile
    deleted). The resolver reports it as empty and lets the caller phrase the
    error; it does not raise from inside the seam."""
    resolver = PostgresModelResolver(app_engine, crypto)
    assert await resolver.resolve_route(workspace, tier="fast") == []


# --- resolve_builtin -------------------------------------------------------


async def test_resolve_builtin_prefers_head_then_workspace_default(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """The seam that stops embedding work resolving a chat model. With the
    builtin populated it answers the head; with it empty it degrades to the
    workspace default rather than failing, so no workspace regresses on upgrade."""
    chat_default = await _profile(admin_engine, workspace, "chatty", is_default=True)
    embed = await _profile(admin_engine, workspace, "embedder", modality="embedding")
    resolver = PostgresModelResolver(app_engine, crypto)

    await _collection(
        admin_engine, workspace, "embedding", [], modality="embedding", builtin="embedding"
    )
    empty = await resolver.resolve_builtin(workspace, "embedding")
    assert empty is not None and empty["name"] == "chatty"

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_collection_members"
                " (collection_id, profile_id, workspace_id, position)"
                " SELECT c.id, :pid, :ws, 0 FROM model_collections c"
                " WHERE c.workspace_id = :ws AND c.builtin = 'embedding'"
            ),
            {"pid": embed, "ws": workspace},
        )
    populated = await resolver.resolve_builtin(workspace, "embedding")
    assert populated is not None and populated["name"] == "embedder"
    assert chat_default  # the default is still there; it just is not preferred


# --- membership integrity --------------------------------------------------


async def test_deleting_a_profile_removes_it_from_every_collection(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """The reason membership is by id, not by name. Under the old
    tier table a
    deleted or renamed profile left a dead name in the array forever and the
    cascade silently shortened; the FK makes it self-healing."""
    keep = await _profile(admin_engine, workspace, "keep")
    doomed = await _profile(admin_engine, workspace, "doomed")
    await _collection(admin_engine, workspace, "fast", [doomed, keep])
    await _collection(admin_engine, workspace, "deep", [doomed])
    resolver = PostgresModelResolver(app_engine, crypto)

    assert _names(await resolver.resolve_route(workspace, tier="fast")) == ["doomed", "keep"]

    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM model_profiles WHERE id = :id"), {"id": doomed})

    assert _names(await resolver.resolve_route(workspace, tier="fast")) == ["keep"]
    # 'deep' is now empty and falls through — there is no default here, so empty.
    assert await resolver.resolve_route(workspace, tier="deep") == []


async def test_a_profile_may_belong_to_several_collections(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """One model in many collections, with a different position in each."""
    shared = await _profile(admin_engine, workspace, "shared")
    other = await _profile(admin_engine, workspace, "other")
    await _collection(admin_engine, workspace, "fast", [shared, other])
    await _collection(admin_engine, workspace, "deep", [other, shared])
    resolver = PostgresModelResolver(app_engine, crypto)

    assert _names(await resolver.resolve_route(workspace, tier="fast")) == ["shared", "other"]
    assert _names(await resolver.resolve_route(workspace, tier="deep")) == ["other", "shared"]


# --- isolation and grants --------------------------------------------------


async def test_collections_are_workspace_isolated(
    admin_engine: AsyncEngine, app_engine: AsyncEngine, crypto: EnvelopeCrypto, workspace: str
) -> None:
    """Same slug, two workspaces, no leakage. RLS is FORCEd on both new tables,
    and the resolver sets app.workspace_id per transaction."""
    other_ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'Other', :slug)"),
            {"id": other_ws, "slug": f"other-{uuid.uuid4().hex[:8]}"},
        )
    mine = await _profile(admin_engine, workspace, "mine")
    theirs = await _profile(admin_engine, other_ws, "theirs")
    await _collection(admin_engine, workspace, "fast", [mine])
    await _collection(admin_engine, other_ws, "fast", [theirs])
    resolver = PostgresModelResolver(app_engine, crypto)

    assert _names(await resolver.resolve_route(workspace, tier="fast")) == ["mine"]
    assert _names(await resolver.resolve_route(other_ws, tier="fast")) == ["theirs"]


async def test_worker_role_reads_but_cannot_write(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, workspace: str
) -> None:
    """Grants match model_profiles: the worker resolves a route at model-call
    time, so it SELECTs; only the API writes."""
    profile = await _profile(admin_engine, workspace, "readable")
    await _collection(admin_engine, workspace, "fast", [profile])

    async with engine_role_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace}
        )
        assert (
            await conn.execute(text("SELECT count(*) FROM model_collections"))
        ).scalar_one() == 1
        assert (
            await conn.execute(text("SELECT count(*) FROM model_collection_members"))
        ).scalar_one() == 1

    with pytest.raises(Exception, match="permission denied"):
        async with engine_role_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace}
            )
            await conn.execute(
                text(
                    "INSERT INTO model_collections (workspace_id, slug, name)"
                    " VALUES (:ws, 'sneaky', 'Sneaky')"
                ),
                {"ws": workspace},
            )
