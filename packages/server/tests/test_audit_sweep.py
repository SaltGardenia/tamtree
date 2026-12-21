"""Config-mutation audit sweep.

- Totality: every mutating route in the authz matrix derives a
  well-formed `resource.verb` action (the matrix bijection test already ties
  the matrix to the mounted surface, so together the sweep covers every
  mutating /api route); the handler-owned and override sets never go stale.
- Behavior: a config mutation writes one row with the actor; handler-owned
  routes never double-write; a run trigger audits as `run.trigger`; a
  role-denied attempt records `outcome='denied'`.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.audit.sweep import (
    ACTION_OVERRIDES,
    HANDLER_OWNED,
    derive_audit_action,
    sweep_coverage,
)
from tamtree_server.auth.authz import ROUTE_TABLE
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


# -- derivation (no DB) ---------------------------------------------------------


def test_every_mutating_matrix_route_derives_an_action() -> None:
    coverage = sweep_coverage()
    assert coverage, "no mutating routes found in the matrix"
    for key, action in coverage.items():
        resource, _, verb = action.partition(".")
        assert resource and verb, f"{key} derived malformed action {action!r}"


def test_handler_owned_and_overrides_track_the_matrix() -> None:
    matrix = set(ROUTE_TABLE)
    assert matrix >= HANDLER_OWNED, sorted(HANDLER_OWNED - matrix)
    assert set(ACTION_OVERRIDES) <= matrix, sorted(set(ACTION_OVERRIDES) - matrix)


def test_derivation_spot_checks() -> None:
    assert derive_audit_action("POST", "/api/agents") == ("agent.create", "agent")
    assert derive_audit_action("PATCH", "/api/agents/{agent_id}") == ("agent.update", "agent")
    assert derive_audit_action("DELETE", "/api/folders/{folder_id}") == ("folder.delete", "folder")
    assert derive_audit_action("POST", "/api/flows/{flow_id}/activate") == (
        "flow.activate",
        "flow",
    )
    assert derive_audit_action("PUT", "/api/flows/{flow_id}/gates/{suite_id}") == (
        "flow_gate.update",
        "flow_gate",
    )
    assert derive_audit_action("POST", "/api/eval-suites/{suite_id}/cases") == (
        "eval_suite_case.create",
        "eval_suite_case",
    )
    assert derive_audit_action("POST", "/api/flows/{flow_id}/test-run") == (
        "run.trigger",
        "flow",
    )


# -- behavior -------------------------------------------------------------------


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
        auth=AuthDeps(db=app_engine, jwt_secret="sweep-test-secret-0123456789abcd"),
    )


@pytest.fixture
async def owner(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": "Sweep Owner",
            "email": f"sweep-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    yield client
    await client.aclose()


async def _audit_rows(client: httpx.AsyncClient, action: str) -> list[dict[str, Any]]:
    resp = await client.get("/api/audit")
    assert resp.status_code == 200, resp.text
    return [row for row in resp.json()["items"] if row["action"] == action]


async def test_config_mutation_writes_one_row_with_actor(owner: httpx.AsyncClient) -> None:
    created = await owner.post(
        "/api/personas", json={"name": "Audited", "content_md": "Be brief."}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    rows = await _audit_rows(owner, "persona.create")
    assert len(rows) == 1
    row = rows[0]
    assert row["outcome"] == "success"
    assert row["target_type"] == "persona"
    assert row["actor_user_id"] is not None
    assert row["actor_role"] == "owner"

    updated = await owner.patch(
        f"/api/personas/{created.json()['id']}", json={"name": "Audited 2"}, headers=CSRF
    )
    assert updated.status_code == 200, updated.text
    update_rows = await _audit_rows(owner, "persona.update")
    assert len(update_rows) == 1
    assert update_rows[0]["target_id"] == created.json()["id"]


async def test_handler_owned_routes_never_double_write(owner: httpx.AsyncClient) -> None:
    minted = await owner.post(
        "/api/keys", json={"name": "sweep", "scopes": ["read:runs"]}, headers=CSRF
    )
    assert minted.status_code == 201, minted.text
    rows = await _audit_rows(owner, "api_key.create")
    assert len(rows) == 1  # the handler's richer row only
    assert not await _audit_rows(owner, "key.create")  # no generic double


async def test_failed_mutations_are_not_audit_noise(owner: httpx.AsyncClient) -> None:
    missing = await owner.patch(
        f"/api/personas/{uuid.uuid4()}", json={"name": "nope"}, headers=CSRF
    )
    assert missing.status_code == 404
    rows = await _audit_rows(owner, "persona.update")
    assert rows == []  # 4xx validation/conflict noise is not an audit event


async def test_denied_attempt_records_denied_outcome(
    ws_app: FastAPI, owner: httpx.AsyncClient
) -> None:
    # provision a viewer through the invite journey (real role, real session)
    invite = await owner.post(
        "/api/workspaces/invites",
        json={"email": "sweep-viewer@example.com", "role": "viewer"},
        headers=CSRF,
    )
    assert invite.status_code == 201, invite.text
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as viewer:
        registered = await viewer.post(
            "/api/auth/register",
            json={
                "name": "Sweep Viewer",
                "email": "sweep-viewer@example.com",
                "password": "viewer pass long enough",
                "invite_token": invite.json()["token"],
            },
            headers=CSRF,
        )
        assert registered.status_code == 201, registered.text
        denied = await viewer.post("/api/folders", json={"name": "Nope"}, headers=CSRF)
        assert denied.status_code == 403, denied.text
    rows = await _audit_rows(owner, "folder.create")
    assert len(rows) == 1
    assert rows[0]["outcome"] == "denied"
    assert rows[0]["actor_role"] == "viewer"


def test_an_extension_route_can_declare_its_own_audit_row() -> None:
    """`ExtensionRoute.audited_by_handler` puts the route in the sweep's
    handler-owned set, under its mounted path; the flag off leaves it generic."""
    from tamtree_kernel.application import ExtensionAuthorization, ExtensionRoute
    from tamtree_server.auth.authz import (
        _swap_extension_authorization,
        extension_handler_audited,
        installed_extension_name,
    )

    assert installed_extension_name() is None
    spec = ExtensionAuthorization(
        routes=(
            ExtensionRoute("POST", "/things", "write:settings", audited_by_handler=True),
            ExtensionRoute("DELETE", "/things/{thing_id}", "write:settings"),
        ),
        path_params={"thing_id": None},
    )
    _swap_extension_authorization("fake", spec)
    try:
        assert extension_handler_audited() == {("POST", "/api/x/fake/things")}
    finally:
        _swap_extension_authorization(None, None)
    assert extension_handler_audited() == frozenset()
