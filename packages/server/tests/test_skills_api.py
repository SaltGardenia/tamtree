"""Skills API tests (+ the SkillSource import surface)."""

import subprocess
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk.extensions import SkillDocument
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

CLEAN_SKILL = """---
name: hello-skill
description: A harmless skill.
---

# Hello

Do helpful things.
"""

QUARANTINED_SKILL = """---
name: leaky-skill
description: Has a secret.
---

AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE
"""

AWS_KEY = "AKIAIOSFODNN7EXAMPLE"


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=PluginRegistry(),
            workspace_id=str(uuid.uuid4()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="ws3-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Skills Tester",
                "email": f"skills-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def test_create_clean_skill(api: httpx.AsyncClient) -> None:
    create = await api.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    skill = create.json()
    assert skill["name"] == "hello-skill"
    assert skill["description"] == "A harmless skill."
    assert skill["scan_status"] == "clean"
    assert skill["scan_findings"] == []
    assert skill["version"] == 1
    assert skill["skill_version_id"]

    listed = await api.get("/api/skills")
    assert listed.status_code == 200
    assert any(item["id"] == skill["id"] for item in listed.json()["items"])


async def test_create_quarantined_skill(api: httpx.AsyncClient) -> None:
    create = await api.post("/api/skills", json={"content_md": QUARANTINED_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    skill = create.json()
    assert skill["scan_status"] == "quarantined"
    assert any(finding["rule"] == "aws_access_key_id" for finding in skill["scan_findings"])
    for finding in skill["scan_findings"]:
        assert AWS_KEY not in finding["detail"]


ADVISORY_SKILL = """---
name: linky-skill
description: Links.
---

Read https://example.com/docs before answering.
"""


async def test_an_advisory_only_skill_is_clean_and_carries_its_severities(
    api: httpx.AsyncClient,
) -> None:
    """Warn/info findings reach the client — the report renders them —
    but the version scans clean and stays attachable."""
    create = await api.post("/api/skills", json={"content_md": ADVISORY_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    skill = create.json()
    assert skill["scan_status"] == "clean"
    assert {f["rule"]: f["severity"] for f in skill["scan_findings"]} == {
        "weak_description": "warn",
        "external_urls": "info",
    }

    listed = await api.get("/api/skills")
    stored = next(item for item in listed.json()["items"] if item["id"] == skill["id"])
    # the severities survive the JSONB round-trip, not just the write response
    assert {f["rule"]: f["severity"] for f in stored["scan_findings"]} == {
        "weak_description": "warn",
        "external_urls": "info",
    }


async def test_blocking_findings_report_their_severity(api: httpx.AsyncClient) -> None:
    create = await api.post("/api/skills", json={"content_md": QUARANTINED_SKILL}, headers=CSRF)
    blocking = [f for f in create.json()["scan_findings"] if f["rule"] == "aws_access_key_id"]
    assert blocking and blocking[0]["severity"] == "block"


async def test_create_missing_frontmatter_rejected(api: httpx.AsyncClient) -> None:
    create = await api.post(
        "/api/skills",
        json={"content_md": "# Just markdown\n"},
        headers=CSRF,
    )
    assert create.status_code == 422


async def test_an_over_long_name_is_a_422_not_a_500(api: httpx.AsyncClient) -> None:
    """The paste-import tab and the editable Name field both let a user supply
    an arbitrary name, so the parser's length bound has to arrive as a
    validation error rather than as an unhandled pydantic one."""
    create = await api.post(
        "/api/skills",
        json={"content_md": f"---\nname: {'a' * 201}\ndescription: too long\n---\nbody\n"},
        headers=CSRF,
    )
    assert create.status_code == 422, create.text


async def test_patch_bumps_version_and_updates_name(api: httpx.AsyncClient) -> None:
    create = await api.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    skill_id = create.json()["id"]

    updated_content = """---
name: renamed-skill
description: Updated description.
---

# Updated

Still harmless.
"""
    updated = await api.patch(
        f"/api/skills/{skill_id}",
        json={"content_md": updated_content},
        headers=CSRF,
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["version"] == 2
    assert body["name"] == "renamed-skill"
    assert body["description"] == "Updated description."
    assert body["scan_status"] == "clean"
    assert body["scan_findings"] == []


async def test_patch_clean_to_quarantined(api: httpx.AsyncClient) -> None:
    create = await api.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    skill_id = create.json()["id"]

    updated = await api.patch(
        f"/api/skills/{skill_id}",
        json={"content_md": QUARANTINED_SKILL},
        headers=CSRF,
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["version"] == 2
    assert body["scan_status"] == "quarantined"
    assert any(finding["rule"] == "aws_access_key_id" for finding in body["scan_findings"])


async def test_delete_skill(api: httpx.AsyncClient) -> None:
    create = await api.post("/api/skills", json={"content_md": CLEAN_SKILL}, headers=CSRF)
    assert create.status_code == 201, create.text
    skill_id = create.json()["id"]

    deleted = await api.delete(f"/api/skills/{skill_id}", headers=CSRF)
    assert deleted.status_code == 204

    listed = await api.get("/api/skills")
    assert listed.status_code == 200
    assert listed.json()["items"] == []


# -- Import through a SkillSource ---------------------------------


class _StubSource:
    """Minimal SkillSource: returns canned documents or raises."""

    kind = "stub"
    name = "stub"

    def __init__(
        self, documents: list[SkillDocument] | None = None, error: str | None = None
    ) -> None:
        self._documents = documents or []
        self._error = error

    async def fetch(self, config: dict[str, object]) -> list[SkillDocument]:
        if self._error is not None:
            raise RuntimeError(self._error)
        return self._documents


@asynccontextmanager
async def _api_for(
    app_engine: AsyncEngine, registry: PluginRegistry
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="ws3-test-secret-0123456789abcdef"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Skill Importer",
                "email": f"skill-import-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


def _registry_with(name: str, source: object) -> PluginRegistry:
    registry = PluginRegistry()
    registry.register("tamtree.skill_sources", name, source, plugin="test-skill-source")
    return registry


async def test_import_source_creates_then_upserts_by_name(app_engine: AsyncEngine) -> None:
    documents = [SkillDocument(name="ignored", content_md=CLEAN_SKILL, source_ref="stub:hello")]
    registry = _registry_with("stub", _StubSource(documents))
    async with _api_for(app_engine, registry) as api:
        first = await api.post(
            "/api/skills/import-source", json={"source": "stub", "config": {}}, headers=CSRF
        )
        assert first.status_code == 201, first.text
        body = first.json()
        # the frontmatter name wins over whatever the source guessed
        assert body["created"] == ["hello-skill"] and body["updated"] == []
        assert body["items"][0]["version"] == 1
        assert body["items"][0]["scan_status"] == "clean"

        again = await api.post(
            "/api/skills/import-source", json={"source": "stub", "config": {}}, headers=CSRF
        )
        assert again.status_code == 201, again.text
        body = again.json()
        assert body["created"] == [] and body["updated"] == ["hello-skill"]
        assert body["items"][0]["version"] == 2

        listed = await api.get("/api/skills")
        assert len(listed.json()["items"]) == 1  # upsert, never a duplicate


async def test_import_source_quarantines_secret_material(app_engine: AsyncEngine) -> None:
    documents = [SkillDocument(name="leaky", content_md=QUARANTINED_SKILL)]
    registry = _registry_with("stub", _StubSource(documents))
    async with _api_for(app_engine, registry) as api:
        imported = await api.post(
            "/api/skills/import-source", json={"source": "stub", "config": {}}, headers=CSRF
        )
        assert imported.status_code == 201, imported.text
        item = imported.json()["items"][0]
        assert item["scan_status"] == "quarantined"  # Landed held, cannot attach
        assert any(f["rule"] == "aws_access_key_id" for f in item["scan_findings"])


async def test_import_source_unknown_source_and_fetch_error(app_engine: AsyncEngine) -> None:
    registry = _registry_with("stub", _StubSource(error="repo unreachable"))
    async with _api_for(app_engine, registry) as api:
        unknown = await api.post(
            "/api/skills/import-source", json={"source": "git", "config": {}}, headers=CSRF
        )
        assert unknown.status_code == 422
        assert unknown.json()["error"]["code"] == "unknown_skill_source"

        failed = await api.post(
            "/api/skills/import-source", json={"source": "stub", "config": {}}, headers=CSRF
        )
        assert failed.status_code == 422
        assert failed.json()["error"]["code"] == "skill_source_error"
        assert "repo unreachable" in failed.json()["error"]["message"]


async def test_import_source_git_end_to_end(app_engine: AsyncEngine, tmp_path: Path) -> None:
    """The accept line: a Git repo of SKILL.md files imports through the
    real `git` source and every skill lands via the scan path."""
    from tamtree_nodes.skills import GitSkillSource

    root = tmp_path / "repo"
    (root / "skills" / "hello").mkdir(parents=True)
    (root / "skills" / "hello" / "SKILL.md").write_text(CLEAN_SKILL)

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
            cwd=root,
            check=True,
            capture_output=True,
        )

    _git("init", "-q", "-b", "main", ".")
    _git("add", "-A")
    _git("commit", "-qm", "init")

    registry = _registry_with("git", GitSkillSource(allow_local_urls=True))
    async with _api_for(app_engine, registry) as api:
        imported = await api.post(
            "/api/skills/import-source",
            json={"source": "git", "config": {"url": root.as_uri()}},
            headers=CSRF,
        )
        assert imported.status_code == 201, imported.text
        body = imported.json()
        assert body["created"] == ["hello-skill"]
        assert body["items"][0]["scan_status"] == "clean"
