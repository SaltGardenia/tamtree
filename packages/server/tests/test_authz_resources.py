"""Every path parameter is classified, and under a
resource-scoped policy the route gate decides from the target's project.

The pure half checks the tables against the mounted app: `PATH_PARAMS` and the
path parameters of every `/api` and `/v1` route are in bijection, so a new
route with a new parameter fails here before it can reach the gate
unclassified. The integration half runs `OneProjectPolicy`: a member limited
to project A reaches A's flow, gets 404 for B's (its existence does not leak),
and is refused a listing until the project filter exists.
"""

import re
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.authz import PATH_PARAMS, RESOURCE_TYPES
from tamtree_server.auth.permissions import CATALOGUE
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

from .authz_fakes import OneProjectPolicy

CSRF = {"X-Tamtree-Client": "studio"}

FLOW_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [{"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]}],
    "connections": [],
    "nodes_in_order": ["start"],
}


def _mounted_routes(app: FastAPI) -> list[APIRoute]:
    routes: list[APIRoute] = []
    for route in app.routes:
        if isinstance(route, APIRoute):
            routes.append(route)
        elif hasattr(route, "original_router"):  # FastAPI _IncludedRouter
            routes.extend(r for r in route.original_router.routes if isinstance(r, APIRoute))
    return [r for r in routes if r.path_format.startswith(("/api", "/v1"))]


def test_path_params_and_mounted_routes_are_in_bijection() -> None:
    mounted = {
        name
        for route in _mounted_routes(create_app())
        for name in re.findall(r"\{(\w+)", route.path_format)
    }
    assert not mounted - PATH_PARAMS.keys(), "unclassified path parameters"
    assert not PATH_PARAMS.keys() - mounted, "stale PATH_PARAMS entries"


def test_every_resource_type_is_registered_and_reads_a_known_permission() -> None:
    named = {t for t in PATH_PARAMS.values() if t is not None}
    assert named == RESOURCE_TYPES.keys()
    for rtype in RESOURCE_TYPES.values():
        assert rtype.read in CATALOGUE, rtype


def test_project_bearing_types_are_flows_and_what_hangs_off_them() -> None:
    # Flows and runs, and every type reached through them.
    assert {n for n, t in RESOURCE_TYPES.items() if t.project_bearing} == {
        "flow",
        "folder",
        "project",
        "run",
        "conversation",
        "change_proposal",
        "widget",
        "trigger",
        "eval_suite",
        "guardrail_event",
        "tool",
        "asset",
    }
    for shared in ("agent", "credential", "knowledge_base"):
        assert not RESOURCE_TYPES[shared].project_bearing


# -- under a resource-scoped policy ---------------------------------------------


@pytest.fixture
def policy() -> OneProjectPolicy:
    return OneProjectPolicy()


@pytest.fixture
def scoped_app(app_engine: AsyncEngine, policy: OneProjectPolicy) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    registry.register_hook("authorization_policy", policy)
    return create_app(
        V1Deps(
            db=app_engine,  # invites and members need the app role
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="authz-res-secret-0123456789abcdef"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def _email(tag: str) -> str:
    return f"res-{tag}-{uuid.uuid4().hex[:10]}@example.com"


async def _post(client: httpx.AsyncClient, path: str, body: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(path, json=body, headers=CSRF)
    assert response.status_code == 201, response.text
    out: dict[str, Any] = response.json()
    return out


async def _filed_flow(owner: httpx.AsyncClient, project_id: str, name: str) -> tuple[str, str]:
    folder = await _post(owner, "/api/folders", {"name": name, "project_id": project_id})
    flow = await _post(owner, "/api/flows", {"name": name, "definition": FLOW_DEFINITION})
    filed = await owner.put(
        f"/api/flows/{flow['id']}/organization",
        json={"folder_id": folder["id"], "tag_ids": []},
        headers=CSRF,
    )
    assert filed.status_code == 200, filed.text
    return str(flow["id"]), str(folder["id"])


@pytest.fixture
async def scoped(scoped_app: FastAPI, policy: OneProjectPolicy) -> AsyncIterator[dict[str, Any]]:
    async with _client(scoped_app) as owner, _client(scoped_app) as member:
        await _post(
            owner,
            "/api/auth/register",
            {"name": "Owner", "email": _email("owner"), "password": "correct horse ok"},
        )
        project_a = await _post(owner, "/api/projects", {"name": "A"})
        project_b = await _post(owner, "/api/projects", {"name": "B"})
        flow_a, folder_a = await _filed_flow(owner, project_a["id"], "a")
        flow_b, folder_b = await _filed_flow(owner, project_b["id"], "b")
        unfiled = await _post(owner, "/api/flows", {"name": "u", "definition": FLOW_DEFINITION})

        email = _email("member")
        invite = await _post(owner, "/api/workspaces/invites", {"email": email, "role": "editor"})
        me = await _post(
            member,
            "/api/auth/register",
            {
                "name": "Member",
                "email": email,
                "password": "correct horse ok",
                "invite_token": invite["token"],
            },
        )
        policy.user_id = me["id"]
        policy.project_id = project_a["id"]
        yield {
            "owner": owner,
            "member": member,
            "member_id": me["id"],
            "flow_a": flow_a,
            "flow_b": flow_b,
            "folder_a": folder_a,
            "folder_b": folder_b,
            "project_a": project_a["id"],
            "project_b": project_b["id"],
            "unfiled": unfiled["id"],
        }


async def test_a_project_member_reaches_their_project_only(scoped: dict[str, Any]) -> None:
    member: httpx.AsyncClient = scoped["member"]
    seen = await member.get(f"/api/flows/{scoped['flow_a']}")
    assert seen.status_code == 200, seen.text
    for hidden in (scoped["flow_b"], scoped["unfiled"], str(uuid.uuid4()), "not-a-uuid"):
        response = await member.get(f"/api/flows/{hidden}")
        assert response.status_code == 404, (hidden, response.text)


async def test_a_project_member_cannot_act_beyond_their_grants(scoped: dict[str, Any]) -> None:
    member: httpx.AsyncClient = scoped["member"]
    # The member holds `write:flows` on A only. B's flow is not even readable
    # to them, so the delete answers 404 (not 403) and changes nothing.
    gone = await member.delete(f"/api/flows/{scoped['flow_b']}", headers=CSRF)
    assert gone.status_code == 404, gone.text
    still = await scoped["owner"].get(f"/api/flows/{scoped['flow_b']}")
    assert still.status_code == 200


async def test_listings_show_the_members_projects_only(scoped: dict[str, Any]) -> None:
    member: httpx.AsyncClient = scoped["member"]

    async def ids(path: str) -> set[str]:
        response = await member.get(path)
        assert response.status_code == 200, (path, response.text)
        return {item["id"] for item in response.json()["items"]}

    assert await ids("/api/flows") == {scoped["flow_a"]}  # not B's, not unfiled
    assert await ids("/api/folders") == {scoped["folder_a"]}
    assert await ids("/api/projects") == {scoped["project_a"]}
    # Narrowing to B's project returns nothing rather than B's flow.
    assert await ids(f"/api/flows?project_id={scoped['project_b']}") == set()
    # The rollup is scoped like the listing, not refused as wide.
    rollup = (await member.get("/api/flows/rollup")).json()
    assert {entry["flow_id"] for entry in rollup["items"]} == {scoped["flow_a"]}


async def test_shared_reads_pass_and_wide_routes_refuse(scoped: dict[str, Any]) -> None:
    member: httpx.AsyncClient = scoped["member"]
    for shared in ("/api/agents", "/api/tags", "/api/node-types", "/api/models"):
        response = await member.get(shared)
        assert response.status_code == 200, (shared, response.text)
    for wide in ("/api/digests", "/api/feedback", "/api/guardrail-events"):
        response = await member.get(wide)
        assert response.status_code == 403, (wide, response.text)
    # Not classified for partial holders yet (assets): refused.
    assert (await member.get("/api/assets")).status_code == 403


async def test_body_targets_are_checked(scoped: dict[str, Any]) -> None:
    member: httpx.AsyncClient = scoped["member"]
    # A project member files a new flow, into a folder they hold.
    unfiled = await member.post(
        "/api/flows", json={"name": "loose", "definition": FLOW_DEFINITION}, headers=CSRF
    )
    assert unfiled.status_code == 422, unfiled.text
    elsewhere = await member.post(
        "/api/flows",
        json={"name": "theirs", "definition": FLOW_DEFINITION, "folder_id": scoped["folder_b"]},
        headers=CSRF,
    )
    assert elsewhere.status_code == 404, elsewhere.text
    made = await member.post(
        "/api/flows",
        json={"name": "mine", "definition": FLOW_DEFINITION, "folder_id": scoped["folder_a"]},
        headers=CSRF,
    )
    assert made.status_code == 201, made.text
    assert made.json()["folder_id"] == scoped["folder_a"]

    # Moving A's flow into B's folder, or out of every project, is refused.
    for folder_id, status in ((scoped["folder_b"], 404), (None, 403)):
        moved = await member.put(
            f"/api/flows/{scoped['flow_a']}/organization",
            json={"folder_id": folder_id, "tag_ids": []},
            headers=CSRF,
        )
        assert moved.status_code == status, (folder_id, moved.text)
    # A folder under B's tree, or at the top with no project, likewise.
    for body, status in (
        ({"name": "x", "parent_id": scoped["folder_b"]}, 404),
        ({"name": "x"}, 403),
    ):
        response = await member.post("/api/folders", json=body, headers=CSRF)
        assert response.status_code == status, (body, response.text)
    inside = await member.post(
        "/api/folders", json={"name": "sub", "parent_id": scoped["folder_a"]}, headers=CSRF
    )
    assert inside.status_code == 201, inside.text


async def test_the_owner_is_unaffected(scoped: dict[str, Any]) -> None:
    owner: httpx.AsyncClient = scoped["owner"]
    assert (await owner.get("/api/flows")).status_code == 200
    for flow_id in (scoped["flow_a"], scoped["flow_b"], scoped["unfiled"]):
        assert (await owner.get(f"/api/flows/{flow_id}")).status_code == 200


async def test_none_is_accepted_under_a_resource_scoped_policy(scoped: dict[str, Any]) -> None:
    owner: httpx.AsyncClient = scoped["owner"]
    changed = await owner.patch(
        f"/api/workspaces/members/{scoped['member_id']}", json={"role": "none"}, headers=CSRF
    )
    assert changed.status_code == 200, changed.text
    members = (await owner.get("/api/workspaces/members")).json()["items"]
    assert {m["role"] for m in members if m["user_id"] == scoped["member_id"]} == {"none"}


async def test_a_flows_own_suite_gates_that_flow_only(scoped: dict[str, Any]) -> None:
    # Flow A could be gated on flow B's suite.
    owner: httpx.AsyncClient = scoped["owner"]
    case = await _post(
        owner,
        f"/api/flows/{scoped['flow_b']}/test-cases",
        {
            "name": "b case",
            "fixture": {"v": 1, "scope": {"kind": "flow"}, "trigger": {"items": [{"json": {}}]}},
        },
    )
    suite_b = case["suite_id"]
    crossed = await owner.put(
        f"/api/flows/{scoped['flow_a']}/gates/{suite_b}", json={"threshold": 0.5}, headers=CSRF
    )
    assert crossed.status_code == 422, crossed.text
    own = await owner.put(
        f"/api/flows/{scoped['flow_b']}/gates/{suite_b}", json={"threshold": 0.5}, headers=CSRF
    )
    assert own.status_code == 200, own.text


async def test_a_draft_may_not_reach_a_flow_the_member_cannot_run(
    scoped: dict[str, Any],
) -> None:
    # An error-flow setting pointing at B's flow is refused on save,
    # naming where it came from; pointing at A's own flow is fine.
    member: httpx.AsyncClient = scoped["member"]
    for target, status in ((scoped["flow_b"], 422), (scoped["flow_a"], 200)):
        definition = {**FLOW_DEFINITION, "settings": {"error_flow_id": target}}
        saved = await member.put(
            f"/api/flows/{scoped['flow_a']}", json={"definition": definition}, headers=CSRF
        )
        assert saved.status_code == status, (target, saved.text)
        if status == 422:
            assert saved.json()["error"]["detail"]["flow_id"] == scoped["flow_b"]


async def test_the_check_route_answers_per_resource(scoped: dict[str, Any]) -> None:
    member: httpx.AsyncClient = scoped["member"]
    items = [
        ("read:workspace", "flow", scoped["flow_a"], True),
        ("write:flows", "flow", scoped["flow_a"], True),
        ("read:workspace", "flow", scoped["flow_b"], False),
        ("read:workspace", "flow", scoped["unfiled"], False),
        ("read:workspace", "flow", str(uuid.uuid4()), False),
        ("read:workspace", "flow", "not-a-uuid", False),
        ("read:workspace", "folder", scoped["folder_a"], True),
        ("read:workspace", "project", scoped["project_b"], False),
        ("read:workspace", "agent", str(uuid.uuid4()), True),  # shared: held at all
        ("write:agents", "agent", str(uuid.uuid4()), False),  # workspace-kind, not held
        ("no:such", "flow", scoped["flow_a"], False),
        ("read:workspace", "no_such_type", scoped["flow_a"], False),
    ]
    response = await member.post(
        "/api/authz/check",
        json={
            "items": [
                {"permission": p, "resource_type": t, "resource_id": i} for p, t, i, _ in items
            ]
        },
        headers=CSRF,
    )
    assert response.status_code == 200, response.text
    assert response.json()["results"] == [expected for *_, expected in items]
    # The owner holds everything workspace-wide; an unknown id is still false.
    owner = await scoped["owner"].post(
        "/api/authz/check",
        json={
            "items": [
                {"permission": "write:flows", "resource_type": "flow", "resource_id": i}
                for i in (scoped["flow_b"], str(uuid.uuid4()))
            ]
        },
        headers=CSRF,
    )
    assert owner.json()["results"] == [True, False]


def test_referenced_flows_walks_every_kind_of_reference() -> None:
    from tamtree_kernel import FlowDefinition
    from tamtree_server.flows.refs import ERROR_FLOW, referenced_agents, referenced_flows

    definition = FlowDefinition.model_validate(
        {
            "flow_type": "pipeline",
            "nodes": [
                {"id": "start", "type": "tamtree.manual_trigger", "position": [0, 0]},
                {
                    "id": "sub",
                    "type": "tamtree.subworkflow",
                    "position": [1, 0],
                    "params": {"flow_id": "f-sub"},
                },
                {
                    "id": "loop",
                    "type": "tamtree.loop",
                    "position": [2, 0],
                    "params": {"flow_id": "f-loop"},
                },
                {
                    "id": "crew",
                    "type": "tamtree.crew",
                    "position": [3, 0],
                    "params": {
                        "crew_flow_id": "f-crew",
                        "agent_id": "a-lead",
                        "members": [{"agent_id": "a-member"}],
                    },
                },
            ],
            "connections": [],
            "nodes_in_order": ["start", "sub", "loop", "crew"],
            "settings": {"error_flow_id": "f-error"},
        }
    )
    assert referenced_flows(definition) == {
        "f-sub": "sub",
        "f-loop": "loop",
        "f-crew": "crew",
        "f-error": ERROR_FLOW,
    }
    assert referenced_agents(definition) == {"a-lead": "crew", "a-member": "crew"}
