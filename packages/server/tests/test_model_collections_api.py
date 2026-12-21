"""`/api/model-collections` — collections CRUD, ordering, and the two
rules that make the feature safe rather than merely present: membership is
constrained to the collection's modality, and position 0 *is* the default.

Also covers the write check on `agent_versions.model_tier`: an agent may
only name a collection that exists and has a member.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.models.collections_api import RESERVED_SLUGS
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="mc-test-secret-0123456789abcdef"),
    )


async def _register(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Collection Tester",
            "email": f"mc-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app)
    yield client
    await client.aclose()


async def _workspace_id(api: httpx.AsyncClient, admin_engine: AsyncEngine) -> str:
    resp = await api.post(
        "/api/end-users",
        json={"channel": "widget", "external_id": f"v-{uuid.uuid4().hex[:8]}"},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text("SELECT workspace_id FROM end_users WHERE id = :id"),
                    {"id": resp.json()["id"]},
                )
            ).scalar_one()
        )


async def _seed_profile(
    admin_engine: AsyncEngine, workspace_id: str, name: str, modality: str = "chat"
) -> str:
    async with admin_engine.begin() as conn:
        return str(
            (
                await conn.execute(
                    text(
                        "INSERT INTO model_profiles (workspace_id, name, provider, model, modality)"
                        " VALUES (:ws, :name, 'fake', 'fakemodel', :modality) RETURNING id"
                    ),
                    {"ws": workspace_id, "name": name, "modality": modality},
                )
            ).scalar_one()
        )


async def _create(api: httpx.AsyncClient, name: str, **body: object) -> dict[str, Any]:
    resp = await api.post("/api/model-collections", json={"name": name, **body}, headers=CSRF)
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


# -- builtins -----------------------------------------------------------------


async def test_builtins_are_ensured_on_first_read(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A workspace that never opened the page still sees Composer and
    Embedding — they are created lazily on read, not seeded at signup."""
    await _workspace_id(api, admin_engine)
    items = (await api.get("/api/model-collections")).json()["items"]
    builtins = {c["builtin"]: c for c in items if c["builtin"]}
    assert set(builtins) == {"composer", "embedding"}
    assert builtins["composer"]["modality"] == "chat"
    assert builtins["embedding"]["modality"] == "embedding"
    # Idempotent: a second read does not duplicate them.
    again = (await api.get("/api/model-collections")).json()["items"]
    assert len(again) == len(items)


async def test_builtins_cannot_be_deleted_even_with_force(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    items = (await api.get("/api/model-collections")).json()["items"]
    embedding = next(c for c in items if c["builtin"] == "embedding")
    for url in (
        f"/api/model-collections/{embedding['id']}",
        f"/api/model-collections/{embedding['id']}?force=true",
    ):
        resp = await api.delete(url, headers=CSRF)
        assert resp.status_code == 409, resp.text
        assert resp.json()["error"]["code"] == "builtin_collection"


# -- create, slug, rename -----------------------------------------------------


async def test_create_derives_a_slug_and_freezes_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    created = await _create(api, "Cheap & Fast!", description="for drafts")
    assert created["slug"] == "cheap-fast"
    assert created["members"] == []
    assert created["builtin"] is None

    # A rename moves the label and leaves the identifier alone — every
    # stored `model_tier` keys off the slug.
    renamed = await api.patch(
        f"/api/model-collections/{created['id']}", json={"name": "Draft models"}, headers=CSRF
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "Draft models"
    assert renamed.json()["slug"] == "cheap-fast"
    # `slug` is not in the update model at all, so sending it changes nothing.
    ignored = await api.patch(
        f"/api/model-collections/{created['id']}", json={"slug": "something-else"}, headers=CSRF
    )
    assert ignored.json()["slug"] == "cheap-fast"


async def test_slug_collisions_and_reserved_names_get_a_suffix(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    assert (await _create(api, "Drafts"))["slug"] == "drafts"
    assert (await _create(api, "Drafts"))["slug"] == "drafts-2"
    assert (await _create(api, "drafts!"))["slug"] == "drafts-3"
    # A reserved slug counts as taken, not as a validation error: the user
    # named the collection, never the identifier.
    assert (await _create(api, "Default"))["slug"] == "default-2"
    assert (await _create(api, "Embedding"))["slug"] == "embedding-2"


async def test_unslugable_and_one_character_names_still_satisfy_the_check(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The slug CHECK needs a first *and* a last character, so a one-char name
    cannot become a one-char slug, and a name with no latin alphanumerics at
    all has to fall back to something."""
    await _workspace_id(api, admin_engine)
    assert (await _create(api, "A"))["slug"] == "a-collection"
    assert (await _create(api, "日本語"))["slug"] == "collection"
    assert (await _create(api, "!!!"))["slug"] == "collection-2"


async def test_reserved_slugs_are_never_handed_out(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    for reserved in sorted(RESERVED_SLUGS):
        created = await _create(api, reserved)
        assert created["slug"] != reserved, reserved


# -- membership ---------------------------------------------------------------


async def test_members_are_an_ordered_list_and_position_zero_is_the_default(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    cheap = await _seed_profile(admin_engine, ws, "cheap")
    smart = await _seed_profile(admin_engine, ws, "smart")
    collection = await _create(api, "Everyday")

    set_members = await api.put(
        f"/api/model-collections/{collection['id']}/members",
        json={"profile_ids": [cheap, smart]},
        headers=CSRF,
    )
    assert set_members.status_code == 200, set_members.text
    assert [m["name"] for m in set_members.json()["members"]] == ["cheap", "smart"]
    assert [m["position"] for m in set_members.json()["members"]] == [0, 1]

    # "Make default" is "move to position 0" — the same write, no second route.
    reordered = await api.put(
        f"/api/model-collections/{collection['id']}/members",
        json={"profile_ids": [smart, cheap]},
        headers=CSRF,
    )
    assert [m["name"] for m in reordered.json()["members"]] == ["smart", "cheap"]
    assert [m["position"] for m in reordered.json()["members"]] == [0, 1]

    # A repeat collapses rather than 422-ing: the PK forbids two positions for
    # one profile, and the UI cannot act on the error.
    deduped = await api.put(
        f"/api/model-collections/{collection['id']}/members",
        json={"profile_ids": [cheap, smart, cheap]},
        headers=CSRF,
    )
    assert [m["name"] for m in deduped.json()["members"]] == ["cheap", "smart"]

    emptied = await api.put(
        f"/api/model-collections/{collection['id']}/members",
        json={"profile_ids": []},
        headers=CSRF,
    )
    assert emptied.json()["members"] == []


async def test_membership_is_constrained_to_the_collection_modality(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The bug this feature exists to fix: a chat model in the Embedding
    collection is an embedding call answered by a chat model."""
    ws = await _workspace_id(api, admin_engine)
    chat = await _seed_profile(admin_engine, ws, "chatty")
    embedder = await _seed_profile(admin_engine, ws, "embedder", modality="embedding")
    items = (await api.get("/api/model-collections")).json()["items"]
    embedding = next(c for c in items if c["builtin"] == "embedding")

    rejected = await api.put(
        f"/api/model-collections/{embedding['id']}/members",
        json={"profile_ids": [chat]},
        headers=CSRF,
    )
    assert rejected.status_code == 422, rejected.text
    assert rejected.json()["error"]["code"] == "modality_mismatch"

    accepted = await api.put(
        f"/api/model-collections/{embedding['id']}/members",
        json={"profile_ids": [embedder]},
        headers=CSRF,
    )
    assert accepted.status_code == 200, accepted.text
    assert [m["name"] for m in accepted.json()["members"]] == ["embedder"]


async def test_members_must_belong_to_the_workspace(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    collection = await _create(api, "Everyday")
    resp = await api.put(
        f"/api/model-collections/{collection['id']}/members",
        json={"profile_ids": [str(uuid.uuid4())]},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "unknown_profile"


# -- delete -------------------------------------------------------------------


async def test_delete_refuses_while_an_agent_uses_it_and_force_overrides(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    cheap = await _seed_profile(admin_engine, ws, "cheap")
    collection = await _create(api, "Everyday")
    await api.put(
        f"/api/model-collections/{collection['id']}/members",
        json={"profile_ids": [cheap]},
        headers=CSRF,
    )
    agent = await api.post(
        "/api/agents",
        json={"name": "Router", "model_tier": collection["slug"]},
        headers=CSRF,
    )
    assert agent.status_code == 201, agent.text

    listed = next(
        c
        for c in (await api.get("/api/model-collections")).json()["items"]
        if c["id"] == collection["id"]
    )
    assert listed["used_by_agents"] == 1

    refused = await api.delete(f"/api/model-collections/{collection['id']}", headers=CSRF)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "collection_in_use"
    assert "Router" in refused.json()["error"]["message"]

    forced = await api.delete(f"/api/model-collections/{collection['id']}?force=true", headers=CSRF)
    assert forced.status_code == 204, forced.text
    # Members cascade; the agent version keeps its now-unresolvable slug, which
    # the resolver tolerates by falling back.
    assert (await api.get(f"/api/agents/{agent.json()['id']}")).json()["model_tier"] == collection[
        "slug"
    ]


async def test_delete_an_unused_collection_needs_no_force(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    await _workspace_id(api, admin_engine)
    collection = await _create(api, "Spare")
    assert (
        await api.delete(f"/api/model-collections/{collection['id']}", headers=CSRF)
    ).status_code == 204
    assert (
        await api.delete(f"/api/model-collections/{collection['id']}", headers=CSRF)
    ).status_code == 404


# -- What an agent may name ------------------------------------------------


async def test_agent_cannot_name_an_unknown_or_empty_collection(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)
    empty = await _create(api, "Nothing in here")

    unknown = await api.post(
        "/api/agents", json={"name": "A", "model_tier": "no-such-thing"}, headers=CSRF
    )
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["error"]["code"] == "unknown_collection"

    blank = await api.post(
        "/api/agents", json={"name": "B", "model_tier": empty["slug"]}, headers=CSRF
    )
    assert blank.status_code == 422, blank.text
    assert blank.json()["error"]["code"] == "empty_collection"

    # Populate it and the same write goes through — a collection is usable the
    # moment it has a head.
    profile = await _seed_profile(admin_engine, ws, "cheap")
    await api.put(
        f"/api/model-collections/{empty['id']}/members",
        json={"profile_ids": [profile]},
        headers=CSRF,
    )
    ok = await api.post(
        "/api/agents", json={"name": "C", "model_tier": empty["slug"]}, headers=CSRF
    )
    assert ok.status_code == 201, ok.text
    assert ok.json()["model_tier"] == empty["slug"]


async def test_agent_accepts_a_user_created_collection_not_only_the_tiers(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The point: `model_tier` keeps its name and widens its values."""
    ws = await _workspace_id(api, admin_engine)
    profile = await _seed_profile(admin_engine, ws, "cheap")
    collection = await _create(api, "Cheap first")
    await api.put(
        f"/api/model-collections/{collection['id']}/members",
        json={"profile_ids": [profile]},
        headers=CSRF,
    )
    created = await api.post(
        "/api/agents", json={"name": "Router", "model_tier": "cheap-first"}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    updated = await api.patch(
        f"/api/agents/{created.json()['id']}", json={"model_tier": None}, headers=CSRF
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["model_tier"] is None


# -- tenancy -------------------------------------------------------------------


async def test_cross_tenant_isolation(ws_app: FastAPI, admin_engine: AsyncEngine) -> None:
    client_a = await _register(ws_app)
    client_b = await _register(ws_app)
    try:
        await _workspace_id(client_a, admin_engine)
        await _workspace_id(client_b, admin_engine)
        mine = await _create(client_a, "A's models")
        b_items = (await client_b.get("/api/model-collections")).json()["items"]
        assert mine["id"] not in {c["id"] for c in b_items}
        # B has its own builtins and cannot touch A's rows.
        assert {c["builtin"] for c in b_items if c["builtin"]} == {"composer", "embedding"}
        assert (
            await client_b.delete(f"/api/model-collections/{mine['id']}", headers=CSRF)
        ).status_code == 404
        assert (
            await client_b.patch(
                f"/api/model-collections/{mine['id']}", json={"name": "hijack"}, headers=CSRF
            )
        ).status_code == 404
    finally:
        await client_a.aclose()
        await client_b.aclose()
