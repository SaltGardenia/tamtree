"""(.B) credential-key rotation: root re-wrap + per-workspace DEK
rotation, both idempotent and crash-resumable."""

from __future__ import annotations

import json
import secrets
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.crypto import EnvelopeCrypto, _open, _seal, credential_aad

ROOT_A = b"\xa1" * 32
ROOT_B = b"\xb2" * 32


async def _seed_workspace(engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'rot', :slug)"),
            {"id": workspace_id, "slug": f"rot-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def _encrypt_credential(
    engine: AsyncEngine, crypto: EnvelopeCrypto, workspace_id: str, name: str, secret: str
) -> str:
    credential_id = str(uuid7())
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        data_enc = await crypto.encrypt(
            conn,
            workspace_id,
            json.dumps({"api_key": secret}),
            aad=credential_aad(workspace_id, credential_id),
        )
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, :name, 'api_key', :data)"
            ),
            {"id": credential_id, "ws": workspace_id, "name": name, "data": data_enc},
        )
    return credential_id


async def _decrypt_credential(
    engine: AsyncEngine, crypto: EnvelopeCrypto, workspace_id: str, credential_id: str
) -> dict[str, str]:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT data_enc FROM credentials WHERE id = :id"), {"id": credential_id}
            )
        ).first()
        assert row is not None
        result: dict[str, str] = json.loads(
            await crypto.decrypt(
                conn,
                workspace_id,
                bytes(row.data_enc),
                aad=credential_aad(workspace_id, credential_id),
            )
        )
        return result


async def _workspace_keys(engine: AsyncEngine, workspace_id: str) -> list[tuple[bytes, bool]]:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        rows = (
            await conn.execute(
                text("SELECT dek_wrapped, active FROM workspace_keys WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).all()
    return [(bytes(row.dek_wrapped), row.active) for row in rows]


@pytest.mark.asyncio
async def test_rotate_root_rewraps_and_stays_decryptable(app_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(app_engine)
    crypto_a = EnvelopeCrypto(ROOT_A)
    credential_id = await _encrypt_credential(app_engine, crypto_a, workspace_id, "k", "s3cret")

    # Before rotation the DEK is wrapped under ROOT_A; a fresh ROOT_B-only
    # provider cannot open it (previous key required).
    rotator = EnvelopeCrypto(ROOT_B, previous_root_key=ROOT_A)
    rewrapped = await rotator.rotate_root(app_engine, workspace_ids=[workspace_id])
    assert rewrapped == 1

    # After rotation the DEK is wrapped under ROOT_B alone.
    crypto_b = EnvelopeCrypto(ROOT_B)
    decrypted = await _decrypt_credential(app_engine, crypto_b, workspace_id, credential_id)
    assert decrypted == {"api_key": "s3cret"}


@pytest.mark.asyncio
async def test_rotate_root_is_idempotent(app_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(app_engine)
    crypto_a = EnvelopeCrypto(ROOT_A)
    await _encrypt_credential(app_engine, crypto_a, workspace_id, "k", "s3cret")

    rotator = EnvelopeCrypto(ROOT_B, previous_root_key=ROOT_A)
    assert await rotator.rotate_root(app_engine, workspace_ids=[workspace_id]) == 1
    # A re-run (or a resume after a crash) re-wraps nothing.
    assert await rotator.rotate_root(app_engine, workspace_ids=[workspace_id]) == 0


@pytest.mark.asyncio
async def test_rotate_dek_old_secrets_decrypt_new_secrets_use_new_dek(
    app_engine: AsyncEngine,
) -> None:
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT_A)
    old_cred = await _encrypt_credential(app_engine, crypto, workspace_id, "old", "old-secret")

    migrated = await crypto.rotate_dek(app_engine, workspace_id)
    assert migrated == 1

    keys = await _workspace_keys(app_engine, workspace_id)
    assert len(keys) == 2  # old (inactive) kept + new (active)
    assert sum(1 for _, active in keys if active) == 1

    # The old secret still decrypts, and its ciphertext now opens under the new
    # active DEK (it was re-encrypted).
    assert await _decrypt_credential(app_engine, crypto, workspace_id, old_cred) == {
        "api_key": "old-secret"
    }
    active_dek = next(crypto._unwrap_dek(wrapped) for wrapped, active in keys if active)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT data_enc FROM credentials WHERE id = :id"), {"id": old_cred}
            )
        ).first()
        assert row is not None
    # rotate_dek re-seals under the new DEK and upgrades to the 0x02 AAD layout.
    _open(active_dek, bytes(row.data_enc), credential_aad(workspace_id, old_cred))

    # A secret stored after the rotation also uses the new DEK.
    new_cred = await _encrypt_credential(app_engine, crypto, workspace_id, "new", "new-secret")
    assert await _decrypt_credential(app_engine, crypto, workspace_id, new_cred) == {
        "api_key": "new-secret"
    }


@pytest.mark.asyncio
async def test_rotate_dek_resume_is_crash_safe(app_engine: AsyncEngine) -> None:
    """A crash mid-migration leaves some credentials on the old DEK and some on
    the new. Re-running the re-encryption pass completes cleanly with nothing
    lost or double-encrypted."""
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT_A)
    old_dek = secrets.token_bytes(32)
    new_dek = secrets.token_bytes(32)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_keys (workspace_id, dek_wrapped, root_key_version, active)"
                " VALUES (:ws, :dek, 1, false)"
            ),
            {"ws": workspace_id, "dek": _seal(ROOT_A, old_dek)},
        )
        await conn.execute(
            text(
                "INSERT INTO workspace_keys (workspace_id, dek_wrapped, root_key_version, active)"
                " VALUES (:ws, :dek, 1, true)"
            ),
            {"ws": workspace_id, "dek": _seal(ROOT_A, new_dek)},
        )
        # 'a' already migrated to the new DEK; 'b' and 'c' still on the old one.
        for name, dek, secret in [("a", new_dek, "sa"), ("b", old_dek, "sb"), ("c", old_dek, "sc")]:
            blob = _seal(dek, json.dumps({"api_key": secret}).encode())
            await conn.execute(
                text(
                    "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                    " VALUES (:id, :ws, :name, 'api_key', :data)"
                ),
                {"id": str(uuid7()), "ws": workspace_id, "name": name, "data": blob},
            )

    migrated = await crypto._reencrypt_credentials(app_engine, workspace_id, new_dek)
    assert migrated == 3

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        rows = (
            await conn.execute(
                text("SELECT id, name, data_enc FROM credentials WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).all()
    # The re-encryption upgraded every row to the 0x02 AAD-bound layout.
    secrets_by_name = {
        row.name: json.loads(
            _open(new_dek, bytes(row.data_enc), credential_aad(workspace_id, str(row.id)))
        )
        for row in rows
    }
    assert secrets_by_name == {
        "a": {"api_key": "sa"},
        "b": {"api_key": "sb"},
        "c": {"api_key": "sc"},
    }
