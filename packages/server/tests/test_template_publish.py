"""The workspace catalog tier (`templates`, migration
`1789511035`, and `POST /api/templates/publish` /
`DELETE /api/templates/workspace/{id}`).

The publish contract has five rows and each one is a test here:

- no `metadata.catalog` in the package → derived server-side → **201**
- same name, same version → **200**, a no-op re-publish that moves `updated_at`
- same name, different version → **422** naming the published version
- same name, another editor → **409** naming the publisher
- a different name onto a used slug → **409** naming the conflicting row

Plus the guarantees around it: the secret scan blocks a poisoned package, RLS
keeps one workspace's published tier invisible to another, a published entry
appears in the catalog endpoint's `workspace` tier with its derived cover
inputs and readiness, unpublish leaves installed resources alone, a non-editor
gets 403, and both verbs write audit rows.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import install_memory_store
from temporalio.client import Client as TemporalClient

from .test_templates import FakeSystemClient, _seed_closure

CSRF = {"X-Tamtree-Client": "studio"}
TABLE = "templates"


@pytest.fixture
def system_client() -> FakeSystemClient:
    return FakeSystemClient()


@pytest.fixture
def store() -> InMemoryObjectStore:
    """Held by the test as well as the app so the stored package can be
    asserted on directly — publishing is supposed to put the zip somewhere."""
    return InMemoryObjectStore()


@pytest.fixture
def ws_app(
    app_engine: AsyncEngine,
    system_client: FakeSystemClient,
    store: InMemoryObjectStore,
) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=store,
            temporal_system=cast(TemporalClient, system_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="b1-publish-secret-0123456789abcd"),
    )


PASSWORD = "correct horse ok"


async def _register(ws_app: FastAPI, tag: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    email = f"pub-{tag}-{uuid.uuid4().hex[:10]}@example.com"
    resp = await client.post(
        "/api/auth/register",
        json={"name": f"Publish {tag}", "email": email, "password": PASSWORD},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    # The session's role travels in the JWT claims, not re-read per request, so
    # a test that changes a membership row must re-issue the session for the
    # change to be visible. Stash the address to log back in with.
    client.headers["X-Test-Email"] = email
    return client


async def _relogin_as(api: httpx.AsyncClient, app_engine: AsyncEngine, role: str) -> None:
    """Change this session's workspace role and re-issue the token.

    Two steps because they are two different things: the membership row is the
    authority, and the JWT is a cached copy of it that only a fresh login
    refreshes.
    """
    async with _scoped(app_engine, await _ws_id(api)) as conn:
        await conn.execute(text("UPDATE workspace_memberships SET role = :role"), {"role": role})
    resp = await api.post(
        "/api/auth/login",
        json={"email": api.headers["X-Test-Email"], "password": PASSWORD},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture
async def publisher(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app, "owner")
    yield client
    await client.aclose()


@pytest.fixture
async def other(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A second workspace, for the RLS and cross-editor cases."""
    client = await _register(ws_app, "other")
    yield client
    await client.aclose()


async def _ws_id(api: httpx.AsyncClient) -> str:
    return str((await api.get("/api/auth/me")).json()["workspace_id"])


@asynccontextmanager
async def _scoped(engine: AsyncEngine, workspace_id: str) -> AsyncIterator[AsyncConnection]:
    """A raw connection inside the workspace's RLS scope.

    `templates` is `FORCE ROW LEVEL SECURITY`, which applies to the table owner
    too — so an unscoped connection sees (and updates) nothing, silently. Every
    direct-SQL assertion below goes through here for that reason.
    """
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        yield conn


async def _publish(
    api: httpx.AsyncClient, flow_id: str, catalog: dict[str, Any] | None = None
) -> httpx.Response:
    body: dict[str, Any] = {"flow_id": flow_id}
    if catalog is not None:
        body["catalog"] = catalog
    return await api.post("/api/templates/publish", json=body, headers=CSRF)


# -- the publish contract, row by row -------------------------------------------


async def test_publish_without_a_catalog_block_derives_one_and_returns_201(
    publisher: httpx.AsyncClient, store: InMemoryObjectStore, app_engine: AsyncEngine
) -> None:
    """Row 1. A direct API caller sends no catalog metadata and still gets a
    complete, renderable card — the manifest's additive posture."""
    seeded = await _seed_closure(publisher)
    resp = await _publish(publisher, seeded["flow_id"])
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["name"] and body["version"]
    assert body["slug"] == "support-crew"

    catalog = (await publisher.get("/api/templates/catalog")).json()["items"]
    entry = next(item for item in catalog if item["trust"] == "workspace")
    # Derived, not blank: a title and a category the author never supplied.
    assert entry["title"]
    assert entry["category"]
    assert entry["shape"] is not None, "the cover needs a shape to draw"

    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        key = (await conn.execute(text("SELECT package_key FROM templates"))).scalar_one()
    assert key.startswith("ws/") and key.endswith(".zip")
    assert await store.get_bytes(key), "the published package must reach the object store"


async def test_republishing_the_same_version_is_a_200_noop_that_moves_updated_at(
    publisher: httpx.AsyncClient,
) -> None:
    """Row 2."""
    seeded = await _seed_closure(publisher)
    first = await _publish(publisher, seeded["flow_id"])
    assert first.status_code == 201, first.text

    second = await _publish(publisher, seeded["flow_id"])
    assert second.status_code == 200, second.text
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["updated_at"] >= first.json()["updated_at"]

    catalog = (await publisher.get("/api/templates/catalog")).json()["items"]
    assert len([item for item in catalog if item["trust"] == "workspace"]) == 1


async def test_a_different_version_of_a_published_name_is_422(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """Row 3. v1 is single-version, and the error says how to proceed."""
    seeded = await _seed_closure(publisher)
    assert (await _publish(publisher, seeded["flow_id"])).status_code == 201

    # Move the stored row back a version: the next publish of the same flow
    # then arrives as a different version of a published name.
    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        updated = await conn.execute(text("UPDATE templates SET version = '0.0.1'"))
    assert updated.rowcount == 1

    resp = await _publish(publisher, seeded["flow_id"])
    assert resp.status_code == 422, resp.text
    body = resp.json()
    assert "0.0.1" in body["error"]["message"], body
    assert body["error"]["detail"]["published_version"] == "0.0.1"


async def test_publishing_over_another_editors_row_is_409_naming_them(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """Row 4. The message tells you who to ask, because you cannot unpublish
    it yourself."""
    seeded = await _seed_closure(publisher)
    assert (await _publish(publisher, seeded["flow_id"])).status_code == 201

    stranger = str(uuid.uuid4())
    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        await conn.execute(
            text("INSERT INTO users (id, email) VALUES (CAST(:id AS uuid), :email)"),
            {"id": stranger, "email": f"stranger-{uuid.uuid4().hex[:8]}@example.com"},
        )
        updated = await conn.execute(
            text("UPDATE templates SET published_by = CAST(:id AS uuid)"), {"id": stranger}
        )
    assert updated.rowcount == 1

    # The session registered as the workspace *owner*, who is allowed to
    # publish over someone else's row — demote to a plain editor so the
    # ownership rule is the thing under test.
    await _relogin_as(publisher, app_engine, "editor")

    resp = await _publish(publisher, seeded["flow_id"])
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["detail"]["published_by"] == stranger
    assert "unpublish" in resp.json()["error"]["message"]


async def test_an_admin_may_publish_over_another_editors_row(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """The documented escalation path: an admin is who you go to when the
    publisher has left. Mirrors unpublish's "publisher or admin" rule."""
    seeded = await _seed_closure(publisher)
    assert (await _publish(publisher, seeded["flow_id"])).status_code == 201

    stranger = str(uuid.uuid4())
    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        await conn.execute(
            text("INSERT INTO users (id, email) VALUES (CAST(:id AS uuid), :email)"),
            {"id": stranger, "email": f"stranger-{uuid.uuid4().hex[:8]}@example.com"},
        )
        await conn.execute(
            text("UPDATE templates SET published_by = CAST(:id AS uuid)"), {"id": stranger}
        )

    await _relogin_as(publisher, app_engine, "admin")
    resp = await _publish(publisher, seeded["flow_id"])
    assert resp.status_code == 200, resp.text


async def test_a_name_colliding_on_slug_is_409_with_the_conflicting_row(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """Row 5. Two names, one catalog URL — refused, naming the row that holds
    the slug."""
    seeded = await _seed_closure(publisher)
    assert (await _publish(publisher, seeded["flow_id"])).status_code == 201

    # Rename the published row so its *name* no longer matches the flow's, but
    # its slug still does. The next publish is then a different name landing on
    # a taken slug.
    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        updated = await conn.execute(text("UPDATE templates SET name = 'Support Crew'"))
    assert updated.rowcount == 1

    resp = await _publish(publisher, seeded["flow_id"])
    assert resp.status_code == 409, resp.text
    detail = resp.json()["error"]["detail"]
    assert detail["slug"] == "support-crew"
    assert detail["name"] == "Support Crew"


# -- the guarantees around the contract -----------------------------------------


async def test_publish_blocks_a_package_carrying_a_credential_value(
    publisher: httpx.AsyncClient, store: InMemoryObjectStore, app_engine: AsyncEngine
) -> None:
    """The gate that makes publishing safe at all. A package carrying a
    credential value must never reach the object store, let alone another
    workspace — same scanner the import path runs, asserted here on the
    publish path because this is the one that hands packages *out*."""
    agent = await publisher.post(
        "/api/agents",
        json={
            "name": "Leaky agent",
            "instructions": "Use AKIAABCDEFGHIJKLMNOP to sign requests.",
        },
        headers=CSRF,
    )
    assert agent.status_code == 201, agent.text
    flow = await publisher.post(
        "/api/flows",
        json={
            "name": "Leaky crew",
            "definition": {
                "flow_type": "crew",
                "nodes": [
                    {
                        "id": "lead",
                        "type": "tamtree.agent",
                        "position": [0.0, 0.0],
                        "params": {"agent_id": agent.json()["id"]},
                    }
                ],
                "connections": [],
                "nodes_in_order": ["lead"],
            },
        },
        headers=CSRF,
    )
    assert flow.status_code == 201, flow.text

    resp = await _publish(publisher, flow.json()["id"])
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "secret_material_found"

    # Nothing was written: no catalog row, and no package in the store.
    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        count = (await conn.execute(text("SELECT count(*) FROM templates"))).scalar_one()
    assert count == 0
    assert store._bytes == {}, "a refused package must not reach the store"


async def test_a_published_template_is_invisible_to_another_workspace(
    publisher: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    """RLS through the route, not just on the table."""
    seeded = await _seed_closure(publisher)
    assert (await _publish(publisher, seeded["flow_id"])).status_code == 201

    theirs = (await other.get("/api/templates/catalog")).json()["items"]
    assert [item for item in theirs if item["trust"] == "workspace"] == []


async def test_unpublish_removes_the_entry_and_audits_both_verbs(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    seeded = await _seed_closure(publisher)
    published = await _publish(publisher, seeded["flow_id"])
    template_id = published.json()["id"]

    resp = await publisher.delete(f"/api/templates/workspace/{template_id}", headers=CSRF)
    assert resp.status_code == 200, resp.text

    catalog = (await publisher.get("/api/templates/catalog")).json()["items"]
    assert [item for item in catalog if item["trust"] == "workspace"] == []

    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        actions = [
            (row[0], row[1])
            for row in await conn.execute(
                text(
                    "SELECT action, target_id FROM audit_log"
                    " WHERE action IN ('template.publish', 'template.unpublish')"
                    " ORDER BY created_at"
                )
            )
        ]
    # Exactly one row each: both routes are `HANDLER_OWNED`, so the
    # sweep skips their successes rather than writing a second, thinner row.
    assert actions == [
        ("template.publish", template_id),
        ("template.unpublish", template_id),
    ]


async def test_unpublish_leaves_an_installed_copy_untouched(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """An install is a copy and carries no link home — unpublishing the
    catalog entry must not reach into anyone's resources."""
    seeded = await _seed_closure(publisher)
    published = await _publish(publisher, seeded["flow_id"])

    before = (await publisher.get("/api/flows")).json()["items"]
    resp = await publisher.delete(
        f"/api/templates/workspace/{published.json()['id']}", headers=CSRF
    )
    assert resp.status_code == 200, resp.text

    after = (await publisher.get("/api/flows")).json()["items"]
    assert {item["id"] for item in after} == {item["id"] for item in before}


async def test_unpublishing_an_unknown_id_is_404(publisher: httpx.AsyncClient) -> None:
    resp = await publisher.delete(f"/api/templates/workspace/{uuid.uuid4()}", headers=CSRF)
    assert resp.status_code == 404, resp.text
    # A malformed id is the same answer, not a 500.
    assert (
        await publisher.delete("/api/templates/workspace/not-a-uuid", headers=CSRF)
    ).status_code == 404


async def test_a_viewer_cannot_publish(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    seeded = await _seed_closure(publisher)
    await _relogin_as(publisher, app_engine, "viewer")

    resp = await _publish(publisher, seeded["flow_id"])
    assert resp.status_code == 403, resp.text


# -- the table itself -----------------------------------------------------------


@pytest.mark.parametrize("verb", ("SELECT", "INSERT", "UPDATE", "DELETE"))
async def test_app_role_holds_full_crud(app_engine: AsyncEngine, verb: str) -> None:
    """`templates` is server-owned, and the API is its only writer."""
    async with app_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege('tamtree_app', :t, :v)"),
                {"t": TABLE, "v": verb},
            )
        ).scalar_one()
    assert held, f"tamtree_app needs {verb} on {TABLE}"


@pytest.mark.parametrize("verb", ("INSERT", "UPDATE", "DELETE"))
async def test_engine_role_cannot_write_the_catalog(
    engine_role_engine: AsyncEngine, verb: str
) -> None:
    async with engine_role_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege('tamtree_engine', :t, :v)"),
                {"t": TABLE, "v": verb},
            )
        ).scalar_one()
    assert not held, f"tamtree_engine must not hold {verb} on {TABLE}"


async def test_rls_is_enabled_and_forced(app_engine: AsyncEngine) -> None:
    async with app_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE relname = :t"),
                {"t": TABLE},
            )
        ).one()
    assert row[0] and row[1], "templates needs RLS enabled and forced"


# -- The publish preview, and the catalog block the modal sends back --------


async def _preview(api: httpx.AsyncClient, flow_id: str) -> httpx.Response:
    return await api.get(f"/api/flows/{flow_id}/publish-preview")


async def test_preview_derives_the_catalog_and_names_what_is_stripped(
    publisher: httpx.AsyncClient,
) -> None:
    """The modal's whole first screen in one call: what travels, what does
    not, and the form values derived."""
    seeded = await _seed_closure(publisher)
    resp = await _preview(publisher, seeded["flow_id"])
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["flow_id"] == seeded["flow_id"]
    assert body["slug"] == "support-crew"
    # What travels: the closure, not just the flow.
    kinds = {resource["kind"] for resource in body["resources"]}
    assert {"Flow", "Agent", "Persona", "Skill", "KnowledgeBase"} <= kinds

    # The derived block is complete enough to render a card without an edit.
    assert body["catalog"]["title"]
    assert body["catalog"]["category"]
    assert body["catalog"]["setup_minutes"] >= 1
    assert body["shape"] is not None, "the live cover preview needs a shape"

    # The seeded closure carries a knowledge base, so its documents are the
    # one thing here that has to stay behind.
    knowledge = [item for item in body["stripped"] if item["kind"] == "knowledge"]
    assert len(knowledge) == 1
    assert "Product docs" in knowledge[0]["detail"]


async def test_preview_names_the_credential_slot_and_the_trigger_it_switches_off(
    publisher: httpx.AsyncClient,
) -> None:
    """The other two promised strip rules. Both are read back off the
    package the exporter built, so neither can claim a strip that did not
    happen: the slot exists in `requires` *because* a credential id was lifted
    out of the node."""
    # Any id: the exporter replaces a node's credential id with a slot named
    # after its *type* and never reads the row, which is exactly the property
    # under test. (This app fixture has no envelope provider, so a real
    # credential could not be created here anyway.)
    flow = await publisher.post(
        "/api/flows",
        json={
            "name": "Polled feed",
            "definition": {
                "flow_type": "pipeline",
                "nodes": [
                    {
                        "id": "poll",
                        "type": "tamtree.poll_trigger",
                        "position": [0.0, 0.0],
                        "params": {},
                        "credentials": {"api_key": str(uuid.uuid4())},
                    }
                ],
                "connections": [],
                "nodes_in_order": ["poll"],
            },
        },
        headers=CSRF,
    )
    assert flow.status_code == 201, flow.text

    body = (await _preview(publisher, flow.json()["id"])).json()
    credentials = [item for item in body["stripped"] if item["kind"] == "credentials"]
    triggers = [item for item in body["stripped"] if item["kind"] == "triggers"]
    assert len(credentials) == 1 and "api_key" in credentials[0]["detail"]
    assert len(triggers) == 1 and "Polled feed" in triggers[0]["detail"]


async def test_preview_reports_the_entry_a_republish_would_replace(
    publisher: httpx.AsyncClient,
) -> None:
    """So the modal can warn before the form is filled in, rather than letting
    the contract refuse it after."""
    seeded = await _seed_closure(publisher)
    assert (await _preview(publisher, seeded["flow_id"])).json()["published"] is None

    published = await _publish(publisher, seeded["flow_id"])
    assert published.status_code == 201, published.text

    again = (await _preview(publisher, seeded["flow_id"])).json()["published"]
    assert again is not None
    assert again["id"] == published.json()["id"]
    assert again["version"] == published.json()["version"]


async def test_preview_refuses_a_flow_carrying_a_credential_value(
    publisher: httpx.AsyncClient, store: InMemoryObjectStore
) -> None:
    """The same refusal publishing gives, ten fields earlier. Read-only, so
    nothing reaches the store either way."""
    agent = await publisher.post(
        "/api/agents",
        json={"name": "Leaky agent", "instructions": "Use AKIAABCDEFGHIJKLMNOP to sign."},
        headers=CSRF,
    )
    assert agent.status_code == 201, agent.text
    flow = await publisher.post(
        "/api/flows",
        json={
            "name": "Leaky crew",
            "definition": {
                "flow_type": "crew",
                "nodes": [
                    {
                        "id": "lead",
                        "type": "tamtree.agent",
                        "position": [0.0, 0.0],
                        "params": {"agent_id": agent.json()["id"]},
                    }
                ],
                "connections": [],
                "nodes_in_order": ["lead"],
            },
        },
        headers=CSRF,
    )
    assert flow.status_code == 201, flow.text

    resp = await _preview(publisher, flow.json()["id"])
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "secret_material_found"
    assert store._bytes == {}


async def test_preview_of_an_unknown_flow_is_404(publisher: httpx.AsyncClient) -> None:
    resp = await _preview(publisher, str(uuid.uuid4()))
    assert resp.status_code == 404, resp.text


async def test_a_viewer_cannot_preview_a_publish(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """Editor-gated like the export it previews: a viewer cannot publish, so
    previewing a publish tells them nothing they could act on."""
    seeded = await _seed_closure(publisher)
    await _relogin_as(publisher, app_engine, "viewer")
    resp = await _preview(publisher, seeded["flow_id"])
    assert resp.status_code == 403, resp.text


async def test_preview_writes_no_audit_row(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """It writes nothing and hands back no package bytes, so it is a question
    about a flow rather than an export of it — unlike `GET /flows/{id}/export`,
    which keeps its `template.export` row."""
    seeded = await _seed_closure(publisher)
    assert (await _preview(publisher, seeded["flow_id"])).status_code == 200

    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        count = (
            await conn.execute(
                text("SELECT count(*) FROM audit_log WHERE action LIKE 'template.%'")
            )
        ).scalar_one()
    assert count == 0


async def test_the_modals_edits_win_over_the_derivation(publisher: httpx.AsyncClient) -> None:
    """The whole point: the person in the modal is the last one in the loop.
    Untouched fields are not sent, and must keep their derived values rather
    than being blanked by the edit."""
    seeded = await _seed_closure(publisher)
    derived = (await _preview(publisher, seeded["flow_id"])).json()["catalog"]

    resp = await _publish(
        publisher,
        seeded["flow_id"],
        {"title": "Front-line support", "category": "customer-support", "tags": ["triage"]},
    )
    assert resp.status_code == 201, resp.text

    catalog = (await publisher.get("/api/templates/catalog")).json()["items"]
    entry = next(item for item in catalog if item["trust"] == "workspace")
    assert entry["title"] == "Front-line support"
    assert entry["category"] == "customer-support"
    assert entry["tags"] == ["triage"]
    # `summary` was never sent; the derivation still holds it.
    assert entry["summary"] == derived["summary"]


async def test_an_oversized_title_is_refused_in_the_validators_own_words(
    publisher: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """Renders the server's sentence rather than re-deriving copy from an
    error code, so the sentence has to be the readable one — not FastAPI's
    flat "invalid request" plus a pydantic error array."""
    seeded = await _seed_closure(publisher)
    resp = await _publish(publisher, seeded["flow_id"], {"title": "x" * 61})
    assert resp.status_code == 422, resp.text
    error = resp.json()["error"]
    assert error["code"] == "validation_error"
    assert "61" in error["message"] and "60" in error["message"]
    assert error["message"] != "invalid request"

    # Refused before the transaction: no row, and no export ran.
    async with _scoped(app_engine, await _ws_id(publisher)) as conn:
        count = (await conn.execute(text("SELECT count(*) FROM templates"))).scalar_one()
    assert count == 0


async def test_a_catalog_field_the_block_does_not_define_is_refused(
    publisher: httpx.AsyncClient,
) -> None:
    """`TemplateCatalog` forbids extras, and this block used to be an unchecked
    dict — a key nobody defined would have been stored and then rendered by a
    card built for neither."""
    seeded = await _seed_closure(publisher)
    resp = await _publish(publisher, seeded["flow_id"], {"headline": "not a field"})
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "validation_error"


async def test_a_ninth_tag_is_refused(publisher: httpx.AsyncClient) -> None:
    seeded = await _seed_closure(publisher)
    resp = await _publish(
        publisher, seeded["flow_id"], {"tags": [f"tag-{index}" for index in range(9)]}
    )
    assert resp.status_code == 422, resp.text
    assert "8" in resp.json()["error"]["message"]


# -- The workspace tier is a place you can install from and unpublish ------


async def _install_published(api: httpx.AsyncClient, slug: str, profile_id: str) -> httpx.Response:
    """Install a workspace-tier entry, binding whatever model slots the package
    turns out to declare. The seeded closure has a model profile, so it has a
    slot; reading it off `inspect` keeps the test from re-deriving the name the
    exporter slugified it into."""
    inspected = await api.post("/api/templates/inspect", json={"workspace": slug}, headers=CSRF)
    assert inspected.status_code == 200, inspected.text
    models = {slot["slot"]: profile_id for slot in inspected.json()["models"]}
    return await api.post(
        "/api/templates/import",
        json={
            "workspace": slug,
            "credentials": {},
            "models": models,
            "acknowledged_grants": True,
        },
        headers=CSRF,
    )


async def test_a_published_template_installs_from_the_workspace_tier(
    publisher: httpx.AsyncClient,
) -> None:
    """What makes the tab more than a shelf. A workspace entry's package lives
    in the object store, so `gallery:` cannot reach it — `workspace: <slug>`
    resolves the row inside the caller's RLS scope and reads the key off it."""
    seeded = await _seed_closure(publisher)
    published = await _publish(publisher, seeded["flow_id"])
    assert published.status_code == 201, published.text
    slug = published.json()["slug"]

    inspected = await publisher.post(
        "/api/templates/inspect", json={"workspace": slug}, headers=CSRF
    )
    assert inspected.status_code == 200, inspected.text
    assert inspected.json()["name"] == published.json()["name"]

    installed = await _install_published(publisher, slug, seeded["profile"]["id"])
    assert installed.status_code == 201, installed.text
    assert installed.json()["flows"], "the install must have created the flow"


async def test_installing_an_unpublished_slug_is_404(publisher: httpx.AsyncClient) -> None:
    resp = await publisher.post(
        "/api/templates/inspect", json={"workspace": "never-published"}, headers=CSRF
    )
    assert resp.status_code == 404, resp.text


async def test_another_workspaces_slug_is_not_installable(
    publisher: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    """The slug is resolved inside the caller's own RLS scope, so knowing one
    is not a way to reach the package behind it. Cross-workspace installation
    is Wave C's question, not a query with a different workspace id."""
    seeded = await _seed_closure(publisher)
    slug = (await _publish(publisher, seeded["flow_id"])).json()["slug"]

    resp = await other.post("/api/templates/inspect", json={"workspace": slug}, headers=CSRF)
    assert resp.status_code == 404, resp.text


async def test_two_sources_at_once_are_refused(publisher: httpx.AsyncClient) -> None:
    """`workspace` joins the exactly-one rule rather than sitting beside it."""
    resp = await publisher.post(
        "/api/templates/inspect",
        json={"workspace": "a-slug", "gallery": "support-crew"},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert "exactly one" in resp.json()["error"]["message"]


async def test_the_catalog_entry_carries_what_manage_needs(
    publisher: httpx.AsyncClient,
) -> None:
    """`published_by` gates the card's `Manage`; `template_id` is the row the
    unpublish route takes. The entry's own `id` is the display form the detail
    route uses, and the two are not interchangeable."""
    seeded = await _seed_closure(publisher)
    published = (await _publish(publisher, seeded["flow_id"])).json()

    items = (await publisher.get("/api/templates/catalog")).json()["items"]
    workspace = next(item for item in items if item["trust"] == "workspace")
    assert workspace["template_id"] == published["id"]
    assert workspace["published_by"] == published["published_by"]
    assert workspace["id"] == f"workspace/{published['slug']}"

    # The bundled tier has neither: a bundled template has an author, not a
    # publisher, and no row to unpublish.
    official = next((item for item in items if item["trust"] == "official"), None)
    if official is not None:
        assert official["template_id"] is None
        assert official["published_by"] is None


async def test_unpublishing_leaves_an_installed_copy_alone(
    publisher: httpx.AsyncClient,
) -> None:
    """The sentence the Manage dialog puts in bold, asserted. An install is a
    copy that carries no link home."""
    seeded = await _seed_closure(publisher)
    published = (await _publish(publisher, seeded["flow_id"])).json()
    installed = await _install_published(publisher, published["slug"], seeded["profile"]["id"])
    assert installed.status_code == 201, installed.text
    flow_id = next(iter(installed.json()["flows"].values()))

    removed = await publisher.delete(f"/api/templates/workspace/{published['id']}", headers=CSRF)
    assert removed.status_code == 200, removed.text

    still_there = await publisher.get(f"/api/flows/{flow_id}")
    assert still_there.status_code == 200, still_there.text
