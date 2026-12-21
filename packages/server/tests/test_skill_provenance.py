"""Skills v1.1: `skill_source_refs` — where a skill came from.

Provenance is a *trust cue* in the UI ("from Git: github.com/blader/humanizer"),
so the tests that matter here are the ones about who may set which kind and what
a re-import does to the row, not just that a row appears.
"""

import subprocess
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.extensions import SkillDocument
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.skills.provenance import (
    frontmatter_version,
    redact_repo_url,
    relative_from_source_ref,
    repo_directory,
    upsert_source_ref,
)
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

CLEAN_SKILL = """---
name: hello-skill
description: A harmless skill.
---

# Hello

Do helpful things.
"""

VERSIONED_SKILL = """---
name: humanish
description: Rewrites text so it reads like a person wrote it.
version: 2.8.2
---

Drop the throat-clearing.
"""


# -- the pure helpers ---------------------------------------------------------


def test_redact_repo_url_strips_userinfo() -> None:
    assert (
        redact_repo_url("https://ghp_tokentokentoken@github.com/acme/skills.git")
        == "https://github.com/acme/skills.git"
    )
    assert redact_repo_url("https://github.com/acme/skills") == "https://github.com/acme/skills"


def test_frontmatter_version_reads_only_the_frontmatter_block() -> None:
    assert frontmatter_version(VERSIONED_SKILL) == "2.8.2"
    assert frontmatter_version(CLEAN_SKILL) is None
    # a `version:` line in the *body* is prose, not metadata
    assert frontmatter_version("---\nname: x\n---\n\nversion: 9.9.9\n") is None
    # quoted values unwrap like the strict parser's do
    assert frontmatter_version('---\nname: x\nversion: "1.0"\n---\n\nbody\n') == "1.0"
    # a document that is not a SKILL.md at all never raises
    assert frontmatter_version("# just markdown") is None


def test_relative_from_source_ref_takes_the_tail() -> None:
    ref = "https://github.com/acme/skills@HEAD:packs/tone/SKILL.md"
    assert relative_from_source_ref(ref) == "packs/tone/SKILL.md"
    assert relative_from_source_ref(None) == ""


def test_repo_directory_joins_the_scope_and_the_documents_folder() -> None:
    # the value is fed back to the git source as `path` when checking for
    # updates, so it must name a *directory*, never the file
    assert repo_directory("", "SKILL.md") == ""
    assert repo_directory("", "tone/SKILL.md") == "tone"
    assert repo_directory("packs", "tone/SKILL.md") == "packs/tone"
    assert repo_directory("/packs/", "tone.md") == "packs"


# -- API paths ----------------------------------------------------------------


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    return create_app(
        V1Deps(db=app_engine, registry=PluginRegistry(), workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="prov-test-secret-0123456789abcd"),
    )


async def _register(app: FastAPI) -> tuple[httpx.AsyncClient, str]:
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": "Provenance Tester",
            "email": f"prov-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return client, str(resp.json()["workspace_id"])


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client, _ = await _register(ws_app)
    yield client
    await client.aclose()


async def _ref_rows(engine: AsyncEngine, skill_id: str) -> list[Any]:
    async with engine.begin() as conn:
        return list(
            (
                await conn.execute(
                    text("SELECT * FROM skill_source_refs WHERE skill_id = :id"),
                    {"id": skill_id},
                )
            ).all()
        )


async def _ref(engine: AsyncEngine, skill_id: str) -> Any:
    rows = await _ref_rows(engine, skill_id)
    assert len(rows) == 1, f"expected exactly one provenance row, got {len(rows)}"
    return rows[0]


class _StubSource:
    kind = "stub"
    name = "stub"

    def __init__(self, documents: list[SkillDocument]) -> None:
        self._documents = documents

    async def fetch(self, config: dict[str, object]) -> list[SkillDocument]:
        return self._documents


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def _head(root: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


async def test_create_records_inline_provenance_by_default(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    created = await api.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
    assert created.status_code == 201, created.text
    row = await _ref(admin_engine, created.json()["id"])
    assert row.kind == "inline"
    assert row.repo_url is None
    assert row.upstream_state == "unknown"
    assert row.last_checked_at is None


@pytest.mark.parametrize("origin", ["inline", "paste", "upload", "generated"])
async def test_create_accepts_every_client_declarable_origin(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, origin: str
) -> None:
    content = CLEAN_SKILL.replace("hello-skill", f"hello-{origin}")
    created = await api.post(
        "/api/skills", json={"content_md": content, "origin": origin}, headers=CSRF
    )
    assert created.status_code == 201, created.text
    assert (await _ref(admin_engine, created.json()["id"])).kind == origin


@pytest.mark.parametrize("origin", ["git", "template", "marketplace"])
async def test_create_refuses_a_server_set_or_unknown_origin(
    api: httpx.AsyncClient, origin: str
) -> None:
    """A client that could claim `git` could forge the "from Git" trust cue."""
    created = await api.post(
        "/api/skills", json={"content_md": CLEAN_SKILL, "origin": origin}, headers=CSRF
    )
    assert created.status_code == 422, created.text
    assert created.json()["error"]["code"] == "validation_error"


async def test_update_does_not_rewrite_provenance(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Provenance is origin, not last editor: editing a pasted skill in the UI
    does not turn it into an inline one."""
    created = await api.post(
        "/api/skills", json={"content_md": CLEAN_SKILL, "origin": "paste"}, headers=CSRF
    )
    skill_id = created.json()["id"]
    edited = await api.patch(
        f"/api/skills/{skill_id}",
        json={"content_md": CLEAN_SKILL + "\nMore.\n"},
        headers=CSRF,
    )
    assert edited.status_code == 200, edited.text
    assert (await _ref(admin_engine, skill_id)).kind == "paste"


async def test_git_import_records_the_repo_and_the_commit(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, tmp_path: Path
) -> None:
    from tamtree_nodes.skills import GitSkillSource

    root = tmp_path / "repo"
    (root / "packs" / "tone").mkdir(parents=True)
    (root / "packs" / "tone" / "SKILL.md").write_text(VERSIONED_SKILL)
    _git(root, "init", "-q", "-b", "main", ".")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "init")
    first_sha = _head(root)

    registry = PluginRegistry()
    registry.register(
        "tamtree.skill_sources", "git", GitSkillSource(allow_local_urls=True), plugin="test-git"
    )
    app = create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="prov-test-secret-0123456789abcd"),
    )
    client, _ = await _register(app)
    try:
        config = {"url": root.as_uri(), "ref": "main", "path": "packs"}
        imported = await client.post(
            "/api/skills/import-source", json={"source": "git", "config": config}, headers=CSRF
        )
        assert imported.status_code == 201, imported.text
        skill_id = imported.json()["items"][0]["id"]

        row = await _ref(admin_engine, skill_id)
        assert row.kind == "git"
        assert row.repo_url == root.as_uri()
        assert row.repo_ref == "main"
        # a directory, so it can be handed straight back as the source's `path`
        assert row.repo_path == "packs/tone"
        assert row.imported_commit_sha == first_sha
        assert row.imported_frontmatter_version == "2.8.2"
        assert row.upstream_state == "current"
        assert row.last_checked_at is not None

        # a re-import at a newer commit updates the single row, never adds one
        (root / "packs" / "tone" / "SKILL.md").write_text(VERSIONED_SKILL + "\nAlso this.\n")
        _git(root, "add", "-A")
        _git(root, "commit", "-qm", "more")
        second_sha = _head(root)

        again = await client.post(
            "/api/skills/import-source", json={"source": "git", "config": config}, headers=CSRF
        )
        assert again.status_code == 201, again.text
        assert again.json()["updated"] == ["humanish"]
        row = await _ref(admin_engine, skill_id)
        assert row.imported_commit_sha == second_sha != first_sha
    finally:
        await client.aclose()


async def test_git_import_refuses_a_url_carrying_its_own_userinfo(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """Spirit: a `token@host` URL must not be persisted verbatim — the
    provenance line is rendered in the UI and exported in support bundles.

    This used to assert the *softer* half of that: the import succeeded and the
    URL was stored redacted. That was replaced — silently redacting was how a
    private import worked exactly once and then failed forever with nothing
    saying the credential had been dropped. There is a field for the credential
    now, so the URL form is refused and the message says so. `redact_repo_url`
    still runs on every stored URL as the backstop; it is unit-tested above."""
    documents = [
        SkillDocument(
            name="ignored",
            content_md=CLEAN_SKILL,
            source_ref="https://github.com/acme/skills@HEAD:SKILL.md",
            source_commit="a" * 40,
        )
    ]
    registry = PluginRegistry()
    registry.register("tamtree.skill_sources", "git", _StubSource(documents), plugin="test-stub")
    app = create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="prov-test-secret-0123456789abcd"),
    )
    client, _ = await _register(app)
    try:
        imported = await client.post(
            "/api/skills/import-source",
            json={
                "source": "git",
                "config": {"url": "https://ghp_secrettokenvalue@github.com/acme/skills"},
            },
            headers=CSRF,
        )
        assert imported.status_code == 422, imported.text
        message = imported.json()["error"]["message"]
        assert "credential_id" in message
        # the refusal must not echo the token it refused
        assert "ghp_" not in imported.text
    finally:
        await client.aclose()


async def test_upsert_round_trips_a_credential_id_and_defaults_it_to_null(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The binding is an *id* on the row (migration 0088). Omitting it must
    leave NULL — that is what every pre-existing row and every public repository
    is, and both take the path they took before this column existed."""
    client, workspace_id = await _register(ws_app)
    try:
        created = await client.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
        assert created.status_code == 201, created.text
        skill_id = created.json()["id"]
    finally:
        await client.aclose()

    assert (await _ref(admin_engine, skill_id)).credential_id is None

    credential_id = str(uuid.uuid4())
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await upsert_source_ref(
            conn,
            workspace_id,
            skill_id,
            kind="git",
            repo_url="https://github.com/acme/private-skills",
            credential_id=credential_id,
        )
    assert str((await _ref(admin_engine, skill_id)).credential_id) == credential_id

    # and a later upsert without one clears it, the same way every other
    # EXCLUDED. column on this row behaves
    async with app_engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        await upsert_source_ref(
            conn,
            workspace_id,
            skill_id,
            kind="git",
            repo_url="https://github.com/acme/public-skills",
        )
    assert (await _ref(admin_engine, skill_id)).credential_id is None


async def test_a_plugin_source_import_records_no_provenance_row(
    app_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """`skill_source_kind` has no member for a third-party source. Rather than
    invent one, the import leaves no row and the skill reads as inline — the
    same default as every skill that predates the table."""
    documents = [SkillDocument(name="ignored", content_md=CLEAN_SKILL, source_ref="stub:hello")]
    registry = PluginRegistry()
    registry.register("tamtree.skill_sources", "stub", _StubSource(documents), plugin="test-stub")
    app = create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="prov-test-secret-0123456789abcd"),
    )
    client, _ = await _register(app)
    try:
        imported = await client.post(
            "/api/skills/import-source", json={"source": "stub", "config": {}}, headers=CSRF
        )
        assert imported.status_code == 201, imported.text
        assert await _ref_rows(admin_engine, imported.json()["items"][0]["id"]) == []
    finally:
        await client.aclose()


async def test_provenance_rows_are_invisible_across_workspaces(
    ws_app: FastAPI, app_engine: AsyncEngine
) -> None:
    """RLS: the app role sees only its own workspace's refs."""
    alice, alice_ws = await _register(ws_app)
    bob, bob_ws = await _register(ws_app)
    try:
        created = await alice.post(
            "/api/skills", json={"content_md": CLEAN_SKILL, "origin": "upload"}, headers=CSRF
        )
        assert created.status_code == 201, created.text
        skill_id = created.json()["id"]

        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": alice_ws}
            )
            mine = (
                await conn.execute(
                    text("SELECT kind FROM skill_source_refs WHERE skill_id = :id"),
                    {"id": skill_id},
                )
            ).all()
        assert [row.kind for row in mine] == ["upload"]

        async with app_engine.begin() as conn:
            await conn.execute(
                text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": bob_ws}
            )
            theirs = (
                await conn.execute(
                    text("SELECT kind FROM skill_source_refs WHERE skill_id = :id"),
                    {"id": skill_id},
                )
            ).all()
        assert theirs == []
    finally:
        await alice.aclose()
        await bob.aclose()
