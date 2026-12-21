"""`GET /api/search` over the trigger-maintained index.

The HTTP tests write through the real API and search as the studio's login,
so they cover the runtime role's grants as well as the query. The access
tests call `run_search` with hand-built grants, because the core policy
grants every member the whole workspace and per-project grants only come
from an enterprise policy.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.hooks import Grants, WorkspaceContext
from tamtree_server.auth.authz import Authz
from tamtree_server.auth.session import AuthDeps
from tamtree_server.knowledge.search_api import (
    RUN_KIND,
    SearchGroup,
    list_recent,
    record_open,
    run_search,
)
from tamtree_server.knowledge.search_index import SEARCH_KINDS
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import ApiError, V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [{"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]}],
    "connections": [],
    "nodes_in_order": ["start"],
}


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


async def _flow(client: httpx.AsyncClient, name: str, description: str = "") -> str:
    created = await client.post(
        "/api/flows",
        json={"name": name, "description": description, "definition": DEFINITION},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


async def _search(client: httpx.AsyncClient, **params: Any) -> dict[str, Any]:
    response = await client.get("/api/search", params=params)
    assert response.status_code == 200, response.text
    return dict(response.json())


def _group(body: dict[str, Any], kind: str) -> dict[str, Any] | None:
    return next((g for g in body["groups"] if g["kind"] == kind), None)


def _must(body: dict[str, Any], kind: str) -> dict[str, Any]:
    group = _group(body, kind)
    assert group is not None, kind
    return group


def _titles(body: dict[str, Any], kind: str = "flow") -> list[str]:
    group = _group(body, kind)
    return [] if group is None else [item["title"] for item in group["items"]]


# -- ranking, typos, prefixes, snippets ---------------------------------------


async def test_exact_title_ranks_first_then_prefix_then_body(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    await _flow(client, "Weekly report", "Collects every invoice from the inbox")
    await _flow(client, "Invoice triage")
    await _flow(client, "Invoice")

    body = await _search(client, q="invoice")
    titles = _titles(body)
    assert titles[:2] == ["Invoice", "Invoice triage"]
    assert "Weekly report" in titles
    group = _group(body, "flow")
    assert group is not None and group["label"] == "Workflows" and group["total"] == 3
    report = next(i for i in group["items"] if i["title"] == "Weekly report")
    assert "<mark>invoice</mark>" in report["snippet_html"]
    assert isinstance(body["took_ms"], int)


async def test_typo_and_half_typed_words_match(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    await _flow(client, "Invoice triage")
    assert _titles(await _search(client, q="invoce")) == ["Invoice triage"]
    assert _titles(await _search(client, q="invo tri")) == ["Invoice triage"]
    assert _titles(await _search(client, q="payroll")) == []


async def test_stemming_applies_to_the_body(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    await _flow(client, "Finance desk", "Sends the reports to finance")
    assert _titles(await _search(client, q="sending")) == ["Finance desk"]


async def test_snippet_is_escaped_and_only_marks(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    await _flow(client, "Desk", 'Before <img src=x onerror="alert(1)"> the invoices & receipts')
    [item] = _must(await _search(client, q="invoices"), "flow")["items"]
    snippet = item["snippet_html"]
    assert "<mark>invoices</mark>" in snippet
    assert "<img" not in snippet
    without_marks = snippet.replace("<mark>", "").replace("</mark>", "")
    assert "<" not in without_marks and ">" not in without_marks.replace("&gt;", "")


async def test_per_kind_limit_reports_the_total(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    for n in range(7):
        await _flow(client, f"Report {n}")
    group = _group(await _search(client, q="report"), "flow")
    assert group is not None and group["total"] == 7 and len(group["items"]) == 5
    group = _group(await _search(client, q="report", limit=2), "flow")
    assert group is not None and len(group["items"]) == 2


async def test_query_syntax_never_errors(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    await _flow(client, "Invoice triage")
    for q in ["", "   ", "_", "!!", "a & b | !c", "inv:*", "'\"", "%", "\\", "(((", "the"]:
        body = await _search(client, q=q)
        assert isinstance(body["groups"], list), q
    assert (await _search(client, q=""))["groups"] == []


async def test_kinds_filter_and_unknown_kind(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    await _flow(client, "Invoice triage")
    assert _titles(await _search(client, q="invoice", kinds="agent,skill")) == []
    assert _titles(await _search(client, q="invoice", kinds="flow")) == ["Invoice triage"]
    # Memories are not an indexed kind, so asking for them is refused rather
    # than silently answered.
    refused = await client.get("/api/search", params={"q": "x", "kinds": "memory"})
    assert refused.status_code == 422


async def test_another_workspace_is_never_returned(ws_app: FastAPI) -> None:
    mine, _ = await _register(ws_app)
    theirs, _ = await _register(ws_app)
    try:
        await _flow(theirs, "Invoice triage")
        assert _titles(await _search(mine, q="invoice")) == []
        assert _titles(await _search(theirs, q="invoice")) == ["Invoice triage"]
    finally:
        await mine.aclose()
        await theirs.aclose()


# -- runs by id ----------------------------------------------------------------


async def _run(admin_engine: AsyncEngine, workspace_id: str, flow_id: str) -> str:
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status, trigger_type,"
                " started_at, completed_at)"
                " VALUES (:id, :ws, :flow, 1, 'failed', 'api', now(), now() + interval '2 s')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id},
        )
    return run_id


async def test_run_found_by_id_prefix(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    flow_id = await _flow(client, "Invoice triage")
    run_id = await _run(admin_engine, workspace_id, flow_id)

    for q in (run_id[:8], run_id, run_id.upper()):
        group = _group(await _search(client, q=q), RUN_KIND)
        assert group is not None, q
        [hit] = group["items"]
        assert hit["id"] == run_id
        assert hit["url"] == f"/runs/{run_id}"
        assert hit["title"] == f"Invoice triage · run {run_id[:8]}"
        assert hit["meta"]["status"] == "failed"
        assert hit["meta"]["duration_ms"] == 2000

    assert _group(await _search(client, q=run_id[:7]), RUN_KIND) is None  # too short
    assert _group(await _search(client, q=run_id[:8], kinds="flow"), RUN_KIND) is None


# -- access: project-scoped grants --------------------------------------------


def _authz(workspace_id: str, *, workspace: set[str], by_project: dict[str, set[str]]) -> Authz:
    ctx = WorkspaceContext(workspace_id=workspace_id, principal="user:u", role="viewer", scopes=[])
    grants = Grants(
        workspace=frozenset(workspace),
        by_project={p: frozenset(names) for p, names in by_project.items()},
    )
    return Authz(ctx, grants, resource_scoped=True)


async def _in_project(admin_engine: AsyncEngine, workspace_id: str, flow_id: str) -> str:
    """Put the flow in a new folder of a new project; returns the project id."""
    project_id, folder_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO projects (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": project_id, "ws": workspace_id, "name": f"P {project_id[:4]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO folders (id, workspace_id, name, project_id)"
                " VALUES (:id, :ws, 'F', :project)"
            ),
            {"id": folder_id, "ws": workspace_id, "project": project_id},
        )
        await conn.execute(
            text("UPDATE flows SET folder_id = :folder WHERE id = :flow"),
            {"folder": folder_id, "flow": flow_id},
        )
    return project_id


async def _as(
    admin_engine: AsyncEngine, authz: Authz, q: str, kinds: list[str] | None = None
) -> list[SearchGroup]:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"),
            {"ws": authz.ctx.workspace_id},
        )
        return await run_search(conn, authz, q, kinds or [*SEARCH_KINDS, RUN_KIND], 5)


def _ids(groups: list[SearchGroup], kind: str) -> set[str]:
    return {hit.id for g in groups if g.kind == kind for hit in g.items}


async def test_project_member_sees_only_their_projects_flows_and_runs(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    mine = await _flow(client, "Invoice mine")
    theirs = await _flow(client, "Invoice theirs")
    loose = await _flow(client, "Invoice unfiled")
    my_project = await _in_project(admin_engine, workspace_id, mine)
    await _in_project(admin_engine, workspace_id, theirs)
    my_run = await _run(admin_engine, workspace_id, mine)
    their_run = await _run(admin_engine, workspace_id, theirs)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO search_documents (workspace_id, kind, entity_id, title, url,"
                " updated_at) VALUES (:ws, 'agent', 'a1', 'Invoice clerk', '/agents/a1', now())"
            ),
            {"ws": workspace_id},
        )

    member = _authz(
        workspace_id,
        workspace=set(),
        by_project={my_project: {"read:workspace", "read:runs"}},
    )
    groups = await _as(admin_engine, member, "invoice")
    assert _ids(groups, "flow") == {mine}
    assert _ids(groups, "agent") == {"a1"}  # shared workspace content
    flow_group = next(g for g in groups if g.kind == "flow")
    assert flow_group.total == 1  # the total does not leak hidden flows either
    # Runs of the matching workflows: only those of flows the member can see.
    assert _ids(groups, RUN_KIND) == {my_run}
    assert "last_run" in flow_group.items[0].meta

    assert _ids(await _as(admin_engine, member, my_run[:12]), RUN_KIND) == {my_run}
    assert _ids(await _as(admin_engine, member, their_run[:12]), RUN_KIND) == set()

    # Workspace-wide: everything, including the unfiled flow.
    admin = _authz(workspace_id, workspace={"read:workspace", "read:runs"}, by_project={})
    assert _ids(await _as(admin_engine, admin, "invoice"), "flow") == {mine, theirs, loose}
    assert _ids(await _as(admin_engine, admin, their_run[:12]), RUN_KIND) == {their_run}

    # Content but not runs: no run lookup at all.
    reader = _authz(workspace_id, workspace=set(), by_project={my_project: {"read:workspace"}})
    assert _ids(await _as(admin_engine, reader, my_run[:12]), RUN_KIND) == set()

    # No grants: nothing.
    nobody = _authz(workspace_id, workspace=set(), by_project={})
    assert await _as(admin_engine, nobody, "invoice") == []


# -- Recents (server-side) ------------------------------------------------


async def _me(client: httpx.AsyncClient) -> str:
    me = await client.get("/api/auth/me")
    assert me.status_code == 200, me.text
    return str(me.json()["id"])


async def _open(client: httpx.AsyncClient, kind: str, entity_id: str) -> int:
    response = await client.post(
        "/api/search/recent", json={"kind": kind, "id": entity_id}, headers=CSRF
    )
    return response.status_code


async def _recent(client: httpx.AsyncClient, **params: Any) -> list[dict[str, Any]]:
    response = await client.get("/api/search/recent", params=params)
    assert response.status_code == 200, response.text
    return list(response.json()["items"])


async def test_recents_newest_first_live_titles_and_deletions_drop_out(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    first = await _flow(client, "Invoice triage")
    second = await _flow(client, "Weekly report")
    run_id = await _run(admin_engine, workspace_id, first)
    assert await _recent(client) == []

    for kind, entity_id in [("flow", first), ("flow", second), (RUN_KIND, run_id), ("flow", first)]:
        assert await _open(client, kind, entity_id) == 204
    items = await _recent(client)
    assert [(i["kind"], i["id"]) for i in items] == [
        ("flow", first),
        (RUN_KIND, run_id),
        ("flow", second),
    ]
    assert items[0]["url"] == f"/flows/{first}/edit"
    assert items[1]["title"] == f"Invoice triage · run {run_id[:8]}"
    assert [i["id"] for i in await _recent(client, limit=1)] == [first]

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET name = 'Invoice desk' WHERE id = :id"), {"id": first}
        )
    assert (await _recent(client))[0]["title"] == "Invoice desk"

    deleted = await client.delete(f"/api/flows/{second}", headers=CSRF)
    assert deleted.status_code in (200, 204), deleted.text
    assert second not in {i["id"] for i in await _recent(client)}

    # An open changes no configuration: no audit row for it.
    async with admin_engine.connect() as conn:
        rows = await conn.scalar(
            text(
                "SELECT count(*) FROM audit_log WHERE workspace_id = :ws AND action LIKE 'search%'"
            ),
            {"ws": workspace_id},
        )
    assert rows == 0


async def test_recording_refuses_unknown_kinds_and_unseen_things(ws_app: FastAPI) -> None:
    mine, _ = await _register(ws_app)
    theirs, _ = await _register(ws_app)
    try:
        their_flow = await _flow(theirs, "Invoice triage")
        assert await _open(mine, "memory", their_flow) == 422
        assert await _open(mine, "flow", their_flow) == 404  # another workspace's
        assert await _open(mine, "flow", str(uuid.uuid4())) == 404
        assert await _open(mine, RUN_KIND, "not-a-uuid") == 404
        assert await _recent(mine) == []
    finally:
        await mine.aclose()
        await theirs.aclose()


async def test_recents_keep_the_newest_thirty(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    user_id = await _me(client)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO recent_items (workspace_id, user_id, kind, entity_id, opened_at)"
                " SELECT :ws, :user, 'flow', 'gone-' || n, now() - make_interval(mins => n)"
                " FROM generate_series(1, 35) n"
            ),
            {"ws": workspace_id, "user": user_id},
        )
    flow_id = await _flow(client, "Invoice triage")
    assert await _open(client, "flow", flow_id) == 204
    async with admin_engine.connect() as conn:
        kept = (
            await conn.execute(
                text(
                    "SELECT entity_id FROM recent_items WHERE workspace_id = :ws"
                    " ORDER BY opened_at DESC"
                ),
                {"ws": workspace_id},
            )
        ).all()
    assert len(kept) == 30
    assert kept[0].entity_id == flow_id
    assert kept[-1].entity_id == "gone-29"
    # Rows whose thing is gone are never shown.
    assert [i["id"] for i in await _recent(client)] == [flow_id]


async def test_recents_follow_project_grants(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    user_id = await _me(client)
    mine = await _flow(client, "Invoice mine")
    theirs = await _flow(client, "Invoice theirs")
    my_project = await _in_project(admin_engine, workspace_id, mine)
    await _in_project(admin_engine, workspace_id, theirs)
    their_run = await _run(admin_engine, workspace_id, theirs)
    for kind, entity_id in [("flow", mine), ("flow", theirs), (RUN_KIND, their_run)]:
        assert await _open(client, kind, entity_id) == 204  # recorded as a full member

    member = _authz(
        workspace_id, workspace=set(), by_project={my_project: {"read:workspace", "read:runs"}}
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        visible = await list_recent(conn, member, user_id, 20)
        assert [hit.id for hit in visible] == [mine]
        with pytest.raises(ApiError) as refused:
            await record_open(conn, member, user_id, "flow", theirs)
        assert refused.value.status == 404


# -- More kinds, related runs, live details ----------------------------------


async def _sql(admin_engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with admin_engine.begin() as conn:
        result = await conn.execute(text(sql), params)
        return result.scalar() if result.returns_rows else None


async def test_new_kinds_are_searchable_and_grouped_in_order(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    await _flow(client, "Refund approvals")
    persona = await _sql(
        admin_engine,
        "INSERT INTO personas (workspace_id, name) VALUES (:ws, 'Refund desk voice')"
        " RETURNING id::text",
        ws=workspace_id,
    )
    await _sql(
        admin_engine,
        "INSERT INTO policies (workspace_id, name) VALUES (:ws, 'Refund limits')",
        ws=workspace_id,
    )
    body = await _search(client, q="refund")
    kinds = [g["kind"] for g in body["groups"]]
    assert kinds == ["flow", "persona", "policy"]
    assert _must(body, "persona")["items"][0]["url"] == f"/personas/{persona}"
    assert _must(body, "persona")["label"] == "Personas"
    assert _titles(await _search(client, q="refund", kinds="policy"), "policy") == ["Refund limits"]


async def test_assets_need_read_assets(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    _, workspace_id = api
    asset = await _sql(
        admin_engine,
        "INSERT INTO assets (workspace_id, name, kind, mime_type, size_bytes, storage_key)"
        " VALUES (:ws, 'brand-logo.svg', 'logo', 'image/svg+xml', 10, 'k') RETURNING id::text",
        ws=workspace_id,
    )
    with_assets = _authz(workspace_id, workspace={"read:workspace", "read:assets"}, by_project={})
    without = _authz(workspace_id, workspace={"read:workspace"}, by_project={})
    assert _ids(await _as(admin_engine, with_assets, "brand logo"), "asset") == {asset}
    assert _ids(await _as(admin_engine, without, "brand logo"), "asset") == set()


async def test_workflow_hits_carry_runs_and_a_seven_day_sparkline(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    flow_id = await _flow(client, "Nightly ledger sync")
    quiet = await _flow(client, "Ledger archive")
    runs = [await _run(admin_engine, workspace_id, flow_id) for _ in range(6)]
    await _sql(
        admin_engine,
        "UPDATE runs SET created_at = now() - interval '2 days' WHERE id = :id",
        id=runs[0],
    )
    body = await _search(client, q="ledger")
    hits = {h["id"]: h for h in _must(body, "flow")["items"]}
    meta = hits[flow_id]["meta"]
    assert len(meta["last_runs"]) == 5
    assert meta["last_run"]["status"] == "failed"
    assert meta["runs_7d"][-1] == 5 and meta["runs_7d"][-3] == 1 and sum(meta["runs_7d"]) == 6
    assert hits[quiet]["meta"]["last_runs"] == [] and sum(hits[quiet]["meta"]["runs_7d"]) == 0
    assert "last_run" not in hits[quiet]["meta"]

    run_group = _group(body, RUN_KIND)
    assert run_group is not None and run_group["total"] == 6
    assert {h["id"] for h in run_group["items"]} <= set(runs)
    assert all(h["score"] < hits[flow_id]["score"] for h in run_group["items"])
    assert run_group["items"][0]["meta"]["flow_name"] == "Nightly ledger sync"


async def test_knowledge_and_eval_live_details(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    kb = await _sql(
        admin_engine,
        "INSERT INTO knowledge_bases (workspace_id, name) VALUES (:ws, 'Warranty docs')"
        " RETURNING id::text",
        ws=workspace_id,
    )
    await _sql(
        admin_engine,
        "INSERT INTO kb_documents (workspace_id, kb_id, source_kind, title)"
        " SELECT :ws, CAST(:kb AS uuid), 'upload', 'doc ' || g FROM generate_series(1, 3) g",
        ws=workspace_id,
        kb=kb,
    )
    suite = await _sql(
        admin_engine,
        "INSERT INTO eval_suites (workspace_id, name) VALUES (:ws, 'Warranty answers')"
        " RETURNING id::text",
        ws=workspace_id,
    )
    await _sql(
        admin_engine,
        "INSERT INTO eval_runs (workspace_id, suite_id, flow_id, flow_version, status, score)"
        " VALUES (:ws, CAST(:s AS uuid), CAST(:f AS uuid), 1, 'succeeded', 0.82)",
        ws=workspace_id,
        s=suite,
        f=await _flow(client, "Eval target"),
    )
    body = await _search(client, q="warranty")
    assert _must(body, "knowledge")["items"][0]["meta"]["doc_count"] == 3
    eval_meta = _must(body, "eval")["items"][0]["meta"]
    assert eval_meta["last_score"] == 0.82 and eval_meta["last_status"] == "succeeded"


async def test_offset_pages_one_kind_and_the_run_group(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    flows = [await _flow(client, f"Payroll export {i:02d}") for i in range(7)]
    for flow_id in flows[:3]:
        await _run(admin_engine, workspace_id, flow_id)
    first = await _search(client, q="payroll", kinds="flow", limit=5)
    second = await _search(client, q="payroll", kinds="flow", limit=5, offset=5)
    ids = [h["id"] for h in _must(first, "flow")["items"] + _must(second, "flow")["items"]]
    assert sorted(ids) == sorted(flows) and _must(second, "flow")["total"] == 7
    # The Runs tab alone still finds the runs of the matching workflows.
    runs = _group(await _search(client, q="payroll", kinds="run", limit=2, offset=2), RUN_KIND)
    assert runs is not None and runs["total"] == 3 and len(runs["items"]) == 1
    bad = await client.get("/api/search", params={"q": "x", "offset": -1})
    assert bad.status_code == 422
