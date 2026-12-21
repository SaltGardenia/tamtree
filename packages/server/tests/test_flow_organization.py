"""Flow-organization accept suite: projects/folders/tags CRUD (the
0002 tables finally get an API) plus flow assignment and list filtering.

Core semantics under test: organizational only. Folder nesting is
cycle-guarded; tag names are unique per workspace; deleting a folder
unfiles its flows (FK SET NULL) and deleting a tag detaches it everywhere
(flow_tags cascade). Assignment is full-set: `PUT
/api/flows/{id}/organization` replaces folder + tags in one call.
"""

import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

FLOW_DEFINITION: dict[str, Any] = {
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


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def ws_app(
    engine_role_engine: AsyncEngine, app_engine: AsyncEngine, registry: PluginRegistry
) -> FastAPI:
    # The studio control plane runs under the engine role; auth under app.
    return create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="org-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Organizer",
                "email": f"org-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _post(api: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await api.post(path, json=body, headers=CSRF)
    assert response.status_code == 201, response.text
    out: dict[str, Any] = response.json()
    return out


async def test_project_folder_tag_crud(api: httpx.AsyncClient) -> None:
    project = await _post(api, "/api/projects", {"name": "Growth", "description": "Q3"})
    renamed = await api.patch(
        f"/api/projects/{project['id']}", json={"name": "Growth 2"}, headers=CSRF
    )
    assert renamed.status_code == 200 and renamed.json()["name"] == "Growth 2"

    top = await _post(api, "/api/folders", {"name": "Campaigns", "project_id": project["id"]})
    child = await _post(api, "/api/folders", {"name": "Email", "parent_id": top["id"]})
    listed = (await api.get("/api/folders")).json()["items"]
    assert {f["id"] for f in listed} == {top["id"], child["id"]}
    assert next(f for f in listed if f["id"] == top["id"])["project_id"] == project["id"]

    # Reference validation + cycle guard.
    dangling = await api.post(
        "/api/folders", json={"name": "x", "parent_id": str(uuid.uuid4())}, headers=CSRF
    )
    assert dangling.status_code == 422, dangling.text
    self_parent = await api.patch(
        f"/api/folders/{top['id']}",
        json={"name": "Campaigns", "parent_id": top["id"]},
        headers=CSRF,
    )
    assert self_parent.status_code == 409, self_parent.text
    cycle = await api.patch(
        f"/api/folders/{top['id']}",
        json={"name": "Campaigns", "parent_id": child["id"]},
        headers=CSRF,
    )
    assert cycle.status_code == 409, cycle.text

    tag = await _post(api, "/api/tags", {"name": "prod"})
    duplicate = await api.post("/api/tags", json={"name": "prod"}, headers=CSRF)
    assert duplicate.status_code == 409, duplicate.text

    # Deleting the project leaves the folder unassigned (FK SET NULL);
    # deleting the parent folder cascades the child.
    assert (await api.delete(f"/api/projects/{project['id']}", headers=CSRF)).status_code == 204
    assert (
        next(f for f in (await api.get("/api/folders")).json()["items"] if f["id"] == top["id"])[
            "project_id"
        ]
        is None
    )
    assert (await api.delete(f"/api/folders/{top['id']}", headers=CSRF)).status_code == 204
    assert (await api.get("/api/folders")).json()["items"] == []
    assert (await api.delete(f"/api/tags/{tag['id']}", headers=CSRF)).status_code == 204
    assert (await api.delete(f"/api/tags/{tag['id']}", headers=CSRF)).status_code == 404


async def test_flow_assignment_and_filtering(api: httpx.AsyncClient) -> None:
    project = await _post(api, "/api/projects", {"name": "Support"})
    folder = await _post(api, "/api/folders", {"name": "Bots", "project_id": project["id"]})
    urgent = await _post(api, "/api/tags", {"name": "urgent"})
    beta = await _post(api, "/api/tags", {"name": "beta"})
    flow = await _post(api, "/api/flows", {"name": "greeter", "definition": FLOW_DEFINITION})
    other = await _post(api, "/api/flows", {"name": "bystander", "definition": FLOW_DEFINITION})

    organized = await api.put(
        f"/api/flows/{flow['id']}/organization",
        json={"folder_id": folder["id"], "tag_ids": [urgent["id"], beta["id"]]},
        headers=CSRF,
    )
    assert organized.status_code == 200, organized.text
    assert organized.json()["folder_id"] == folder["id"]
    assert {t["name"] for t in organized.json()["tags"]} == {"urgent", "beta"}

    # Unknown references are 422s, not silent drops.
    for body in (
        {"folder_id": str(uuid.uuid4()), "tag_ids": []},
        {"folder_id": None, "tag_ids": [str(uuid.uuid4())]},
    ):
        response = await api.put(f"/api/flows/{flow['id']}/organization", json=body, headers=CSRF)
        assert response.status_code == 422, response.text

    # List filtering: folder, project (via its folders), and tag.
    for params in (
        {"folder_id": folder["id"]},
        {"project_id": project["id"]},
        {"tag_id": urgent["id"]},
    ):
        page = (await api.get("/api/flows", params=params)).json()["items"]
        assert [f["id"] for f in page] == [flow["id"]], params
    everything = (await api.get("/api/flows")).json()["items"]
    assert {f["id"] for f in everything} == {flow["id"], other["id"]}

    # Full-set semantics: null folder + fewer tags replaces the set.
    trimmed = await api.put(
        f"/api/flows/{flow['id']}/organization",
        json={"folder_id": None, "tag_ids": [urgent["id"]]},
        headers=CSRF,
    )
    assert trimmed.status_code == 200
    assert trimmed.json()["folder_id"] is None
    assert [t["name"] for t in trimmed.json()["tags"]] == ["urgent"]

    # Organization deletion side effects: refile then delete the folder ->
    # the flow unfiles; delete the tag -> it detaches from the flow.
    await api.put(
        f"/api/flows/{flow['id']}/organization",
        json={"folder_id": folder["id"], "tag_ids": [urgent["id"]]},
        headers=CSRF,
    )
    assert (await api.delete(f"/api/folders/{folder['id']}", headers=CSRF)).status_code == 204
    assert (await api.delete(f"/api/tags/{urgent['id']}", headers=CSRF)).status_code == 204
    survivor = (await api.get(f"/api/flows/{flow['id']}")).json()
    assert survivor["folder_id"] is None and survivor["tags"] == []


async def test_a_folder_tree_lives_in_one_project(api: httpx.AsyncClient) -> None:
    """Only a root folder chooses its project; a folder
    under a parent takes the parent's, and every write keeps the tree whole."""
    a = await _post(api, "/api/projects", {"name": "A"})
    b = await _post(api, "/api/projects", {"name": "B"})

    async def projects() -> dict[str, str | None]:
        items = (await api.get("/api/folders")).json()["items"]
        return {f["name"]: f["project_id"] for f in items}

    root = await _post(api, "/api/folders", {"name": "root", "project_id": a["id"]})
    # Naming no project under a parent inherits it; naming the parent's is fine.
    child = await _post(api, "/api/folders", {"name": "child", "parent_id": root["id"]})
    assert child["project_id"] == a["id"]
    grand = await _post(
        api, "/api/folders", {"name": "grand", "parent_id": child["id"], "project_id": a["id"]}
    )
    assert grand["project_id"] == a["id"]
    # Naming a different one is refused, on create and on update.
    other = await api.post(
        "/api/folders",
        json={"name": "x", "parent_id": root["id"], "project_id": b["id"]},
        headers=CSRF,
    )
    assert other.status_code == 422, other.text
    moved_off = await api.patch(
        f"/api/folders/{child['id']}",
        json={"name": "child", "parent_id": root["id"], "project_id": b["id"]},
        headers=CSRF,
    )
    assert moved_off.status_code == 422, moved_off.text

    # Changing the root's project carries the whole tree.
    rehomed = await api.patch(
        f"/api/folders/{root['id']}", json={"name": "root", "project_id": b["id"]}, headers=CSRF
    )
    assert rehomed.status_code == 200, rehomed.text
    assert await projects() == {"root": b["id"], "child": b["id"], "grand": b["id"]}

    # Moving a subtree under another root takes that root's project, all of it.
    other_root = await _post(api, "/api/folders", {"name": "other", "project_id": a["id"]})
    moved = await api.patch(
        f"/api/folders/{child['id']}",
        json={"name": "child", "parent_id": other_root["id"]},
        headers=CSRF,
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["project_id"] == a["id"]
    assert await projects() == {
        "root": b["id"],
        "other": a["id"],
        "child": a["id"],
        "grand": a["id"],
    }

    # Lifting a folder to the top makes it a root: it chooses again.
    lifted = await api.patch(
        f"/api/folders/{child['id']}", json={"name": "child", "project_id": None}, headers=CSRF
    )
    assert lifted.status_code == 200, lifted.text
    assert (await projects())["grand"] is None

    # Deleting a project clears every folder in its tree together (SET NULL).
    await api.patch(
        f"/api/folders/{child['id']}", json={"name": "child", "project_id": a["id"]}, headers=CSRF
    )
    assert (await api.delete(f"/api/projects/{a['id']}", headers=CSRF)).status_code == 204
    after = await projects()
    assert after["other"] is None and after["child"] is None and after["grand"] is None
    assert after["root"] == b["id"]
