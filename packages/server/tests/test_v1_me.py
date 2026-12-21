"""MP5: `GET /v1/me`, the calling key describing itself.

Any key may call it whatever its scopes; it reports the key's workspace,
identity and expiry, and the scopes it holds *now* (declared, narrowed to its
creator's current grants), each workspace-wide or on named projects only. It
never returns a token, a hash or another key.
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
from tamtree_kernel.hooks import Grants
from tamtree_server.auth.permissions import ROLE_PERMISSIONS
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}


def _app(app_engine: AsyncEngine, policy: Any = None) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    if policy is not None:
        registry.register_hook("authorization_policy", policy)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="v1-me-secret-0123456789abcdefghij"),
    )


async def _register(client: httpx.AsyncClient) -> dict[str, Any]:
    response = await client.post(
        "/api/auth/register",
        json={
            "name": "Me Owner",
            "email": f"me-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert response.status_code == 201, response.text
    out: dict[str, Any] = response.json()
    return out


async def _mint(client: httpx.AsyncClient, scopes: list[str], **extra: Any) -> dict[str, Any]:
    response = await client.post(
        "/api/keys", json={"name": "me-key", "scopes": scopes, **extra}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    out: dict[str, Any] = response.json()
    return out


def _bearer(key: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {key['key']}"}


@pytest.fixture
async def owner(app_engine: AsyncEngine) -> AsyncIterator[tuple[httpx.AsyncClient, dict[str, Any]]]:
    transport = httpx.ASGITransport(app=_app(app_engine))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client, await _register(client)


async def test_a_key_reads_itself(owner: tuple[httpx.AsyncClient, dict[str, Any]]) -> None:
    client, me = owner
    key = await _mint(client, ["read:runs"], expires_in_days=30)
    response = await client.get("/v1/me", headers=_bearer(key))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["workspace_id"] == me["workspace_id"]
    assert body["key"]["id"] == key["id"]
    assert body["key"]["prefix"] == key["prefix"]
    assert body["key"]["name"] == "me-key"
    assert body["key"]["declared_scopes"] == ["read:runs"]
    assert body["key"]["created_by"] == me["id"]
    assert body["key"]["expires_at"] is not None
    assert body["scopes"] == [{"scope": "read:runs", "held": "workspace", "project_ids": []}]
    # Never the token, nor anything shaped like a hash.
    assert key["key"] not in response.text
    assert "hash" not in response.text


@pytest.mark.parametrize("scope", ["read:usage", "manage:keys", "write:settings"])
async def test_any_scope_may_call_it(
    owner: tuple[httpx.AsyncClient, dict[str, Any]], scope: str
) -> None:
    client, _ = owner
    key = await _mint(client, [scope])
    response = await client.get("/v1/me", headers=_bearer(key))
    assert response.status_code == 200, response.text
    held = [entry["scope"] for entry in response.json()["scopes"]]
    # A scope's implied scopes are held too (`write:settings` reads the
    # workspace), and /v1/me reports what the key holds, not what it declared.
    assert scope in held


async def test_without_a_key_it_answers_401(
    owner: tuple[httpx.AsyncClient, dict[str, Any]],
) -> None:
    client, _ = owner
    # The studio session the client holds does not count on /v1.
    assert (await client.get("/v1/me")).status_code == 401
    bad = {"Authorization": "Bearer tk_not-a-real-key"}
    assert (await client.get("/v1/me", headers=bad)).status_code == 401


async def test_an_admin_key_lists_what_its_creator_holds(
    owner: tuple[httpx.AsyncClient, dict[str, Any]],
) -> None:
    client, _ = owner
    key = await _mint(client, ["admin"])
    body = (await client.get("/v1/me", headers=_bearer(key))).json()
    held = [entry["scope"] for entry in body["scopes"]]
    assert "admin" in held and "manage:keys" in held and "run:flow" in held
    assert all(entry["held"] == "workspace" for entry in body["scopes"])
    assert body["key"]["declared_scopes"] == ["admin"]


async def test_a_revoked_key_cannot_read_itself(
    owner: tuple[httpx.AsyncClient, dict[str, Any]],
) -> None:
    client, _ = owner
    key = await _mint(client, ["read:runs"])
    revoked = await client.delete(f"/api/keys/{key['id']}", headers=CSRF)
    assert revoked.status_code in (200, 204), revoked.text
    assert (await client.get("/v1/me", headers=_bearer(key))).status_code == 401


class _ProjectDrafter:
    """The owner holds key management workspace-wide but drafts on one
    project only, so a key minted with both shows one of each."""

    resource_scoped = True

    def __init__(self) -> None:
        self.user_id: str | None = None
        self.project_id = str(uuid.uuid4())

    async def grants(self, workspace_id: str, user_id: str, role: str | None) -> Grants:
        if user_id == self.user_id:
            return Grants(
                workspace=frozenset({"manage:keys", "read:workspace"}),
                by_project={self.project_id: frozenset({"draft:flows"})},
            )
        return Grants(workspace=ROLE_PERMISSIONS.get(role or "", frozenset()))


async def test_a_scope_held_on_some_projects_names_them(app_engine: AsyncEngine) -> None:
    policy = _ProjectDrafter()
    transport = httpx.ASGITransport(app=_app(app_engine, policy))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        me = await _register(client)
        policy.user_id = me["id"]
        key = await _mint(client, ["manage:keys", "draft:flows"])
        response = await client.get("/v1/me", headers=_bearer(key))
    assert response.status_code == 200, response.text
    scopes = {entry["scope"]: entry for entry in response.json()["scopes"]}
    assert scopes["manage:keys"] == {"scope": "manage:keys", "held": "workspace", "project_ids": []}
    assert scopes["draft:flows"] == {
        "scope": "draft:flows",
        "held": "projects",
        "project_ids": [policy.project_id],
    }
    # `draft:flows` implies `read:workspace`, which the creator holds everywhere.
    assert scopes["read:workspace"]["held"] == "workspace"
    assert set(scopes) == {"manage:keys", "draft:flows", "read:workspace"}
