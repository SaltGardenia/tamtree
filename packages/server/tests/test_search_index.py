"""The trigger-maintained global search index.

Writes go through the real API (studio runs as `tamtree_engine`, skills and
agents as `tamtree_app`), then the index is read as the owner. Covered: every
registered kind's tables carry a trigger; a committed write is searchable and a
rolled-back one leaves nothing; renames cascade; reconcile and reindex repair
the index for one workspace only; runtime roles cannot write it directly.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.knowledge.search_index import (
    SEARCH_KINDS,
    PgSearchIndexMaintainer,
    reconcile,
    reindex,
)
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "parse_invoice_pdf",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "parse_invoice_pdf"}],
    "nodes_in_order": ["start", "parse_invoice_pdf"],
}

SKILL = """---
name: vendor-lookup
description: Finds the vendor for an invoice.
---
# Vendor lookup
Look the vendor up.
"""


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def ws_app(
    engine_role_engine: AsyncEngine, app_engine: AsyncEngine, registry: PluginRegistry
) -> FastAPI:
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="search-test-secret-0123456789abcd"),
    )


@pytest.fixture
def app_role_app(app_engine: AsyncEngine, registry: PluginRegistry) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="search-test-secret-0123456789abcd"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Searcher",
            "email": f"search-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    return client, str(register.json()["workspace_id"])


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _register(ws_app)
    yield client, workspace_id
    await client.aclose()


@pytest.fixture
async def app_api(app_role_app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    client, workspace_id = await _register(app_role_app)
    yield client, workspace_id
    await client.aclose()


async def _rows(engine: AsyncEngine, workspace_id: str, kind: str) -> list[Any]:
    async with engine.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT entity_id, title, subtitle, keywords, body, url, meta"
                " FROM search_documents WHERE workspace_id = :ws AND kind = :kind"
                " ORDER BY title"
            ),
            {"ws": workspace_id, "kind": kind},
        )
        return list(result)


async def test_every_registered_kind_has_its_triggers(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT DISTINCT c.relname FROM pg_trigger t"
                " JOIN pg_class c ON c.oid = t.tgrelid"
                " WHERE NOT t.tgisinternal AND t.tgname LIKE 'search\\_%'"
            )
        )
        triggered = {row[0] for row in rows}
    for kind in SEARCH_KINDS.values():
        assert kind.table in kind.trigger_tables, kind.key
        missing = set(kind.trigger_tables) - triggered
        assert not missing, f"kind {kind.key!r}: no search trigger on {sorted(missing)}"


async def test_reindex_accepts_exactly_the_registered_kinds(admin_engine: AsyncEngine) -> None:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        for kind in SEARCH_KINDS:
            assert await reindex(conn, workspace_id, kind) == 0
    with pytest.raises(DBAPIError):
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("SELECT search_reindex(CAST(:ws AS uuid), 'nope')"), {"ws": workspace_id}
            )


async def test_flow_write_is_searchable_and_delete_removes_it(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    created = await client.post(
        "/api/flows",
        json={
            "name": "Invoice triage",
            "description": "Sends invoices to finance",
            "definition": DEFINITION,
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    flow_id = created.json()["id"]

    [row] = await _rows(admin_engine, workspace_id, "flow")
    assert row.entity_id == flow_id
    assert row.title == "Invoice triage"
    assert row.url == f"/flows/{flow_id}/edit"
    assert "parse invoice pdf" in row.keywords
    assert "manual trigger" in row.keywords
    assert row.body == "Sends invoices to finance"
    assert row.meta["trigger"] == "tamtree.manual_trigger"
    assert row.meta["published"] is False

    # Typo-tolerant on the title, stemmed on the body. A one-letter typo in a
    # seven-letter word scores 0.57, under the 0.6 default; the query lowers
    # the threshold per transaction the same way (the GIN index still serves it).
    async with admin_engine.begin() as conn:
        await conn.execute(text("SET LOCAL pg_trgm.word_similarity_threshold = 0.5"))
        typo = await conn.scalar(
            text(
                "SELECT count(*) FROM search_documents"
                " WHERE workspace_id = :ws AND 'invoce' <% title"
            ),
            {"ws": workspace_id},
        )
        stemmed = await conn.scalar(
            text(
                "SELECT count(*) FROM search_documents WHERE workspace_id = :ws"
                " AND tsv @@ websearch_to_tsquery('english', 'sending invoice')"
            ),
            {"ws": workspace_id},
        )
    assert typo == 1 and stemmed == 1

    renamed = await client.put(
        f"/api/flows/{flow_id}", json={"name": "Invoice routing"}, headers=CSRF
    )
    assert renamed.status_code == 200, renamed.text
    [row] = await _rows(admin_engine, workspace_id, "flow")
    assert row.title == "Invoice routing"

    deleted = await client.delete(f"/api/flows/{flow_id}", headers=CSRF)
    assert deleted.status_code == 204, deleted.text
    assert await _rows(admin_engine, workspace_id, "flow") == []


async def test_folder_and_tags_feed_the_flow_row(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    flow = (
        await client.post(
            "/api/flows", json={"name": "Payables", "definition": DEFINITION}, headers=CSRF
        )
    ).json()
    project = (await client.post("/api/projects", json={"name": "Finance"}, headers=CSRF)).json()
    folder = (
        await client.post(
            "/api/folders", json={"name": "AP", "project_id": project["id"]}, headers=CSRF
        )
    ).json()
    tag = (await client.post("/api/tags", json={"name": "quarterly"}, headers=CSRF)).json()
    assigned = await client.put(
        f"/api/flows/{flow['id']}/organization",
        json={"folder_id": folder["id"], "tag_ids": [tag["id"]]},
        headers=CSRF,
    )
    assert assigned.status_code == 200, assigned.text

    [row] = await _rows(admin_engine, workspace_id, "flow")
    assert row.subtitle == "Finance \u203a AP"
    assert "quarterly" in row.keywords

    renamed = await client.patch(
        f"/api/folders/{folder['id']}",
        json={"name": "Payables", "project_id": project["id"]},
        headers=CSRF,
    )
    assert renamed.status_code == 200, renamed.text
    [row] = await _rows(admin_engine, workspace_id, "flow")
    assert row.subtitle == "Finance \u203a Payables"


async def test_rolled_back_write_leaves_no_row(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, api: tuple[httpx.AsyncClient, str]
) -> None:
    _, workspace_id = api
    async with engine_role_engine.connect() as conn:
        tx = await conn.begin()
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text("INSERT INTO flows (workspace_id, name) VALUES (:ws, 'Never saved')"),
            {"ws": workspace_id},
        )
        visible = await conn.scalar(
            text("SELECT count(*) FROM search_documents WHERE title = 'Never saved'")
        )
        assert visible == 1  # same transaction: searchable before commit
        await tx.rollback()
    assert await _rows(admin_engine, workspace_id, "flow") == []


async def test_agent_carries_its_skills_and_a_skill_rename_cascades(
    app_api: tuple[httpx.AsyncClient, str], app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    client, workspace_id = app_api
    skill = await client.post("/api/skills", json={"content_md": SKILL}, headers=CSRF)
    assert skill.status_code == 201, skill.text
    skill_out = skill.json()
    agent = await client.post(
        "/api/agents",
        json={
            "name": "AP clerk",
            "instructions": "Match invoices to purchase orders.",
            "skill_version_ids": [skill_out["skill_version_id"]],
        },
        headers=CSRF,
    )
    assert agent.status_code == 201, agent.text

    [skill_row] = await _rows(admin_engine, workspace_id, "skill")
    assert skill_row.title == "vendor-lookup"
    assert skill_row.body == "Finds the vendor for an invoice."
    [agent_row] = await _rows(admin_engine, workspace_id, "agent")
    assert agent_row.keywords == "vendor-lookup"
    assert agent_row.subtitle == "Agent · 1 skill"
    assert "purchase orders" in agent_row.body

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text("UPDATE skills SET name = 'supplier-lookup' WHERE id = :id"),
            {"id": skill_out["id"]},
        )
    [agent_row] = await _rows(admin_engine, workspace_id, "agent")
    assert agent_row.keywords == "supplier-lookup"


async def test_template_row(admin_engine: AsyncEngine, api: tuple[httpx.AsyncClient, str]) -> None:
    _, workspace_id = api
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO templates (workspace_id, name, slug, version, manifest, catalog,"
                " package_key) VALUES (:ws, 'invoice-pack', 'invoice-pack', '1.0.0', '{}',"
                " CAST(:catalog AS jsonb), 'k')"
            ),
            {
                "ws": workspace_id,
                "catalog": '{"title": "Invoice pack", "summary": "Route invoices",'
                ' "category": "finance", "integrations": ["gmail", "slack"]}',
            },
        )
    [row] = await _rows(admin_engine, workspace_id, "template")
    assert row.title == "Invoice pack"
    assert row.url == "/templates/workspace/invoice-pack"
    assert "gmail" in row.keywords and "finance" in row.keywords


async def test_reconcile_and_reindex_repair_one_workspace_only(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    for name in ("Alpha", "Beta"):
        created = await client.post(
            "/api/flows", json={"name": name, "definition": DEFINITION}, headers=CSRF
        )
        assert created.status_code == 201, created.text
    other_ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'Other', :slug)"),
            {"id": other_ws, "slug": f"other-{other_ws[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (workspace_id, name) VALUES (:ws, 'Other flow')"),
            {"ws": other_ws},
        )
        # Simulate a missed trigger and an orphan.
        await conn.execute(
            text("DELETE FROM search_documents WHERE workspace_id = :ws AND title = 'Alpha'"),
            {"ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO search_documents (workspace_id, kind, entity_id, title, url,"
                " updated_at) VALUES (:ws, 'flow', :id, 'Ghost', '/x', now())"
            ),
            {"ws": workspace_id, "id": str(uuid.uuid4())},
        )
    async with admin_engine.begin() as conn:
        counts = {c.kind: c for c in await reconcile(conn, workspace_id)}
    assert (counts["flow"].inserted, counts["flow"].deleted) == (1, 1)
    assert [r.title for r in await _rows(admin_engine, workspace_id, "flow")] == ["Alpha", "Beta"]

    async with admin_engine.begin() as conn:
        assert await reindex(conn, workspace_id) == 2
    assert [r.title for r in await _rows(admin_engine, other_ws, "flow")] == ["Other flow"]


async def test_maintainer_runs_as_the_engine_role(
    engine_role_engine: AsyncEngine, api: tuple[httpx.AsyncClient, str]
) -> None:
    workspaces, inserted, deleted = await PgSearchIndexMaintainer(
        engine_role_engine
    ).reconcile_all()
    assert workspaces >= 1
    assert inserted >= 0 and deleted >= 0


async def test_runtime_roles_cannot_write_the_index(
    app_engine: AsyncEngine, engine_role_engine: AsyncEngine, api: tuple[httpx.AsyncClient, str]
) -> None:
    _, workspace_id = api
    for engine in (app_engine, engine_role_engine):
        with pytest.raises(DBAPIError, match="permission denied"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("SELECT set_config('app.workspace_id', :ws, true)"),
                    {"ws": workspace_id},
                )
                await conn.execute(
                    text(
                        "INSERT INTO search_documents (workspace_id, kind, entity_id, title,"
                        " url, updated_at) VALUES (:ws, 'flow', 'x', 'x', '/x', now())"
                    ),
                    {"ws": workspace_id},
                )
        with pytest.raises(DBAPIError, match="permission denied"):
            async with engine.begin() as conn:
                await conn.execute(
                    text("SELECT search_reindex(CAST(:ws AS uuid))"), {"ws": workspace_id}
                )


# -- the remaining kinds (migration 1795300000) ------------------------------

SECRET = "sk-live-NEVER-INDEX-0f3c9a"


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'S4', :slug)"),
            {"id": ws, "slug": f"s4-{ws[:8]}"},
        )
    return ws


async def _exec(admin_engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with admin_engine.begin() as conn:
        result = await conn.execute(text(sql), params)
        return result.scalar() if result.returns_rows else None


async def test_sql_sources_match_the_registry(admin_engine: AsyncEngine) -> None:
    async with admin_engine.connect() as conn:
        rows = (await conn.execute(text("SELECT kind, tbl FROM search_sources()"))).all()
    assert {r.kind: r.tbl for r in rows} == {k.key: k.table for k in SEARCH_KINDS.values()}


def test_credential_sql_never_reads_the_secret_columns() -> None:
    from pathlib import Path

    import tamtree_server

    path = Path(tamtree_server.__file__).parent / "migrations/search/v2/30_credential.sql"
    code = "\n".join(
        line for line in path.read_text().splitlines() if not line.lstrip().startswith("--")
    )
    for column in ("data_enc", "oauth_state"):
        assert column not in code


async def test_credential_row_carries_name_and_type_only(admin_engine: AsyncEngine) -> None:
    ws = await _workspace(admin_engine)
    cred = await _exec(
        admin_engine,
        "INSERT INTO credentials (workspace_id, name, type, data_enc, oauth_state)"
        " VALUES (:ws, 'Stripe live', 'stripe_api', convert_to(:secret, 'UTF8'),"
        " jsonb_build_object('token', CAST(:secret AS text))) RETURNING id::text",
        ws=ws,
        secret=SECRET,
    )
    (row,) = await _rows(admin_engine, ws, "credential")
    assert (row.entity_id, row.title, row.url) == (cred, "Stripe live", f"/credentials/{cred}/edit")
    assert row.meta == {"type": "stripe_api"}
    async with admin_engine.connect() as conn:
        dump = await conn.scalar(
            text("SELECT row_to_json(d)::text FROM search_documents d WHERE entity_id = :id"),
            {"id": cred},
        )
    assert SECRET not in dump
    # A token refresh does not touch the row; a rename does.
    await _exec(
        admin_engine,
        "UPDATE credentials SET data_enc = convert_to('rotated', 'UTF8') WHERE id = :id",
        id=cred,
    )
    await _exec(admin_engine, "UPDATE credentials SET name = 'Stripe prod' WHERE id = :id", id=cred)
    assert [r.title for r in await _rows(admin_engine, ws, "credential")] == ["Stripe prod"]


async def test_knowledge_base_indexes_document_titles_unless_restricted(
    admin_engine: AsyncEngine,
) -> None:
    ws = await _workspace(admin_engine)
    kb = await _exec(
        admin_engine,
        "INSERT INTO knowledge_bases (workspace_id, name, description)"
        " VALUES (:ws, 'Sales KB', 'Everything sales') RETURNING id::text",
        ws=ws,
    )
    await _exec(
        admin_engine,
        "INSERT INTO kb_documents (workspace_id, kb_id, source_kind, title)"
        " SELECT :ws, CAST(:kb AS uuid), 'upload', t"
        "   FROM unnest(ARRAY['Q3 pricing deck', 'Discount matrix']) t",
        ws=ws,
        kb=kb,
    )
    (row,) = await _rows(admin_engine, ws, "knowledge")
    assert row.url == f"/knowledge/{kb}"
    assert "Q3 pricing deck" in row.body and "Discount matrix" in row.body

    await _exec(admin_engine, "UPDATE knowledge_bases SET restricted = true WHERE id = :id", id=kb)
    (row,) = await _rows(admin_engine, ws, "knowledge")
    assert row.body == "Everything sales"
    assert row.meta["restricted"] is True

    await _exec(admin_engine, "DELETE FROM knowledge_bases WHERE id = :id", id=kb)
    assert await _rows(admin_engine, ws, "knowledge") == []


async def test_asset_trash_and_restore(admin_engine: AsyncEngine) -> None:
    ws = await _workspace(admin_engine)
    asset = await _exec(
        admin_engine,
        "INSERT INTO assets (workspace_id, name, kind, mime_type, size_bytes, storage_key,"
        " metadata) VALUES (:ws, 'logo-dark.png', 'image', 'image/png', 1024, 'k',"
        ' \'{"tags": ["brand"]}\') RETURNING id::text',
        ws=ws,
    )
    (row,) = await _rows(admin_engine, ws, "asset")
    assert "brand" in row.keywords and row.meta["asset_kind"] == "image"
    await _exec(admin_engine, "UPDATE assets SET last_used_at = now() WHERE id = :id", id=asset)
    await _exec(admin_engine, "UPDATE assets SET deleted_at = now() WHERE id = :id", id=asset)
    assert await _rows(admin_engine, ws, "asset") == []
    async with admin_engine.begin() as conn:
        counts = {c.kind: c for c in await reconcile(conn, ws)}
    assert (counts["asset"].inserted, counts["asset"].deleted) == (0, 0)
    await _exec(admin_engine, "UPDATE assets SET deleted_at = NULL WHERE id = :id", id=asset)
    assert [r.title for r in await _rows(admin_engine, ws, "asset")] == ["logo-dark.png"]


async def test_versioned_kinds_index_the_active_version(admin_engine: AsyncEngine) -> None:
    ws = await _workspace(admin_engine)
    for table, versions, kind in (
        ("personas", "persona_versions", "persona"),
        ("policies", "policy_versions", "policy"),
    ):
        fk = "persona_id" if kind == "persona" else "policy_id"
        entity = await _exec(
            admin_engine,
            f"INSERT INTO {table} (workspace_id, name) VALUES (:ws, 'Tone') RETURNING id::text",
            ws=ws,
        )
        version = await _exec(
            admin_engine,
            f"INSERT INTO {versions} (workspace_id, {fk}, version, content_md)"
            " VALUES (:ws, CAST(:e AS uuid), 1, 'Always answer in a warm register')"
            " RETURNING id::text",
            ws=ws,
            e=entity,
        )
        (row,) = await _rows(admin_engine, ws, kind)
        assert row.body is None
        await _exec(
            admin_engine,
            f"UPDATE {table} SET active_version_id = CAST(:v AS uuid) WHERE id = :e",
            v=version,
            e=entity,
        )
        (row,) = await _rows(admin_engine, ws, kind)
        assert row.body == "Always answer in a warm register", kind


async def test_reindex_and_reconcile_cover_every_new_kind(admin_engine: AsyncEngine) -> None:
    ws = await _workspace(admin_engine)
    await _exec(
        admin_engine,
        "INSERT INTO model_profiles (workspace_id, name, provider, model)"
        " VALUES (:ws, 'Fast', 'anthropic', 'claude-haiku-5-5')",
        ws=ws,
    )
    await _exec(
        admin_engine,
        "INSERT INTO model_collections (workspace_id, slug, name) VALUES (:ws, 'cheap', 'Cheap')",
        ws=ws,
    )
    await _exec(
        admin_engine, "INSERT INTO eval_suites (workspace_id, name) VALUES (:ws, 'Refunds')", ws=ws
    )
    (model,) = await _rows(admin_engine, ws, "model")
    assert "haiku" in model.keywords and model.subtitle == "anthropic · claude-haiku-5-5"
    await _exec(admin_engine, "DELETE FROM search_documents WHERE workspace_id = :ws", ws=ws)
    async with admin_engine.begin() as conn:
        counts = {c.kind: c.inserted for c in await reconcile(conn, ws)}
    assert set(counts) == set(SEARCH_KINDS)
    assert (counts["model"], counts["model_collection"], counts["eval"]) == (1, 1, 1)
    async with admin_engine.begin() as conn:
        assert await reindex(conn, ws) == 3
        assert await reindex(conn, ws, "eval") == 1
