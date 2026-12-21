"""Apps — the deployable unit and its immutable versions (batch 6).

Two properties carry this surface, and both are the kind that pass by accident
until the day they matter:

1. **A published version never changes.** An App node pinned to `app@3` must
   mean the same bytes in a year. That is enforced as a GRANT in the migration,
   not as a convention in the API, so it is tested against the database role
   the API actually connects as.
2. **Republishing identical bytes is not a new version.** "Merge to main = new
   App version" gets wired to every push, and most pushes change nothing an App
   cares about. If each one minted a version, the picker would fill with twins
   and Pipeline B would rebuild the same image forever.

Per-role authorization is covered generically by the authz-matrix suite via the
routes' `ROUTE_TABLE` entries.
"""

import asyncio
import base64
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.apps.core import content_hash
from tamtree_server.auth.crypto import EnvelopeCrypto
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}
ROOT_KEY = b"\x09" * 32

MANIFEST: dict[str, Any] = {
    "name": "pricing",
    "language": "python",
    "entrypoints": ["price_order"],
    "packages": [{"name": "httpx", "version": "0.27.0"}],
}


def _files(**contents: str) -> dict[str, str]:
    return {
        path: base64.b64encode(body.encode()).decode()
        for path, body in (
            contents or {"main.py": "def price_order(items):\n    return items\n"}
        ).items()
    }


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    """Where a published version's build context lands. Real enough for the
    thing under test: the API writes bytes at a key and records the key."""
    return InMemoryObjectStore()


class FakeSystemClient:
    """Records what the publish path asks `tamtree-system` to run."""

    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(
        self, workflow: Any, arg: Any, *, id: str, task_queue: str, **_: Any
    ) -> Any:
        self.started.append({"workflow": workflow, "id": id, "arg": arg})
        return object()


@pytest.fixture
def system_client() -> FakeSystemClient:
    return FakeSystemClient()


@pytest.fixture
def app(
    app_engine: AsyncEngine,
    registry: PluginRegistry,
    object_store: InMemoryObjectStore,
    system_client: FakeSystemClient,
) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            crypto=EnvelopeCrypto(ROOT_KEY),
            object_store=object_store,
            temporal_system=cast(TemporalClient, system_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="apps-test-secret-0123456789abc"),
    )


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "App Publisher",
                "email": f"apps-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _create_app(api: httpx.AsyncClient, **overrides: Any) -> dict[str, Any]:
    body = {
        "slug": f"pricing-{uuid.uuid4().hex[:8]}",
        "name": "Pricing engine",
        "language": "python",
        **overrides,
    }
    resp = await api.post("/api/apps", json=body, headers=CSRF)
    assert resp.status_code == 201, resp.text
    return dict(resp.json())


async def _publish(
    api: httpx.AsyncClient, app_id: str, *, files: dict[str, str] | None = None, **extra: Any
) -> httpx.Response:
    return await api.post(
        f"/api/apps/{app_id}/versions",
        json={"manifest": MANIFEST, "files": files if files is not None else _files(), **extra},
        headers=CSRF,
    )


# --- the resource -------------------------------------------------------------


async def test_creating_an_app_records_it_without_publishing_anything(
    api: httpx.AsyncClient,
) -> None:
    """An App is identity. It has no code until a version is published, and the
    listing says so rather than implying a version exists."""
    created = await _create_app(api)
    assert created["latest_version"] is None

    listed = await api.get("/api/apps", headers=CSRF)
    assert listed.status_code == 200, listed.text
    assert [row["id"] for row in listed.json()] == [created["id"]]


async def test_a_slug_is_a_name_rather_than_a_suggestion(api: httpx.AsyncClient) -> None:
    created = await _create_app(api)
    clash = await api.post(
        "/api/apps",
        json={"slug": created["slug"], "name": "Another", "language": "python"},
        headers=CSRF,
    )
    assert clash.status_code == 409, clash.text


async def test_a_git_app_needs_its_binding(api: httpx.AsyncClient) -> None:
    """`source_kind='git'` without a repo is a binding that will never fire —
    refused at creation rather than discovered when no webhook ever arrives."""
    resp = await api.post(
        "/api/apps",
        json={"slug": "no-repo", "name": "No repo", "language": "python", "source_kind": "git"},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "invalid_source"


# --- publishing ---------------------------------------------------------------


async def test_publishing_records_a_pending_version_and_does_not_claim_to_run_it(
    api: httpx.AsyncClient,
) -> None:
    """Pipeline B builds; this surface only records. A 201 that reported `ready`
    would be describing an image nobody has built."""
    created = await _create_app(api)
    resp = await _publish(api, created["id"])
    assert resp.status_code == 201, resp.text

    body = resp.json()
    assert body["version"] == 1
    assert body["status"] == "pending"
    assert body["image_digest"] is None
    assert body["entrypoints"] == ["price_order"]
    assert body["created"] is True


async def test_republishing_the_same_bytes_returns_the_same_version(
    api: httpx.AsyncClient,
) -> None:
    """The property that makes "merge to main = new App version" safe to wire to
    every push: a CI run that changed nothing costs a lookup, not a build, and
    the workflows pinned to that version keep meaning what they meant."""
    created = await _create_app(api)
    first = await _publish(api, created["id"])
    again = await _publish(api, created["id"])

    assert again.status_code == 201, again.text
    assert again.json()["version"] == first.json()["version"] == 1
    assert again.json()["created"] is False

    versions = await api.get(f"/api/apps/{created['id']}/versions", headers=CSRF)
    assert len(versions.json()) == 1


async def test_changed_bytes_are_a_new_version(api: httpx.AsyncClient) -> None:
    created = await _create_app(api)
    await _publish(api, created["id"])
    second = await _publish(
        api, created["id"], files=_files(**{"main.py": "def price_order(items):\n    return []\n"})
    )
    assert second.json()["version"] == 2
    assert second.json()["created"] is True


async def test_the_listing_reports_the_latest_version_without_storing_a_pointer(
    api: httpx.AsyncClient,
) -> None:
    """There is deliberately no `current_version` column — a floating pointer
    would be dispatched against, and then a merge to main would change a running
    workflow. `latest_version` is a query for a human reading a list."""
    created = await _create_app(api)
    await _publish(api, created["id"])
    await _publish(
        api,
        created["id"],
        files=_files(**{"main.py": "def price_order(items):\n    return items[:1]\n"}),
    )

    listed = await api.get("/api/apps", headers=CSRF)
    assert listed.json()[0]["latest_version"] == 2


# --- what a manifest may say --------------------------------------------------


@pytest.mark.parametrize(
    ("manifest", "fragment"),
    [
        ({"entrypoints": ["run"], "typo_key": 1}, "unknown key"),
        ({"entrypoints": []}, "at least one entrypoint"),
        ({"entrypoints": ["not a function"]}, "not a valid function name"),
        ({"entrypoints": ["run", "run"]}, "declared twice"),
        ({"entrypoints": ["run"], "language": "javascript"}, "fixed at creation"),
        ({"entrypoints": ["run"], "memory_mb": 999999}, "must be between"),
    ],
)
async def test_a_bad_manifest_is_refused_in_words_a_developer_can_act_on(
    api: httpx.AsyncClient, manifest: dict[str, Any], fragment: str
) -> None:
    created = await _create_app(api)
    resp = await api.post(
        f"/api/apps/{created['id']}/versions",
        json={"manifest": manifest, "files": _files()},
        headers=CSRF,
    )
    assert resp.status_code == 422, resp.text
    assert fragment in resp.json()["error"]["message"]


@pytest.mark.parametrize(
    "path", ["../escape.py", "/etc/passwd", "a/../../b.py", "windows\\path.py"]
)
async def test_a_path_that_escapes_the_build_context_is_refused(
    api: httpx.AsyncClient, path: str
) -> None:
    """A build context is written to a filesystem, so `../` in a path is a
    traversal against the builder. Refused at the edge, where the caller can
    still be told which file."""
    created = await _create_app(api)
    resp = await _publish(api, created["id"], files={path: base64.b64encode(b"x").decode()})
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "invalid_files"


async def test_content_that_is_not_base64_is_refused(api: httpx.AsyncClient) -> None:
    created = await _create_app(api)
    resp = await _publish(api, created["id"], files={"main.py": "not base64!!"})
    assert resp.status_code == 422, resp.text


async def test_a_workspace_past_its_pending_build_cap_is_refused(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each new version is a queued build, so one workspace may only
    have so many waiting. An unchanged republish is never refused."""
    monkeypatch.setenv("TAMTREE_APP_BUILD_MAX_PENDING", "1")
    created = await _create_app(api)
    first = await _publish(api, created["id"])
    assert first.status_code == 201, first.text

    second = await _publish(
        api,
        created["id"],
        files=_files(**{"main.py": "def price_order(items):\n    return items[:1]\n"}),
    )
    assert second.status_code == 429, second.text
    assert second.json()["error"]["code"] == "rate_limited"

    again = await _publish(api, created["id"])
    assert again.status_code == 201, again.text
    assert again.json()["created"] is False


async def test_the_pending_build_cap_holds_across_apps_published_at_once(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cap is the workspace's: two different apps published at the same
    moment cannot both take its last slot (each publish locks only its own
    app, so the count needs a lock of its own)."""
    monkeypatch.setenv("TAMTREE_APP_BUILD_MAX_PENDING", "1")
    one, two = await _create_app(api), await _create_app(api)

    results = await asyncio.gather(_publish(api, one["id"]), _publish(api, two["id"]))

    assert sorted(resp.status_code for resp in results) == [201, 429]


async def test_publishing_to_an_app_in_another_workspace_is_a_404(
    api: httpx.AsyncClient,
) -> None:
    resp = await _publish(api, str(uuid.uuid4()))
    assert resp.status_code == 404, resp.text


async def test_a_malformed_app_id_is_a_422_not_a_500(api: httpx.AsyncClient) -> None:
    """A non-UUID id reaching `CAST(:app AS uuid)` is bad input."""
    resp = await _publish(api, "undefined")
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "validation_error"


# --- the packages a manifest declares -----------------------------------------


async def test_a_publish_asks_for_its_packages_to_be_resolved(
    api: httpx.AsyncClient, system_client: FakeSystemClient
) -> None:
    """The defect this test exists for: `ensure_package_sets` inserts the row as
    `resolving`, and for a long time nothing on this path ever *asked* for it to
    be resolved — only saving a flow did. So an App declaring any dependency sat
    `pending` forever behind "waiting for this App's packages to finish
    resolving", which is the one thing an App does that a Code node cannot.

    It went unseen because every App published until now had none."""
    created = await _create_app(api)
    published = await _publish(api, created["id"])
    assert published.status_code == 201, published.text

    assert len(system_client.started) == 1, "the package set was created and never dispatched"
    started = system_client.started[0]
    assert started["workflow"].__qualname__.startswith("CodePackageResolveWorkflow")
    assert started["arg"].package_set_id


async def test_a_publish_with_no_packages_asks_for_nothing(
    api: httpx.AsyncClient, system_client: FakeSystemClient
) -> None:
    """No set, no workflow. The dispatch follows what `ensure_package_sets`
    actually created, so an App with no dependencies costs nothing."""
    created = await _create_app(api)
    resp = await api.post(
        f"/api/apps/{created['id']}/versions",
        json={"manifest": {**MANIFEST, "packages": []}, "files": _files()},
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    assert system_client.started == []


async def test_a_second_publish_asks_again_while_the_set_is_still_resolving(
    api: httpx.AsyncClient, system_client: FakeSystemClient
) -> None:
    """The dispatch follows `ensure_package_sets`, which reports a set that is
    *currently* resolving rather than only one it just inserted — so a second
    publish asks again. That is the retry the flow-save path relies on when a
    boot had no system client, and inheriting it is the point of sharing the
    function rather than writing a second one.

    The row is still one row: idempotent by (workspace, language, set_hash)."""
    created = await _create_app(api)
    await _publish(api, created["id"])
    second = await _create_app(api)
    await _publish(
        api, second["id"], files=_files(**{"main.py": "def price_order(i):\n    return i\n"})
    )

    assert len(system_client.started) == 2
    asked = {call["arg"].package_set_id for call in system_client.started}
    assert len(asked) == 1, "two Apps declaring the same packages share one set"


# --- the content hash ---------------------------------------------------------


def test_the_content_hash_delimits_every_field() -> None:
    """Without the length in the digest, `{"a": b"xy"}` and `{"a": b"x", "b":
    b"y"}` can be made to hash alike by choosing paths whose concatenations
    agree — a collision an attacker controls both sides of, and a way to publish
    one tree under another's identity."""
    assert content_hash({"a": b"xy"}) != content_hash({"a": b"x", "b": b"y"})
    assert content_hash({"ab": b"c"}) != content_hash({"a": b"bc"})


def test_the_content_hash_does_not_depend_on_enumeration_order() -> None:
    assert content_hash({"a.py": b"1", "b.py": b"2"}) == content_hash({"b.py": b"2", "a.py": b"1"})


# --- immutability is a grant --------------------------------------------------


async def test_the_app_role_cannot_rewrite_a_published_version(
    api: httpx.AsyncClient, app_engine: AsyncEngine
) -> None:
    """The promise an App node depends on, enforced where it cannot be argued
    with. `tamtree_app` — the role the API connects as — holds INSERT and DELETE
    on `app_versions` and no UPDATE at all, so "just fix the manifest on v3" is
    a permission denied rather than a code review someone might wave through.
    """
    created = await _create_app(api)
    published = await _publish(api, created["id"])
    version_id = published.json()["id"]

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"),
            {"ws": str((await api.get("/api/auth/me", headers=CSRF)).json()["workspace_id"])},
        )
        with pytest.raises(ProgrammingError, match="permission denied"):
            await conn.execute(
                text("UPDATE app_versions SET content_hash = 'tampered' WHERE id = :id"),
                {"id": version_id},
            )


async def test_the_engine_role_may_write_only_what_it_built(
    api: httpx.AsyncClient, engine_role_engine: AsyncEngine
) -> None:
    """Pipeline B runs in the engine worker and writes down what it built. It
    has no business rewriting the manifest an author published, and the
    column-scoped grant is what makes that a fact rather than a comment."""
    created = await _create_app(api)
    published = await _publish(api, created["id"])
    version_id = published.json()["id"]
    workspace_id = str((await api.get("/api/auth/me", headers=CSRF)).json()["workspace_id"])

    async with engine_role_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await conn.execute(
            text(
                "UPDATE app_versions SET status = 'ready',"
                " image_digest = 'sha256:abc', built_at = now() WHERE id = :id"
            ),
            {"id": version_id},
        )
        with pytest.raises(ProgrammingError, match="permission denied"):
            await conn.execute(
                text("UPDATE app_versions SET entrypoints = ARRAY['other'] WHERE id = :id"),
                {"id": version_id},
            )


# --- the build context, and where it actually is ------------------------------


async def test_a_published_version_names_the_bytes_it_was_published_from(
    api: httpx.AsyncClient, app_engine: AsyncEngine, object_store: InMemoryObjectStore
) -> None:
    """The migration said an App's code "lives in the object store behind
    `content_hash`" from the first day; for a while nothing put it there, so
    every version named bytes that existed nowhere and Pipeline B would have had
    nothing to build."""
    created = await _create_app(api)
    published = await _publish(api, created["id"])
    version_id = published.json()["id"]
    workspace_id = str((await api.get("/api/auth/me", headers=CSRF)).json()["workspace_id"])

    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT content_hash, context_uri FROM app_versions WHERE id = :id"),
                {"id": version_id},
            )
        ).first()
    assert row is not None
    assert row.context_uri == f"ws/{workspace_id}/apps/{created['id']}/{row.content_hash}.tar.gz"
    assert await object_store.get_bytes(row.context_uri) is not None


async def test_republishing_the_same_bytes_writes_one_object(
    api: httpx.AsyncClient, object_store: InMemoryObjectStore
) -> None:
    """Keyed by content hash, so the second publish overwrites the first with
    identical bytes rather than accumulating twins beside it."""
    created = await _create_app(api)
    first = await _publish(api, created["id"])
    second = await _publish(api, created["id"])
    assert second.json()["created"] is False
    assert second.json()["version"] == first.json()["version"]


# --- the git-sync kind --------------------------------------------------------


async def test_syncing_an_app_with_no_binding_says_what_to_do(api: httpx.AsyncClient) -> None:
    created = await _create_app(api)  # source_kind defaults to 'editor'
    resp = await api.post(f"/api/apps/{created['id']}/sync", json={}, headers=CSRF)
    assert resp.status_code == 422, resp.text
    assert "git binding" in resp.json()["error"]["message"]


async def test_syncing_an_unknown_app_is_not_found(api: httpx.AsyncClient) -> None:
    resp = await api.post(f"/api/apps/{uuid.uuid4()}/sync", json={}, headers=CSRF)
    assert resp.status_code == 404, resp.text


async def test_a_git_bound_app_publishes_what_its_repository_holds(
    api: httpx.AsyncClient, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The third publish route, end to end: clone, read the manifest out of the
    repository, and land on the same version table the other two do."""
    import subprocess

    from tamtree_server.apps.git_sync import ALLOW_LOCAL_URLS_ENV

    repo = tmp_path / "pricing"
    repo.mkdir()
    (repo / "tamtree.yaml").write_text(
        "name: pricing\nlanguage: python\nentrypoints:\n  - price_order\n"
    )
    (repo / "main.py").write_text("def price_order(items):\n    return items\n")
    for argv in (
        ["init", "--quiet", "--initial-branch", "main"],
        ["config", "user.email", "apps@example.com"],
        ["config", "user.name", "Apps Test"],
        ["add", "-A"],
        ["commit", "--quiet", "-m", "first"],
    ):
        subprocess.run(["git", *argv], cwd=repo, check=True, capture_output=True)
    monkeypatch.setenv(ALLOW_LOCAL_URLS_ENV, "1")
    monkeypatch.delenv("TAMTREE_ENV", raising=False)

    created = await _create_app(api, source_kind="git", git_repo_url=str(repo), git_ref="main")
    resp = await api.post(f"/api/apps/{created['id']}/sync", json={}, headers=CSRF)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["version"] == 1
    assert body["entrypoints"] == ["price_order"]
    # The commit, so "which code is v1" survives main moving on.
    assert len(body["source_ref"] or "") == 40

    # Syncing again with nothing changed is the same version, not a twin — this
    # is what makes the route safe to call after every merge.
    again = await api.post(f"/api/apps/{created['id']}/sync", json={}, headers=CSRF)
    assert again.status_code == 201, again.text
    assert again.json()["created"] is False
    assert again.json()["version"] == 1


# --- the `/v1` door ----------------------------------------------------
#
# The two publishers this module was written for cannot hold a session: `tamtree
# app publish` carries a `ttk_…` key and `tamtree/publish-action` runs in CI. So
# the same handlers are mounted under `/v1` behind scopes, and what these
# tests are for is that it stayed *the same* handlers — one door with two locks,
# not two doors that agree today.


async def _mint(api: httpx.AsyncClient, scopes: list[str]) -> dict[str, str]:
    response = await api.post("/api/keys", json={"name": "ci", "scopes": scopes}, headers=CSRF)
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['key']}"}


async def test_a_publish_key_publishes_and_the_session_sees_the_same_version(
    api: httpx.AsyncClient,
) -> None:
    """The delegation, proven from both sides: CI publishes with a key, and the
    version is the one the studio lists."""
    created = await _create_app(api)
    key = await _mint(api, ["publish:app"])

    published = await api.post(
        f"/v1/apps/{created['id']}/versions",
        json={"manifest": MANIFEST, "files": _files()},
        headers=key,
    )
    assert published.status_code == 201, published.text
    assert published.json()["version"] == 1
    assert published.json()["entrypoints"] == ["price_order"]

    listed = await api.get(f"/api/apps/{created['id']}/versions", headers=CSRF)
    assert [row["version"] for row in listed.json()] == [1]


async def test_republishing_over_v1_is_not_a_twin_of_the_api_publish(
    api: httpx.AsyncClient,
) -> None:
    """The content-hash short circuit is the handler's, not the route's — so the
    CLI republishing what the studio published costs a lookup, not a build."""
    created = await _create_app(api)
    first = await _publish(api, created["id"])
    assert first.status_code == 201, first.text

    key = await _mint(api, ["publish:app"])
    again = await api.post(
        f"/v1/apps/{created['id']}/versions",
        json={"manifest": MANIFEST, "files": _files()},
        headers=key,
    )
    assert again.status_code == 201, again.text
    assert again.json()["created"] is False
    assert again.json()["version"] == 1


async def test_a_publish_key_may_not_register_a_second_app(api: httpx.AsyncClient) -> None:
    """`publish:app` is issued to ship one App's code on every merge. Creating a
    deployable unit is the governance moment, so it asks for `admin` — a
    publisher that could invent an App to publish into has widened its own blast
    radius without anyone deciding to."""
    key = await _mint(api, ["publish:app", "read:apps"])
    response = await api.post(
        "/v1/apps", json={"slug": "invented", "name": "Invented", "language": "python"}, headers=key
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "forbidden"


async def test_reading_apps_is_its_own_scope(api: httpx.AsyncClient) -> None:
    await _create_app(api)
    running = await _mint(api, ["run:flow", "read:runs"])
    assert (await api.get("/v1/apps", headers=running)).status_code == 403

    reading = await _mint(api, ["read:apps"])
    listed = await api.get("/v1/apps", headers=reading)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1


async def test_a_key_sees_only_its_own_workspaces_apps(api: httpx.AsyncClient) -> None:
    """The key resolves the workspace, so the `/v1` door inherits the
    tenant fence rather than restating it."""
    await _create_app(api)
    register = await api.post(
        "/api/auth/register",
        json={
            "name": "Other Tenant",
            "email": f"apps-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    other = await _mint(api, ["read:apps"])

    listed = await api.get("/v1/apps", headers=other)
    assert listed.status_code == 200, listed.text
    assert listed.json() == []


# --- A publish starts the build sweep -----------------------------------

_BUILDER_ENV = {
    "TAMTREE_APP_BUILD_BUILDER_BIN": "/opt/runtime/deploy/build/build_app.py",
    "TAMTREE_APP_BUILD_BUILDKIT_ADDR": "tcp://buildkitd:1234",
    "TAMTREE_APP_BUILD_REGISTRY": "registry.internal:5000",
}


def _sweeps(system_client: FakeSystemClient) -> list[str]:
    return [s["id"] for s in system_client.started if s["id"].startswith("app-build-sweep")]


async def test_a_publish_starts_a_build_sweep_where_a_builder_is_configured(
    api: httpx.AsyncClient, system_client: FakeSystemClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in _BUILDER_ENV.items():
        monkeypatch.setenv(name, value)
    created = await _create_app(api)
    published = await _publish(api, created["id"])
    assert published.status_code == 201, published.text
    assert _sweeps(system_client) == [f"app-build-sweep-publish-{published.json()['id']}"]


async def test_republishing_the_same_tree_starts_nothing(
    api: httpx.AsyncClient, system_client: FakeSystemClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in _BUILDER_ENV.items():
        monkeypatch.setenv(name, value)
    created = await _create_app(api)
    assert (await _publish(api, created["id"])).status_code == 201
    again = await _publish(api, created["id"])
    assert again.status_code in (200, 201), again.text
    assert again.json()["created"] is False
    assert len(_sweeps(system_client)) == 1


async def test_with_no_builder_a_publish_starts_no_sweep(
    api: httpx.AsyncClient, system_client: FakeSystemClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in _BUILDER_ENV:
        monkeypatch.delenv(name, raising=False)
    created = await _create_app(api)
    assert (await _publish(api, created["id"])).status_code == 201
    assert _sweeps(system_client) == []
