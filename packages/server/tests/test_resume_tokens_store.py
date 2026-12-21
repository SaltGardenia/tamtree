"""Step suspension: `resume_tokens` under the real roles.

The rest of the suite connects as the schema owner, where a missing grant or a
too-wide one is invisible. These run the worker's store as `tamtree_engine`
and the resume route's lookup and spend as `tamtree_app`, and check the split
migration 1790560000 draws between them: the worker mints, suspends and
revokes; the route finds a row by its hash alone and may spend it, and nothing
else.
"""

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import ResumeTokenRequest
from tamtree_kernel.ids import uuid7
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.runs.resume_tokens import (
    RESUME_PATH,
    DbResumeTokenStore,
    _aad,
    new_token,
    token_hash,
)

ROOT_KEY = b"\x09" * 32


async def _seed_run(admin_engine: AsyncEngine) -> tuple[str, str]:
    ws_id, flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, 'resume', 'pipeline')"
            ),
            {"id": flow_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 1, CAST('running' AS run_status), 'api')"
            ),
            {"id": run_id, "ws": ws_id, "flow": flow_id},
        )
    return ws_id, run_id


def _request(ws_id: str, run_id: str) -> ResumeTokenRequest:
    return ResumeTokenRequest(
        workspace_id=ws_id,
        run_id=run_id,
        workflow_id=f"run-{run_id}-loop.1.",
        node_id="fn",
        step_prefix="loop.1.",
        attempt=2,
        purpose="node_callback",
        expires_at=datetime.now(UTC) + timedelta(hours=1),
    )


def _token_of(url: str) -> str:
    path = urlsplit(url).path
    assert path.startswith(RESUME_PATH)
    return path.removeprefix(RESUME_PATH)


def test_a_token_is_256_bits_and_url_safe() -> None:
    token = new_token()
    assert token.startswith("rt_")
    assert len(token) == 3 + 43  # 32 bytes, base64url, unpadded
    assert token.replace("rt_", "", 1).replace("-", "").replace("_", "").isalnum()
    assert new_token() != token


@pytest.mark.asyncio
async def test_the_worker_mints_suspends_and_revokes_as_the_engine_role(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    crypto = EnvelopeCrypto(ROOT_KEY)
    store = DbResumeTokenStore(engine_role_engine, crypto, public_url="https://tamtree.example/")

    handle = await store.prepare(_request(ws_id, run_id))
    token = _token_of(handle.url)
    assert handle.url.startswith("https://tamtree.example/webhook/resume/rt_")

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT token_hash, token_enc, workflow_id FROM resume_tokens WHERE id = :id"),
                {"id": handle.token_id},
            )
        ).one()
    # Only the hash finds the row, and a node's callback token is not kept
    # recoverably at all — which is also what lets a workspace with no DEK yet
    # (nothing sealed so far) suspend: the engine role may not mint one.
    assert bytes(row.token_hash) == hashlib.sha256(token.encode()).digest()
    assert row.token_enc is None
    # Fixed at prepare, so a callback that beats the activity's return still
    # reaches the child workflow that will wait for it (review).
    assert row.workflow_id == f"run-{run_id}-loop.1."

    assert await store.mark_suspended(ws_id, handle.token_id, {"job": "j-1"}) == "suspended"
    record = await store.load(ws_id, handle.token_id)
    assert record is not None
    assert (record.status, record.state, record.attempt) == ("suspended", {"job": "j-1"}, 2)

    # RLS: another workspace sees nothing and changes nothing.
    other_ws, _ = await _seed_run(admin_engine)
    assert await store.load(other_ws, handle.token_id) is None
    await store.revoke(other_ws, handle.token_id)
    assert (await store.load(ws_id, handle.token_id)).status == "suspended"  # type: ignore[union-attr]

    await store.revoke(ws_id, handle.token_id)
    await store.revoke(ws_id, handle.token_id)
    assert (await store.load(ws_id, handle.token_id)).status == "revoked"  # type: ignore[union-attr]
    assert await store.mark_suspended(ws_id, handle.token_id, {}) is None


@pytest.mark.asyncio
async def test_a_token_the_route_spent_first_stays_spent_and_gets_its_state(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    store = DbResumeTokenStore(
        engine_role_engine, EnvelopeCrypto(ROOT_KEY), public_url="https://t.example"
    )
    handle = await store.prepare(_request(ws_id, run_id))
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE resume_tokens SET status = 'spent' WHERE id = :id"),
            {"id": handle.token_id},
        )

    assert await store.mark_suspended(ws_id, handle.token_id, {"job": "j-2"}) == "spent"
    record = await store.load(ws_id, handle.token_id)
    assert record is not None and record.state == {"job": "j-2"}


@pytest.mark.asyncio
async def test_the_app_role_finds_a_row_by_hash_alone_and_may_only_spend_it(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    store = DbResumeTokenStore(
        engine_role_engine, EnvelopeCrypto(ROOT_KEY), public_url="https://t.example"
    )
    handle = await store.prepare(_request(ws_id, run_id))
    digest = token_hash(_token_of(handle.url)).hex()

    async with app_engine.begin() as conn:
        # No workspace context and no hash: the table reads as empty.
        assert (await conn.execute(text("SELECT count(*) FROM resume_tokens"))).scalar() == 0

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.resume_token_hash', :h, true)"),
            {"h": token_hash("rt_wrong").hex()},
        )
        assert (await conn.execute(text("SELECT count(*) FROM resume_tokens"))).scalar() == 0

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.resume_token_hash', :h, true)"), {"h": digest}
        )
        rows = (await conn.execute(text("SELECT id FROM resume_tokens"))).all()
        assert [str(row.id) for row in rows] == [handle.token_id]
        spent = await conn.execute(
            text(
                "UPDATE resume_tokens SET status = 'spent', spent_at = now(),"
                " spent_webhook_id = 'msg_1', event_ref = 'ws/x/resume/y/z'"
                " WHERE status IN ('prepared', 'suspended')"
            )
        )
        assert spent.rowcount == 1

    # Spending is all it may do: not the node's state, not a new row.
    for statement in (
        "UPDATE resume_tokens SET state = '{}'::jsonb",
        "UPDATE resume_tokens SET workflow_id = 'run-elsewhere'",
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with app_engine.begin() as conn:
                await conn.execute(
                    text("SELECT set_config('app.resume_token_hash', :h, true)"), {"h": digest}
                )
                await conn.execute(text(statement))
    with pytest.raises(DBAPIError, match="permission denied"):
        async with app_engine.begin() as conn:
            await conn.execute(text("DELETE FROM resume_tokens"))


@pytest.mark.asyncio
async def test_the_engine_role_cannot_spend_a_token(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws_id, run_id = await _seed_run(admin_engine)
    store = DbResumeTokenStore(
        engine_role_engine, EnvelopeCrypto(ROOT_KEY), public_url="https://t.example"
    )
    handle = await store.prepare(_request(ws_id, run_id))
    with pytest.raises(DBAPIError, match="permission denied"):
        async with engine_role_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_id}
            )
            await conn.execute(
                text("UPDATE resume_tokens SET spent_at = now() WHERE id = :id"),
                {"id": handle.token_id},
            )


@pytest.mark.asyncio
async def test_a_wait_token_is_kept_sealed_to_its_row(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    # `$execution.resume_url` shows a Wait node's URL again later in the run,
    # so that one token is sealed under the workspace DEK, bound by AAD.
    ws_id, run_id = await _seed_run(admin_engine)
    crypto = EnvelopeCrypto(ROOT_KEY)
    async with admin_engine.begin() as conn:  # the API mints a DEK on first seal
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_id})
        await crypto.encrypt(conn, ws_id, "first secret")
    store = DbResumeTokenStore(engine_role_engine, crypto, public_url="https://t.example")

    handle = await store.prepare(
        _request(ws_id, run_id).model_copy(update={"purpose": "wait_webhook"})
    )
    token = _token_of(handle.url)

    async with admin_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_id})
        sealed = (
            await conn.execute(
                text("SELECT token_enc FROM resume_tokens WHERE id = :id"), {"id": handle.token_id}
            )
        ).scalar_one()
        assert token.encode() not in bytes(sealed)
        assert (
            await crypto.decrypt(conn, ws_id, bytes(sealed), aad=_aad(ws_id, handle.token_id))
            == token
        )
        with pytest.raises(Exception):  # noqa: B017 — any AEAD failure will do
            await crypto.decrypt(conn, ws_id, bytes(sealed), aad=_aad(ws_id, str(uuid7())))


@pytest.mark.asyncio
async def test_a_wait_token_is_minted_once_and_can_mint_the_first_dek(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    # A workspace that has never sealed anything has no DEK, and the
    # worker must be able to create it (migration 1790570000).
    ws_id, run_id = await _seed_run(admin_engine)
    store = DbResumeTokenStore(
        engine_role_engine, EnvelopeCrypto(ROOT_KEY), public_url="https://t.example"
    )
    request = _request(ws_id, run_id).model_copy(update={"purpose": "wait_webhook"})

    first = await store.prepare_wait(request)
    again = await store.prepare_wait(request)
    assert (again.token_id, again.url) == (first.token_id, first.url)
    async with admin_engine.begin() as conn:
        keys = (
            await conn.execute(
                text("SELECT count(*) FROM workspace_keys WHERE workspace_id = :ws"), {"ws": ws_id}
            )
        ).scalar_one()
    assert keys == 1

    # An early callback spent it: the Wait must still find it, not mint another.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE resume_tokens SET status = 'spent' WHERE id = :id"), {"id": first.token_id}
        )
    assert (await store.prepare_wait(request)).token_id == first.token_id

    # Revoked is dead: the next ask mints a fresh one.
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE resume_tokens SET status = 'revoked' WHERE id = :id"),
            {"id": first.token_id},
        )
    assert (await store.prepare_wait(request)).token_id != first.token_id


@pytest.mark.asyncio
async def test_the_sweep_revokes_orphans_and_prunes_across_workspaces_as_the_engine_role(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    # The tamtree-system sweep has no workspace of its own: it must reach
    # every tenant's rows through RLS, one workspace at a time.
    store = DbResumeTokenStore(
        engine_role_engine, EnvelopeCrypto(ROOT_KEY), public_url="https://t.example"
    )
    ws_a, run_a = await _seed_run(admin_engine)
    ws_b, run_b = await _seed_run(admin_engine)
    orphan = (await store.prepare(_request(ws_a, run_a))).token_id
    fresh = (await store.prepare(_request(ws_a, run_a))).token_id
    early_wait = (
        await store.prepare(
            _request(ws_a, run_a).model_copy(update={"purpose": "wait_webhook", "node_id": "w"})
        )
    ).token_id
    old = (await store.prepare(_request(ws_b, run_b))).token_id
    now = datetime.now(UTC)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE resume_tokens SET created_at = :at WHERE id IN (:a, :b)"),
            {"at": now - timedelta(hours=2), "a": orphan, "b": early_wait},
        )
        await conn.execute(
            text(
                "UPDATE resume_tokens SET status = 'spent', expires_at = :at,"
                " event_ref = :ref WHERE id = :id"
            ),
            {"at": now - timedelta(days=31), "ref": f"ws/{ws_b}/resume/{run_b}/{old}", "id": old},
        )

    revoked, deleted, refs = await store.sweep(
        prepared_before=now - timedelta(hours=1),
        expired_before=now - timedelta(days=30),
        limit_per_workspace=100,
    )

    # Other tests' rows share the database, so count only these.
    assert revoked >= 1 and deleted >= 1
    assert f"ws/{ws_b}/resume/{run_b}/{old}" in refs
    assert (await store.load(ws_a, orphan)).status == "revoked"  # type: ignore[union-attr]
    assert (await store.load(ws_a, fresh)).status == "prepared"  # type: ignore[union-attr]
    assert (await store.load(ws_a, early_wait)).status == "prepared"  # type: ignore[union-attr]
    assert await store.load(ws_b, old) is None
