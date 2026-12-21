"""A DEK a transaction rolled back must not survive in the process.

The bug this locks out cost a real credential. `_dek` mints the workspace's
first DEK and used to cache it in an in-process `{workspace_id: dek}` map at the
moment of minting -- before the surrounding transaction committed. `decrypt`
reached that same branch when no stored DEK opened a blob, and then raised, so
one failed read was enough: the insert rolled back, the cache kept the key, and
every credential the process sealed afterwards went to disk under a key that
existed only in memory. At the next restart those rows were unreadable forever.

It leaves a signature, and the dev database had it exactly: `credentials` rows
holding a valid AEAD blob with `workspace_keys` empty, and Postgres reporting
`n_tup_ins > 0, n_tup_del = 0, n_live_tup = 0` on `workspace_keys` -- inserts
that were never anything but rolled back.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.crypto import CredentialDecryptionError, EnvelopeCrypto, credential_aad

ROOT = b"\x33" * 32


async def _seed_workspace(engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'phantom', :slug)"),
            {"id": workspace_id, "slug": f"phantom-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


@pytest.mark.asyncio
async def test_a_rolled_back_mint_leaves_nothing_behind(app_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(app_engine)
    crypto = EnvelopeCrypto(ROOT)

    # A transaction that mints a DEK and then fails, as a failed request does.
    with pytest.raises(RuntimeError, match="deliberate"):
        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
            )
            await crypto.encrypt(conn, workspace_id, '{"api_key":"first"}')
            raise RuntimeError("deliberate")

    # The next write must mint again and commit, not reuse a key that no longer
    # exists anywhere. Same crypto instance -- a live process, not a restart.
    credential_id = str(uuid7())
    aad = credential_aad(workspace_id, credential_id)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        blob = await crypto.encrypt(conn, workspace_id, '{"api_key":"second"}', aad=aad)

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        stored = (
            await conn.execute(
                text("SELECT count(*) FROM workspace_keys WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert stored == 1, "the committed write must leave exactly one DEK on record"

    # The proof that matters: a fresh process opens it.
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        assert (
            await EnvelopeCrypto(ROOT).decrypt(conn, workspace_id, blob, aad=aad)
            == '{"api_key":"second"}'
        )


@pytest.mark.asyncio
async def test_a_failed_read_does_not_create_key_material(app_engine: AsyncEngine) -> None:
    # Reading is not a reason to mint. The old `decrypt` fell back to `_dek` when
    # no stored DEK opened -- producing a key that by construction decrypts
    # nothing, purely to have something to try.
    workspace_id = await _seed_workspace(app_engine)
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        with pytest.raises(CredentialDecryptionError):
            await EnvelopeCrypto(ROOT).decrypt(conn, workspace_id, b"\x01" + b"\x00" * 40)
        stored = (
            await conn.execute(
                text("SELECT count(*) FROM workspace_keys WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()

    assert stored == 0
