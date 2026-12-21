"""An application extension's authorization.

The extension declares its permissions, a rule for each route it mounts and
how their path parameters are classified (`ApplicationExtension.authorization`).
The core adds them to its catalogue and route table before the catalogue
closes, and its one gate decides every `/api/x/...` route as it decides its
own. The extension's policy only returns grants (ruling).

The fake extension here has two permissions: `use:things`, which only its
policy grants (no fixed role holds it), and `read:things`, which every fixed
role holds from `viewer` up. Its policy gives a member stored with the role
`none` exactly `use:things`, and everyone else their fixed role's set.
"""

import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import APIRouter, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.application import (
    ExtensionAuthorization,
    ExtensionPermission,
    ExtensionRoute,
)
from tamtree_kernel.hooks import Grants
from tamtree_server.auth.authz import PATH_PARAMS, ROUTE_TABLE, install_extension_authorization
from tamtree_server.auth.permissions import CATALOGUE, ROLE_PERMISSIONS, CatalogueFrozenError
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.application import (
    FakeApplicationExtension,
    installed_application_extension,
)

CSRF = {"X-Tamtree-Client": "studio"}
_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)

AUTHORIZATION = ExtensionAuthorization(
    permissions=(
        ExtensionPermission("use:things", "workspace", "Things", "Open a thing."),
        ExtensionPermission(
            "read:things", "workspace", "Things", "List things.", min_role="viewer"
        ),
    ),
    routes=(
        ExtensionRoute("GET", "/things/{thing_id}", "use:things"),
        ExtensionRoute("GET", "/things", "read:things"),
    ),
    path_params={"thing_id": None},
)


class FakePolicy:
    """`none` holds `use:things`; every other role holds its fixed set."""

    resource_scoped = False

    async def grants(self, workspace_id: str, user_id: str, role: str | None) -> Grants:
        if role == "none":
            return Grants(workspace=frozenset({"use:things"}))
        return Grants(workspace=ROLE_PERMISSIONS.get(role or "", frozenset()))


def _router() -> APIRouter:
    router = APIRouter()

    @router.get("/things")
    async def list_things() -> dict[str, list[str]]:
        return {"items": ["7"]}

    @router.get("/things/{thing_id}")
    async def read_thing(thing_id: str) -> dict[str, str]:
        return {"id": thing_id}

    @router.post("/unlisted")
    async def unlisted() -> dict[str, bool]:
        return {"ok": True}

    return router


@pytest.fixture
def extension() -> Iterator[FakeApplicationExtension]:
    extension = FakeApplicationExtension(
        name="fake",
        routers=[_router()],
        authorization=AUTHORIZATION,
        policy=FakePolicy(),
    )
    with installed_application_extension(extension):
        yield extension


@pytest.fixture
async def app(app_engine: AsyncEngine, extension: FakeApplicationExtension) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    await extension.on_api_boot(registry, app_engine, None)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="ext-authz-test-secret-0123456789ab"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
async def clients(
    app: FastAPI, admin_engine: AsyncEngine
) -> AsyncIterator[dict[str, httpx.AsyncClient]]:
    """A signed-in owner and a signed-in member stored with the role `none`."""
    owner = _client(app)
    register = await owner.post(
        "/api/auth/register",
        json={
            "name": "Ext Owner",
            "email": f"ext-owner-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    workspace_id = str(register.json()["workspace_id"])

    email = f"ext-none-{uuid.uuid4().hex[:10]}@example.com"
    password = "none member pass long enough"
    async with admin_engine.begin() as conn:
        user_id = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Ext None') RETURNING id"
                ),
                {"email": email, "hash": _HASHER.hash(password)},
            )
        ).scalar_one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'none')"
            ),
            {"ws": workspace_id, "user": str(user_id)},
        )
    member = _client(app)
    login = await member.post(
        "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
    )
    assert login.status_code == 200, login.text
    assert login.json()["role"] == "none"
    try:
        yield {"owner": owner, "none": member}
    finally:
        await owner.aclose()
        await member.aclose()


# -- the catalogue and route table (no database) ----------------------------------


def test_installing_adds_permissions_rows_and_params(extension: object) -> None:
    assert CATALOGUE["use:things"].area == "Things"
    assert "use:things" not in ROLE_PERMISSIONS["owner"]  # only the policy grants it
    assert "read:things" in ROLE_PERMISSIONS["viewer"]
    assert "read:things" in ROLE_PERMISSIONS["owner"]
    rule = ROUTE_TABLE[("GET", "/api/x/fake/things/{thing_id}")]
    assert rule.permission == "use:things"
    assert PATH_PARAMS["thing_id"] is None


def test_uninstalling_withdraws_them() -> None:
    extension = FakeApplicationExtension(name="fake", authorization=AUTHORIZATION)
    with installed_application_extension(extension):
        assert "use:things" in CATALOGUE
    assert "use:things" not in CATALOGUE
    assert "read:things" not in ROLE_PERMISSIONS["owner"]
    assert ("GET", "/api/x/fake/things") not in ROUTE_TABLE
    assert "thing_id" not in PATH_PARAMS


def test_install_after_the_freeze_is_refused(app: FastAPI) -> None:
    # `create_app` has closed the catalogue: a later install cannot widen it.
    with pytest.raises(CatalogueFrozenError):
        install_extension_authorization("other", AUTHORIZATION)


def test_a_path_param_must_name_a_known_resource_type() -> None:
    bad = ExtensionAuthorization(path_params={"thing_id": "no-such-type"})
    with (
        pytest.raises(ValueError, match="unknown resource type"),
        installed_application_extension(FakeApplicationExtension(name="bad", authorization=bad)),
    ):
        pass


def test_a_route_naming_an_unknown_permission_is_refused() -> None:
    bad = ExtensionAuthorization(routes=(ExtensionRoute("GET", "/x", "use:nothing"),))
    with (
        pytest.raises(ValueError, match="unknown permissions"),
        installed_application_extension(FakeApplicationExtension(name="bad", authorization=bad)),
    ):
        pass


# -- the gate (HTTP) --------------------------------------------------------------


async def test_the_policy_grants_a_none_member_an_extension_route(
    clients: dict[str, httpx.AsyncClient],
) -> None:
    response = await clients["none"].get("/api/x/fake/things/7", headers=CSRF)
    assert response.status_code == 200, response.text
    assert response.json() == {"id": "7"}


async def test_a_fixed_role_without_the_permission_is_refused(
    clients: dict[str, httpx.AsyncClient],
) -> None:
    response = await clients["owner"].get("/api/x/fake/things/7", headers=CSRF)
    assert response.status_code == 403
    assert "'use:things'" in response.json()["error"]["message"]


async def test_a_permission_given_to_the_fixed_roles(
    clients: dict[str, httpx.AsyncClient],
) -> None:
    assert (await clients["owner"].get("/api/x/fake/things", headers=CSRF)).status_code == 200
    assert (await clients["none"].get("/api/x/fake/things", headers=CSRF)).status_code == 403


async def test_an_extension_route_without_a_row_is_refused(
    clients: dict[str, httpx.AsyncClient],
) -> None:
    response = await clients["owner"].post("/api/x/fake/unlisted", headers=CSRF)
    assert response.status_code == 403
    assert "authorization matrix" in response.json()["error"]["message"]


async def test_a_none_member_holds_only_what_the_policy_grants(
    clients: dict[str, httpx.AsyncClient],
) -> None:
    me = (await clients["none"].get("/api/auth/me", headers=CSRF)).json()
    assert me["permissions"] == ["use:things"]
    assert (await clients["none"].get("/api/runs", headers=CSRF)).status_code == 403


async def test_none_is_accepted_on_invite_and_update_under_an_extension_policy(
    clients: dict[str, httpx.AsyncClient],
) -> None:
    owner = clients["owner"]
    invite = await owner.post(
        "/api/workspaces/invites",
        json={"email": f"ext-invite-{uuid.uuid4().hex[:8]}@example.com", "role": "none"},
        headers=CSRF,
    )
    assert invite.status_code == 201, invite.text
    assert invite.json()["role"] == "none"

    me = (await clients["none"].get("/api/auth/me", headers=CSRF)).json()
    promoted = await owner.patch(
        f"/api/workspaces/members/{me['id']}", json={"role": "viewer"}, headers=CSRF
    )
    assert promoted.status_code == 200, promoted.text
    demoted = await owner.patch(
        f"/api/workspaces/members/{me['id']}", json={"role": "none"}, headers=CSRF
    )
    assert demoted.status_code == 200, demoted.text
    assert demoted.json()["role"] == "none"
