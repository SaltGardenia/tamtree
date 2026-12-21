"""The community-catalog gate (`GET/PUT /api/templates/registry`).

 the contract, and the product rules, one test each:

- the shipped state is **off**, on the instance default URL, with no override —
  an instance carries a working registry URL and still fetches nothing
- an admin turns it on; the change is audited with what it was before
- an editor cannot: the gate is `admin` because turning this on is what decides
  the workspace talks to a third party at all
- a viewer *can read* it — the catalog page renders a different empty state
  when the tiers are off than when they are merely empty
- the URL override must be `https://`, refused with a sentence rather than a
  failed fetch an hour later
- an override is readable back, and clearing it falls back to the instance
  default rather than to empty
- one workspace's setting is invisible to another (RLS, and the setting lives
  in the `workspaces` row)

**The gate is the flag, never the URL.** The last test asserts that directly:
a workspace with an override set but `enabled` false is still off.
"""

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import install_memory_store
from temporalio.client import Client as TemporalClient

from .test_templates import FakeSystemClient

CSRF = {"X-Tamtree-Client": "studio"}
PASSWORD = "correct horse ok"
DEFAULT_URL = "https://registry.tamtree.dev/catalog-index.json"
MIRROR = "https://mirror.acme.example/catalog-index.json"


@pytest.fixture
def ws_app(app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    app = create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, FakeSystemClient()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="c1-registry-secret-0123456789ab"),
    )
    # The handlers read settings off app.state when it is there, so the default
    # URL under test is this one rather than whatever the environment holds.
    # Set through the env var rather than as a kwarg: the field carries a
    # `validation_alias`, so the env path is the one production uses.
    monkeypatch.setenv("TAMTREE_REGISTRY_URL", DEFAULT_URL)
    app.state.settings = Settings()
    return app


async def _register(ws_app: FastAPI, tag: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    email = f"reg-{tag}-{uuid.uuid4().hex[:10]}@example.com"
    resp = await client.post(
        "/api/auth/register",
        json={"name": f"Registry {tag}", "email": email, "password": PASSWORD},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    client.headers["X-Test-Email"] = email
    return client


@asynccontextmanager
async def _scoped(engine: AsyncEngine, workspace_id: str) -> AsyncIterator[AsyncConnection]:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        yield conn


async def _ws_id(api: httpx.AsyncClient) -> str:
    return str((await api.get("/api/auth/me")).json()["workspace_id"])


async def _relogin_as(api: httpx.AsyncClient, app_engine: AsyncEngine, role: str) -> None:
    """The membership row is the authority; the JWT is a cached copy that only a
    fresh login refreshes."""
    async with _scoped(app_engine, await _ws_id(api)) as conn:
        await conn.execute(text("UPDATE workspace_memberships SET role = :role"), {"role": role})
    resp = await api.post(
        "/api/auth/login",
        json={"email": api.headers["X-Test-Email"], "password": PASSWORD},
        headers=CSRF,
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture
async def admin(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app, "admin")
    yield client
    await client.aclose()


@pytest.fixture
async def other(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A second workspace, for the isolation case."""
    client = await _register(ws_app, "other")
    yield client
    await client.aclose()


# -- the shipped state ---------------------------------------------------------


async def test_default_is_off_on_the_instance_url_with_no_override(
    admin: httpx.AsyncClient,
) -> None:
    """The default, and the central rule: the feature is gated by the
    flag, **not** by the presence of a URL. A fresh workspace carries a real,
    reachable registry URL and is nevertheless off."""
    resp = await admin.get("/api/templates/registry")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["enabled"] is False
    assert body["url"] == DEFAULT_URL
    assert body["url_is_override"] is False
    assert body["default_url"] == DEFAULT_URL


# -- who may change it ---------------------------------------------------------


async def test_admin_turns_it_on_and_the_change_is_audited(
    admin: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    resp = await admin.put("/api/templates/registry", json={"enabled": True}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is True
    assert (await admin.get("/api/templates/registry")).json()["enabled"] is True

    async with _scoped(app_engine, await _ws_id(admin)) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT action, metadata FROM audit_log"
                    " WHERE action = 'workspace.community_catalog'"
                )
            )
        ).first()
    assert row is not None, "turning the community catalog on must be audited"
    # What it was before is the half that makes the row worth keeping — it is
    # how "who turned this on, and was it already on" gets answered.
    assert row.metadata["enabled"] is True
    assert row.metadata["was_enabled"] is False


async def test_an_editor_cannot_change_it(
    admin: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """Is owner/admin only. Deciding this workspace talks to a third
    party is a step past editing its content."""
    await _relogin_as(admin, app_engine, "editor")
    resp = await admin.put("/api/templates/registry", json={"enabled": True}, headers=CSRF)
    assert resp.status_code == 403, resp.text
    assert resp.json()["error"]["code"] == "forbidden"


async def test_a_viewer_can_read_it(admin: httpx.AsyncClient, app_engine: AsyncEngine) -> None:
    """The read is `viewer` on purpose: the catalog page has to tell "off" from
    "empty" to render the right empty state."""
    await _relogin_as(admin, app_engine, "viewer")
    resp = await admin.get("/api/templates/registry")
    assert resp.status_code == 200, resp.text
    assert resp.json()["enabled"] is False


# -- the URL override ----------------------------------------------------------


async def test_the_override_must_be_https(admin: httpx.AsyncClient) -> None:
    """`SafeHttpClient` is what actually stops SSRF at fetch time;
    this refusal exists so the person typing it finds out immediately."""
    resp = await admin.put(
        "/api/templates/registry",
        json={"enabled": True, "url": "http://mirror.acme.example/catalog-index.json"},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "invalid_url"


async def test_an_override_is_stored_and_read_back(admin: httpx.AsyncClient) -> None:
    """The advanced field — how an enterprise points at its own mirror,
    and how an air-gapped org gets a private catalog without us building one."""
    resp = await admin.put(
        "/api/templates/registry", json={"enabled": True, "url": MIRROR}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    body = (await admin.get("/api/templates/registry")).json()
    assert body["url"] == MIRROR
    assert body["url_is_override"] is True
    # The instance default still travels, so the form can show what clearing
    # the override would fall back to without a second request.
    assert body["default_url"] == DEFAULT_URL


async def test_clearing_the_override_falls_back_to_the_instance_default(
    admin: httpx.AsyncClient,
) -> None:
    await admin.put("/api/templates/registry", json={"enabled": True, "url": MIRROR}, headers=CSRF)
    resp = await admin.put("/api/templates/registry", json={"enabled": True}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = (await admin.get("/api/templates/registry")).json()
    assert body["url"] == DEFAULT_URL, "clearing must fall back, not blank out"
    assert body["url_is_override"] is False


async def test_an_override_alone_does_not_turn_the_feature_on(
    admin: httpx.AsyncClient,
) -> None:
    """The gate is the flag, never the URL — stated here and asserted so
    the fetch can rely on it before it makes a single request."""
    resp = await admin.put(
        "/api/templates/registry", json={"enabled": False, "url": MIRROR}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    body = (await admin.get("/api/templates/registry")).json()
    assert body["url"] == MIRROR
    assert body["enabled"] is False


# -- isolation -----------------------------------------------------------------


async def test_one_workspace_setting_is_invisible_to_another(
    admin: httpx.AsyncClient, other: httpx.AsyncClient
) -> None:
    await admin.put("/api/templates/registry", json={"enabled": True, "url": MIRROR}, headers=CSRF)
    body = (await other.get("/api/templates/registry")).json()
    assert body["enabled"] is False
    assert body["url"] == DEFAULT_URL
    assert body["url_is_override"] is False
