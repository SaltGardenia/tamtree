"""The application extension seam, server side (`tamtree_server.workspaces.application`):
the edition endpoint, route mounting behind the default-deny gate, hook
override at boot, and what a worker gains. Uses the test kit's fake; nothing
here knows any real extension."""

import subprocess
import sys
import uuid
from collections.abc import AsyncIterator, Iterator

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.runtime import EngineSettings, RuntimeContext
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.application import ApplicationExtensionError
from tamtree_kernel.hooks import AuditEntry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.ext import EXT_VERSION
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from tamtree_server.workspaces import application
from tamtree_testkit.application import (
    FakeApplicationExtension,
    installed_application_extension,
)

CSRF = {"X-Tamtree-Client": "studio"}


def test_what_a_worker_imports_at_boot_stays_inside_its_budget() -> None:
    """`tamtree worker` imports these two modules whether or not an extension
    is installed, so neither may load what `test_import_budget` keeps out of a
    worker. That test probes `build_runtime_context`, which is before this."""
    probe = (
        "import sys, tamtree_server.workspaces.application,"
        " tamtree_server.db.extension_migrations\n"
        "banned = ['tamtree_server.auth.session', 'tamtree_server.v1.api',"
        " 'alembic', 'litellm', 'boto3']\n"
        "print(','.join(m for m in banned if m in sys.modules))"
    )
    loaded = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert loaded == ""


class RecordingSink:
    def __init__(self) -> None:
        self.entries: list[AuditEntry] = []

    async def record(self, entry: AuditEntry) -> None:
        self.entries.append(entry)


def _router() -> APIRouter:
    router = APIRouter()

    @router.get("/things/{thing_id}")
    async def read_thing(thing_id: str) -> dict[str, str]:
        return {"id": thing_id}

    return router


def _app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="ext-test-secret-0123456789abcdef"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _get(app: FastAPI, path: str, *, signed_in: bool) -> httpx.Response:
    """GET `path` as a freshly registered workspace owner, or as nobody."""
    client = _client(app)
    try:
        if signed_in:
            response = await client.post(
                "/api/auth/register",
                json={
                    "name": "Ext Owner",
                    "email": f"ext-owner-{uuid.uuid4().hex[:10]}@example.com",
                    "password": "correct horse ok",
                },
                headers=CSRF,
            )
            assert response.status_code == 201, response.text
        return await client.get(path)
    finally:
        await client.aclose()


@pytest.fixture
async def fake() -> AsyncIterator[FakeApplicationExtension]:
    extension = FakeApplicationExtension(
        name="fake", edition="fake-edition", features=["b.two", "a.one", "a.one"]
    )
    extension._routers = [_router()]
    with installed_application_extension(extension):
        yield extension


@pytest.fixture(autouse=True)
def _none_installed_by_default() -> Iterator[None]:
    # Whatever this environment has installed, each test starts from "none".
    with installed_application_extension(None):
        yield


# -- with no extension: nothing changes ---------------------------------------


def test_no_extension_contributes_nothing() -> None:
    assert application.application_extension() is None
    assert application.extension_routers(lambda: None) == []  # type: ignore[arg-type,return-value]
    assert application.edition().model_dump() == {
        "edition": "community",
        "features": [],
        "ext_version": EXT_VERSION,
    }


async def test_no_extension_leaves_a_worker_context_untouched() -> None:
    context = RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())
    assert await application.attach_to_worker(context, object(), object()) is context  # type: ignore[arg-type]
    assert context.extra_workflows == ()
    assert context.extra_activities == ()


async def test_no_extension_mounts_no_extension_routes(app_engine: AsyncEngine) -> None:
    response = await _get(_app(app_engine), "/api/x/fake/things/1", signed_in=True)
    assert response.status_code == 404


async def test_edition_endpoint_answers_community(app_engine: AsyncEngine) -> None:
    app = _app(app_engine)
    assert (await _get(app, "/api/edition", signed_in=False)).status_code == 401
    response = await _get(app, "/api/edition", signed_in=True)
    assert response.status_code == 200
    assert response.json() == {"edition": "community", "features": [], "ext_version": EXT_VERSION}


# -- with the fake installed ----------------------------------------------------


async def test_edition_endpoint_reports_the_extension(
    fake: FakeApplicationExtension, app_engine: AsyncEngine
) -> None:
    response = await _get(_app(app_engine), "/api/edition", signed_in=True)
    assert response.json() == {
        "edition": "fake-edition",
        "features": ["a.one", "b.two"],
        "ext_version": EXT_VERSION,
    }


async def test_extension_routes_mount_under_its_name_and_are_denied_by_default(
    fake: FakeApplicationExtension, app_engine: AsyncEngine
) -> None:
    app = _app(app_engine)
    # Mounted under the extension's own name and nowhere else.
    assert (await _get(app, "/api/x/other/things/1", signed_in=True)).status_code == 404
    assert (await _get(app, "/api/x/fake/things/1", signed_in=False)).status_code == 401
    response = await _get(app, "/api/x/fake/things/1", signed_in=True)
    # Even the workspace owner: the fake's `authorization()` lists no row for
    # the route, so the gate refuses it, as it does an unlisted core route.
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "forbidden"


async def test_a_hook_the_extension_registers_at_boot_wins(
    app_engine: AsyncEngine,
) -> None:
    registry = PluginRegistry()
    servers_sink, extensions_sink = RecordingSink(), RecordingSink()
    registry.register_hook("audit_sink", servers_sink)
    extension = FakeApplicationExtension(
        on_boot=lambda component, reg: reg.register_hook("audit_sink", extensions_sink)
    )
    with installed_application_extension(extension):
        await application.boot_api_extension(registry, app_engine, object(), servers_sink)
    assert registry.audit_sink() is extensions_sink
    assert [call[0] for call in extension.calls] == ["on_api_boot"]
    # The boot is on the record, through the sink the server was using.
    (entry,) = servers_sink.entries
    assert entry.action == "application_extension.loaded"
    assert entry.resource_id == "fake"
    assert entry.detail["component"] == "api"


async def test_a_worker_gains_the_extensions_workflows_and_activities() -> None:
    class SomeWorkflow: ...

    async def some_activity() -> None: ...

    extension = FakeApplicationExtension(workflows=[SomeWorkflow], activities=[some_activity])
    registry = PluginRegistry()
    registry.discover()
    context = RuntimeContext(registry=registry, settings=EngineSettings(namespace="tamtree-system"))
    with installed_application_extension(extension):
        attached = await application.attach_to_worker(context, object(), object())  # type: ignore[arg-type]
    assert attached.extra_workflows == (SomeWorkflow,)
    assert attached.extra_activities == (some_activity,)
    assert attached.registry is registry
    assert ("on_worker_boot", registry) in extension.calls
    assert ("workflows", "tamtree-system") in extension.calls
    assert context.extra_workflows == ()  # the original is not mutated


async def test_schedules_are_ensured_and_a_failure_does_not_stop_boot() -> None:
    client = object()
    extension = FakeApplicationExtension()
    with installed_application_extension(extension):
        await application.ensure_extension_schedules(client)
    assert ("ensure_schedules", client) in extension.calls

    class Failing(FakeApplicationExtension):
        async def ensure_schedules(self, client: object) -> None:
            raise RuntimeError("temporal is down")

    with installed_application_extension(Failing()):
        await application.ensure_extension_schedules(client)  # logged, not raised


def test_an_extension_built_for_another_facade_version_is_refused() -> None:
    with pytest.raises(ApplicationExtensionError, match=r"\^9\.0"):
        application.override_application_extension(FakeApplicationExtension(ext_version="^9.0"))
    assert application.application_extension() is None


def test_override_restores_what_was_there() -> None:
    first, second = FakeApplicationExtension(name="first"), FakeApplicationExtension(name="second")
    with installed_application_extension(first):
        with installed_application_extension(second):
            assert application.application_extension() is second
        assert application.application_extension() is first
    assert application.application_extension() is None
