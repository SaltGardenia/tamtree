"""Hand-written audit events (the pieces the sweep can't reach).

- auth surface: `auth.login` success/denied, `auth.logout`, the new
  `POST /api/auth/password` route (`auth.password_change` + session
  revocation), and no generic sweep double for any of them;
- `/v1`: `flow.publish` and `run.trigger` rows carrying the api-key
  principal;
- engine-fired triggers: schedule-style + error-handler runs write
  `run.trigger` under the worker role; a budget-skipped fire writes a
  `budget.kill_switch` denied row;
- `PgAuditSink`: workspace-scoped entries land as attributed rows;
  instance-level entries (NULL workspace, migration 0036) land invisible to
  tenant reads; the boot inventory records every loaded plugin;
- credential decrypt-access: `EnvelopeEncryptionProvider.get` leaves a
  `credential.access` row keyed by `run_id`.
"""

import json
import uuid
from collections.abc import AsyncIterator
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.hooks import AuditEntry
from tamtree_server.audit.sink import PgAuditSink, record_plugin_inventory
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import EnvelopeEncryptionProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
PASSWORD = "correct horse ok"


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
        auth=AuthDeps(db=app_engine, jwt_secret="events-test-secret-0123456789abcd"),
    )


@pytest.fixture
async def owner(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    email = f"events-{uuid.uuid4().hex[:10]}@example.com"
    resp = await client.post(
        "/api/auth/register",
        json={"name": "Events Owner", "email": email, "password": PASSWORD},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    yield client, email
    await client.aclose()


async def _audit_rows(client: httpx.AsyncClient, action: str) -> list[dict[str, Any]]:
    resp = await client.get("/api/audit")
    assert resp.status_code == 200, resp.text
    return [row for row in resp.json()["items"] if row["action"] == action]


# -- auth surface ---------------------------------------------------------------


async def test_login_success_and_denied_rows(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, email = owner
    ok = await client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}, headers=CSRF
    )
    assert ok.status_code == 200, ok.text
    rows = await _audit_rows(client, "auth.login")
    assert len(rows) == 1  # registration itself is not a login
    assert rows[0]["outcome"] == "success"
    assert rows[0]["actor_user_id"] is not None
    assert rows[0]["actor_role"] == "owner"

    bad = await client.post(
        "/api/auth/login", json={"email": email, "password": "wrong password!"}, headers=CSRF
    )
    assert bad.status_code == 401
    rows = await _audit_rows(client, "auth.login")
    denied = [row for row in rows if row["outcome"] == "denied"]
    assert len(denied) == 1
    assert denied[0]["metadata"]["reason"] == "bad_password"

    # an unknown email has no workspace to attribute — no row, same 401 body
    unknown = await client.post(
        "/api/auth/login",
        json={"email": "nobody@example.com", "password": "wrong password!"},
        headers=CSRF,
    )
    assert unknown.status_code == 401
    assert unknown.json() == bad.json()
    assert len(await _audit_rows(client, "auth.login")) == 2


async def test_logout_writes_a_row(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, email = owner
    assert (await client.post("/api/auth/logout", headers=CSRF)).status_code == 204
    # the logout cleared the session cookie — sign back in to read the trail
    ok = await client.post(
        "/api/auth/login", json={"email": email, "password": PASSWORD}, headers=CSRF
    )
    assert ok.status_code == 200, ok.text
    rows = await _audit_rows(client, "auth.logout")
    assert len(rows) == 1
    assert rows[0]["actor_user_id"] is not None


async def test_password_change_audits_and_revokes_other_sessions(
    ws_app: FastAPI, owner: tuple[httpx.AsyncClient, str]
) -> None:
    client, email = owner
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as other:
        login = await other.post(
            "/api/auth/login", json={"email": email, "password": PASSWORD}, headers=CSRF
        )
        assert login.status_code == 200, login.text

        denied = await client.post(
            "/api/auth/password",
            json={"current_password": "not my password!", "new_password": "brand new pass 9"},
            headers=CSRF,
        )
        assert denied.status_code == 403, denied.text
        denied_rows = [
            row
            for row in await _audit_rows(client, "auth.password_change")
            if row["outcome"] == "denied"
        ]
        assert len(denied_rows) == 1
        assert denied_rows[0]["metadata"]["reason"] == "bad_current_password"

        changed = await client.post(
            "/api/auth/password",
            json={"current_password": PASSWORD, "new_password": "brand new pass 9"},
            headers=CSRF,
        )
        assert changed.status_code == 204, changed.text

        # The token_version bump revoked the other live session…
        assert (await other.get("/api/auth/me")).status_code == 401
    # …while the changing client got a fresh cookie and stays signed in.
    rows = await _audit_rows(client, "auth.password_change")
    assert [row["outcome"] for row in rows].count("success") == 1
    # the sweep skipped the auth surface — no generic derived row
    assert await _audit_rows(client, "auth.password") == []
    relogin = await client.post(
        "/api/auth/login", json={"email": email, "password": "brand new pass 9"}, headers=CSRF
    )
    assert relogin.status_code == 200, relogin.text


# -- /v1 key-authenticated surface ----------------------------------------------


async def test_v1_publish_and_run_write_attributed_rows(
    owner: tuple[httpx.AsyncClient, str],
    engine_role_engine: AsyncEngine,
) -> None:
    client, _ = owner
    workspace_id = (await client.get("/api/auth/me")).json()["workspace_id"]

    definition = {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
            {
                "id": "greet",
                "type": "tamtree.set",
                "position": [1.0, 0.0],
                "params": {"fields": {"greeting": "hello"}},
            },
        ],
        "connections": [{"from_node": "start", "to_node": "greet"}],
        "nodes_in_order": ["start", "greet"],
    }
    # Flow + run DML is engine-role territory while the audit read
    # lives with the app role — in production one DB user holds both, so the
    # role-split test drives the /v1 writes through an injected-mode app on
    # the worker role, sharing the same database and workspace.
    registry = PluginRegistry()
    registry.discover()
    engine_app = create_app(
        V1Deps(db=engine_role_engine, registry=registry, workspace_id=workspace_id)
    )
    transport = httpx.ASGITransport(app=engine_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as injected:
        created = await injected.post(
            "/v1/flows", json={"name": "events flow", "definition": definition}
        )
        assert created.status_code == 201, created.text
        flow_id = created.json()["id"]
        published = await injected.post(f"/v1/flows/{flow_id}/publish")
        assert published.status_code == 200, published.text
        # temporal is not wired — the 500 lands *after* the run row and its
        # audit row committed, which is the point being proven.
        ran = await injected.post(f"/v1/flows/{flow_id}/run")
        assert ran.status_code == 500

    publish_rows = [
        row
        for row in await _audit_rows(client, "flow.publish")
        if row["metadata"].get("surface") == "v1"
    ]
    assert len(publish_rows) == 1
    assert publish_rows[0]["target_id"] == flow_id
    assert publish_rows[0]["actor_user_id"] is None
    # injected mode has no api key — the fallback system principal is kept
    assert publish_rows[0]["metadata"]["principal"] == "system:v1"

    run_rows = [
        row
        for row in await _audit_rows(client, "run.trigger")
        if row["metadata"].get("surface") == "v1"
    ]
    assert len(run_rows) == 1
    assert run_rows[0]["metadata"]["trigger"] == "api"
    assert run_rows[0]["target_id"] == flow_id


async def test_record_audit_keeps_api_key_principals(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Key-authenticated `/v1` calls attribute their rows via the principal
    stash (no `users` row to point at) — the exact context `_v1_auth` builds."""
    from tamtree_kernel.hooks import WorkspaceContext
    from tamtree_server.audit.writer import record_audit

    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
    async with app_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_id})
        await record_audit(
            conn,
            WorkspaceContext(
                workspace_id=ws_id, principal="api_key:abc12345", role=None, scopes=["admin"]
            ),
            action="run.trigger",
            target_type="flow",
            target_id="flow-1",
            metadata={"trigger": "api", "surface": "v1"},
        )
    rows = await _admin_rows(admin_engine, ws_id, "run.trigger")
    assert len(rows) == 1
    assert rows[0]["actor_user_id"] is None
    assert rows[0]["metadata"]["principal"] == "api_key:abc12345"


# -- engine-fired triggers (worker role) ------------------------------------------


@pytest.fixture
async def seeded_flow(admin_engine: AsyncEngine) -> tuple[str, str]:
    """(workspace_id, flow_id) — a published, active pipeline."""
    ws_id, flow_id, version_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    definition = (
        '{"api_version": "tamtree.dev/v1", "flow_type": "pipeline", "nodes": [],'
        ' "connections": [], "nodes_in_order": []}'
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, is_active)"
                " VALUES (:id, :ws, 'fired', true)"
            ),
            {"id": flow_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version,"
                " definition, status)"
                " VALUES (:id, :ws, :flow, 1, CAST(:def AS jsonb), 'published')"
            ),
            {"id": version_id, "ws": ws_id, "flow": flow_id, "def": definition},
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": flow_id},
        )
    return ws_id, flow_id


async def _admin_rows(
    admin_engine: AsyncEngine, ws_id: str | None, action: str
) -> list[dict[str, Any]]:
    async with admin_engine.connect() as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT * FROM audit_log WHERE action = :action"
                        " AND workspace_id IS NOT DISTINCT FROM CAST(:ws AS uuid)"
                        " ORDER BY created_at"
                    ),
                    {"action": action, "ws": ws_id},
                )
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


async def test_engine_fired_triggers_write_run_trigger_rows(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, seeded_flow: tuple[str, str]
) -> None:
    ws_id, flow_id = seeded_flow
    store = PostgresRunStore(engine_role_engine)

    fired = await store.create_triggered_run(
        ws_id, flow_id, "schedule", idempotency_key=f"sched:{flow_id}:1"
    )
    assert fired is not None
    # the replayed fire hands back the original run and never re-audits
    replay = await store.create_triggered_run(
        ws_id, flow_id, "schedule", idempotency_key=f"sched:{flow_id}:1"
    )
    assert replay is not None and replay.run_id == fired.run_id
    rows = await _admin_rows(admin_engine, ws_id, "run.trigger")
    assert len(rows) == 1
    assert rows[0]["actor_role"] == "system"
    assert rows[0]["metadata"] == {"run_id": fired.run_id, "trigger": "schedule"}

    error_run = await store.create_error_run(
        ws_id, flow_id, failed_run_id=fired.run_id, idempotency_key=f"errflow:{fired.run_id}"
    )
    assert error_run is not None
    rows = await _admin_rows(admin_engine, ws_id, "run.trigger")
    assert len(rows) == 2
    assert rows[1]["metadata"]["trigger"] == "error"
    assert rows[1]["metadata"]["failed_run_id"] == fired.run_id


async def test_budget_skipped_fire_writes_kill_switch_row(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, seeded_flow: tuple[str, str]
) -> None:
    ws_id, flow_id = seeded_flow
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO budgets (workspace_id, monthly_limit_usd, enabled)"
                " VALUES (:ws, 0, true)"
            ),
            {"ws": ws_id},
        )
    store = PostgresRunStore(engine_role_engine)
    skipped = await store.create_triggered_run(
        ws_id, flow_id, "schedule", idempotency_key=f"sched:{flow_id}:budget"
    )
    assert skipped is None
    rows = await _admin_rows(admin_engine, ws_id, "budget.kill_switch")
    assert len(rows) == 1
    assert rows[0]["outcome"] == "denied"
    assert rows[0]["actor_role"] == "system"
    assert rows[0]["metadata"] == {"trigger": "schedule", "reason": "fire_skipped"}
    assert await _admin_rows(admin_engine, ws_id, "run.trigger") == []


# -- PgAuditSink + boot inventory ------------------------------------------


async def test_pg_audit_sink_workspace_and_instance_rows(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    ws_id, user_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
    sink = PgAuditSink(app_engine)
    await sink.record(
        AuditEntry(
            workspace_id=ws_id,
            principal=f"user:{user_id}",
            action="budget.kill_switch",
            resource_type="run",
            resource_id="run-1",
            detail={"flow_id": "f-1"},
        )
    )
    rows = await _admin_rows(admin_engine, ws_id, "budget.kill_switch")
    assert len(rows) == 1
    assert str(rows[0]["actor_user_id"]) == user_id
    assert rows[0]["target_type"] == "run"
    assert rows[0]["metadata"] == {"flow_id": "f-1"}

    # instance-level entry (migration 0036): NULL workspace, written under
    # the NOBYPASSRLS app role, invisible to any tenant-scoped read.
    marker = f"instance-{uuid.uuid4().hex[:8]}"
    await sink.record(
        AuditEntry(
            workspace_id=None,
            principal="system:boot",
            action="plugin.inventory",
            resource_type="instance",
            detail={"marker": marker},
        )
    )
    instance_rows = [
        row
        for row in await _admin_rows(admin_engine, None, "plugin.inventory")
        if row["metadata"].get("marker") == marker
    ]
    assert len(instance_rows) == 1
    assert instance_rows[0]["actor_role"] == "system"
    async with app_engine.connect() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_id})
        visible = (
            await conn.execute(text("SELECT count(*) FROM audit_log WHERE workspace_id IS NULL"))
        ).scalar_one()
    assert visible == 0


async def test_boot_plugin_inventory_lists_loaded_plugins(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    registry = PluginRegistry()
    registry.discover()
    sink = PgAuditSink(app_engine)
    await record_plugin_inventory(sink, registry, component="api")
    rows = [
        row
        for row in await _admin_rows(admin_engine, None, "plugin.inventory")
        if row["metadata"].get("component") == "api"
    ]
    assert rows, "no inventory row written"
    plugins = rows[-1]["metadata"]["plugins"]
    assert plugins, "discovered registry produced an empty inventory"
    names = {plugin["name"] for plugin in plugins}
    assert "tamtree-server" in names
    for plugin in plugins:
        assert plugin["version"]
        assert len(plugin["manifest_sha256"]) == 64
        # The inventory names the deployment config each plugin reads, so
        # the record stays honest about it. Present on every row, even empty.
        assert isinstance(plugin["settings"], list)


async def test_boot_inventory_records_declared_settings_by_name_only(
    app_engine: AsyncEngine, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Names, never values. Writing the values would turn the audit record
    that exists for honesty into a config leak of its own."""
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "data" / "settingsplugin"))
    monkeypatch.setenv("TAMTREE_PLUGIN_SETTINGSPLUGIN_ENDPOINT", "https://acme.internal")
    registry = PluginRegistry()
    registry.discover(
        lambda: [
            EntryPoint(
                name="settingsplugin",
                value="tamtree_settingsplugin:register",
                group="tamtree.plugins",
            )
        ]
    )
    sink = PgAuditSink(app_engine)
    await record_plugin_inventory(sink, registry, component="api")
    rows = await _admin_rows(admin_engine, None, "plugin.inventory")
    plugins = rows[-1]["metadata"]["plugins"]
    declared = next(p for p in plugins if p["name"] == "settingsplugin")
    assert declared["settings"] == [
        "TAMTREE_PLUGIN_SETTINGSPLUGIN_ENDPOINT",
        "TAMTREE_PLUGIN_SETTINGSPLUGIN_TIMEOUT_S",
    ]
    assert "https://acme.internal" not in json.dumps(rows[-1]["metadata"])


# -- credential decrypt-access -----------------------------------------------------


async def test_credential_access_row_is_keyed_by_run(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    ws_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
    provider = EnvelopeEncryptionProvider(app_engine, EnvelopeCrypto(b"\x07" * 32))
    async with app_engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws_id})
        credential_id = await provider.create(
            conn, ws_id, name="events", type_="slack_api", data={"token": "s3cret"}
        )
    run_id = str(uuid.uuid4())
    assert await provider.get(ws_id, credential_id, run_id=run_id) == {"token": "s3cret"}
    rows = await _admin_rows(admin_engine, ws_id, "credential.access")
    assert len(rows) == 1
    assert rows[0]["target_id"] == credential_id
    assert rows[0]["actor_role"] == "system"
    assert rows[0]["metadata"] == {"type": "slack_api", "run_id": run_id}
    # a non-run access (credential test, admin surfaces) still leaves a row
    await provider.get(ws_id, credential_id)
    rows = await _admin_rows(admin_engine, ws_id, "credential.access")
    assert len(rows) == 2
    assert "run_id" not in rows[1]["metadata"]
