"""An application extension's API routes (`api_routers()`, mounted under
`/v1/x/{name}`): API keys reach them through the core's `/v1` gate, each
declares exactly one scope, the extension may register its own API-key scopes,
and the core's OpenAPI document never describes them. Uses the test kit's
fake; nothing here knows any real extension."""

import json
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.application import (
    ApplicationExtensionError,
    ExtensionAuthorization,
    ExtensionPermission,
)
from tamtree_server.auth.permissions import CORE_API_SCOPES, api_scopes
from tamtree_server.auth.session import AuthDeps
from tamtree_server.ext.api import V1AuthDep, scope
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1_SCOPES, V1Deps
from tamtree_server.workspaces import application
from tamtree_testkit.application import (
    FakeApplicationExtension,
    installed_application_extension,
)

CSRF = {"X-Tamtree-Client": "studio"}

#: Held by every fixed role from viewer up, and offered as an API-key scope.
READ_THINGS = ExtensionPermission(
    "read:things", "workspace", "Things", "Read things.", min_role="viewer", v1_scope=True
)
#: An API-key scope no fixed role holds: only the extension's policy grants it.
AUDIT_THINGS = ExtensionPermission(
    "audit:things", "workspace", "Things", "Audit things.", v1_scope=True
)
AUTHORIZATION = ExtensionAuthorization(
    permissions=(READ_THINGS, AUDIT_THINGS), path_params={"thing_id": None}
)


class Thing(BaseModel):
    id: str


class ThingList(BaseModel):
    items: list[Thing]


def _api_router() -> APIRouter:
    router = APIRouter()

    @router.get("/things/{thing_id}", dependencies=[scope("read:things")])
    async def read_thing(thing_id: str, context: V1AuthDep) -> dict[str, str | None]:
        return {"id": thing_id, "workspace_id": context.workspace_id if context else None}

    @router.get("/settings-echo", dependencies=[scope("read:workspace")])
    async def settings_echo() -> dict[str, bool]:
        return {"ok": True}

    @router.get("/audit", dependencies=[scope("audit:things")])
    async def audit_things() -> dict[str, bool]:
        return {"ok": True}

    @router.get("/things", dependencies=[scope("read:things")])
    async def list_things() -> ThingList:
        return ThingList(items=[Thing(id="1")])

    @router.get("/pro-things", dependencies=[scope("read:things", feature="things.pro")])
    async def pro_things() -> dict[str, bool]:
        return {"ok": True}

    return router


class Gate:
    """An `EntitlementGate` that turns on only the features it is given and
    records what it was asked."""

    def __init__(self, *features: str) -> None:
        self.features = set(features)
        self.asked: list[tuple[str, str]] = []

    async def check(self, workspace_id: str, feature: str) -> bool:
        self.asked.append((workspace_id, feature))
        return feature in self.features


def _fake(*routers: APIRouter, authorization: ExtensionAuthorization = AUTHORIZATION) -> Any:
    return FakeApplicationExtension(
        name="fake", api_routers=list(routers), authorization=authorization
    )


def _app(app_engine: AsyncEngine, gate: Gate | None = None) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    if gate is not None:
        registry.register_hook("entitlement_gate", gate)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="ext-api-secret-0123456789abcdef"),
    )


@pytest.fixture(autouse=True)
def _none_installed_by_default() -> Iterator[None]:
    with installed_application_extension(None):
        yield


@pytest.fixture
def fake() -> Iterator[Any]:
    with installed_application_extension(_fake(_api_router())):
        yield


@asynccontextmanager
async def _owner(app: FastAPI) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/auth/register",
            json={
                "name": "Ext API Owner",
                "email": f"ext-api-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert response.status_code == 201, response.text
        yield client, str(response.json()["workspace_id"])


@pytest.fixture
async def owner(fake: Any, app_engine: AsyncEngine) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    async with _owner(_app(app_engine)) as pair:
        yield pair


async def _mint(client: httpx.AsyncClient, scopes: list[str]) -> httpx.Response:
    return await client.post("/api/keys", json={"name": "ext", "scopes": scopes}, headers=CSRF)


async def _key(client: httpx.AsyncClient, scopes: list[str]) -> dict[str, str]:
    response = await _mint(client, scopes)
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['key']}"}


# -- mounting ---------------------------------------------------------------------


async def test_no_extension_mounts_nothing_under_v1_x(app_engine: AsyncEngine) -> None:
    async with _owner(_app(app_engine)) as (client, _):
        key = await _key(client, ["read:workspace"])
        assert (await client.get("/v1/x/fake/things/1", headers=key)).status_code == 404


def test_every_extension_api_route_declares_exactly_one_scope(fake: Any) -> None:
    # FastAPI includes a prefixed router lazily, so the app's route list holds
    # the router, not prefixed routes: read what the app mounts from the seam.
    mounted = application.extension_api_routers()
    assert [prefix for _, prefix in mounted] == ["/v1/x/fake"]
    routes = [route for router, _ in mounted for route in router.routes]
    assert {route.path_format for route in routes if isinstance(route, APIRoute)} == {
        "/things/{thing_id}",
        "/settings-echo",
        "/audit",
        "/things",
        "/pro-things",
    }
    for route in routes:
        assert isinstance(route, APIRoute)
        declared = [
            getattr(dep.dependency, "required_scope", None)
            for dep in route.dependencies
            if getattr(dep.dependency, "required_scope", None)
        ]
        assert len(declared) == 1, route.path_format


@pytest.mark.parametrize(
    ("dependencies", "message"),
    [
        ([], r"declares \[\]"),
        ([scope("read:things"), scope("read:runs")], "declares"),
        ([scope("read:nothing")], "not an API-key scope"),
    ],
)
def test_a_route_without_exactly_one_known_scope_stops_the_app(
    dependencies: list[Any], message: str
) -> None:
    router = APIRouter()

    @router.get("/open", dependencies=dependencies)
    async def open_route() -> None:
        return None

    with (
        installed_application_extension(_fake(router)),
        pytest.raises(ApplicationExtensionError, match=message),
    ):
        create_app()


# -- scopes -----------------------------------------------------------------------


def test_extension_scopes_are_offered_but_the_core_list_is_unchanged(fake: Any) -> None:
    assert V1_SCOPES == CORE_API_SCOPES
    assert len(CORE_API_SCOPES) == 14
    assert api_scopes() == (*CORE_API_SCOPES, "read:things", "audit:things")


def test_without_the_extension_its_scopes_are_gone() -> None:
    assert api_scopes() == CORE_API_SCOPES


async def test_a_key_with_the_extension_scope_reaches_its_route(
    owner: tuple[httpx.AsyncClient, str],
) -> None:
    client, workspace_id = owner
    key = await _key(client, ["read:things"])
    response = await client.get("/v1/x/fake/things/42", headers=key)
    assert response.status_code == 200, response.text
    assert response.json() == {"id": "42", "workspace_id": workspace_id}


async def test_no_key_answers_401(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = owner
    client.cookies.clear()  # a session is not enough on `/v1`
    response = await client.get("/v1/x/fake/things/42")
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


async def test_a_key_without_the_scope_answers_403(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = owner
    key = await _key(client, ["read:runs"])
    response = await client.get("/v1/x/fake/things/42", headers=key)
    assert response.status_code == 403


async def test_a_route_may_declare_a_core_scope(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = owner
    core_key = await _key(client, ["read:workspace"])
    extension_key = await _key(client, ["read:things"])
    assert (await client.get("/v1/x/fake/settings-echo", headers=core_key)).status_code == 200
    assert (await client.get("/v1/x/fake/settings-echo", headers=extension_key)).status_code == 403


async def test_an_admin_key_reaches_what_its_creator_holds(
    owner: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = owner
    key = await _key(client, ["admin"])
    assert (await client.get("/v1/x/fake/things/1", headers=key)).status_code == 200
    # No fixed role holds `audit:things`, so the owner does not, and neither
    # does the owner's admin key.
    assert (await client.get("/v1/x/fake/audit", headers=key)).status_code == 403


async def test_nobody_mints_a_scope_they_do_not_hold(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = owner
    response = await _mint(client, ["audit:things"])
    assert response.status_code == 422
    assert response.json()["error"]["detail"] == {"above_role": ["audit:things"]}


async def test_an_unknown_scope_is_refused_at_minting(owner: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = owner
    response = await _mint(client, ["read:nothing"])
    assert response.status_code == 422
    assert response.json()["error"]["detail"] == {"invalid": ["read:nothing"]}


async def test_a_key_outlives_the_extension_that_offered_its_scope(
    app_engine: AsyncEngine,
) -> None:
    """Removing the extension leaves a key holding its scope valid for the
    core scopes it also holds; reinstalling it brings the route back."""
    with installed_application_extension(_fake(_api_router())):
        async with _owner(_app(app_engine)) as (client, _):
            key = await _key(client, ["read:things", "read:workspace"])
    with installed_application_extension(None):
        transport = httpx.ASGITransport(app=_app(app_engine))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as bare:
            assert (await bare.get("/v1/x/fake/things/1", headers=key)).status_code == 404
            assert (await bare.get("/v1/flows", headers=key)).status_code == 200
    with installed_application_extension(_fake(_api_router())):
        transport = httpx.ASGITransport(app=_app(app_engine))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as again:
            assert (await again.get("/v1/x/fake/things/1", headers=key)).status_code == 200


# -- entitlement (feature=) -------------------------------------------------------


async def test_a_feature_route_answers_402_when_the_plan_lacks_it(
    fake: Any, app_engine: AsyncEngine
) -> None:
    gate = Gate()
    async with _owner(_app(app_engine, gate)) as (client, workspace_id):
        key = await _key(client, ["read:things"])
        response = await client.get("/v1/x/fake/pro-things", headers=key)
        assert response.status_code == 402
        error = response.json()["error"]
        assert error["code"] == "entitlement_denied"
        assert error["detail"] == {"feature": "things.pro"}
        assert gate.asked == [(workspace_id, "things.pro")]
        # A route without `feature=` never asks.
        assert (await client.get("/v1/x/fake/things/1", headers=key)).status_code == 200
        assert len(gate.asked) == 1


async def test_a_feature_route_answers_200_when_the_plan_has_it(
    fake: Any, app_engine: AsyncEngine
) -> None:
    async with _owner(_app(app_engine, Gate("things.pro"))) as (client, _):
        key = await _key(client, ["read:things"])
        assert (await client.get("/v1/x/fake/pro-things", headers=key)).status_code == 200


async def test_the_scope_is_checked_before_the_plan(fake: Any, app_engine: AsyncEngine) -> None:
    """A key that may not use the route gets 403 and the gate is never asked,
    so the answer says nothing about the workspace's plan."""
    gate = Gate()
    async with _owner(_app(app_engine, gate)) as (client, _):
        key = await _key(client, ["read:runs"])
        assert (await client.get("/v1/x/fake/pro-things", headers=key)).status_code == 403
        assert gate.asked == []


async def test_a_key_survives_a_lapsed_plan(fake: Any, app_engine: AsyncEngine) -> None:
    """Scopes stay mintable and keys stay valid without the feature: the same
    key works again once the plan includes it."""
    lapsed = Gate()
    async with _owner(_app(app_engine, lapsed)) as (client, _):
        key = await _key(client, ["read:things"])
        assert (await client.get("/v1/x/fake/pro-things", headers=key)).status_code == 402
    transport = httpx.ASGITransport(app=_app(app_engine, Gate("things.pro")))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as renewed:
        assert (await renewed.get("/v1/x/fake/pro-things", headers=key)).status_code == 200


# -- the core's OpenAPI document --------------------------------------------------


async def test_the_core_openapi_document_never_describes_extension_routes(
    owner: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = owner
    response = await client.get("/v1/openapi.json")
    assert response.status_code == 200
    paths = response.json()["paths"]
    assert paths
    assert not [path for path in paths if path.startswith("/v1/x/")]


async def test_the_extension_serves_its_own_document(owner: tuple[httpx.AsyncClient, str]) -> None:
    """Public like the core's: its paths only, and only the schemas they reach."""
    client, _ = owner
    client.cookies.clear()
    response = await client.get("/v1/x/fake/openapi.json")
    assert response.status_code == 200
    document = response.json()
    assert sorted(document["paths"]) == [
        "/v1/x/fake/audit",
        "/v1/x/fake/pro-things",
        "/v1/x/fake/settings-echo",
        "/v1/x/fake/things",
        "/v1/x/fake/things/{thing_id}",
    ]
    schemas = set(document["components"]["schemas"])
    assert {"Thing", "ThingList"} <= schemas
    assert "RunOut" not in schemas  # nothing of the core's
    for name in schemas:  # every schema it carries is reached from its paths
        assert f"#/components/schemas/{name}" in json.dumps(document)


async def test_no_extension_serves_no_extension_document(app_engine: AsyncEngine) -> None:
    transport = httpx.ASGITransport(app=_app(app_engine))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/v1/x/fake/openapi.json")).status_code == 404


async def test_the_role_catalogue_marks_api_key_scopes(
    owner: tuple[httpx.AsyncClient, str],
) -> None:
    """The key-creation screen lists extension scopes from this flag."""
    client, _ = owner
    response = await client.get("/api/authz/roles")
    assert response.status_code == 200
    flags = {row["name"]: row["api_scope"] for row in response.json()["permissions"]}
    assert flags["read:things"] is True
    assert flags["audit:things"] is True
    assert flags["run:flow"] is True
    assert flags["manage:members"] is False


# -- GET /v1/me ---------------------------------------------------------------


async def test_v1_me_lists_the_extension_scopes_a_key_holds(
    owner: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = owner
    key = await _key(client, ["read:things", "read:runs"])
    response = await client.get("/v1/me", headers=key)
    assert response.status_code == 200, response.text
    held = [entry["scope"] for entry in response.json()["scopes"]]
    # Catalogue order: the core's scopes, then the extension's.
    assert held == ["read:runs", "read:things"]


async def test_v1_me_drops_an_extension_scope_once_the_extension_is_gone(
    fake: Any, app_engine: AsyncEngine
) -> None:
    async with _owner(_app(app_engine)) as (client, _):
        key = await _key(client, ["read:things", "read:runs"])
    with installed_application_extension(None):
        async with _owner(_app(app_engine)) as (again, _):
            body = (await again.get("/v1/me", headers=key)).json()
    assert [entry["scope"] for entry in body["scopes"]] == ["read:runs"]
    # Still declared, so it comes back with the extension.
    assert body["key"]["declared_scopes"] == ["read:things", "read:runs"]
