"""Credential AEAD row binding: a ``credentials.data_enc`` blob is
bound to its ``{workspace_id}:{credential_id}`` via GCM associated data, so it is
non-transferable to another credential/tenant even under a shared DEK. Legacy
``0x01`` blobs written before still open, and ``rotate_dek`` upgrades them
to the ``0x02`` AAD-bound layout.

The property here is that the blob **does not open**; the exception type is
`CredentialDecryptionError` rather than `cryptography`'s `InvalidTag` because a
blob no live key opens is not separable from the outside — a credential whose
DEK is gone looks identical — and answering that with a bare 500 is what this
suite's sibling, `test_credential_undecryptable`, exists to prevent."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.crypto import (
    _VERSION_AAD,
    _VERSION_LEGACY,
    CredentialDecryptionError,
    EnvelopeCrypto,
    credential_aad,
)

ROOT = b"\xc3" * 32


async def _seed_workspace(engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'aad', :slug)"),
            {"id": workspace_id, "slug": f"aad-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


@pytest.mark.asyncio
async def test_blob_is_non_transferable_across_credentials(app_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT)
    cred_a, cred_b = str(uuid7()), str(uuid7())
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        blob = await crypto.encrypt(
            conn, workspace_id, '{"api_key":"secret"}', aad=credential_aad(workspace_id, cred_a)
        )
        # A write with an aad emits the 0x02 layout.
        assert blob[:1] == _VERSION_AAD
        # Opens under its own row identity.
        assert (
            await crypto.decrypt(conn, workspace_id, blob, aad=credential_aad(workspace_id, cred_a))
            == '{"api_key":"secret"}'
        )
        # The same DEK, a different credential id — the AAD binding rejects it.
        with pytest.raises(CredentialDecryptionError):
            await crypto.decrypt(conn, workspace_id, blob, aad=credential_aad(workspace_id, cred_b))
        # Presenting a 0x02 blob with no aad (as if it were legacy) also fails.
        with pytest.raises(CredentialDecryptionError):
            await crypto.decrypt(conn, workspace_id, blob)


@pytest.mark.asyncio
async def test_legacy_blob_opens_without_aad(app_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        legacy = await crypto.encrypt(conn, workspace_id, "plain")  # no aad -> 0x01
        assert legacy[:1] == _VERSION_LEGACY
        assert await crypto.decrypt(conn, workspace_id, legacy) == "plain"
        # A stray aad is ignored for a 0x01 blob (version byte selects AAD-less).
        assert (
            await crypto.decrypt(
                conn, workspace_id, legacy, aad=credential_aad(workspace_id, "whatever")
            )
            == "plain"
        )


@pytest.mark.asyncio
async def test_rotate_dek_upgrades_legacy_rows_to_aad(app_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT)
    cred_id = str(uuid7())
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        legacy = await crypto.encrypt(conn, workspace_id, '{"api_key":"old"}')  # 0x01, AAD-less
        assert legacy[:1] == _VERSION_LEGACY
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, 'k', 'api_key', :data)"
            ),
            {"id": cred_id, "ws": workspace_id, "data": legacy},
        )

    assert await crypto.rotate_dek(app_engine, workspace_id) == 1

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT data_enc FROM credentials WHERE id = :id"), {"id": cred_id}
            )
        ).first()
        assert row is not None
        blob = bytes(row.data_enc)
        # The re-encryption upgraded the row to the AAD-bound layout...
        assert blob[:1] == _VERSION_AAD
        # ...and it now opens only under its own row identity.
        own_aad = credential_aad(workspace_id, cred_id)
        assert await crypto.decrypt(conn, workspace_id, blob, aad=own_aad) == '{"api_key":"old"}'
        with pytest.raises(CredentialDecryptionError):
            await crypto.decrypt(
                conn, workspace_id, blob, aad=credential_aad(workspace_id, str(uuid7()))
            )
