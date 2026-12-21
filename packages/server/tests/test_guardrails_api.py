"""Guardrails judge-profile regression: the valid-profile PUT path was
never exercised against Postgres and 500'd under asyncpg (the `jsonb_set`
text[] path parameter must bind from a Python list, not a `"{key}"` literal
string). Found while building the evals judge-profile endpoints, fixed
in both places; this proves the guardrails round-trip."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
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
        auth=AuthDeps(db=app_engine, jwt_secret="p7-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Guardrail Tester",
            "email": f"guard-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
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


async def test_guardrail_judge_profile_round_trip(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    ws = await _workspace_id(api, admin_engine)

    initial = await api.get("/api/guardrails/judge-profile")
    assert initial.status_code == 200
    assert initial.json()["profile_name"] is None

    unknown = await api.put(
        "/api/guardrails/judge-profile", json={"profile_name": "ghost"}, headers=CSRF
    )
    assert unknown.status_code == 422

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_profiles (workspace_id, name, provider, model)"
                " VALUES (:ws, 'guard-judge', 'fake', 'fakemodel')"
            ),
            {"ws": ws},
        )

    ok = await api.put(
        "/api/guardrails/judge-profile", json={"profile_name": "guard-judge"}, headers=CSRF
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["profile_name"] == "guard-judge"
    assert (await api.get("/api/guardrails/judge-profile")).json()["profile_name"] == "guard-judge"

    assert ok.json()["status"] == "ok"

    # Set but unable to run: the warning says so instead of skipping quietly.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_profiles (workspace_id, name, provider, model)"
                " VALUES (:ws, 'keyless-bedrock', 'bedrock', 'anthropic.claude')"
            ),
            {"ws": ws},
        )
    keyless = await api.put(
        "/api/guardrails/judge-profile", json={"profile_name": "keyless-bedrock"}, headers=CSRF
    )
    assert keyless.json()["status"] == "missing_credential"
    assert "skipped" in keyless.json()["message"]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "DELETE FROM model_profiles WHERE workspace_id = :ws AND name = 'keyless-bedrock'"
            ),
            {"ws": ws},
        )
    deleted = (await api.get("/api/guardrails/judge-profile")).json()
    assert deleted["status"] == "missing_profile"
    assert deleted["profile_name"] == "keyless-bedrock"

    cleared = await api.put(
        "/api/guardrails/judge-profile", json={"profile_name": None}, headers=CSRF
    )
    assert cleared.status_code == 200
    assert (await api.get("/api/guardrails/judge-profile")).json()["profile_name"] is None
    assert cleared.json()["status"] == "off"
