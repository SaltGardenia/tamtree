"""Who may switch `code_run` on — the workspace admin's "Agents may run
code" setting, the agents API's save-time refusal, and the picker's status."""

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
from tamtree_server.tools.builtin import CODE_RUN_NO_RUNTIME, CODE_RUN_OFF
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


def _app(app_engine: AsyncEngine) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="code-run-test-secret-0123456789ab"),
    )


@pytest.fixture
async def owner(app_engine: AsyncEngine) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_app(app_engine)), base_url="http://test"
    )
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Code Run Owner",
            "email": f"cr-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    yield client, str(register.json()["workspace_id"])
    await client.aclose()


async def _status(client: httpx.AsyncClient) -> dict[str, object]:
    rows = (await client.get("/api/agents/builtin-tools")).json()
    return next(row for row in rows if row["id"] == "code_run")


_CODE_AGENT = {
    "name": "Analyst",
    "builtin_tools": [{"id": "code_run", "approval": "after_untrusted_content"}],
}


async def test_code_run_is_on_until_an_admin_switches_it_off(
    owner: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Code execution is built in, so a new workspace has the switch on."""
    client, workspace_id = owner
    assert (await client.get("/api/workspaces")).json()["agents_may_run_code"] is True
    assert (await _status(client))["available"] is True
    created = await client.post("/api/agents", json=_CODE_AGENT, headers=CSRF)
    assert created.status_code == 201, created.text
    assert created.json()["builtin_tools"] == [
        {"id": "code_run", "allow_autonomous": False, "approval": "after_untrusted_content"}
    ]

    off = await client.patch("/api/workspaces", json={"agents_may_run_code": False}, headers=CSRF)
    assert off.status_code == 200, off.text
    assert off.json()["agents_may_run_code"] is False
    assert await _status(client) == {"id": "code_run", "available": False, "hint": CODE_RUN_OFF}
    # Switching it on in an agent is not refused; the crew leaves it out and
    # the engine refuses each call until an admin allows it again.
    late = await client.post(
        "/api/agents", json={**_CODE_AGENT, "name": "Late analyst"}, headers=CSRF
    )
    assert late.status_code == 201, late.text

    # Who switched it off is on the audit log.
    async with admin_engine.begin() as conn:
        audited = (
            await conn.execute(
                text(
                    "SELECT metadata FROM audit_log WHERE workspace_id = :ws"
                    " AND action = 'workspace.update' ORDER BY created_at DESC LIMIT 1"
                ),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert audited == {"agents_may_run_code": False}


async def test_an_agent_with_code_run_stays_saveable_after_the_switch_goes_off(
    owner: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = owner
    await client.patch("/api/workspaces", json={"agents_may_run_code": True}, headers=CSRF)
    agent = (await client.post("/api/agents", json=_CODE_AGENT, headers=CSRF)).json()
    await client.patch("/api/workspaces", json={"agents_may_run_code": False}, headers=CSRF)
    patched = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"instructions": "Check the sums.", "builtin_tools": _CODE_AGENT["builtin_tools"]},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text


@pytest.mark.parametrize(
    ("env", "value"),
    [
        pytest.param("TAMTREE_DEPLOYMENT_PROFILE", "hosted", id="hosted"),
        pytest.param("TAMTREE_APP_RUNTIME_ENDPOINT", "runtime:7443", id="app-runtime-endpoint"),
    ],
)
async def test_code_run_is_available_whatever_the_app_runtime(
    owner: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch, env: str, value: str
) -> None:
    """`code_run` is built in and runs in the app's own sandbox: neither the
    hosted profile nor an App Runtime endpoint takes it away."""
    client, _ = owner
    await client.patch("/api/workspaces", json={"agents_may_run_code": True}, headers=CSRF)
    monkeypatch.setenv(env, value)
    assert (await _status(client))["hint"] is None


async def test_the_crew_check_says_why_code_run_cannot_run(
    owner: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    """What the harness asks before binding `code_run` for a crew."""
    from tamtree_server.tools.builtin import CodeRunAvailability

    client, workspace_id = owner
    check = CodeRunAvailability(engine=app_engine, runtime=True)
    assert await check(workspace_id) is None  # On by default
    off = await client.patch("/api/workspaces", json={"agents_may_run_code": False}, headers=CSRF)
    assert off.status_code == 200, off.text
    assert await check(workspace_id) == CODE_RUN_OFF
    no_runtime = CodeRunAvailability(engine=app_engine, runtime=False)
    assert await no_runtime(workspace_id) == CODE_RUN_NO_RUNTIME


async def test_approval_belongs_to_code_run_only(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = owner
    response = await client.post(
        "/api/agents",
        json={"name": "Reader", "builtin_tools": [{"id": "web_fetch", "approval": "never"}]},
        headers=CSRF,
    )
    assert response.status_code == 422
