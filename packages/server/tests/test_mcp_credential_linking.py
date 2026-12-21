"""Relinking a credential to an existing MCP server, and the delete guard that
stops the link being broken silently in the first place.

The bug these cover: `0016`'s `ON DELETE SET NULL` means deleting a credential
unlinks every server using it. Nothing could put the link back — `PATCH
/mcp-servers/{id}` took only `description`, and `POST` always *minted* a new
credential rather than referencing one — so the only recovery was disconnect +
reconnect, discarding synced tools and their approval state. Worse, the API then
reported the server as `public`, because a NULL `credential_id` alone cannot
tell "needs no auth" from "lost its auth".
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)


@pytest.fixture
def crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(b"\x09" * 32)


@pytest.fixture
def ws_app(app_engine: AsyncEngine, crypto: EnvelopeCrypto) -> FastAPI:
    # Real envelope crypto, per `test_credentials_api.py` — these tests store
    # and link actual credentials, so the provider has to be live.
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            crypto=crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="mcp-cred-link-secret-0123456"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Link Tester",
            "email": f"mcpl-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


async def _login_editor(
    app: FastAPI, admin_engine: AsyncEngine, workspace_id: str
) -> httpx.AsyncClient:
    """Mirrors `test_mcp_server_detail_api._login_editor`."""
    email = f"editor-{uuid.uuid4().hex[:10]}@example.com"
    password = "editor pass long enough"
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Link Editor') RETURNING id"
                ),
                {"email": email, "hash": _TEST_HASHER.hash(password)},
            )
        ).one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'editor')"
            ),
            {"ws": workspace_id, "user": str(row.id)},
        )
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    login = await client.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
    )
    assert login.status_code == 200, login.text
    return client


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _register(ws_app)
    yield client, workspace_id
    await client.aclose()


async def _seed_server(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    name: str = "Fixture",
    credential_id: str | None = None,
    expects_auth: bool = False,
) -> str:
    server_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO mcp_servers"
                " (id, workspace_id, name, url, status, credential_id, expects_auth)"
                " VALUES (:id, :ws, :name, 'https://fixture.test/mcp', 'healthy',"
                " :credential_id, :expects_auth)"
            ),
            {
                "id": server_id,
                "ws": workspace_id,
                "name": name,
                "credential_id": credential_id,
                "expects_auth": expects_auth,
            },
        )
    return server_id


async def _make_credential(client: httpx.AsyncClient, name: str = "Fal.ai API Key") -> str:
    created = await client.post(
        "/api/credentials",
        json={"name": name, "type": "bearer", "data": {"token": "s3cret-token"}},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def test_patch_links_a_credential_to_an_existing_server(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The headline repair: a server that lost its credential gets one back
    without being disconnected and rebuilt."""
    client, workspace_id = api
    credential_id = await _make_credential(client)
    # expects_auth=True, credential_id=None is precisely the post-delete state.
    server_id = await _seed_server(admin_engine, workspace_id, expects_auth=True)

    before = await client.get(f"/api/mcp-servers/{server_id}")
    assert before.json()["auth_status"] == "unlinked"
    assert before.json()["auth_type"] == "none"

    patched = await client.patch(
        f"/api/mcp-servers/{server_id}",
        json={"credential_id": credential_id},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["credential_id"] == credential_id
    assert body["auth_status"] == "linked"
    # auth_type is derived from the linked credential, so it follows the link.
    assert body["auth_type"] == "bearer"


async def test_explicit_null_unlinks_and_marks_the_server_public(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A *deliberate* unlink is the one thing that clears `expects_auth` — the
    server is public now, and must not be nagged about a missing credential."""
    client, workspace_id = api
    credential_id = await _make_credential(client)
    server_id = await _seed_server(
        admin_engine, workspace_id, credential_id=credential_id, expects_auth=True
    )

    patched = await client.patch(
        f"/api/mcp-servers/{server_id}", json={"credential_id": None}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["credential_id"] is None
    assert patched.json()["auth_status"] == "public"


async def test_deleting_a_credential_leaves_the_server_unlinked_not_public(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The asymmetry that makes `expects_auth` worth a column: a credential
    deleted out from under a server is *not* the same as going public, and the
    API must stop claiming it is."""
    client, workspace_id = api
    credential_id = await _make_credential(client)
    server_id = await _seed_server(
        admin_engine, workspace_id, credential_id=credential_id, expects_auth=True
    )

    forced = await client.delete(f"/api/credentials/{credential_id}?force=true", headers=CSRF)
    assert forced.status_code == 204, forced.text

    after = await client.get(f"/api/mcp-servers/{server_id}")
    assert after.json()["credential_id"] is None
    assert after.json()["auth_status"] == "unlinked"


async def test_omitted_credential_id_leaves_the_link_alone(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Editing the lede must not silently drop the credential — the whole point
    of keying on `model_fields_set` rather than `is not None`."""
    client, workspace_id = api
    credential_id = await _make_credential(client)
    server_id = await _seed_server(
        admin_engine, workspace_id, credential_id=credential_id, expects_auth=True
    )

    patched = await client.patch(
        f"/api/mcp-servers/{server_id}", json={"description": "Image models."}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["description"] == "Image models."
    assert patched.json()["credential_id"] == credential_id
    assert patched.json()["auth_status"] == "linked"


async def test_credential_id_alone_leaves_the_description_alone(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The mirror case: linking a credential must not blank the hero lede,
    which is why `description` stopped being a required field."""
    client, workspace_id = api
    credential_id = await _make_credential(client)
    server_id = await _seed_server(admin_engine, workspace_id, expects_auth=True)
    await client.patch(
        f"/api/mcp-servers/{server_id}", json={"description": "Keep me."}, headers=CSRF
    )

    patched = await client.patch(
        f"/api/mcp-servers/{server_id}", json={"credential_id": credential_id}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["description"] == "Keep me."


async def test_a_credential_from_another_workspace_is_not_linkable(
    ws_app: FastAPI, api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Cross-tenant links must 404 rather than succeed: RLS would hide the row
    from the read side, leaving a link that silently resolves to no auth."""
    client, workspace_id = api
    other_client, _ = await _register(ws_app)
    try:
        foreign_id = await _make_credential(other_client, name="Someone else's key")
    finally:
        await other_client.aclose()

    server_id = await _seed_server(admin_engine, workspace_id, expects_auth=True)
    patched = await client.patch(
        f"/api/mcp-servers/{server_id}", json={"credential_id": foreign_id}, headers=CSRF
    )
    assert patched.status_code == 404, patched.text

    unchanged = await client.get(f"/api/mcp-servers/{server_id}")
    assert unchanged.json()["credential_id"] is None


async def test_a_public_server_reports_public_not_unlinked(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The majority case — 40 of the 41 servers in the dev DB. A warning that
    misfires here would be worse than no warning at all."""
    client, workspace_id = api
    server_id = await _seed_server(admin_engine, workspace_id, expects_auth=False)
    assert (await client.get(f"/api/mcp-servers/{server_id}")).json()["auth_status"] == "public"


async def test_deleting_a_credential_in_use_is_refused_and_names_the_servers(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The guard on the mistake that started this: the delete used to succeed
    silently and degrade every dependent server to unauthenticated."""
    client, workspace_id = api
    credential_id = await _make_credential(client)
    await _seed_server(
        admin_engine, workspace_id, name="Fal.AI", credential_id=credential_id, expects_auth=True
    )

    refused = await client.delete(f"/api/credentials/{credential_id}", headers=CSRF)
    assert refused.status_code == 409, refused.text
    assert "Fal.AI" in refused.text

    # And it really did not delete (there is no GET /credentials/{id}, so the
    # listing is what proves the row survived rather than the status code).
    listed = await client.get("/api/credentials")
    assert credential_id in {str(item["id"]) for item in listed.json()["items"]}


async def test_an_unused_credential_still_deletes_without_force(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """The guard must not turn every delete into a two-step."""
    client, _ = api
    credential_id = await _make_credential(client)
    deleted = await client.delete(f"/api/credentials/{credential_id}", headers=CSRF)
    assert deleted.status_code == 204, deleted.text


async def test_linking_a_credential_is_forbidden_for_an_editor(
    ws_app: FastAPI, api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Attaching a secret to an outbound server is an admin action,
    same footing as every other MCP-server mutation."""
    client, workspace_id = api
    credential_id = await _make_credential(client)
    server_id = await _seed_server(admin_engine, workspace_id, expects_auth=True)

    editor = await _login_editor(ws_app, admin_engine, workspace_id)
    try:
        refused = await editor.patch(
            f"/api/mcp-servers/{server_id}",
            json={"credential_id": credential_id},
            headers=CSRF,
        )
        assert refused.status_code == 403, refused.text
    finally:
        await editor.aclose()

    still_unlinked = await client.get(f"/api/mcp-servers/{server_id}")
    assert still_unlinked.json()["credential_id"] is None
