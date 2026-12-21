"""Template provenance (`template_installs` /
`template_install_resources`, migration `0089`, and the two read APIs over
them):

- grants: `tamtree_app` holds full CRUD on both tables (the pinned matrix in);
  `tamtree_engine` holds SELECT only, added in migration `0093` once the
  studio flow listing itself started reading provenance; `tamtree_ai` still
  holds nothing;
- RLS: a workspace cannot read another workspace's installs;
- an import records one `template_installs` row and one
  `template_install_resources` row per created resource, matching
  `InstallResult`'s counts;
- a failing (re)install rolls back the provenance rows with everything else
  (the `0035` guarantee, re-asserted for the new tables);
- an imported skill's `skill_source_refs.source_name` is the package name
  (the `upsert_source_ref` call in `templates/install.py:_install_skills`);
- `GET /api/templates/installs` / `installs/{id}`: shapes, resource
  `display_name`/`exists`, tombstone on a deleted resource, 404 on an unknown
  id, RLS through the route (not just the table);
- `GET /api/templates/origin/{kind}/{resource_id}`: 200 shape, 404 on no
  recorded origin.

 (the UI) are a later batch.
"""

import dataclasses
import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.templates.api import _RESOURCE_KIND_FIELDS, _known_kind
from tamtree_server.templates.package_io import InstallResult
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import install_memory_store

CSRF = {"X-Tamtree-Client": "studio"}
TABLES = ("template_installs", "template_install_resources")
VERBS = ("SELECT", "INSERT", "UPDATE", "DELETE")


# Own fixtures rather than importing `test_templates.py`'s: cross-file reuse in
# this suite is by importing plain helper functions and calling them directly
# (see `test_budget_402.py`'s `_activated_flow` imports), not by importing
# fixtures for pytest injection — that would bind `exporter`/`importer` at
# module scope, colliding with every test below that needs the same name as
# its own parameter. Same convention as `test_skill_provenance.py`'s own
# `ws_app`. Installs the memory store (unlike that file's minimal `ws_app`)
# because the gallery packages here include a `KnowledgeBase` resource.
@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="prov-tpl-test-secret-0123456789ab"),
    )


async def _register(ws_app: FastAPI, tag: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": f"Provenance {tag}",
            "email": f"prov-tpl-{tag}-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return client


@pytest.fixture
async def exporter(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app, "exporter")
    yield client
    await client.aclose()


@pytest.fixture
async def importer(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register(ws_app, "importer")
    yield client
    await client.aclose()


# -- The pinned grant matrix ------------------------------------------------


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("verb", VERBS)
async def test_app_role_holds_full_crud(app_engine: AsyncEngine, table: str, verb: str) -> None:
    """The `/api/templates` control plane is the only writer."""
    async with app_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege('tamtree_app', :t, :v)"),
                {"t": table, "v": verb},
            )
        ).scalar_one()
    assert held, f"tamtree_app needs {verb} on {table}"


@pytest.mark.parametrize("table", TABLES)
async def test_engine_role_holds_read_only(engine_role_engine: AsyncEngine, table: str) -> None:
    """Migration `0093`: the studio flow listing reads provenance now too —
    `_FLOW_SELECT`'s LATERAL join (follow-on, `/flows` grouping) runs on
    the `tamtree_engine` connection. SELECT is a legitimate, narrow need;
    writes stay app-only, asserted below."""
    async with engine_role_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege('tamtree_engine', :t, 'SELECT')"),
                {"t": table},
            )
        ).scalar_one()
    assert held, f"tamtree_engine needs SELECT on {table}"


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("verb", ("INSERT", "UPDATE", "DELETE"))
async def test_engine_role_holds_no_write(
    engine_role_engine: AsyncEngine, table: str, verb: str
) -> None:
    """The engine still never writes an import record — `/api/templates` is
    the only writer (`test_app_role_holds_full_crud` above)."""
    async with engine_role_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege('tamtree_engine', :t, :v)"),
                {"t": table, "v": verb},
            )
        ).scalar_one()
    assert not held, f"tamtree_engine must not hold {verb} on {table}"


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize("verb", VERBS)
async def test_ai_role_holds_nothing(admin_engine: AsyncEngine, table: str, verb: str) -> None:
    """No `tamtree_ai` login role exists in this suite — there is no ai
    process, the same reason `test_worker_role_runtime_grants.py` gives for
    `tamtree_engine` covering the idempotency store. `has_table_privilege`
    takes the role to check as an explicit argument, so any connection can
    ask about `tamtree_ai`'s grants without logging in as it — checked here
    from the schema owner only because that is the connection already on
    hand."""
    async with admin_engine.connect() as conn:
        held = (
            await conn.execute(
                text("SELECT has_table_privilege('tamtree_ai', :t, :v)"),
                {"t": table, "v": verb},
            )
        ).scalar_one()
    assert not held, f"tamtree_ai must not hold {verb} on {table}"


# -- RLS ---------------------------------------------------------------------


async def test_installs_are_invisible_across_workspaces(
    exporter: httpx.AsyncClient,
    importer: httpx.AsyncClient,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
) -> None:
    """RLS: each workspace sees only its own installs."""
    mine = await importer.post(
        "/api/templates/import", json={"gallery": "support-crew"}, headers=CSRF
    )
    assert mine.status_code == 201, mine.text
    theirs = await exporter.post(
        "/api/templates/import", json={"gallery": "data-stamper"}, headers=CSRF
    )
    assert theirs.status_code == 201, theirs.text

    # the schema owner bypasses RLS — needed here only to look up which
    # workspace the importer landed in, not to read provenance itself
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT workspace_id FROM template_installs WHERE id = :id"),
                {"id": mine.json()["install_id"]},
            )
        ).one()
        importer_ws = row.workspace_id

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": str(importer_ws)}
        )
        visible = (await conn.execute(text("SELECT package_name FROM template_installs"))).all()
    assert [row.package_name for row in visible] == ["support-crew"]


# -- Recording the install ----------------------------------------------------


def test_resource_kind_fields_cover_every_install_result_map_except_skill_versions() -> None:
    """Guards the kind/field mapping `_record_install` walks: no gallery
    package currently populates `knowledge_sources` or `nodes`, so a typo or a
    dropped entry there would go untested by the recording test below. This
    also catches a future tenth `InstallResult` map added without updating
    `_RESOURCE_KIND_FIELDS` — it would otherwise be silently skipped rather
    than raising."""
    all_fields = {f.name for f in dataclasses.fields(InstallResult)}
    covered = {field_name for field_name, _ in _RESOURCE_KIND_FIELDS}
    # `skill_versions` is a second map over the same skills; `reused` is
    # not a resource map at all but the set of `(kind, slug)` pairs this
    # install bound to existing resources — it is what `_record_install` reads
    # to choose each row's `disposition`, not a source of rows. workflow-promote
    # adds two more of the same sort: `updated` (the pairs that get
    # `disposition = 'updated'`) and `package_sets` (set ids to resolve after
    # commit, not resources the install produced). Step Workbench 7.3 adds
    # `test_cases`: each flow's first shipped case, for the editor link — a
    # case belongs to its suite, which is recorded under `eval_suites`.
    assert all_fields - covered == {
        "skill_versions",
        "reused",
        "updated",
        "package_sets",
        "test_cases",
    }


def test_known_kind_covers_every_kind_recording_writes() -> None:
    """`exists` for a resource of an *unrecognized* kind must not read as
    `False` (the tombstone signal) — that would be actively false, not just
    incomplete. Every kind `_record_install` can actually write must be
    `_known_kind`, so this can only regress if a future ninth kind is added
    to `_RESOURCE_KIND_FIELDS` without a matching table/family in
    `_resolve_display_names`."""
    for _, kind in _RESOURCE_KIND_FIELDS:
        assert _known_kind(kind), f"{kind} is recorded but has no display-name join"
    assert not _known_kind("SomeFutureKind")


async def test_import_records_one_install_and_a_resource_row_per_created_resource(
    importer: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-escalation-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    install_id = created["install_id"]

    expected_count = sum(
        len(created[field])
        for field in ("flows", "agents", "skills", "personas", "knowledge_bases", "policies")
    )

    async with admin_engine.begin() as conn:
        install_rows = (
            await conn.execute(
                text(
                    "SELECT package_name, package_version, source_kind, source_ref"
                    " FROM template_installs WHERE id = :id"
                ),
                {"id": install_id},
            )
        ).all()
        resource_rows = (
            await conn.execute(
                text(
                    "SELECT kind, slug, resource_id FROM template_install_resources"
                    " WHERE install_id = :id"
                ),
                {"id": install_id},
            )
        ).all()

    assert len(install_rows) == 1
    install = install_rows[0]
    assert install.package_name == "support-escalation-crew"
    assert install.source_kind == "gallery"
    assert install.source_ref == "support-escalation-crew"
    assert len(resource_rows) == expected_count

    by_kind_slug = {(row.kind, row.slug): str(row.resource_id) for row in resource_rows}
    assert by_kind_slug[("Agent", "escalation-lead")] == created["agents"]["escalation-lead"]
    assert (
        by_kind_slug[("Skill", "escalation-playbook")] == created["skills"]["escalation-playbook"]
    )


async def test_failed_reinstall_leaves_no_duplicate_or_orphan_install_row(
    importer: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A second install of the same package records **exactly one more**
    install row — one per import call, no duplicate and no orphan.

    Until the fix this test's second install failed on the per-workspace name
    uniques and the assertion was `count == 1`; the collision now renames and
    succeeds, so the invariant is restated at the value it always
    meant: install rows track import *calls*, not outcomes. The `0035`
    rollback guarantee is exercised by
    `test_a_failure_after_recording_rolls_back_the_provenance_rows` below,
    which is where it always actually lived."""
    body = {"gallery": "support-crew"}
    first = await importer.post("/api/templates/import", json=body, headers=CSRF)
    assert first.status_code == 201, first.text

    second = await importer.post("/api/templates/import", json=body, headers=CSRF)
    assert second.status_code == 201, second.text
    assert second.json()["install_id"] != first.json()["install_id"]

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT workspace_id FROM template_installs WHERE id = :id"),
                {"id": first.json()["install_id"]},
            )
        ).one()
        count = (
            await conn.execute(
                text("SELECT count(*) FROM template_installs WHERE workspace_id = :ws"),
                {"ws": row.workspace_id},
            )
        ).scalar_one()
        # Every resource of the renamed second install is its own creation —
        # nothing was reused, because nothing was asked to be.
        dispositions = {
            r.disposition
            for r in await conn.execute(
                text(
                    "SELECT DISTINCT disposition FROM template_install_resources"
                    " WHERE install_id = :id"
                ),
                {"id": second.json()["install_id"]},
            )
        }
    assert count == 2
    assert dispositions == {"created"}


async def test_a_failure_after_recording_rolls_back_the_provenance_rows(
    importer: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `0035` guarantee, actually exercised: `_record_install` runs inside
    the same `_tx` as `install_template_package` and is followed by
    `record_audit`, still inside that transaction. Forcing `record_audit` to
    raise proves a failure *after* the provenance rows are written rolls them
    back too — the reinstall-conflict test above only proves a failure
    *before* they are written leaves no duplicate, which every write path
    gets for free from the unique constraint."""
    from tamtree_server.templates import api as templates_api

    async def _boom(*args: object, **kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(templates_api, "record_audit", _boom)
    # httpx's ASGI transport re-raises rather than turning an unhandled error
    # into a 500 response — there is no handler for a bare `RuntimeError`
    with pytest.raises(RuntimeError, match="boom"):
        await importer.post(
            "/api/templates/import", json={"gallery": "agent-council"}, headers=CSRF
        )
    monkeypatch.undo()

    # a real import afterwards, to resolve this workspace's id
    ok = await importer.post(
        "/api/templates/import", json={"gallery": "support-crew"}, headers=CSRF
    )
    assert ok.status_code == 201, ok.text

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT workspace_id FROM template_installs WHERE id = :id"),
                {"id": ok.json()["install_id"]},
            )
        ).one()
        count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM template_installs"
                    " WHERE workspace_id = :ws AND package_name = 'agent-council'"
                ),
                {"ws": row.workspace_id},
            )
        ).scalar_one()
    assert count == 0


async def test_imported_skills_source_name_is_the_package_name(
    importer: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-escalation-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    skill_id = resp.json()["skills"]["escalation-playbook"]

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT source_name FROM skill_source_refs WHERE skill_id = :id"),
                {"id": skill_id},
            )
        ).one()
    assert row.source_name == "support-escalation-crew"


# -- GET /api/templates/installs -----------------------------------------------


async def test_list_installs_is_newest_first_with_resource_counts(
    importer: httpx.AsyncClient,
) -> None:
    first = await importer.post(
        "/api/templates/import", json={"gallery": "support-crew"}, headers=CSRF
    )
    assert first.status_code == 201, first.text
    second = await importer.post(
        "/api/templates/import", json={"gallery": "data-stamper"}, headers=CSRF
    )
    assert second.status_code == 201, second.text

    listed = await importer.get("/api/templates/installs")
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [item["package_name"] for item in items] == ["data-stamper", "support-crew"]
    assert items[0]["id"] == second.json()["install_id"]
    assert items[0]["source_kind"] == "gallery"
    assert items[0]["source_ref"] == "data-stamper"
    # a resource-bearing count, not the literal zero a naive join would give
    assert items[0]["resource_count"] == sum(
        len(second.json()[field])
        for field in ("flows", "agents", "skills", "personas", "knowledge_bases", "policies")
    )


async def test_list_installs_resolves_imported_by_name_to_a_display_name(
    importer: httpx.AsyncClient,
) -> None:
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text

    listed = await importer.get("/api/templates/installs")
    assert listed.status_code == 200, listed.text
    # `_register`'s fixture registers as "Provenance importer"
    assert listed.json()["items"][0]["imported_by_name"] == "Provenance importer"


async def test_installs_list_is_scoped_by_workspace_through_the_route(
    exporter: httpx.AsyncClient, importer: httpx.AsyncClient
) -> None:
    """RLS through the actual route, not just the table directly (that's
    `test_installs_are_invisible_across_workspaces` above)."""
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text

    listed = await exporter.get("/api/templates/installs")
    assert listed.status_code == 200, listed.text
    assert listed.json()["items"] == []


# -- GET /api/templates/installs/{id} ------------------------------------------


async def test_get_install_returns_resources_with_display_names(
    importer: httpx.AsyncClient,
) -> None:
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-escalation-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()

    detail = await importer.get(f"/api/templates/installs/{created['install_id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["package_name"] == "support-escalation-crew"

    by_kind_slug = {(r["kind"], r["slug"]): r for r in body["resources"]}
    agent = by_kind_slug[("Agent", "escalation-lead")]
    assert agent["resource_id"] == created["agents"]["escalation-lead"]
    assert agent["exists"] is True
    assert agent["display_name"] == "Escalation lead"


async def test_get_install_404s_on_an_unknown_id(importer: httpx.AsyncClient) -> None:
    detail = await importer.get(f"/api/templates/installs/{uuid.uuid4()}")
    assert detail.status_code == 404, detail.text


async def test_get_install_is_404_across_workspaces(
    exporter: httpx.AsyncClient, importer: httpx.AsyncClient
) -> None:
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text

    detail = await exporter.get(f"/api/templates/installs/{resp.json()['install_id']}")
    assert detail.status_code == 404, detail.text


async def test_get_install_tombstones_a_deleted_resource(
    importer: httpx.AsyncClient,
) -> None:
    """The deletion semantics: the row survives the resource and renders as
    a tombstone (`exists: false`, `display_name: null`) rather than dropping
    out of the list or breaking the response."""
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-escalation-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    kb_id = created["knowledge_bases"]["product-help-center"]

    deleted = await importer.delete(f"/api/knowledge-bases/{kb_id}", headers=CSRF)
    assert deleted.status_code == 204, deleted.text

    detail = await importer.get(f"/api/templates/installs/{created['install_id']}")
    assert detail.status_code == 200, detail.text
    by_kind_slug = {(r["kind"], r["slug"]): r for r in detail.json()["resources"]}
    tombstoned = by_kind_slug[("KnowledgeBase", "product-help-center")]
    assert tombstoned["exists"] is False
    assert tombstoned["display_name"] is None
    # everything else in the same install is unaffected
    assert by_kind_slug[("Agent", "escalation-lead")]["exists"] is True


# -- GET /api/templates/origin/{kind}/{resource_id} -----------------------------


async def test_get_origin_returns_the_owning_install(importer: httpx.AsyncClient) -> None:
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-escalation-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()
    agent_id = created["agents"]["escalation-lead"]

    origin = await importer.get(f"/api/templates/origin/Agent/{agent_id}")
    assert origin.status_code == 200, origin.text
    body = origin.json()
    assert body["install_id"] == created["install_id"]
    assert body["package_name"] == "support-escalation-crew"
    assert body["slug"] == "escalation-lead"


async def test_get_origin_404s_for_a_resource_with_no_recorded_origin(
    importer: httpx.AsyncClient,
) -> None:
    created = await importer.post(
        "/api/agents",
        json={"name": "Hand-built agent", "instructions": "Do the thing."},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text

    origin = await importer.get(f"/api/templates/origin/Agent/{created.json()['id']}")
    assert origin.status_code == 404, origin.text
