"""The declared plugin set, its hash, the rollout view, and the
build input rendered from it.

In the order an operator meets them: the hash means the same thing to every
producer (`plugin_set_hash`), the API refuses a desired state that could never
converge, the rollout view tells the truth about which components are running
it, and the requirements file the image build installs is generated from the
declaration rather than hand-edited beside it.
"""

from __future__ import annotations

import asyncio
import json
import tomllib
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_kernel.registry import LoadedPlugin
from tamtree_plugin_sdk.plugin_manifest import PluginContracts, PluginManifest
from tamtree_server import cli
from tamtree_server.auth.session import AuthDeps
from tamtree_server.db import create_engine
from tamtree_server.platform.app import create_app
from tamtree_server.plugins.plugin_set import (
    EMPTY_SET_HASH,
    FIRST_PARTY_DISTRIBUTIONS,
    GENERATED_MARKER,
    DeclaredPluginSet,
    PluginSetError,
    installed_plugin_set,
    normalize_distribution,
    normalize_requirements,
    parse_requirement_line,
    plugin_set_hash,
    record_plugin_set_boot,
    refuse_unallowed_distributions,
    render_requirements_file,
)
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}
_TEST_HASHER = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)
REPO_ROOT = Path(__file__).resolve().parents[3]


# --- the hash: one meaning, three readers -----------------------------------


def test_hash_ignores_order_whitespace_and_name_case() -> None:
    canonical = plugin_set_hash(["acme-source==1.2.0", "beta-plugin==0.9"])
    assert canonical == plugin_set_hash(["beta-plugin==0.9", "acme-source==1.2.0"])
    assert canonical == plugin_set_hash(["  acme-source==1.2.0  ", "beta-plugin==0.9"])
    # PEP 503: pip treats these as one project, so the plugin set must too.
    assert canonical == plugin_set_hash(["Acme_Source==1.2.0", "Beta.Plugin==0.9"])


def test_version_case_is_not_normalized() -> None:
    """Only the *name* normalizes. Two different versions are two sets, and a
    version's case can be significant (PEP 440 local versions)."""
    assert plugin_set_hash(["acme-source==1.2.0+Build1"]) != plugin_set_hash(
        ["acme-source==1.2.0+build1"]
    )


def test_empty_set_has_a_hash_of_its_own() -> None:
    assert plugin_set_hash([]) == EMPTY_SET_HASH
    assert plugin_set_hash(["acme-source==1.0.0"]) != EMPTY_SET_HASH


@pytest.mark.parametrize(
    "line",
    [
        "acme-source",  # unpinned
        "acme-source>=1.2.0",  # range
        "acme-source==1.2.0 ; python_version < '3.13'",  # marker
        "acme-source==1.2.0  # comment",
        "",
    ],
)
def test_only_exact_pins_are_accepted(line: str) -> None:
    with pytest.raises(PluginSetError):
        parse_requirement_line(line)


def test_duplicate_distribution_is_refused_not_deduplicated() -> None:
    with pytest.raises(PluginSetError, match="declared twice"):
        normalize_requirements(["acme-source==1.0.0", "Acme_Source==2.0.0"])


def test_normalize_sorts_and_rewrites_names() -> None:
    assert normalize_requirements(["Beta.Plugin==0.9", "acme_source==1.2.0"]) == [
        "acme-source==1.2.0",
        "beta-plugin==0.9",
    ]


def test_allowlist_refuses_what_boot_would_not_load() -> None:
    refuse_unallowed_distributions(["acme-source==1.0.0"], allowed=None)  # unset = all
    refuse_unallowed_distributions(
        ["acme-source==1.0.0"], allowed=frozenset({"acme-source", "other"})
    )
    with pytest.raises(PluginSetError, match="TAMTREE_PLUGINS_ALLOWED"):
        refuse_unallowed_distributions(["acme-source==1.0.0"], allowed=frozenset({"other"}))


# --- the installed set: what this process actually loaded --------------------


def test_first_party_distributions_matches_the_workspace_members() -> None:
    """The constant is hand-maintained (a built image has no pyproject.toml to
    read), so this test is what keeps it honest: adding a first-party package
    fails here until it is listed."""
    root = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())
    members = root["tool"]["uv"]["workspace"]["members"]
    names = set()
    for member in members:
        # A glob member is optional: it matches nothing in a community build.
        # The only one is the application extension, which is never discovered
        # as a plugin, so the core's constant does not list it.
        if "*" in member:
            continue
        member_toml = tomllib.loads((REPO_ROOT / member / "pyproject.toml").read_text())
        names.add(member_toml["project"]["name"])
    assert names == set(FIRST_PARTY_DISTRIBUTIONS)


def _manifest(name: str) -> PluginManifest:
    return PluginManifest(
        name=name, version="1.0.0", kinds=["node"], contracts=PluginContracts(sdk="^2.0")
    )


def test_installed_set_excludes_first_party_and_metadata_less_plugins() -> None:
    loaded = {
        # Ships in the image, never declared — must not appear in the set.
        "tamtree-nodes": LoadedPlugin(
            manifest=_manifest("tamtree-nodes"),
            distribution="tamtree-nodes",
            distribution_version="0.1.0",
        ),
        # A third-party plugin, name normalized on the way in.
        "acme": LoadedPlugin(
            manifest=_manifest("acme"),
            distribution="Acme_Source",
            distribution_version="1.2.0",
        ),
        # A TAMTREE_DEV_PLUGINS_DIR editable install: no distribution metadata,
        # so counting it would make a developer's box permanently divergent.
        "dev-editable": LoadedPlugin(manifest=_manifest("dev-editable")),
    }
    assert installed_plugin_set(loaded) == ["acme-source==1.2.0"]


def test_real_registry_reports_distributions_for_installed_plugins() -> None:
    """The provenance is read from installed metadata, not configured — so the
    repo's own plugins resolve to their distributions and land in the first-party
    exclusion rather than in the installed set."""
    registry = PluginRegistry()
    registry.discover()
    plugins = registry.plugins()
    nodes = plugins["tamtree-nodes"]
    assert nodes.distribution == "tamtree-nodes"
    assert nodes.distribution_version
    # A developer's box may also have third-party plugins installed (the
    # `tamtree-plugins` repo, editable), and those belong in the set. What must
    # never appear is one of this repo's own distributions.
    declared = {line.split("==", 1)[0] for line in installed_plugin_set(plugins)}
    assert not declared & {normalize_distribution(name) for name in FIRST_PARTY_DISTRIBUTIONS}


# --- the API ----------------------------------------------------------------


@pytest.fixture
def plugin_set_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="plugin-set-secret-0123456789abc"),
    )


def _client(app: FastAPI) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


@pytest.fixture
async def owner_client(
    plugin_set_app: FastAPI, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[httpx.AsyncClient, str]]:
    """A fresh workspace's owner, named an instance operator, and a
    clean `plugin_set_revisions` table — the tables are instance-scoped, so
    tests share them and must not inherit each other's revisions."""
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM plugin_set_revisions"))
        await conn.execute(text("DELETE FROM plugin_set_boot_reports"))
    client = _client(plugin_set_app)
    email = f"plugin-set-{uuid.uuid4().hex[:10]}@example.com"
    monkeypatch.setenv("TAMTREE_INSTANCE_OPERATORS", f"someone@example.com, {email.upper()}")
    register = await client.post(
        "/api/auth/register",
        json={
            "name": "Set Owner",
            "email": email,
            "password": "long-enough-password",
        },
        headers=CSRF,
    )
    assert register.status_code == 201, register.text
    workspace_id = str(register.json()["workspace_id"])
    plugin_set_app.state.v1.workspace_id = workspace_id
    try:
        yield client, workspace_id
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_empty_instance_reports_the_empty_set_not_unknown(
    owner_client: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = owner_client
    body = (await client.get("/api/admin/plugin-set")).json()
    assert body["current"] is None
    assert body["set_hash"] == EMPTY_SET_HASH
    assert body["history"] == []


@pytest.mark.asyncio
async def test_append_revision_normalizes_hashes_and_audits(
    owner_client: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = owner_client
    response = await client.post(
        "/api/admin/plugin-set",
        json={
            "requirements": ["Beta.Plugin==0.9", "acme_source==1.2.0"],
            "note": "add acme-source 1.2.0",
        },
        headers=CSRF,
    )
    assert response.status_code == 200, response.text
    revision = response.json()
    assert revision["requirements"] == ["acme-source==1.2.0", "beta-plugin==0.9"]
    assert revision["set_hash"] == plugin_set_hash(revision["requirements"])
    assert revision["created_by"].startswith("user:")

    listed = (await client.get("/api/admin/plugin-set")).json()
    assert listed["current"]["revision"] == revision["revision"]
    assert listed["set_hash"] == revision["set_hash"]

    async with admin_engine.begin() as conn:
        row = (
            (
                await conn.execute(
                    text(
                        "SELECT action, target_type, metadata FROM audit_log"
                        " WHERE workspace_id = :ws AND action = 'plugin_set.declare'"
                    ),
                    {"ws": workspace_id},
                )
            )
            .mappings()
            .one()
        )
    assert row["target_type"] == "instance"
    raw = row["metadata"]
    metadata = raw if isinstance(raw, dict) else json.loads(raw)
    assert metadata["set_hash"] == revision["set_hash"]
    assert metadata["note"] == "add acme-source 1.2.0"


@pytest.mark.asyncio
async def test_revisions_accumulate_as_history(
    owner_client: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = owner_client
    for version in ("1.0.0", "1.1.0"):
        response = await client.post(
            "/api/admin/plugin-set",
            json={"requirements": [f"acme-source=={version}"], "note": f"to {version}"},
            headers=CSRF,
        )
        assert response.status_code == 200, response.text
    body = (await client.get("/api/admin/plugin-set")).json()
    assert body["current"]["requirements"] == ["acme-source==1.1.0"]
    assert [item["requirements"] for item in body["history"]] == [["acme-source==1.0.0"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requirements", "expected"),
    [
        (["acme-source"], "not an exact pin"),
        (["acme-source>=1.0"], "not an exact pin"),
        (["acme-source==1.0.0", "Acme_Source==2.0.0"], "declared twice"),
    ],
)
async def test_invalid_desired_state_is_refused_with_its_own_message(
    owner_client: tuple[httpx.AsyncClient, str], requirements: list[str], expected: str
) -> None:
    client, _ = owner_client
    response = await client.post(
        "/api/admin/plugin-set", json={"requirements": requirements}, headers=CSRF
    )
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "invalid_plugin_set"
    assert expected in error["message"]


@pytest.mark.asyncio
async def test_off_allowlist_distribution_is_refused(
    owner_client: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = owner_client
    monkeypatch.setenv("TAMTREE_PLUGINS_ALLOWED", "other-plugin")
    response = await client.post(
        "/api/admin/plugin-set", json={"requirements": ["acme-source==1.0.0"]}, headers=CSRF
    )
    assert response.status_code == 422, response.text
    assert "TAMTREE_PLUGINS_ALLOWED" in response.json()["error"]["message"]


@pytest.mark.asyncio
async def test_hosted_profile_refuses_the_whole_surface(
    owner_client: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cloud corollary: a tenant does not declare a shared image's
    contents, so this is not a self-service surface on hosted Cloud."""
    client, _ = owner_client
    monkeypatch.setenv("TAMTREE_DEPLOYMENT_PROFILE", "hosted")
    for method, path in (
        ("GET", "/api/admin/plugin-set"),
        ("GET", "/api/admin/plugin-set/rollout"),
        ("POST", "/api/admin/plugin-set"),
    ):
        response = await client.request(method, path, json={"requirements": []}, headers=CSRF)
        assert response.status_code == 403, f"{method} {path}: {response.text}"
        assert response.json()["error"]["code"] == "not_available"


@pytest.mark.asyncio
async def test_append_is_owner_only(
    plugin_set_app: FastAPI, admin_engine: AsyncEngine, owner_client: tuple[httpx.AsyncClient, str]
) -> None:
    """An admin configures a workspace; declaring what code the instance runs is
    a step past that (the matrix's first `owner` row)."""
    _, workspace_id = owner_client
    email = f"plugin-set-admin-{uuid.uuid4().hex[:10]}@example.com"
    password = "admin pass long enough"
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Set Admin') RETURNING id"
                ),
                {"email": email, "hash": _TEST_HASHER.hash(password)},
            )
        ).one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'admin')"
            ),
            {"ws": workspace_id, "user": str(row.id)},
        )
    admin = _client(plugin_set_app)
    try:
        login = await admin.post(
            "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
        )
        assert login.status_code == 200, login.text
        # Reads are admin-visible: seeing the rollout is how an admin knows to ask.
        assert (await admin.get("/api/admin/plugin-set")).status_code == 200
        refused = await admin.post("/api/admin/plugin-set", json={"requirements": []}, headers=CSRF)
        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "forbidden"
    finally:
        await admin.aclose()


# --- the rollout view -------------------------------------------------------


async def _report(engine: AsyncEngine, component: str, lines: list[str]) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO plugin_set_boot_reports (component, set_hash, requirements)"
                " VALUES (:component, :set_hash, CAST(:requirements AS jsonb))"
                " ON CONFLICT (component) DO UPDATE SET set_hash = EXCLUDED.set_hash,"
                " requirements = EXCLUDED.requirements, booted_at = now()"
            ),
            {
                "component": component,
                "set_hash": plugin_set_hash(lines),
                "requirements": json.dumps(lines),
            },
        )


@pytest.mark.asyncio
async def test_rollout_never_booted_is_not_converged(
    owner_client: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = owner_client
    body = (await client.get("/api/admin/plugin-set/rollout")).json()
    assert body["components"] == []
    assert body["converged"] is False, "no evidence must not read as converged"
    assert body["desired_set_hash"] == EMPTY_SET_HASH


@pytest.mark.asyncio
async def test_rollout_reports_per_component_convergence(
    owner_client: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, _ = owner_client
    declared = await client.post(
        "/api/admin/plugin-set",
        json={"requirements": ["acme-source==1.2.0"], "note": "add acme"},
        headers=CSRF,
    )
    assert declared.status_code == 200, declared.text

    await _report(admin_engine, "api", ["acme-source==1.2.0"])
    await _report(admin_engine, "worker", ["acme-source==1.1.0"])

    body = (await client.get("/api/admin/plugin-set/rollout")).json()
    assert body["converged"] is False
    by_component = {item["component"]: item for item in body["components"]}
    assert by_component["api"]["converged"] is True
    assert by_component["worker"]["converged"] is False
    # The view says *what* differs, not only that something does.
    assert by_component["worker"]["requirements"] == ["acme-source==1.1.0"]

    await _report(admin_engine, "worker", ["acme-source==1.2.0"])
    converged = (await client.get("/api/admin/plugin-set/rollout")).json()
    assert converged["converged"] is True
    assert all(item["converged"] for item in converged["components"])


@pytest.mark.asyncio
async def test_boot_report_upserts_and_survives_a_second_boot(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM plugin_set_boot_reports"))
    registry = PluginRegistry()
    registry.discover()
    first = await record_plugin_set_boot(app_engine, registry, component="api")
    second = await record_plugin_set_boot(app_engine, registry, component="api")
    assert first == second
    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(text("SELECT component, set_hash FROM plugin_set_boot_reports"))
        ).all()
    assert [(row.component, row.set_hash) for row in rows] == [("api", plugin_set_hash(first))]


@pytest.mark.asyncio
async def test_revisions_are_append_only_for_the_app_role(app_engine: AsyncEngine) -> None:
    """Posture: the desired state's history is the change record, so the
    role the API runs as holds no UPDATE or DELETE on it."""
    async with app_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO plugin_set_revisions (requirements, set_hash, note, created_by)"
                " VALUES (CAST('[]' AS jsonb), :hash, '', 'system:test')"
            ),
            {"hash": EMPTY_SET_HASH},
        )
    with pytest.raises(Exception, match="permission denied"):
        async with app_engine.begin() as conn:
            await conn.execute(text("DELETE FROM plugin_set_revisions"))
    with pytest.raises(Exception, match="permission denied"):
        async with app_engine.begin() as conn:
            await conn.execute(text("UPDATE plugin_set_revisions SET note = 'edited'"))


# --- The build input and the rollout command ----------------------------


def test_render_is_deterministic_and_carries_its_provenance() -> None:
    declared = DeclaredPluginSet(
        revision=7,
        requirements=["acme-source==1.2.0", "beta-plugin==0.9"],
        set_hash=plugin_set_hash(["acme-source==1.2.0", "beta-plugin==0.9"]),
    )
    rendered = render_requirements_file(declared)
    assert rendered == render_requirements_file(declared), "same revision, byte-identical file"
    assert rendered.startswith(GENERATED_MARKER)
    assert "plugin_set revision: 7" in rendered
    assert declared.set_hash in rendered
    # pip must still be able to read it: the pins are bare lines at the end.
    assert rendered.splitlines()[-2:] == ["acme-source==1.2.0", "beta-plugin==0.9"]
    # No timestamp — a build input that changes when nothing changed is a cache
    # miss and an unreviewable diff.
    assert "generated at" not in rendered.lower()


def test_committed_requirements_file_is_the_generated_empty_set() -> None:
    """The file is generated, never hand-edited. This is the half of the
    drift check that needs no database: a hand-edit to the committed file fails
    here even in a CI job with no deployment to ask."""
    committed = (REPO_ROOT / "deploy" / "docker" / "third-party-plugins.txt").read_text()
    assert committed.startswith(GENERATED_MARKER)
    assert committed == render_requirements_file(
        DeclaredPluginSet(revision=None, requirements=[], set_hash=EMPTY_SET_HASH)
    )


@pytest.fixture
def operator_db(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> str:
    """The CLI reads the owner URL, like `db upgrade` and `keys rotate-root`."""
    monkeypatch.setenv("TAMTREE_DATABASE_URL", migrated_db)
    return migrated_db


def _seed_state(url: str, requirements: list[str], reports: dict[str, list[str]]) -> None:
    """Declare a revision and (optionally) some boot reports, synchronously.

    The CLI commands under test call `asyncio.run` themselves — they are
    entrypoints, not library calls — so these tests are sync and own their own
    loop for setup rather than borrowing the async fixtures'.
    """

    async def _seed() -> None:
        engine = create_engine(url)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DELETE FROM plugin_set_revisions"))
                await conn.execute(text("DELETE FROM plugin_set_boot_reports"))
                await conn.execute(
                    text(
                        "INSERT INTO plugin_set_revisions"
                        " (requirements, set_hash, note, created_by)"
                        " VALUES (CAST(:requirements AS jsonb), :set_hash, 'test',"
                        " 'system:test')"
                    ),
                    {
                        "requirements": json.dumps(requirements),
                        "set_hash": plugin_set_hash(requirements),
                    },
                )
                for component, lines in reports.items():
                    await conn.execute(
                        text(
                            "INSERT INTO plugin_set_boot_reports"
                            " (component, set_hash, requirements)"
                            " VALUES (:component, :set_hash, CAST(:requirements AS jsonb))"
                        ),
                        {
                            "component": component,
                            "set_hash": plugin_set_hash(lines),
                            "requirements": json.dumps(lines),
                        },
                    )
        finally:
            await engine.dispose()

    asyncio.run(_seed())


def test_export_writes_the_declared_set_and_check_detects_a_hand_edit(
    operator_db: str, tmp_path: Path
) -> None:
    _seed_state(operator_db, ["acme-source==1.2.0"], {})
    target = tmp_path / "third-party-plugins.txt"

    assert cli.main(["plugin", "export-requirements", "--out", str(target)]) == 0
    written = target.read_text()
    assert "acme-source==1.2.0" in written
    assert written.startswith(GENERATED_MARKER)

    # Freshly exported: no drift.
    assert cli.main(["plugin", "export-requirements", "--out", str(target), "--check"]) == 0

    # Hand-edited: the check is what stops an image whose contents nobody declared.
    target.write_text(written.replace("acme-source==1.2.0", "acme-source==9.9.9"))
    assert cli.main(["plugin", "export-requirements", "--out", str(target), "--check"]) == 1
    # --check writes nothing, even when it disagrees.
    assert "9.9.9" in target.read_text()


def test_export_check_needs_an_out_path(operator_db: str) -> None:
    assert cli.main(["plugin", "export-requirements", "--check"]) == 2


def test_rollout_exit_code_tracks_convergence(
    operator_db: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_state(operator_db, ["acme-source==1.2.0"], {})
    # Nothing has reported: not converged, and the command says so.
    assert cli.main(["plugin", "rollout"]) == 1
    assert "none have reported" in capsys.readouterr().out

    _seed_state(
        operator_db,
        ["acme-source==1.2.0"],
        {"api": ["acme-source==1.2.0"], "worker": ["acme-source==1.1.0"]},
    )
    assert cli.main(["plugin", "rollout"]) == 1
    out = capsys.readouterr().out
    assert "DIVERGED" in out
    assert "acme-source==1.1.0" in out, "the divergent component's actual set is shown"

    _seed_state(
        operator_db,
        ["acme-source==1.2.0"],
        {"api": ["acme-source==1.2.0"], "worker": ["acme-source==1.2.0"]},
    )
    assert cli.main(["plugin", "rollout"]) == 0
    assert "rollout: converged" in capsys.readouterr().out


def test_rollout_wait_times_out_without_hanging(operator_db: str) -> None:
    """`--wait` must exit non-zero on timeout rather than block a make target
    forever — the per-component view printed above it is the diagnosis."""
    _seed_state(operator_db, ["acme-source==1.2.0"], {"api": ["acme-source==1.1.0"]})
    assert cli.main(["plugin", "rollout", "--wait", "--timeout", "0.2", "--interval", "0.05"]) == 1


# -- Declaring the set needs an instance operator ------------------------


@pytest.mark.asyncio
async def test_an_owner_who_is_not_an_operator_cannot_declare(
    owner_client: tuple[httpx.AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Any stranger with open sign-up owns a workspace; owning one is not
    enough to change what the whole instance installs."""
    client, _ = owner_client
    monkeypatch.setenv("TAMTREE_INSTANCE_OPERATORS", "")
    response = await client.post("/api/admin/plugin-set", json={"requirements": []}, headers=CSRF)
    assert response.status_code == 403, response.text
    assert "instance operator" in response.json()["error"]["message"]


@pytest.mark.asyncio
async def test_the_first_workspace_s_owner_can_declare(
    owner_client: tuple[httpx.AsyncClient, str],
    admin_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, workspace_id = owner_client
    monkeypatch.setenv("TAMTREE_INSTANCE_OPERATORS", "")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE workspaces SET created_at = '1970-01-01' WHERE id = :id"),
            {"id": workspace_id},
        )
    try:
        response = await client.post(
            "/api/admin/plugin-set", json={"requirements": []}, headers=CSRF
        )
        assert response.status_code == 200, response.text
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text("UPDATE workspaces SET created_at = now() WHERE id = :id"),
                {"id": workspace_id},
            )
