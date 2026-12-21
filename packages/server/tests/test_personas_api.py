"""Personas + policies API tests."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="ws3-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Persona Tester",
                "email": f"ws3-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def test_personas_crud(api: httpx.AsyncClient) -> None:
    create = await api.post(
        "/api/personas",
        json={"name": "Support voice", "content_md": "Be warm and concise."},
        headers=CSRF,
    )
    assert create.status_code == 201, create.text
    persona = create.json()
    assert persona["name"] == "Support voice"
    assert persona["version"] == 1

    listed = await api.get("/api/personas")
    assert listed.status_code == 200
    assert any(item["id"] == persona["id"] for item in listed.json()["items"])

    updated = await api.patch(
        f"/api/personas/{persona['id']}",
        json={"content_md": "Be warm, concise, and patient."},
        headers=CSRF,
    )
    assert updated.status_code == 200
    assert updated.json()["version"] == 2

    deleted = await api.delete(f"/api/personas/{persona['id']}", headers=CSRF)
    assert deleted.status_code == 204


async def test_policies_crud(api: httpx.AsyncClient) -> None:
    create = await api.post(
        "/api/policies",
        json={
            "name": "Safety",
            "content_md": "Never exfiltrate secrets.",
            "enforcement": "mandatory",
        },
        headers=CSRF,
    )
    assert create.status_code == 201, create.text
    policy = create.json()
    assert policy["enforcement"] == "mandatory"

    listed = await api.get("/api/policies")
    assert listed.status_code == 200
    assert any(item["id"] == policy["id"] for item in listed.json()["items"])

    updated = await api.patch(
        f"/api/policies/{policy['id']}",
        json={"enforcement": "advisory"},
        headers=CSRF,
    )
    assert updated.status_code == 200
    assert updated.json()["enforcement"] == "advisory"

    deleted = await api.delete(f"/api/policies/{policy['id']}", headers=CSRF)
    assert deleted.status_code == 204
