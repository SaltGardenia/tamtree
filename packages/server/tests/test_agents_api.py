"""Agents CRUD tests — roundtrip, copy-forward versioning,
list-replace vs. scalar-clear PATCH semantics, attachment validation, name
uniqueness, and RLS cross-tenant isolation."""

import uuid
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

from ._paging import walk_pages

CSRF = {"X-Tamtree-Client": "studio"}
SKILL_MD = "---\nname: refunds\ndescription: Refund rules.\n---\nRefunds within 30 days.\n"


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="agents-test-secret-0123456789abcd"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Agent Tester",
            "email": f"ag-{uuid.uuid4().hex[:10]}@example.com",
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


async def _seed_collection(
    client: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str, name: str, model: str
) -> str:
    """A model collection holding one profile, returning its slug — the shape
    `model_tier` accepts (a collection with no members is refused)."""
    async with admin_engine.begin() as conn:
        profile_id = str(
            (
                await conn.execute(
                    text(
                        "INSERT INTO model_profiles (workspace_id, name, provider, model)"
                        " VALUES (:ws, :name, 'fake', 'fakemodel') RETURNING id"
                    ),
                    {"ws": workspace_id, "name": model},
                )
            ).scalar_one()
        )
    created = await client.post("/api/model-collections", json={"name": name}, headers=CSRF)
    assert created.status_code == 201, created.text
    members = await client.put(
        f"/api/model-collections/{created.json()['id']}/members",
        json={"profile_ids": [profile_id]},
        headers=CSRF,
    )
    assert members.status_code == 200, members.text
    return str(created.json()["slug"])


async def _seed_skill(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    name: str = "refunds",
    scan_status: str = "clean",
) -> str:
    skill_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO skills (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": skill_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO skill_versions (id, workspace_id, skill_id, version, content_md,"
                " scan_status) VALUES (:id, :ws, :sid, 1, :md, CAST(:st AS skill_scan_status))"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "sid": skill_id,
                "md": SKILL_MD,
                "st": scan_status,
            },
        )
        await conn.execute(
            text("UPDATE skills SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": skill_id},
        )
    return version_id


async def _seed_tool(
    admin_engine: AsyncEngine, workspace_id: str, *, name: str = "lookup", review: str = "approved"
) -> str:
    tool_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, kind, review_status)"
                " VALUES (:id, :ws, :name, CAST('native' AS tool_kind),"
                " CAST(:review AS tool_review_status))"
            ),
            {"id": tool_id, "ws": workspace_id, "name": name, "review": review},
        )
    return tool_id


async def _seed_mcp_tool(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    server_name: str = "GitHub",
    tool_name: str = "create_pr",
) -> tuple[str, str]:
    """An MCP-sourced tool plus its server — the summary must resolve the server
    name so the picker can group by source without a second fetch."""
    server_id, tool_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO mcp_servers (id, workspace_id, name, url)"
                " VALUES (:id, :ws, :name, 'https://mcp.example.com')"
            ),
            {"id": server_id, "ws": workspace_id, "name": server_name},
        )
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, description, kind, mcp_server_id,"
                " mcp_tool_name, side_effecting) VALUES (:id, :ws, :name, 'Open a pull request.',"
                " CAST('mcp_external' AS tool_kind), :server_id, :name, true)"
            ),
            {"id": tool_id, "ws": workspace_id, "name": tool_name, "server_id": server_id},
        )
    return server_id, tool_id


async def _seed_knowledge_base(
    admin_engine: AsyncEngine, workspace_id: str, *, name: str = "handbook"
) -> str:
    kb_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO knowledge_bases (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": kb_id, "ws": workspace_id, "name": name},
        )
    return kb_id


async def _seed_persona(
    admin_engine: AsyncEngine, workspace_id: str, *, name: str = "voice"
) -> str:
    persona_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO personas (id, workspace_id, name) VALUES (:id, :ws, :name)"),
            {"id": persona_id, "ws": workspace_id, "name": name},
        )
        await conn.execute(
            text(
                "INSERT INTO persona_versions (id, workspace_id, persona_id, version, content_md)"
                " VALUES (:id, :ws, :pid, 1, 'Warm and brief.')"
            ),
            {"id": version_id, "ws": workspace_id, "pid": persona_id},
        )
        await conn.execute(
            text("UPDATE personas SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": persona_id},
        )
    return persona_id


async def test_crud_roundtrip(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await client.post(
        "/api/agents",
        json={"name": "Support Lead", "instructions": "Help customers."},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    agent = created.json()
    assert agent["name"] == "Support Lead"
    assert agent["instructions"] == "Help customers."
    assert agent["version"] == 1
    assert agent["skill_version_ids"] == []

    listed = await client.get("/api/agents")
    assert any(item["id"] == agent["id"] for item in listed.json()["items"])

    got = await client.get(f"/api/agents/{agent['id']}")
    assert got.status_code == 200 and got.json()["id"] == agent["id"]

    deleted = await client.delete(f"/api/agents/{agent['id']}", headers=CSRF)
    assert deleted.status_code == 204
    assert (await client.get("/api/agents")).json()["items"] == []


async def test_memory_mode_defaults_sets_and_validates(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    # Default matches the column default: long-term memory on.
    default = await client.post("/api/agents", json={"name": "Def"}, headers=CSRF)
    assert default.status_code == 201, default.text
    assert default.json()["memory_mode"] == "long_term"

    explicit = await client.post(
        "/api/agents",
        json={"name": "Quiet", "instructions": "No memory.", "memory_mode": "none"},
        headers=CSRF,
    )
    assert explicit.status_code == 201, explicit.text
    agent = explicit.json()
    assert agent["memory_mode"] == "none"

    # PATCH bumps a version and copies instructions forward.
    patched = await client.patch(
        f"/api/agents/{agent['id']}", json={"memory_mode": "summary"}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["memory_mode"] == "summary"
    assert patched.json()["version"] == 2
    assert patched.json()["instructions"] == "No memory."

    # An out-of-enum value is a clean 422, never a DB CHECK crash.
    bad = await client.post(
        "/api/agents", json={"name": "Bad", "memory_mode": "forever"}, headers=CSRF
    )
    assert bad.status_code == 422, bad.text


async def test_model_tier_defaults_sets_clears_and_validates(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """`model_tier` names a **model collection** now, not one of three fixed
    tiers — the field name is frozen but the values widened. A named
    collection must exist and hold at least one model, because an empty
    one resolves to nothing and the agent would silently run on the workspace
    default while claiming to route."""
    client, workspace_id = api
    # Default is no routing (NULL) — earlier behaviour (pinned / workspace default).
    default = await client.post("/api/agents", json={"name": "NoRoute"}, headers=CSRF)
    assert default.status_code == 201, default.text
    assert default.json()["model_tier"] is None

    deep = await _seed_collection(client, admin_engine, workspace_id, "Deep", "smart")
    fast = await _seed_collection(client, admin_engine, workspace_id, "Fast", "cheap")

    explicit = await client.post(
        "/api/agents",
        json={"name": "Deep Thinker", "model_tier": deep},
        headers=CSRF,
    )
    assert explicit.status_code == 201, explicit.text
    agent = explicit.json()
    assert agent["model_tier"] == deep

    # PATCH to a different collection bumps a version.
    patched = await client.patch(
        f"/api/agents/{agent['id']}", json={"model_tier": fast}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["model_tier"] == fast
    assert patched.json()["version"] == 2

    # Explicit null clears routing back to no-routing.
    cleared = await client.patch(
        f"/api/agents/{agent['id']}", json={"model_tier": None}, headers=CSRF
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["model_tier"] is None
    assert cleared.json()["version"] == 3

    # A slug no collection holds is a clean 404, never a silent no-op route.
    unknown = await client.post(
        "/api/agents", json={"name": "BadTier", "model_tier": "turbo"}, headers=CSRF
    )
    assert unknown.status_code == 404, unknown.text
    assert unknown.json()["error"]["code"] == "unknown_collection"

    # A malformed slug never reaches the lookup — the Field pattern rejects it.
    malformed = await client.post(
        "/api/agents", json={"name": "BadSlug", "model_tier": "Not A Slug"}, headers=CSRF
    )
    assert malformed.status_code == 422, malformed.text


async def test_duplicate_name_conflicts(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    body = {"name": "Dup"}
    assert (await client.post("/api/agents", json=body, headers=CSRF)).status_code == 201
    second = await client.post("/api/agents", json=body, headers=CSRF)
    assert second.status_code == 409, second.text


async def test_missing_agent_is_404(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    assert (await client.get(f"/api/agents/{uuid.uuid4()}")).status_code == 404


async def test_create_with_clean_skill_and_persona(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    skill = await _seed_skill(admin_engine, workspace_id)
    persona = await _seed_persona(admin_engine, workspace_id)
    created = await client.post(
        "/api/agents",
        json={"name": "Grounded", "skill_version_ids": [skill], "persona_id": persona},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["skill_version_ids"] == [skill]
    assert body["persona_id"] == persona
    assert body["persona_name"] == "voice"


async def test_create_rejects_quarantined_skill(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    skill = await _seed_skill(admin_engine, workspace_id, name="leaky", scan_status="quarantined")
    created = await client.post(
        "/api/agents", json={"name": "Bad", "skill_version_ids": [skill]}, headers=CSRF
    )
    assert created.status_code == 409, created.text
    assert "quarantined" in created.json()["error"]["message"]


async def test_create_rejects_unapproved_tool(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    tool = await _seed_tool(admin_engine, workspace_id, review="pending_review")
    created = await client.post(
        "/api/agents", json={"name": "Tooly", "tool_ids": [tool]}, headers=CSRF
    )
    assert created.status_code == 409, created.text
    assert "pending" in created.json()["error"]["message"]


async def test_create_rejects_unknown_persona(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await client.post(
        "/api/agents", json={"name": "Ghost", "persona_id": str(uuid.uuid4())}, headers=CSRF
    )
    assert created.status_code == 409, created.text


async def test_patch_copies_forward_attachments(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Changing only instructions bumps a version whose skills mirror the prior one."""
    client, workspace_id = api
    skill = await _seed_skill(admin_engine, workspace_id)
    agent = (
        await client.post(
            "/api/agents",
            json={"name": "Evolving", "skill_version_ids": [skill]},
            headers=CSRF,
        )
    ).json()
    patched = await client.patch(
        f"/api/agents/{agent['id']}", json={"instructions": "New guidance."}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["version"] == 2
    assert body["instructions"] == "New guidance."
    assert body["skill_version_ids"] == [skill]  # copied forward


async def test_patch_list_replace_and_scalar_clear(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    skill = await _seed_skill(admin_engine, workspace_id)
    persona = await _seed_persona(admin_engine, workspace_id)
    agent = (
        await client.post(
            "/api/agents",
            json={"name": "Full", "skill_version_ids": [skill], "persona_id": persona},
            headers=CSRF,
        )
    ).json()

    # Omitting a list leaves it unchanged; sending [] detaches.
    name_only = await client.patch(
        f"/api/agents/{agent['id']}", json={"name": "Renamed"}, headers=CSRF
    )
    assert name_only.json()["skill_version_ids"] == [skill]
    assert name_only.json()["version"] == 1  # name alone does not bump a version

    detached = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"skill_version_ids": [], "persona_id": ""},
        headers=CSRF,
    )
    assert detached.status_code == 200, detached.text
    assert detached.json()["skill_version_ids"] == []
    assert detached.json()["persona_id"] is None
    assert detached.json()["version"] == 2


async def test_attachment_summaries_follow_attach_order(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """The agent payload carries resolved attachment summaries so the UI
    renders attached rows from one fetch, in the order they were attached."""
    client, workspace_id = api
    second = await _seed_tool(admin_engine, workspace_id, name="zzz-last")
    first = await _seed_tool(admin_engine, workspace_id, name="aaa-first")
    skill = await _seed_skill(admin_engine, workspace_id)
    kb = await _seed_knowledge_base(admin_engine, workspace_id)

    created = await client.post(
        "/api/agents",
        json={
            "name": "Summarised",
            # Deliberately not alphabetical: attach_order must win over name.
            "tool_ids": [second, first],
            "skill_version_ids": [skill],
            "knowledge_base_ids": [kb],
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert [tool["id"] for tool in body["tools"]] == [second, first]
    assert [tool["name"] for tool in body["tools"]] == ["zzz-last", "aaa-first"]
    assert body["tools"][0]["kind"] == "native"
    assert body["tools"][0]["review_status"] == "approved"
    assert body["tools"][0]["mcp_server_id"] is None
    assert body["skills"] == [
        {
            "skill_version_id": skill,
            "skill_id": body["skills"][0]["skill_id"],
            "name": "refunds",
            "version": 1,
            "scan_status": "clean",
        }
    ]
    assert body["knowledge"] == [{"id": kb, "name": "handbook"}]

    # GET and the list endpoint carry the same summaries.
    got = (await client.get(f"/api/agents/{body['id']}")).json()
    assert [tool["id"] for tool in got["tools"]] == [second, first]
    listed = (await client.get("/api/agents")).json()["items"]
    assert [tool["id"] for tool in listed[0]["tools"]] == [second, first]


async def _audit_rows(
    admin_engine: AsyncEngine, workspace_id: str, *, action: str
) -> list[dict[str, object]]:
    async with admin_engine.begin() as conn:
        rows = (
            (
                await conn.execute(
                    text(
                        "SELECT target_id, metadata FROM audit_log"
                        " WHERE workspace_id = :ws AND action = :action"
                    ),
                    {"ws": workspace_id, "action": action},
                )
            )
            .mappings()
            .all()
        )
    return [dict(row) for row in rows]


async def test_create_with_tool_options_sets_allow_autonomous(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    granted = await _seed_tool(admin_engine, workspace_id, name="granted")
    gated = await _seed_tool(admin_engine, workspace_id, name="gated")
    created = await client.post(
        "/api/agents",
        json={
            "name": "Autonomy",
            "tool_ids": [granted, gated],
            "tool_options": {granted: {"allow_autonomous": True}},
        },
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    by_id = {tool["id"]: tool["allow_autonomous"] for tool in created.json()["tools"]}
    assert by_id == {granted: True, gated: False}

    rows = await _audit_rows(admin_engine, workspace_id, action="agent.tool_allow_autonomous")
    assert rows == [
        {
            "target_id": created.json()["id"],
            "metadata": {"tool_id": granted, "from": False, "to": True},
        }
    ]


async def test_builtin_tools_round_trip_and_copy_forward(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Built-ins are stored on the version — set on create, copied forward
    by a PATCH that omits them, replaced by one that sends them, and readable
    on a historical version."""
    client, _ = api
    entries = [
        {"id": "web_fetch", "allow_autonomous": False},
        {"id": "http_request", "allow_autonomous": True},
    ]
    created = await client.post(
        "/api/agents",
        # A repeated id binds once; the first entry wins.
        json={"name": "Builtins", "builtin_tools": [*entries, {"id": "web_fetch"}]},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    agent = created.json()
    assert agent["builtin_tools"] == entries

    kept = await client.patch(
        f"/api/agents/{agent['id']}", json={"memory_mode": "summary"}, headers=CSRF
    )
    assert kept.status_code == 200, kept.text
    assert kept.json()["version"] == 2
    assert kept.json()["builtin_tools"] == entries

    replaced = await client.patch(
        f"/api/agents/{agent['id']}", json={"builtin_tools": []}, headers=CSRF
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["version"] == 3
    assert replaced.json()["builtin_tools"] == []

    v1 = await client.get(f"/api/agents/{agent['id']}/versions/1")
    assert v1.status_code == 200, v1.text
    assert v1.json()["builtin_tools"] == entries


async def test_a_new_agent_starts_with_the_default_builtins(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """revised by crew economy: omitted, a new agent gets
    web_fetch + current_datetime + code_run (on its default approval mode); an
    explicit empty list is honoured."""
    client, _ = api
    default = await client.post("/api/agents", json={"name": "Defaults"}, headers=CSRF)
    assert default.status_code == 201, default.text
    entries = default.json()["builtin_tools"]
    assert [entry["id"] for entry in entries] == ["web_fetch", "current_datetime", "code_run"]
    assert not any(entry["allow_autonomous"] for entry in entries)
    assert all(entry.get("approval") is None for entry in entries)
    none = await client.post(
        "/api/agents", json={"name": "Bare", "builtin_tools": []}, headers=CSRF
    )
    assert none.status_code == 201, none.text
    assert none.json()["builtin_tools"] == []


async def test_unknown_builtin_tool_is_refused(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    created = await client.post(
        "/api/agents",
        json={"name": "Typo", "builtin_tools": [{"id": "web_scrape"}]},
        headers=CSRF,
    )
    assert created.status_code == 422, created.text
    assert "web_scrape" in created.text


async def test_omitted_tool_options_defaults_every_tool_to_false(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A legacy client posting a plain `tool_ids` list (no `tool_options` key
    at all) must never silently grant autonomy."""
    client, workspace_id = api
    tool = await _seed_tool(admin_engine, workspace_id)
    created = await client.post(
        "/api/agents", json={"name": "Legacy", "tool_ids": [tool]}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    assert created.json()["tools"][0]["allow_autonomous"] is False
    assert await _audit_rows(admin_engine, workspace_id, action="agent.tool_allow_autonomous") == []


async def test_patch_flips_switch_creates_version_and_audit_entry(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    tool = await _seed_tool(admin_engine, workspace_id)
    agent = (
        await client.post(
            "/api/agents", json={"name": "Flippable", "tool_ids": [tool]}, headers=CSRF
        )
    ).json()
    assert agent["tools"][0]["allow_autonomous"] is False

    patched = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"tool_options": {tool: {"allow_autonomous": True}}},
        headers=CSRF,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["version"] == 2  # a real version, not an in-place mutation
    assert body["tool_ids"] == [tool]  # tool_ids untouched, copied forward
    assert body["tools"][0]["allow_autonomous"] is True

    rows = await _audit_rows(admin_engine, workspace_id, action="agent.tool_allow_autonomous")
    assert rows == [
        {"target_id": agent["id"], "metadata": {"tool_id": tool, "from": False, "to": True}}
    ]


async def test_tool_options_omitted_on_patch_preserves_prior_flags(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """`tool_options` not in the PATCH body copies each continuing tool's flag
    forward from the active version -- the same "omitted = unchanged" rule
    every other version-bearing field follows."""
    client, workspace_id = api
    tool = await _seed_tool(admin_engine, workspace_id)
    agent = (
        await client.post(
            "/api/agents",
            json={
                "name": "Sticky",
                "tool_ids": [tool],
                "tool_options": {tool: {"allow_autonomous": True}},
            },
            headers=CSRF,
        )
    ).json()
    # The create itself audited the initial False -> True grant.
    before = await _audit_rows(admin_engine, workspace_id, action="agent.tool_allow_autonomous")
    assert len(before) == 1

    # Touch an unrelated version-bearing field; tool_ids/tool_options untouched.
    patched = await client.patch(
        f"/api/agents/{agent['id']}", json={"memory_mode": "summary"}, headers=CSRF
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["version"] == 2
    assert body["tools"][0]["allow_autonomous"] is True
    # No new audit row: the flag itself did not change between these versions.
    after = await _audit_rows(admin_engine, workspace_id, action="agent.tool_allow_autonomous")
    assert after == before


async def test_version_history_reflects_the_flag_at_that_version(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    tool = await _seed_tool(admin_engine, workspace_id)
    agent = (
        await client.post(
            "/api/agents", json={"name": "Historical", "tool_ids": [tool]}, headers=CSRF
        )
    ).json()
    await client.patch(
        f"/api/agents/{agent['id']}",
        json={"tool_options": {tool: {"allow_autonomous": True}}},
        headers=CSRF,
    )

    v1 = await client.get(f"/api/agents/{agent['id']}/versions/1")
    v2 = await client.get(f"/api/agents/{agent['id']}/versions/2")
    assert v1.json()["tools"][0]["allow_autonomous"] is False
    assert v2.json()["tools"][0]["allow_autonomous"] is True


async def test_summary_reports_status_decay_after_attach(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """A tool suspended *after* attach stays attached (attach_checks only gate
    writes) — the summary must surface the decayed status so the UI can warn."""
    client, workspace_id = api
    tool = await _seed_tool(admin_engine, workspace_id, name="risky")
    agent = (
        await client.post("/api/agents", json={"name": "Decayed", "tool_ids": [tool]}, headers=CSRF)
    ).json()
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tools SET review_status = 'suspended' WHERE id = :id"), {"id": tool}
        )

    got = (await client.get(f"/api/agents/{agent['id']}")).json()
    assert got["tool_ids"] == [tool]
    assert got["tools"][0]["review_status"] == "suspended"


async def test_deleting_a_tool_detaches_it_from_both_projections(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """`agent_tools.tool_id` is `ON DELETE CASCADE` (0014_agents), so deleting a
    tool drops the join row: the id array and the summaries stay in step and no
    dangling reference can survive. `_hydrate` still skips unresolved ids
    defensively, but this is why that path has no reachable trigger today."""
    client, workspace_id = api
    kept = await _seed_tool(admin_engine, workspace_id, name="kept")
    doomed = await _seed_tool(admin_engine, workspace_id, name="doomed")
    agent = (
        await client.post(
            "/api/agents", json={"name": "Ghosted", "tool_ids": [kept, doomed]}, headers=CSRF
        )
    ).json()
    assert agent["tool_ids"] == [kept, doomed]
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM tools WHERE id = :id"), {"id": doomed})

    got = (await client.get(f"/api/agents/{agent['id']}")).json()
    assert got["tool_ids"] == [kept]
    assert [tool["id"] for tool in got["tools"]] == [kept]


async def test_mcp_tool_summary_carries_its_server(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Tools grouped by source need the server name resolved server-side."""
    client, workspace_id = api
    server_id, tool_id = await _seed_mcp_tool(admin_engine, workspace_id)
    agent = (
        await client.post(
            "/api/agents", json={"name": "Connected", "tool_ids": [tool_id]}, headers=CSRF
        )
    ).json()
    summary = agent["tools"][0]
    assert summary["mcp_server_id"] == server_id
    assert summary["mcp_server_name"] == "GitHub"
    assert summary["kind"] == "mcp_external"
    assert summary["description"] == "Open a pull request."


async def test_rls_isolates_across_workspaces(ws_app: FastAPI) -> None:
    alice, _ = await _register(ws_app)
    bob, _ = await _register(ws_app)
    try:
        agent = (await alice.post("/api/agents", json={"name": "Alice Agent"}, headers=CSRF)).json()
        assert (await bob.get("/api/agents")).json()["items"] == []
        assert (await bob.get(f"/api/agents/{agent['id']}")).status_code == 404
    finally:
        await alice.aclose()
        await bob.aclose()


async def test_description_roundtrips_without_publishing_a_version(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """`description` is identity, not behaviour.

    It lives on `agents` beside `name`, so writing it must NOT copy-forward a
    new `agent_versions` row -- nothing at run time reads it, and a typo fix
    that bumped the version would spam a history the user can see.
    """
    client, _ = api
    created = await client.post(
        "/api/agents",
        json={"name": "Refunds", "description": "Decides refunds per policy."},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    agent = created.json()
    assert agent["description"] == "Decides refunds per policy."
    assert agent["version"] == 1

    # The listing carries it too -- that is half the reason it exists.
    listed = await client.get("/api/agents")
    row = next(item for item in listed.json()["items"] if item["id"] == agent["id"])
    assert row["description"] == "Decides refunds per policy."

    edited = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"description": "Decides refunds, cites the rule."},
        headers=CSRF,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["description"] == "Decides refunds, cites the rule."
    assert edited.json()["version"] == 1, "editing a description must not publish a version"

    # A behaviour field in the same PATCH still does publish one.
    bumped = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"description": "Third wording.", "instructions": "New brief."},
        headers=CSRF,
    )
    assert bumped.status_code == 200, bumped.text
    assert bumped.json()["version"] == 2
    assert bumped.json()["description"] == "Third wording."


async def test_description_defaults_null_and_can_be_cleared(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Omitting the key leaves it alone; an explicit null clears it."""
    client, _ = api
    agent = (await client.post("/api/agents", json={"name": "Blank"}, headers=CSRF)).json()
    assert agent["description"] is None

    await client.patch(f"/api/agents/{agent['id']}", json={"description": "Set."}, headers=CSRF)
    # A PATCH that does not mention description must not wipe it.
    untouched = await client.patch(
        f"/api/agents/{agent['id']}", json={"name": "Blank II"}, headers=CSRF
    )
    assert untouched.json()["description"] == "Set."

    cleared = await client.patch(
        f"/api/agents/{agent['id']}", json={"description": None}, headers=CSRF
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["description"] is None


async def test_a_draft_knowledge_base_cannot_be_attached(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    """Nothing uses a draft — attaching one is refused,
    and the same base attaches once it is published."""
    client, workspace_id = api
    kb = await _seed_knowledge_base(admin_engine, workspace_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET status = 'draft' WHERE id = :id"), {"id": kb}
        )

    refused = await client.post(
        "/api/agents", json={"name": "Too soon", "knowledge_base_ids": [kb]}, headers=CSRF
    )
    assert refused.status_code == 409, refused.text
    assert "draft" in refused.json()["error"]["message"]

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE knowledge_bases SET status = 'active' WHERE id = :id"), {"id": kb}
        )
    attached = await client.post(
        "/api/agents", json={"name": "In time", "knowledge_base_ids": [kb]}, headers=CSRF
    )
    assert attached.status_code == 201, attached.text


async def test_agent_list_pages_by_name(api: tuple[httpx.AsyncClient, str]) -> None:
    """`limit` + `cursor` page the list in its unpaged order (by name)."""
    client, _ = api
    for name in ["Cedar", "alder", "Birch", "Birch 2", "Elm"]:
        assert (
            await client.post("/api/agents", json={"name": name}, headers=CSRF)
        ).status_code == 201
    listed = (await client.get("/api/agents")).json()
    assert listed["next_cursor"] is None
    every = [item["id"] for item in listed["items"]]
    assert await walk_pages(client, "/api/agents") == every
    assert (await client.get("/api/agents?cursor=nope")).status_code == 422


# --- overlapping saves -----------------------------------------------------------


async def test_a_save_from_a_stale_form_is_refused_not_applied(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Two editors load version 1. The first saves (version 2). The second's
    full-form save names version 1 and would revert the first's change, so it
    is refused with 409 and nothing is written."""
    client, _ = api
    body = {"name": "Shared", "instructions": "v1"}
    agent = (await client.post("/api/agents", json=body, headers=CSRF)).json()
    first = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"instructions": "from tab one", "expected_version": 1},
        headers=CSRF,
    )
    assert first.status_code == 200, first.text
    assert first.json()["version"] == 2

    stale = await client.patch(
        f"/api/agents/{agent['id']}",
        json={"instructions": "from tab two", "expected_version": 1},
        headers=CSRF,
    )
    assert stale.status_code == 409, stale.text
    assert "version 1" in stale.text and "is 2" in stale.text

    current = (await client.get(f"/api/agents/{agent['id']}")).json()
    assert (current["version"], current["instructions"]) == (2, "from tab one")


async def test_a_save_without_a_precondition_still_works(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    agent = (await client.post("/api/agents", json={"name": "Old client"}, headers=CSRF)).json()
    saved = await client.patch(
        f"/api/agents/{agent['id']}", json={"instructions": "no precondition"}, headers=CSRF
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 2


async def test_concurrent_saves_each_get_their_own_version(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    """Without the parent lock, overlapping saves both computed the same next
    version and the loser failed on the unique key with a 500."""
    import asyncio

    client, _ = api
    agent = (await client.post("/api/agents", json={"name": "Busy"}, headers=CSRF)).json()
    saves = await asyncio.gather(
        *(
            client.patch(
                f"/api/agents/{agent['id']}", json={"instructions": f"save {n}"}, headers=CSRF
            )
            for n in range(5)
        )
    )
    assert [s.status_code for s in saves] == [200] * 5, [s.text for s in saves]
    assert sorted(s.json()["version"] for s in saves) == [2, 3, 4, 5, 6]
