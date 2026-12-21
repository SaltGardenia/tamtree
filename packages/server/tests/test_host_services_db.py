"""The `HostServices` methods that need a live engine.

Each runs on the NOBYPASSRLS role that owns the table in production — `app_engine`
(`tamtree_app`) for credentials, `engine_role_engine` (`tamtree_engine`) for the
usage ledger — never the dev superuser. A cross-workspace assertion made on a
`rolbypassrls` connection proves nothing, because RLS is not enforcing there.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk.host import UsageEntry
from tamtree_server.auth.crypto import EnvelopeCrypto, credential_aad
from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider
from tamtree_server.platform.host_services import ServerHostServices
from tamtree_server.platform.settings import Settings

ROOT = b"\xa7" * 32


async def _seed_workspace(engine: AsyncEngine, label: str) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": label, "slug": f"{label}-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def _seed_credential(engine: AsyncEngine, workspace_id: str, secret: str) -> str:
    credential_id = str(uuid7())
    crypto = EnvelopeCrypto(ROOT)
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        blob = await crypto.encrypt(
            conn,
            workspace_id,
            f'{{"api_key":"{secret}"}}',
            aad=credential_aad(workspace_id, credential_id),
        )
        await conn.execute(
            text(
                "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                " VALUES (:id, :ws, 'k', 'api_key', :data)"
            ),
            {"id": credential_id, "ws": workspace_id, "data": blob},
        )
    return credential_id


def _host_with_credentials(engine: AsyncEngine) -> ServerHostServices:
    host = ServerHostServices(settings=Settings(), engine=engine)
    registry = PluginRegistry(host=host)
    registry.register(
        "tamtree.credential_providers",
        "envelope",
        EnvelopeEncryptionProvider(engine, EnvelopeCrypto(ROOT)),
        plugin="tamtree-server",
    )
    host.bind(registry)
    return host


@pytest.mark.asyncio
async def test_credential_resolves_within_the_workspace(app_engine: AsyncEngine) -> None:
    workspace_id = await _seed_workspace(app_engine, "hostcred")
    credential_id = await _seed_credential(app_engine, workspace_id, "s3cret")
    host = _host_with_credentials(app_engine)

    assert (await host.credential(workspace_id, credential_id))["api_key"] == "s3cret"


@pytest.mark.asyncio
async def test_credential_cannot_reach_another_workspace(app_engine: AsyncEngine) -> None:
    """BC-D: `workspace_id` is not a hint the plugin can lie its way around —
    the provider scopes the read, so another tenant's id is simply absent."""
    owner = await _seed_workspace(app_engine, "hostowner")
    intruder = await _seed_workspace(app_engine, "hostintruder")
    credential_id = await _seed_credential(app_engine, owner, "not-yours")
    host = _host_with_credentials(app_engine)

    with pytest.raises(KeyError):
        await host.credential(intruder, credential_id)


@pytest.mark.asyncio
async def test_ledger_appends_a_usage_row(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The ledger is the worker's table: `tamtree_engine` has
    SELECT/INSERT on it, `tamtree_app` has none. Seeded on the owner, written
    through the host on the role that actually writes it in production."""
    workspace_id = await _seed_workspace(admin_engine, "hostledger")
    run_id, flow_id = str(uuid7()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'ledger flow')"),
            {"id": flow_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'succeeded', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )

    host = ServerHostServices(settings=Settings(), engine=engine_role_engine)
    entry = UsageEntry(
        workspace_id=workspace_id,
        run_id=run_id,
        node_id="n1",
        provider="myvendor",
        model="m",
        tokens_in=10,
        tokens_out=5,
        cost_usd=0.25,
    )
    await host.ledger(entry)
    # Repeating it must not double-count: the NOT EXISTS guard absorbs the
    # at-least-once retry an activity boundary can produce.
    await host.ledger(entry)

    async with engine_role_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        rows = (
            await conn.execute(
                text(
                    "SELECT provider, tokens_in, tokens_out, cost_usd FROM usage_ledger"
                    " WHERE run_id = :run_id"
                ),
                {"run_id": run_id},
            )
        ).all()
    assert len(rows) == 1
    assert rows[0].provider == "myvendor"
    assert rows[0].tokens_in == 10
    assert float(rows[0].cost_usd) == 0.25


@pytest.mark.asyncio
async def test_ledger_never_raises_at_the_caller(engine_role_engine: AsyncEngine) -> None:
    """Best-effort by contract: losing a cost row must not fail the step."""
    host = ServerHostServices(settings=Settings(), engine=engine_role_engine)
    await host.ledger(
        UsageEntry(
            workspace_id=str(uuid.uuid4()),  # no such workspace — the FK will reject it
            run_id=str(uuid7()),
            node_id="n1",
        )
    )
