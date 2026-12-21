"""Workspace plugin enablement tests."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x01" * 32
PUBLIC_URL = "http://test.local"


@pytest.fixture
def plugins_app(
    crypto: EnvelopeCrypto, app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="plugins-test-secret-0123456789ab"),
        cors_origin=PUBLIC_URL,
    )


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT_KEY)


@pytest.fixture
async def api(
    plugins_app: FastAPI,
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=plugins_app)
    async with httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http:
        reg = await http.post(
            "/api/auth/register",
            json={
                "name": "Plugin Tester",
                "email": f"plugins-{uuid.uuid4().hex[:10]}@example.com",
                "password": "long-enough-password",
            },
            headers=CSRF,
        )
        reg.raise_for_status()
        workspace_id = reg.json()["workspace_id"]
        plugins_app.state.v1.workspace_id = workspace_id
        yield http, workspace_id


@pytest.mark.asyncio
async def test_list_plugins_includes_tamtree_nodes(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    items = (await client.get("/api/plugins")).json()["items"]
    names = {item["name"] for item in items}
    assert "tamtree-nodes" in names


@pytest.mark.asyncio
async def test_disable_plugin_hides_nodes_from_palette(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    before = (await client.get("/api/node-types")).json()["items"]
    assert any(item["name"] == "tamtree.slack_post_message" for item in before)

    patched = await client.patch(
        "/api/plugins/tamtree-nodes",
        json={"enabled": False},
        headers=CSRF,
    )
    patched.raise_for_status()
    assert patched.json()["enabled"] is False

    after = (await client.get("/api/node-types")).json()["items"]
    assert not any(item["name"] == "tamtree.slack_post_message" for item in after)

    await client.patch(
        "/api/plugins/tamtree-nodes",
        json={"enabled": True},
        headers=CSRF,
    )


async def test_a_quarantined_plugin_is_listed_as_failed_and_counted_by_health(
    plugins_app: FastAPI, api: tuple[httpx.AsyncClient, str]
) -> None:
    """An operator looking for a missing store sees that its plugin
    failed to load, and monitoring sees the count on /api/health."""
    from tamtree_kernel import FailedPlugin

    http, _ws = api
    registry = plugins_app.state.registry
    registry._failed["tamtree-vectorstore-broken"] = FailedPlugin(
        name="tamtree-vectorstore-broken",
        group="tamtree.plugins",
        error="ModuleNotFoundError: No module named 'broken_sdk'",
        traceback_digest="abc123def456",
        at="2026-10-28T00:00:00+00:00",
        version="0.4.0",
        kinds=("vector_store", "plugin"),
    )
    listed = (await http.get("/api/plugins")).json()["items"]
    (broken,) = [item for item in listed if item["name"] == "tamtree-vectorstore-broken"]
    assert broken["status"] == "failed"
    assert "broken_sdk" in broken["error"] and "abc123def456" in broken["error"]
    assert broken["enabled"] is False
    assert all(item["status"] == "loaded" for item in listed if item is not broken)

    health = (await http.get("/api/health")).json()
    assert health == {"status": "ok", "plugins_failed": 1}
