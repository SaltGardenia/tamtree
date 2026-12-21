"""Policy history reads: `GET /api/policies/{id}/versions` and
`.../versions/{version}`.

`policy_versions` is append-only — a content edit writes a new row rather
than rewriting the active one, which is what makes a history
surface truthful. These tests pin that: the list is a table of contents
(no bodies), the single-version read carries the body a "restore" needs,
and an edit shows up as a *new* version with the old one intact.
"""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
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
        auth=AuthDeps(db=app_engine, jwt_secret="versions-test-secret-0123456789"),
    )


async def _register(ws_app: FastAPI) -> httpx.AsyncClient:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=ws_app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Policy Tester",
            "email": f"policy-{uuid.uuid4().hex[:10]}@example.com",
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


async def _create_policy(api: httpx.AsyncClient, content: str = "v1 body") -> str:
    resp = await api.post(
        "/api/policies",
        json={"name": f"Refunds {uuid.uuid4().hex[:6]}", "content_md": content},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def test_history_lists_newest_first_without_bodies(api: httpx.AsyncClient) -> None:
    policy_id = await _create_policy(api, "v1 body")

    first = await api.get(f"/api/policies/{policy_id}/versions")
    assert first.status_code == 200, first.text
    assert [item["version"] for item in first.json()["items"]] == [1]
    assert first.json()["items"][0]["is_active"] is True
    # A table of contents, not a pile of markdown.
    assert first.json()["items"][0]["content_md"] is None

    edit = await api.patch(
        f"/api/policies/{policy_id}", json={"content_md": "v2 body"}, headers=CSRF
    )
    assert edit.status_code == 200, edit.text

    after = (await api.get(f"/api/policies/{policy_id}/versions")).json()["items"]
    assert [item["version"] for item in after] == [2, 1]
    # The edit moved "active" forward; the old row is still there, untouched.
    assert [item["is_active"] for item in after] == [True, False]


async def test_single_version_carries_the_body_to_restore(api: httpx.AsyncClient) -> None:
    policy_id = await _create_policy(api, "the original text")
    await api.patch(
        f"/api/policies/{policy_id}", json={"content_md": "the replacement"}, headers=CSRF
    )

    old = await api.get(f"/api/policies/{policy_id}/versions/1")
    assert old.status_code == 200, old.text
    assert old.json()["content_md"] == "the original text"
    assert old.json()["is_active"] is False

    current = await api.get(f"/api/policies/{policy_id}/versions/2")
    assert current.json()["content_md"] == "the replacement"
    assert current.json()["is_active"] is True


async def test_a_rename_alone_does_not_burn_a_version(api: httpx.AsyncClient) -> None:
    """A PATCH that omits `content_md` writes no version row, so renaming
    does not fill the history with entries that read identically. (Supplying
    a body always versions it, even an unchanged one — that is the
    "Save as v{n+1}" contract the detail page is built on.)"""
    policy_id = await _create_policy(api, "unchanged body")

    rename = await api.patch(
        f"/api/policies/{policy_id}", json={"name": "Renamed policy"}, headers=CSRF
    )
    assert rename.status_code == 200, rename.text

    assert [
        item["version"]
        for item in (await api.get(f"/api/policies/{policy_id}/versions")).json()["items"]
    ] == [1]


async def test_unknown_policy_and_version_are_404(api: httpx.AsyncClient) -> None:
    policy_id = await _create_policy(api)
    ghost = str(uuid.uuid4())

    assert (await api.get(f"/api/policies/{ghost}/versions")).status_code == 404
    assert (await api.get(f"/api/policies/{ghost}/versions/1")).status_code == 404
    assert (await api.get(f"/api/policies/{policy_id}/versions/99")).status_code == 404


async def test_another_workspaces_policy_is_not_readable(ws_app: FastAPI) -> None:
    """RLS turns a cross-workspace id into a no-row, so it 404s exactly like
    an id that never existed — no existence oracle."""
    mine = await _register(ws_app)
    theirs = await _register(ws_app)
    try:
        their_policy = await _create_policy(theirs, "their private rules")

        assert (await mine.get(f"/api/policies/{their_policy}/versions")).status_code == 404
        assert (await mine.get(f"/api/policies/{their_policy}/versions/1")).status_code == 404

        ours = await theirs.get(f"/api/policies/{their_policy}/versions/1")
        assert ours.status_code == 200
        assert ours.json()["content_md"] == "their private rules"
    finally:
        await mine.aclose()
        await theirs.aclose()
