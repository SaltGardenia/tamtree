"""The project isolation sweep.

Projects A and B; a member limited to A by `OneProjectPolicy`. B's names carry
a unique marker string. Two sweeps over every mounted `/api` route, taken from
`ROUTE_TABLE` (which the matrix test keeps in bijection with the app), so a new
route is swept as soon as it is mounted:

1. every `GET` with no path parameter (the listings and shared reads): B's
   marker appears nowhere in the body;
2. every route, any method, whose root path parameter is project-bearing,
   filled with B's ids (a random id for a type not seeded here): 404 where the
   member holds the permission somewhere (B's resource is not even readable to
   them), 403 where they do not or the route is workspace-wide. B's rows are
   unchanged afterwards.

Body-targeted routes are covered in `test_authz_resources.py`. Not swept here:
`/v1` with a key the member created (a project-only member holds no
workspace-kind `manage:keys` under `OneProjectPolicy`, so cannot mint one), and
the widget visitor runtime, which has no member principal
(section 12).
"""

import re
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
from tamtree_server.auth.authz import PATH_PARAMS, RESOURCE_TYPES, ROUTE_TABLE
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

from .authz_fakes import EDITOR_PROJECT_PERMISSIONS, OneProjectPolicy

CSRF = {"X-Tamtree-Client": "studio"}
MARKER = f"zzb{uuid.uuid4().hex[:12]}"

FLOW_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [{"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]}],
    "connections": [],
    "nodes_in_order": ["start"],
}

# Non-resource path parameters that a handler parses before anything else.
_PARAM_VALUES = {"version": "1", "detector": "pii", "plugin_name": "example"}


@pytest.fixture
def policy() -> OneProjectPolicy:
    return OneProjectPolicy()


@pytest.fixture
def app(app_engine: AsyncEngine, policy: OneProjectPolicy) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    registry.register_hook("authorization_policy", policy)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="authz-iso-secret-0123456789abcdef"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _post(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(path, json=body, headers=CSRF)
    assert response.status_code == 201, response.text
    out: dict[str, Any] = response.json()
    return out


async def _seed_project(owner: httpx.AsyncClient, name: str) -> dict[str, str]:
    project = await _post(owner, "/api/projects", {"name": f"{name} project"})
    folder = await _post(
        owner, "/api/folders", {"name": f"{name} folder", "project_id": project["id"]}
    )
    flow = await _post(
        owner,
        "/api/flows",
        {"name": f"{name} flow", "definition": FLOW_DEFINITION, "folder_id": folder["id"]},
    )
    return {"project": project["id"], "folder": folder["id"], "flow": flow["id"]}


@pytest.fixture
async def world(
    app: FastAPI, policy: OneProjectPolicy, admin_engine: AsyncEngine
) -> AsyncIterator[dict[str, Any]]:
    async with _client(app) as owner, _client(app) as member:
        me = await _post(
            owner,
            "/api/auth/register",
            {
                "name": "Owner",
                "email": f"iso-owner-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
        )
        a = await _seed_project(owner, "alpha")
        b = await _seed_project(owner, MARKER)
        b["run"] = str(uuid.uuid4())
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO runs (id, workspace_id, flow_id, trigger_type)"
                    " VALUES (:id, :ws, :flow, 'api')"
                ),
                {"id": b["run"], "ws": me["workspace_id"], "flow": b["flow"]},
            )
        email = f"iso-member-{uuid.uuid4().hex[:10]}@example.com"
        invite = await _post(owner, "/api/workspaces/invites", {"email": email, "role": "editor"})
        joined = await _post(
            member,
            "/api/auth/register",
            {
                "name": "Member",
                "email": email,
                "password": "correct horse ok",
                "invite_token": invite["token"],
            },
        )
        policy.user_id = joined["id"]
        policy.project_id = a["project"]
        yield {"owner": owner, "member": member, "a": a, "b": b}


def _fill(path: str, ids: dict[str, str]) -> str:
    def value(match: re.Match[str]) -> str:
        name = match.group(1)
        type_name = PATH_PARAMS.get(name)
        if type_name is not None and type_name in ids:
            return ids[type_name]
        return _PARAM_VALUES.get(name, str(uuid.uuid4()))

    return re.sub(r"\{(\w+)\}", value, path)


def _root_type(path: str) -> str | None:
    for name in re.findall(r"\{(\w+)\}", path):
        type_name = PATH_PARAMS.get(name)
        if type_name is not None and RESOURCE_TYPES[type_name].project_bearing:
            return type_name
    return None


async def test_listings_never_mention_another_project(world: dict[str, Any]) -> None:
    member: httpx.AsyncClient = world["member"]
    # Sanity: the marker is visible to the owner, so its absence below means
    # something.
    owner_flows = await world["owner"].get("/api/flows")
    assert MARKER in owner_flows.text
    leaks = []
    for method, path in sorted(ROUTE_TABLE):
        if method != "GET" or "{" in path:
            continue
        response = await member.get(path)
        if MARKER in response.text:
            leaks.append((path, response.status_code))
    assert not leaks, f"another project's data appeared in: {leaks}"


async def test_routes_on_another_projects_resources_answer_404(world: dict[str, Any]) -> None:
    member: httpx.AsyncClient = world["member"]
    b = world["b"]
    ids = {"flow": b["flow"], "folder": b["folder"], "project": b["project"], "run": b["run"]}
    wrong = []
    swept = 0
    for (method, path), rule in sorted(ROUTE_TABLE.items()):
        if _root_type(path) is None:
            continue
        swept += 1
        held = rule.permission in EDITOR_PROJECT_PERMISSIONS and not rule.wide
        expected = 404 if held else 403
        response = await member.request(method, _fill(path, ids), json={}, headers=CSRF)
        if response.status_code != expected:
            wrong.append((method, path, response.status_code, expected))
    assert swept > 100, swept  # the sweep is reaching the routes it should
    assert not wrong, f"routes answering other than expected: {wrong}"

    # B's rows are untouched.
    owner: httpx.AsyncClient = world["owner"]
    flow = await owner.get(f"/api/flows/{b['flow']}")
    assert flow.status_code == 200 and flow.json()["name"] == f"{MARKER} flow"
    assert flow.json()["folder_id"] == b["folder"]
    folders = {f["id"]: f for f in (await owner.get("/api/folders")).json()["items"]}
    assert folders[b["folder"]]["project_id"] == b["project"]
    projects = {p["id"]: p for p in (await owner.get("/api/projects")).json()["items"]}
    assert projects[b["project"]]["name"] == f"{MARKER} project"


async def test_the_member_still_reaches_their_own_project(world: dict[str, Any]) -> None:
    member: httpx.AsyncClient = world["member"]
    a = world["a"]
    assert (await member.get(f"/api/flows/{a['flow']}")).status_code == 200
    flows = (await member.get("/api/flows")).json()["items"]
    assert [f["id"] for f in flows] == [a["flow"]]


async def test_the_flows_rollup_sums_only_the_members_projects(world: dict[str, Any]) -> None:
    """The Workflows stat strip. B holds one run; the member sees A only."""
    a, b = world["a"], world["b"]
    member = (await world["member"].get("/api/flows/rollup")).json()
    assert [entry["flow_id"] for entry in member["items"]] == [a["flow"]]
    assert member["totals"]["flows_total"] == 1
    assert member["totals"]["runs"] == 0
    owner = (await world["owner"].get("/api/flows/rollup")).json()
    assert {entry["flow_id"] for entry in owner["items"]} == {a["flow"], b["flow"]}
    assert owner["totals"]["runs"] == 1
