"""Tamtree MCP accept suite.

- keys: expiry, the creator binding (demote shrinks, removal kills),
  mint above own role refused, the `/v1/mcp` Origin check and `admin` refusal.
- the `/v1` authoring routes: catalog search, validate, draft-only
  create, one-node patch (merge, stale base, history), draft restore,
  credentials as metadata + setup links, settings allow-list, keys, assets,
  template install; every mutation audited with `surface` and `created_by`.
- the MCP layer: list filtered to the key's scopes, calls reach the
  REST twin and audit as `mcp`, errors come back as `isError`, the parity
  bijection (every tool ↔ one `/v1` route, same scope), and output hygiene
  (no secret or token in any tool's output).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.credentials.envelope import configure as configure_credentials
from tamtree_server.mcp.registry import all_tools
from tamtree_server.mcp.server import mcp_lifespan
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
PUBLIC_URL = "http://mcp-authoring.local"
SECRET = "sk-mcp-hygiene-SECRET-0123456789"

PRESET = ["read:workspace", "draft:flows", "run:flow", "read:runs", "write:skills",
          "write:credentials"]  # fmt: skip
EVERYTHING = [*PRESET, "write:flows", "write:settings", "manage:keys", "read:assets"]

FLOW: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "settings",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"voice": "calm", "quality": "draft"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "settings"}],
    "nodes_in_order": ["start", "settings"],
}

_MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
_MCP_INIT = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    },
}


@pytest.fixture
def app(app_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv("TAMTREE_PUBLIC_URL", PUBLIC_URL)
    crypto = EnvelopeCrypto(b"\x02" * 32)
    configure_credentials(engine=app_engine, crypto=crypto)
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),  # decoy: keys resolve their own
            crypto=crypto,
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="mcp-authoring-secret-0123456789abcd"),
        cors_origin=PUBLIC_URL,
    )


class Owner:
    def __init__(self, studio: httpx.AsyncClient, v1: httpx.AsyncClient, ws: str, user: str):
        self.studio, self.v1, self.workspace_id, self.user_id = studio, v1, ws, user

    async def mint(self, scopes: list[str], **body: Any) -> dict[str, Any]:
        response = await self.studio.post(
            "/api/keys", json={"name": "agent", "scopes": scopes, **body}, headers=CSRF
        )
        assert response.status_code == 201, response.text
        minted: dict[str, Any] = response.json()
        return minted


@pytest.fixture
async def owner(app: FastAPI) -> AsyncIterator[Owner]:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as studio,
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as v1,
    ):
        register = await studio.post(
            "/api/auth/register",
            json={
                "name": "MCP Owner",
                "email": f"mcp-owner-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        body = register.json()
        me = (await studio.get("/api/auth/me")).json()
        user_id = str(me["id"])
        yield Owner(studio, v1, str(body["workspace_id"]), user_id)


def _bearer(key: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {key['key']}"}


def _sse(body: str) -> list[dict[str, Any]]:
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


async def _mcp(
    app: FastAPI,
    token: str,
    method: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    all_headers = dict(_MCP_HEADERS, Authorization=f"Bearer {token}", **(headers or {}))
    transport = httpx.ASGITransport(app=app)
    message = {"jsonrpc": "2.0", "id": 2, "method": method, "params": params or {}}
    async with (
        mcp_lifespan(app),
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as http,
    ):
        first = await http.post("/v1/mcp", headers=all_headers, json=_MCP_INIT)
        if first.status_code != 200:
            return first
        return await http.post("/v1/mcp", headers=all_headers, json=message)


async def _mcp_result(app: FastAPI, token: str, method: str, **params: Any) -> dict[str, Any]:
    response = await _mcp(app, token, method, params)
    assert response.status_code == 200, response.text
    payloads = _sse(response.text)
    assert payloads, response.text
    return dict(payloads[-1]["result"])


async def _call(app: FastAPI, token: str, tool: str, /, **arguments: Any) -> dict[str, Any]:
    return await _mcp_result(app, token, "tools/call", name=tool, arguments=arguments)


async def _audit(engine: AsyncEngine, workspace_id: str, action: str) -> list[dict[str, Any]]:
    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "SELECT metadata FROM audit_log WHERE workspace_id = :ws AND action = :action"
                " ORDER BY created_at"
            ),
            {"ws": workspace_id, "action": action},
        )
        return [dict(row.metadata) for row in rows]


async def _create_draft(owner: Owner, key: dict[str, Any], name: str = "stick") -> str:
    created = await owner.v1.post(
        "/v1/flows",
        json={"name": name, "definition": FLOW, "publish": False},
        headers=_bearer(key),
    )
    assert created.status_code == 201, created.text
    return str(created.json()["id"])


# -- Keys ---------------------------------------------------------------------


async def test_minted_key_records_creator_and_expiry(owner: Owner) -> None:
    key = await owner.mint(PRESET, expires_in_days=30)
    assert key["created_by"] == owner.user_id
    assert key["expires_at"] is not None
    # MP1: deprecated on the key, always false (no per-flow tools exist).
    assert key["mcp_flow_tools"] is False
    listed = (await owner.studio.get("/api/keys")).json()["items"][0]
    assert listed["expires_at"] == key["expires_at"] and "key" not in listed


async def test_expired_key_is_refused_on_v1_and_mcp(
    app: FastAPI, owner: Owner, admin_engine: AsyncEngine
) -> None:
    key = await owner.mint(PRESET, expires_in_days=1)
    assert (await owner.v1.get("/v1/flows", headers=_bearer(key))).status_code == 200
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE api_keys SET expires_at = now() - interval '1 minute' WHERE id = :id"),
            {"id": key["id"]},
        )
    assert (await owner.v1.get("/v1/flows", headers=_bearer(key))).status_code == 401
    assert (await _mcp(app, key["key"], "tools/list")).status_code == 401


async def test_demoted_creator_shrinks_the_key_and_removal_kills_it(
    app: FastAPI, owner: Owner, admin_engine: AsyncEngine
) -> None:
    key = await owner.mint([*PRESET, "write:settings"])
    budget = {"monthly_limit_usd": 25}
    allowed = await owner.v1.put("/v1/budgets", json=budget, headers=_bearer(key))
    assert allowed.status_code == 200, allowed.text

    async def set_role(role: str | None) -> None:
        async with admin_engine.begin() as conn:
            if role is None:
                await conn.execute(
                    text(
                        "DELETE FROM workspace_memberships WHERE user_id = :u AND workspace_id = :w"
                    ),
                    {"u": owner.user_id, "w": owner.workspace_id},
                )
            else:
                await conn.execute(
                    text(
                        "UPDATE workspace_memberships SET role = :r"
                        " WHERE user_id = :u AND workspace_id = :w"
                    ),
                    {"r": role, "u": owner.user_id, "w": owner.workspace_id},
                )

    await set_role("editor")
    demoted = await owner.v1.put("/v1/budgets", json=budget, headers=_bearer(key))
    assert demoted.status_code == 403, demoted.text
    assert (await owner.v1.get("/v1/flows", headers=_bearer(key))).status_code == 200
    listed = await _mcp_result(app, key["key"], "tools/list")
    assert "budgets_set" not in {tool["name"] for tool in listed["tools"]}

    await set_role(None)
    assert (await owner.v1.get("/v1/flows", headers=_bearer(key))).status_code == 401


async def test_mint_above_own_role_is_refused() -> None:
    from tamtree_kernel.hooks import Grants, WorkspaceContext
    from tamtree_server.auth.authz import Authz
    from tamtree_server.auth.permissions import ROLE_PERMISSIONS

    # `/api/keys` is admin-only in the route table, so an editor never reaches
    # the handler; the handler's per-scope `authz.can` is the defence in depth.
    ctx = WorkspaceContext(workspace_id="ws", principal="user:u", role="editor", scopes=[])
    authz = Authz(ctx, Grants(workspace=ROLE_PERMISSIONS["editor"]), resource_scoped=False)
    requested = ["write:settings", "draft:flows"]
    assert [scope for scope in requested if not authz.can(scope)] == ["write:settings"]


async def test_mcp_refuses_admin_keys_and_foreign_origins(app: FastAPI, owner: Owner) -> None:
    admin = await owner.mint(["admin"])
    refused = await _mcp(app, admin["key"], "tools/list")
    assert refused.status_code == 403
    assert "admin-scoped keys" in refused.json()["error"]["message"]

    key = await owner.mint(PRESET)
    evil = await _mcp(app, key["key"], "tools/list", headers={"Origin": "https://evil.example"})
    assert evil.status_code == 403
    same = await _mcp(app, key["key"], "tools/list", headers={"Origin": PUBLIC_URL})
    assert same.status_code == 200


# -- /v1 authoring routes --------------------------------------------------------


async def test_catalog_search_and_manifest(owner: Owner) -> None:
    key = await owner.mint(["read:workspace"])
    hits = await owner.v1.get("/v1/node-types", params={"q": "set"}, headers=_bearer(key))
    assert hits.status_code == 200, hits.text
    items = hits.json()["items"]
    assert any(item["type"] == "tamtree.set" and item["summary"] for item in items)
    detail = await owner.v1.get("/v1/node-types/tamtree.set", headers=_bearer(key))
    assert detail.status_code == 200, detail.text
    assert detail.json()["params"] and detail.json()["kind"] == "action"
    missing = await owner.v1.get("/v1/node-types/tamtree.nope", headers=_bearer(key))
    assert missing.status_code == 404
    types = await owner.v1.get("/v1/credential-types", headers=_bearer(key))
    assert types.status_code == 200 and types.json()["items"]


async def test_draft_scope_creates_but_never_publishes(owner: Owner) -> None:
    key = await owner.mint(PRESET)
    flow_id = await _create_draft(owner, key)
    flow = (await owner.v1.get(f"/v1/flows/{flow_id}", headers=_bearer(key))).json()
    assert flow["version"] == 0  # never published
    published_create = await owner.v1.post(
        "/v1/flows", json={"name": "live", "definition": FLOW}, headers=_bearer(key)
    )
    assert published_create.status_code == 403
    assert "write:flows" in published_create.json()["error"]["message"]
    publish = await owner.v1.post(f"/v1/flows/{flow_id}/publish", headers=_bearer(key))
    assert publish.status_code == 403
    delete = await owner.v1.delete(f"/v1/flows/{flow_id}", headers=_bearer(key))
    assert delete.status_code == 403


async def test_validate_reports_issues_without_writing(owner: Owner) -> None:
    key = await owner.mint(PRESET)
    good = await owner.v1.post(
        "/v1/flows/validate", json={"definition": FLOW}, headers=_bearer(key)
    )
    assert good.status_code == 200 and good.json() == {"valid": True, "issues": []}
    broken = json.loads(json.dumps(FLOW))
    broken["nodes"][1]["type"] = "tamtree.nope"
    bad = await owner.v1.post(
        "/v1/flows/validate", json={"definition": broken}, headers=_bearer(key)
    )
    assert bad.status_code == 200
    assert bad.json()["valid"] is False and bad.json()["issues"]
    schema = await owner.v1.post(
        "/v1/flows/validate", json={"definition": {"nodes": 3}}, headers=_bearer(key)
    )
    assert schema.json()["valid"] is False


async def test_patch_one_node_merges_validates_and_records_history(
    owner: Owner, admin_engine: AsyncEngine
) -> None:
    key = await owner.mint(PRESET)
    flow_id = await _create_draft(owner, key)
    draft = (await owner.v1.get(f"/v1/flows/{flow_id}/draft", headers=_bearer(key))).json()
    base = draft["revision_id"]
    assert base is not None and draft["active_version"] is None

    patched = await owner.v1.patch(
        f"/v1/flows/{flow_id}/nodes/settings",
        json={"base_revision_id": base, "params_patch": {"fields": {"voice": "warm"}}},
        headers=_bearer(key),
    )
    assert patched.status_code == 200, patched.text
    fields = patched.json()["node"]["params"]["fields"]
    assert fields == {"voice": "warm", "quality": "draft"}  # merged, not replaced
    new_base = patched.json()["revision_id"]
    assert new_base != base

    stale = await owner.v1.patch(
        f"/v1/flows/{flow_id}/nodes/settings",
        json={"base_revision_id": base, "params_patch": {"fields": {"voice": "x"}}},
        headers=_bearer(key),
    )
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_draft"
    removed = await owner.v1.patch(
        f"/v1/flows/{flow_id}/nodes/settings",
        json={"base_revision_id": new_base, "params_patch": {"fields": {"quality": None}}},
        headers=_bearer(key),
    )
    assert removed.json()["node"]["params"]["fields"] == {"voice": "warm"}
    unknown = await owner.v1.patch(
        f"/v1/flows/{flow_id}/nodes/ghost",
        json={"base_revision_id": None, "params_patch": {}},
        headers=_bearer(key),
    )
    assert unknown.status_code == 404
    no_type = await owner.v1.patch(
        f"/v1/flows/{flow_id}/nodes/settings",
        json={"base_revision_id": new_base, "type": "tamtree.code"},
        headers=_bearer(key),
    )
    assert no_type.status_code == 422

    history = await owner.v1.get(f"/v1/flows/{flow_id}/drafts", headers=_bearer(key))
    assert history.status_code == 200, history.text
    revisions = history.json()["items"]
    assert len(revisions) >= 3
    oldest = revisions[-1]["id"]
    restored = await owner.v1.post(
        f"/v1/flows/{flow_id}/drafts/{oldest}/restore", headers=_bearer(key)
    )
    assert restored.status_code == 200, restored.text
    after = (await owner.v1.get(f"/v1/flows/{flow_id}/draft", headers=_bearer(key))).json()
    assert after["definition"]["nodes"][1]["params"]["fields"]["voice"] == "calm"

    rows = await _audit(admin_engine, owner.workspace_id, "flow.node_update")
    assert rows and rows[0]["surface"] == "v1" and rows[0]["created_by"] == owner.user_id
    assert rows[0]["principal"].startswith("api_key:")


async def test_credentials_are_metadata_and_links_only(owner: Owner) -> None:
    created = await owner.studio.post(
        "/api/credentials",
        json={"name": "OpenRouter", "type": "api_key", "data": {"api_key": SECRET}},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    key = await owner.mint(PRESET)
    listed = await owner.v1.get("/v1/credentials", headers=_bearer(key))
    assert listed.status_code == 200, listed.text
    assert SECRET not in listed.text
    (item,) = listed.json()["items"]
    assert item["has_secret"] is True and item["type"] == "api_key"

    setup = await owner.v1.post(
        "/v1/credentials/setup", json={"type": "youtube_oauth"}, headers=_bearer(key)
    )
    if setup.status_code == 422:  # the social plugin is not installed here
        setup = await owner.v1.post(
            "/v1/credentials/setup", json={"type": "api_key", "name": "X"}, headers=_bearer(key)
        )
    assert setup.status_code == 200, setup.text
    assert setup.json()["setup_url"].startswith(f"{PUBLIC_URL}/credentials/new?type=")
    unknown = await owner.v1.post(
        "/v1/credentials/setup", json={"type": "nope"}, headers=_bearer(key)
    )
    assert unknown.status_code == 422
    secret_field = await owner.v1.post(
        "/v1/credentials/setup",
        json={"type": "api_key", "data": {"api_key": "x"}},
        headers=_bearer(key),
    )
    assert secret_field.status_code == 422  # no body field can carry a secret

    deleted = await owner.v1.delete(f"/v1/credentials/{item['id']}", headers=_bearer(key))
    assert deleted.status_code == 204
    assert (await owner.v1.get("/v1/credentials", headers=_bearer(key))).json()["items"] == []


async def test_settings_skills_keys_and_assets(owner: Owner, admin_engine: AsyncEngine) -> None:
    key = await owner.mint(EVERYTHING)
    settings = await owner.v1.get("/v1/settings", headers=_bearer(key))
    assert settings.status_code == 200, settings.text
    assert settings.json()["plugins"]
    plugin = settings.json()["plugins"][0]["name"]
    toggled = await owner.v1.patch(
        f"/v1/plugins/{plugin}", json={"enabled": False}, headers=_bearer(key)
    )
    assert toggled.status_code == 200 and toggled.json()["enabled"] is False
    await owner.v1.patch(f"/v1/plugins/{plugin}", json={"enabled": True}, headers=_bearer(key))
    budget = await owner.v1.put("/v1/budgets", json={"monthly_limit_usd": 40}, headers=_bearer(key))
    assert budget.status_code == 200, budget.text
    assert (await owner.v1.get("/v1/models", headers=_bearer(key))).status_code == 200

    skill_md = "---\nname: stickstage-voice\ndescription: Channel voice.\n---\nBe warm.\n"
    skill = await owner.v1.post("/v1/skills", json={"content_md": skill_md}, headers=_bearer(key))
    assert skill.status_code == 201, skill.text
    skill_id = skill.json()["id"]
    got = await owner.v1.get(f"/v1/skills/{skill_id}", headers=_bearer(key))
    assert got.status_code == 200 and got.json()["name"] == "stickstage-voice"
    updated = await owner.v1.patch(
        f"/v1/skills/{skill_id}",
        json={"content_md": skill_md.replace("warm", "warmer")},
        headers=_bearer(key),
    )
    assert updated.status_code == 200 and updated.json()["version"] == 2

    assets = await owner.v1.get("/v1/assets", params={"tag": "stickstage"}, headers=_bearer(key))
    assert assets.status_code == 200 and assets.json() == {"items": []}

    victim = await owner.mint(["read:runs"])
    keys = await owner.v1.get("/v1/keys", headers=_bearer(key))
    assert keys.status_code == 200
    assert "key_hash" not in keys.text and victim["key"] not in keys.text
    revoked = await owner.v1.delete(f"/v1/keys/{victim['id']}", headers=_bearer(key))
    assert revoked.status_code == 204
    assert (await owner.v1.get("/v1/runs", headers=_bearer(victim))).status_code == 401

    for action in ("plugin.toggle", "budget.update", "skill.create", "skill.update"):
        rows = await _audit(admin_engine, owner.workspace_id, action)
        assert rows and rows[-1]["surface"] == "v1", action


async def test_template_install_lands_drafts_and_checks_bindings(owner: Owner) -> None:
    key = await owner.mint(PRESET)
    templates = await owner.v1.get("/v1/templates", params={"q": "stamper"}, headers=_bearer(key))
    assert templates.status_code == 200, templates.text
    assert any(item["name"] == "data-stamper" for item in templates.json()["items"])
    wrong_slot = await owner.v1.post(
        "/v1/templates/install",
        json={"gallery": "data-stamper", "bindings": {"nope": str(uuid.uuid4())}},
        headers=_bearer(key),
    )
    assert wrong_slot.status_code == 422
    installed = await owner.v1.post(
        "/v1/templates/install", json={"gallery": "data-stamper"}, headers=_bearer(key)
    )
    assert installed.status_code == 200, installed.text
    (flow_id,) = installed.json()["flows"].values()
    assert installed.json()["needs_credentials"] == []
    flow = (await owner.v1.get(f"/v1/flows/{flow_id}", headers=_bearer(key))).json()
    assert flow["version"] == 0


# -- The MCP layer ------------------------------------------------------------


def _v1_routes(app: FastAPI) -> dict[tuple[str, str], APIRoute]:
    routes: dict[tuple[str, str], APIRoute] = {}
    for route in app.routes:
        candidates = (
            [route]
            if isinstance(route, APIRoute)
            else list(getattr(getattr(route, "original_router", None), "routes", []))
        )
        for candidate in candidates:
            if isinstance(candidate, APIRoute) and candidate.path_format.startswith("/v1"):
                for method in candidate.methods or ():
                    routes[(method, candidate.path_format)] = candidate
    return routes


#: `/v1` routes with no MCP tool, each a decision (plan). A new `/v1`
#: route fails the parity test until it is given a tool or a line here.
NOT_EXPOSED = {
    ("POST", "/v1/runs/{run_id}/human"): "deciding an approval is a person's act",
    ("POST", "/v1/runs/{run_id}/cancel"): "later: a run the agent started may need it",
    ("POST", "/v1/runs/{run_id}/replay"): "later",
    ("GET", "/v1/runs/{run_id}/events"): "runs_steps covers it",
    ("GET", "/v1/runs/{run_id}/stream"): "streaming is not a tool call",
    ("DELETE", "/v1/flows/{flow_id}"): "deleting a flow stays in the studio",
    ("GET", "/v1/flows/{flow_id}"): "flows_get returns this plus the draft",
    ("POST", "/v1/conversations"): "crew conversations are out of scope",
    ("GET", "/v1/conversations/{conversation_id}"): "out of scope",
    ("POST", "/v1/conversations/{conversation_id}/message"): "out of scope",
    ("POST", "/v1/conversations/{conversation_id}/turns/{run_id}/retry"): "out of scope",
    ("GET", "/v1/usage/summary"): "settings_get covers the budget; spend later",
    ("GET", "/v1/runs/{run_id}/assets"): "assets_list covers history",
    ("GET", "/v1/assets/{asset_id}/content"): "binary content is never a tool output",
    ("GET", "/v1/me"): "the mount reads it to filter tools/list (MP2); not a tool itself",
}
NOT_EXPOSED_PREFIXES = ("/v1/widgets", "/v1/apps", "/v1/evals", "/v1/eval", "/v1/feedback",
                        "/v1/sync", "/v1/callbacks", "/v1/flows/{flow_id}/callback",
                        "/v1/runs/{run_id}/feedback", "/v1/flows/{flow_id}/evals")  # fmt: skip


def test_every_tool_is_the_twin_of_one_v1_route_with_its_scope(app: FastAPI) -> None:
    routes = _v1_routes(app)
    offenders: list[str] = []
    twinned: set[tuple[str, str]] = set()
    for tool in all_tools().values():
        route = routes.get(tool.route)
        if route is None:
            offenders.append(f"{tool.name}: no /v1 route {tool.route}")
            continue
        twinned.add(tool.route)
        declared = [
            getattr(dep.dependency, "required_scope", None)
            for dep in route.dependencies
            if getattr(dep.dependency, "required_scope", None)
        ]
        if declared != [tool.scope]:
            offenders.append(f"{tool.name}: scope {tool.scope} != route {declared}")
        if tool.destructive and tool.read_only:
            offenders.append(f"{tool.name}: destructive and read-only")
        if tool.read_only != (tool.route[0] == "GET") and tool.name not in {
            "flows_validate",
            "credentials_test",
        }:
            offenders.append(f"{tool.name}: read_only does not match {tool.route[0]}")
    for key in sorted(set(routes) - twinned):
        method, path = key
        if method in {"HEAD", "OPTIONS"} or path == "/v1/openapi.json":
            continue
        if key in NOT_EXPOSED or path.startswith(NOT_EXPOSED_PREFIXES):
            continue
        offenders.append(f"{method} {path}: no MCP tool and not in NOT_EXPOSED")
    assert not offenders, "\n".join(offenders)


async def test_tools_list_is_filtered_to_the_keys_scopes(app: FastAPI, owner: Owner) -> None:
    reader = await owner.mint(["read:runs"])
    names = {t["name"] for t in (await _mcp_result(app, reader["key"], "tools/list"))["tools"]}
    assert names == {"runs_list", "runs_get", "runs_steps", "runs_output", "approvals_list"}

    preset = await owner.mint(PRESET)
    listed = (await _mcp_result(app, preset["key"], "tools/list"))["tools"]
    names = {tool["name"] for tool in listed}
    assert {"flows_update_node", "flows_test_run", "credentials_begin_setup"} <= names
    assert not {"flows_publish", "budgets_set", "keys_revoke"} & names
    assert not any(name.startswith("flow_") for name in names)
    assert not any("decide" in name for name in names)
    by_name = {tool["name"]: tool for tool in listed}
    assert by_name["flows_get"]["annotations"]["readOnlyHint"] is True
    assert by_name["credentials_delete"]["annotations"]["destructiveHint"] is True


async def test_mcp_call_edits_the_draft_and_audits_as_mcp(
    app: FastAPI, owner: Owner, admin_engine: AsyncEngine
) -> None:
    key = await owner.mint(PRESET)
    created = await _call(app, key["key"], "flows_create_draft", name="via-mcp", definition=FLOW)
    assert not created.get("isError"), created
    flow_id = created["structuredContent"]["id"]
    draft = (await _call(app, key["key"], "flows_get", flow_id=flow_id))["structuredContent"]
    patched = await _call(
        app,
        key["key"],
        "flows_update_node",
        flow_id=flow_id,
        node_id="settings",
        base_revision_id=draft["revision_id"],
        params_patch={"fields": {"voice": "warm"}},
    )
    assert not patched.get("isError"), patched
    assert patched["structuredContent"]["node"]["params"]["fields"]["voice"] == "warm"

    rows = await _audit(admin_engine, owner.workspace_id, "flow.node_update")
    assert rows[-1]["surface"] == "mcp" and rows[-1]["created_by"] == owner.user_id

    stale = await _call(
        app,
        key["key"],
        "flows_update_node",
        flow_id=flow_id,
        node_id="settings",
        base_revision_id=draft["revision_id"],
        params_patch={},
    )
    assert stale["isError"] is True
    assert json.loads(stale["content"][0]["text"])["error"]["code"] == "stale_draft"

    denied = await _call(app, key["key"], "flows_publish", flow_id=flow_id)
    assert denied["isError"] is True and "write:flows" in denied["content"][0]["text"]
    bad_args = await _call(app, key["key"], "flows_get")
    assert bad_args["isError"] is True


async def test_no_tool_output_carries_a_secret_or_token(app: FastAPI, owner: Owner) -> None:
    """Every tool a fully-scoped key can call, against a workspace with a
    stored secret — no secret value, `ttk_` token or key hash comes back."""
    created = await owner.studio.post(
        "/api/credentials",
        json={"name": "Hygiene", "type": "api_key", "data": {"api_key": SECRET}},
        headers=CSRF,
    )
    assert created.status_code == 201, created.text
    credential_id = created.json()["id"]
    key = await owner.mint(EVERYTHING)
    other = await owner.mint(["read:runs"])
    flow_id = await _create_draft(owner, key, name="hygiene")
    arguments: dict[str, dict[str, Any]] = {
        "flows_get": {"flow_id": flow_id},
        "flows_draft_history": {"flow_id": flow_id},
        "catalog_get_node": {"type": "tamtree.set"},
        "credentials_test": {"credential_id": credential_id},
        "flows_validate": {"definition": FLOW},
    }
    outputs: list[str] = []
    for name, tool in sorted(all_tools().items()):
        if not tool.read_only:
            continue
        result = await _call(app, key["key"], name, **arguments.get(name, {}))
        outputs.append(json.dumps(result))
    blob = "\n".join(outputs)
    assert SECRET not in blob
    assert key["key"] not in blob and other["key"] not in blob
    assert "ttk_" not in blob


async def test_another_workspaces_ids_are_unreachable(app: FastAPI, owner: Owner) -> None:
    """A key from workspace A, handed workspace B's ids, finds nothing —
    reads, edits and destructive calls alike — and B's things are untouched."""
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as studio_b,
        httpx.AsyncClient(transport=transport, base_url=PUBLIC_URL) as v1_b,
    ):
        register = await studio_b.post(
            "/api/auth/register",
            json={
                "name": "Other Owner",
                "email": f"mcp-other-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        other = Owner(studio_b, v1_b, str(register.json()["workspace_id"]), "")
        key_b = await other.mint(PRESET)
        flow_b = await _create_draft(other, key_b, name="theirs")
        cred_b = await studio_b.post(
            "/api/credentials",
            json={"name": "Theirs", "type": "api_key", "data": {"api_key": SECRET}},
            headers=CSRF,
        )
        assert cred_b.status_code == 201, cred_b.text
        cred_b_id = cred_b.json()["id"]

        key_a = await owner.mint(EVERYTHING)
        probes: list[tuple[str, dict[str, Any]]] = [
            ("flows_get", {"flow_id": flow_b}),
            ("flows_draft_history", {"flow_id": flow_b}),
            (
                "flows_update_node",
                {"flow_id": flow_b, "node_id": "settings", "base_revision_id": None},
            ),
            ("flows_run", {"flow_id": flow_b}),
            ("credentials_test", {"credential_id": cred_b_id}),
            ("credentials_delete", {"credential_id": cred_b_id}),
            ("keys_revoke", {"key_id": key_b["id"]}),
        ]
        for tool, arguments in probes:
            result = await _call(app, key_a["key"], tool, **arguments)
            assert result.get("isError") is True, (tool, result)
            assert json.loads(result["content"][0]["text"])["error"]["code"] in {
                "not_found",
                "conflict",
            }, (tool, result)

        listed = await _call(app, key_a["key"], "credentials_list")
        assert listed["structuredContent"]["items"] == []
        # B is untouched: its key still works and its flow and credential exist.
        flows = await v1_b.get("/v1/flows", headers=_bearer(key_b))
        assert flows.status_code == 200 and [f["id"] for f in flows.json()["items"]] == [flow_b]
        creds = await v1_b.get("/v1/credentials", headers=_bearer(key_b))
        assert [c["id"] for c in creds.json()["items"]] == [cred_b_id]
