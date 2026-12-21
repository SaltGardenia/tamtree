"""An undecryptable stored credential is a 409 a human can act on, not a 500.

Found the hard way: a dev api running on an auto-generated ephemeral root key
lost the ability to read its own `credentials` rows, and every endpoint that
touched one -- `POST /credentials/{id}/test`, `POST /mcp-servers/{id}/sync` --
answered `500 Internal Server Error` with a text body. Nothing in that response
distinguished "your key is wrong" from "the server is broken", which is how a
working credential came to be deleted and re-created in search of a fault that
was never in the credential.

The one distinction worth drawing is between the two ways to have no usable key,
because they take opposite actions: DEKs on record that will not unwrap mean the
root key moved and a `rotate-root` recovers them, while no usable key for a blob
means it is gone and only re-entering the secret helps.

An earlier draft drew a second distinction -- keeping `InvalidTag` for a
*mismatched* blob (the AAD binding rejecting a row it does not belong to) on
the grounds that it is a tamper signal. Driving it against the real app killed
that: a credential sealed under a lost DEK, in a workspace that has since minted
a working one, is indistinguishable from a mismatch and landed in that branch --
so two live credentials still answered 500. Both are "a blob no live key opens",
and only a caller passing an AAD that is not the row's own produces the mismatch,
which the API never does.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.crypto import CredentialDecryptionError, EnvelopeCrypto, credential_aad
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
ROOT = b"\x11" * 32
OTHER_ROOT = b"\x22" * 32


@pytest.fixture
def app_crypto() -> EnvelopeCrypto:
    return EnvelopeCrypto(ROOT)


@pytest.fixture
def undecryptable_app(app_engine: AsyncEngine, app_crypto: EnvelopeCrypto) -> FastAPI:
    configure_credentials(engine=app_engine, crypto=app_crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=app_crypto,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="undecryptable-test-secret-0123456789"),
    )


@pytest.fixture
async def api(undecryptable_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=undecryptable_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Undecryptable Tester",
                "email": f"undec-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client, register.json()["workspace_id"]


async def _seed_workspace(engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'undec', :slug)"),
            {"id": workspace_id, "slug": f"undec-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


@pytest.mark.asyncio
async def test_a_vanished_dek_names_the_operator_action(app_engine: AsyncEngine) -> None:
    # The exact state the dev database was found in: a credential blob with no
    # surviving `workspace_keys` row. No rotation recovers this.
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT)
    credential_id = str(uuid7())
    aad = credential_aad(workspace_id, credential_id)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        blob = await crypto.encrypt(conn, workspace_id, '{"api_key":"secret"}', aad=aad)
        await conn.execute(
            text("DELETE FROM workspace_keys WHERE workspace_id = :ws"), {"ws": workspace_id}
        )

    fresh = EnvelopeCrypto(ROOT)  # no cached DEK, as after a restart
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        with pytest.raises(CredentialDecryptionError, match="Re-enter the secret"):
            await fresh.decrypt(conn, workspace_id, blob, aad=aad)


@pytest.mark.asyncio
async def test_a_changed_root_key_points_at_rotate_root(app_engine: AsyncEngine) -> None:
    # The restart case: the DEK row survives but no longer unwraps. Recoverable
    # via TAMTREE_ROOT_KEY_PREVIOUS, so the message says so. It also blocks
    # *sealing*, so the assertion is on encrypt, not just decrypt.
    workspace_id = await _seed_workspace(app_engine)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await EnvelopeCrypto(ROOT).encrypt(conn, workspace_id, "{}")

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        with pytest.raises(CredentialDecryptionError, match="rotate-root"):
            await EnvelopeCrypto(OTHER_ROOT).encrypt(conn, workspace_id, "{}")


@pytest.mark.asyncio
async def test_a_lost_dek_reads_the_same_as_a_mismatch(app_engine: AsyncEngine) -> None:
    # The case that killed the tamper/operator distinction. The workspace has a
    # working DEK; this blob was sealed under a different one that is now gone.
    # From inside `decrypt` that is identical to a AAD mismatch, so both
    # must answer the same -- and the answer a user can act on is the right one.
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT)
    credential_id = str(uuid7())
    aad = credential_aad(workspace_id, credential_id)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        orphaned = await crypto.encrypt(conn, workspace_id, '{"api_key":"lost"}', aad=aad)
        await conn.execute(
            text("DELETE FROM workspace_keys WHERE workspace_id = :ws"), {"ws": workspace_id}
        )

    fresh = EnvelopeCrypto(ROOT)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        # The workspace mints a new, working DEK on the next write.
        mine = str(uuid7())
        readable = await fresh.encrypt(
            conn, workspace_id, "{}", aad=credential_aad(workspace_id, mine)
        )
        assert await fresh.decrypt(
            conn, workspace_id, readable, aad=credential_aad(workspace_id, mine)
        )

        # A live key exists, and neither of these opens under it.
        with pytest.raises(CredentialDecryptionError, match="Re-enter the secret"):
            await fresh.decrypt(conn, workspace_id, orphaned, aad=aad)
        with pytest.raises(CredentialDecryptionError, match="Re-enter the secret"):
            await fresh.decrypt(
                conn, workspace_id, readable, aad=credential_aad(workspace_id, str(uuid7()))
            )


async def test_the_api_answers_409_not_500(
    api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    payload: dict[str, Any] = {
        "name": "Orphaned",
        "type": "api_key",
        "data": {"api_key": "sk-test-secret-value"},
    }
    created = await client.post("/api/credentials", json=payload, headers=CSRF)
    assert created.status_code == 201, created.text

    # Strand it exactly as the ephemeral-key restart did. Nothing to invalidate:
    # the DEK is not cached, so the running app sees the loss immediately.
    async with app_engine.begin() as conn:
        # `workspace_keys` is RLS-scoped; without this the delete matches nothing.
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text("DELETE FROM workspace_keys WHERE workspace_id = :ws"), {"ws": workspace_id}
        )

    response = await client.post(f"/api/credentials/{created.json()['id']}/test", headers=CSRF)

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "credential_undecryptable"
    assert "Re-enter the secret" in error["message"]
    assert "sk-test-secret-value" not in response.text
