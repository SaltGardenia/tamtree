"""Skills v1.1: upstream update checks against a real local repo.

The fixture is a genuine git repository in `tmp_path`, reached over `file://`
through the source's `allow_local_urls` test hook — so `git ls-remote`, the
clone, and the SHA comparison are all the real thing, and only the network is
local. Anything less would be testing a mock's opinion of git.
"""

import subprocess
import uuid
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_nodes.skills import GitSkillSource
from tamtree_plugin_sdk.extensions import SkillDocument
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.skills.upstream import UpstreamError, ls_remote
from tamtree_server.v1.api import V1Deps

CSRF = {"X-Tamtree-Client": "studio"}

SKILL_V1 = """---
name: humanish
description: Use when rewriting text so it reads like a person wrote it.
version: 1.0.0
---

Drop the throat-clearing. Say the thing.
"""

SKILL_V2 = """---
name: humanish
description: Use when rewriting text so it reads like a person wrote it.
version: 2.0.0
---

Drop the throat-clearing. Say the thing, then stop.
"""

LEAKY_SKILL = """---
name: humanish
description: Use when rewriting text so it reads like a person wrote it.
---

Export AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE before you start.
"""


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Path]:
    root = tmp_path / "skills-repo"
    (root / "packs" / "humanish").mkdir(parents=True)
    (root / "packs" / "humanish" / "SKILL.md").write_text(SKILL_V1)
    _git(root, "init", "-q", "-b", "main", ".")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "v1")
    yield root


def _commit(root: Path, content: str, message: str = "update") -> str:
    (root / "packs" / "humanish" / "SKILL.md").write_text(content)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", message)
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.register(
        "tamtree.skill_sources", "git", GitSkillSource(allow_local_urls=True), plugin="test-git"
    )
    return create_app(
        V1Deps(db=app_engine, registry=registry, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="upstream-test-secret-01234567"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": "Upstream Tester",
            "email": f"up-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    yield client
    await client.aclose()


async def _import(api: httpx.AsyncClient, repo: Path) -> dict[str, Any]:
    resp = await api.post(
        "/api/skills/import-source",
        json={
            "source": "git",
            "config": {"url": repo.as_uri(), "ref": "main", "path": "packs"},
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return dict(resp.json()["items"][0])


async def _ref_row(engine: AsyncEngine, skill_id: str) -> Any:
    async with engine.begin() as conn:
        return (
            await conn.execute(
                text("SELECT * FROM skill_source_refs WHERE skill_id = :id"), {"id": skill_id}
            )
        ).one()


async def _age_the_check(engine: AsyncEngine, skill_id: str, hours: int) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE skill_source_refs"
                " SET last_checked_at = now() - make_interval(hours => :hours)"
                " WHERE skill_id = :id"
            ),
            {"hours": hours, "id": skill_id},
        )


# -- ls_remote ------------------------------------------------------------------


async def test_ls_remote_reads_the_head_of_a_branch(repo: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")
    assert await ls_remote(repo.as_uri(), "main", allow_local_urls=True) == head
    assert await ls_remote(repo.as_uri(), "", allow_local_urls=True) == head


async def test_ls_remote_reads_the_commit_behind_an_annotated_tag(repo: Path) -> None:
    """An annotated tag names a tag object, not the commit an import lands on.

    The importer stores `rev-parse HEAD`, so returning the tag object here would
    make a skill imported at such a tag compare unequal to itself forever —
    "update available" that no import can ever clear."""
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "-a", "v1", "-m", "release one")
    assert _git(repo, "rev-parse", "v1") != head  # the tag object, not the commit
    assert await ls_remote(repo.as_uri(), "v1", allow_local_urls=True) == head


async def test_ls_remote_reads_a_lightweight_tag_which_has_no_peeled_line(repo: Path) -> None:
    head = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "plain")
    assert await ls_remote(repo.as_uri(), "plain", allow_local_urls=True) == head


async def test_ls_remote_refuses_a_non_https_url_by_default(repo: Path) -> None:
    """The stored URL is data, and this is where it becomes a network call."""
    with pytest.raises(UpstreamError, match="only https://"):
        await ls_remote(repo.as_uri(), "main")


async def test_ls_remote_reports_an_unreachable_repository_plainly(tmp_path: Path) -> None:
    with pytest.raises(UpstreamError, match="could not reach"):
        await ls_remote((tmp_path / "nowhere").as_uri(), allow_local_urls=True)


async def test_ls_remote_redacts_userinfo_from_its_errors() -> None:
    with pytest.raises(UpstreamError) as caught:
        await ls_remote("ssh://token:secret@example.com/repo.git", "main")
    assert "secret" not in str(caught.value)


# -- the credential on the path that never goes through the source --------------
#
# `check-upstream` runs `git ls-remote` directly. A reviewer reading only the
# clone path would not see it missing, and an anonymous check against a private
# repository is exactly the "could not reach" this workstream is closing.


class _CapturedExec:
    """Captures the argv and env `ls_remote` would have handed git."""

    def __init__(self) -> None:
        self.argv: tuple[str, ...] = ()
        self.env: dict[str, str] = {}

    async def __call__(
        self, *argv: str, env: dict[str, str] | None = None, **kwargs: object
    ) -> object:
        if argv[1:] == ("--version",):
            # the one-off support probe, not the check under test
            return _FakeProcess(0, b"git version 2.50.1\n", b"")
        self.argv = argv
        self.env = env or {}
        return _FakeProcess(
            1, b"", b"fatal: Authentication failed for 'https://github.com/acme/x.git/'"
        )


class _FakeProcess:
    def __init__(self, returncode: int, stdout: bytes, stderr: bytes) -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr


LS_CREDENTIAL = {"username": "acme-bot", "password": "ghp_averysecrettokenvalue"}
LS_URL = "https://github.com/acme/private.git"


async def test_ls_remote_authenticates_through_the_environment_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedExec()
    monkeypatch.setattr("asyncio.create_subprocess_exec", captured)
    with pytest.raises(UpstreamError):
        await ls_remote(LS_URL, credential=LS_CREDENTIAL)

    assert captured.env["GIT_CONFIG_KEY_0"] == "http.https://github.com/.extraHeader"
    assert captured.env["GIT_CONFIG_VALUE_0"].startswith("Authorization: Basic ")
    for argument in captured.argv:
        assert LS_CREDENTIAL["password"] not in argument
        assert "Authorization" not in argument


async def test_ls_remote_without_a_credential_sets_no_git_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The environment of an unauthenticated check is unchanged."""
    captured = _CapturedExec()
    monkeypatch.setattr("asyncio.create_subprocess_exec", captured)
    with pytest.raises(UpstreamError):
        await ls_remote(LS_URL)
    assert "GIT_CONFIG_COUNT" not in captured.env


async def test_ls_remote_tells_a_rejected_credential_from_an_outage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _CapturedExec()
    monkeypatch.setattr("asyncio.create_subprocess_exec", captured)
    with pytest.raises(UpstreamError, match="rejected the stored credential") as caught:
        await ls_remote(LS_URL, credential=LS_CREDENTIAL)
    assert "could not reach" not in str(caught.value)
    assert LS_CREDENTIAL["password"] not in str(caught.value)


# -- check-upstream -------------------------------------------------------------


async def test_a_freshly_imported_skill_is_current(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    skill = await _import(api, repo)
    head = _git(repo, "rev-parse", "HEAD")

    resp = await api.post(
        f"/api/skills/{skill['id']}/check-upstream", json={"force": True}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["state"] == "current"
    assert body["imported_commit_sha"] == body["upstream_commit_sha"] == head
    assert body["throttled"] is False
    assert (await _ref_row(admin_engine, skill["id"])).upstream_state == "current"


async def test_a_new_upstream_commit_shows_as_an_update(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    skill = await _import(api, repo)
    new_head = _commit(repo, SKILL_V2)

    resp = await api.post(
        f"/api/skills/{skill['id']}/check-upstream", json={"force": True}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["state"] == "update_available"
    assert body["upstream_commit_sha"] == new_head
    assert body["imported_commit_sha"] != new_head
    # the list endpoint carries it, which is what puts the chip on the row
    listed = (await api.get("/api/skills")).json()["items"][0]
    assert listed["source"]["upstream_state"] == "update_available"


async def test_a_skill_imported_before_tracking_reads_unknown(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    """Claiming "current" without a stored SHA would hide a real update."""
    skill = await _import(api, repo)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE skill_source_refs SET imported_commit_sha = NULL WHERE skill_id = :id"),
            {"id": skill["id"]},
        )
    resp = await api.post(
        f"/api/skills/{skill['id']}/check-upstream", json={"force": True}, headers=CSRF
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["state"] == "unknown"


async def test_the_check_is_throttled_for_a_day_and_force_overrides_it(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    """The page-load check has to be free, or it becomes a burst of network
    calls every time someone opens Skills."""
    skill = await _import(api, repo)
    _commit(repo, SKILL_V2)

    throttled = await api.post(f"/api/skills/{skill['id']}/check-upstream", json={}, headers=CSRF)
    assert throttled.status_code == 200, throttled.text
    assert throttled.json()["throttled"] is True
    assert throttled.json()["state"] == "current"  # the stored answer, unchanged

    forced = await api.post(
        f"/api/skills/{skill['id']}/check-upstream", json={"force": True}, headers=CSRF
    )
    assert forced.json()["throttled"] is False
    assert forced.json()["state"] == "update_available"


async def test_an_expired_check_re_runs_without_force(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    skill = await _import(api, repo)
    _commit(repo, SKILL_V2)
    await _age_the_check(admin_engine, skill["id"], hours=25)

    resp = await api.post(f"/api/skills/{skill['id']}/check-upstream", json={}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    assert resp.json()["throttled"] is False
    assert resp.json()["state"] == "update_available"
    checked_at = (await _ref_row(admin_engine, skill["id"])).last_checked_at
    assert datetime.now(UTC) - checked_at < timedelta(minutes=1)


async def test_a_skill_that_did_not_come_from_a_repository_is_a_409(
    api: httpx.AsyncClient,
) -> None:
    created = await api.post(
        "/api/skills", json={"content_md": SKILL_V1, "origin": "paste"}, headers=CSRF
    )
    skill_id = created.json()["id"]
    for path in ("check-upstream", "preview-update", "import-update"):
        resp = await api.post(f"/api/skills/{skill_id}/{path}", json={}, headers=CSRF)
        assert resp.status_code == 409, f"{path}: {resp.text}"
        assert resp.json()["error"]["code"] == "not_git_imported"


async def test_a_stored_non_https_url_is_refused_at_the_point_of_use(
    app_engine: AsyncEngine, admin_engine: AsyncEngine, repo: Path
) -> None:
    """Belt and braces: on a deployment whose git source is strict, a
    stored `file://` URL must not become a network call — a row written under
    one posture is still just data under another."""
    strict = PluginRegistry()
    strict.register(
        "tamtree.skill_sources", "git", GitSkillSource(allow_local_urls=False), plugin="test-git"
    )
    app = create_app(
        V1Deps(db=app_engine, registry=strict, workspace_id=str(uuid.uuid4())),
        auth=AuthDeps(db=app_engine, jwt_secret="upstream-test-secret-01234567"),
    )
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    try:
        resp = await client.post(
            "/api/auth/register",
            json={
                "name": "Strict Tester",
                "email": f"strict-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert resp.status_code == 201, resp.text
        created = await client.post("/api/skills", json={"content_md": SKILL_V1}, headers=CSRF)
        skill_id = created.json()["id"]
        # Forge the provenance a permissive deployment would have written.
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE skill_source_refs"
                    " SET kind = 'git', repo_url = :url, repo_ref = 'main', repo_path = 'packs',"
                    "     imported_commit_sha = :sha"
                    " WHERE skill_id = :id"
                ),
                {"url": repo.as_uri(), "sha": "0" * 40, "id": skill_id},
            )

        for path in ("check-upstream", "preview-update", "import-update"):
            refused = await client.post(
                f"/api/skills/{skill_id}/{path}", json={"force": True}, headers=CSRF
            )
            assert refused.status_code == 422, f"{path}: {refused.text}"
            assert "only https://" in refused.json()["error"]["message"]
    finally:
        await client.aclose()


# -- preview-update --------------------------------------------------------------


async def test_preview_shows_both_sides_and_writes_nothing(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    skill = await _import(api, repo)
    _commit(repo, SKILL_V2)
    before = await _ref_row(admin_engine, skill["id"])

    resp = await api.post(f"/api/skills/{skill['id']}/preview-update", json={}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["current_md"] == SKILL_V1
    assert body["upstream_md"] == SKILL_V2
    assert body["unchanged"] is False
    assert body["upstream_commit"] == _git(repo, "rev-parse", "HEAD")

    after = await _ref_row(admin_engine, skill["id"])
    assert after.imported_commit_sha == before.imported_commit_sha
    assert after.last_checked_at == before.last_checked_at
    assert (await api.get(f"/api/skills/{skill['id']}/versions")).json()["items"][0]["version"] == 1


async def test_preview_of_an_unchanged_repository_says_so(
    api: httpx.AsyncClient, repo: Path
) -> None:
    """A commit that touched something else still moves HEAD; the preview is
    the file-level truth the repo-level check cannot give."""
    skill = await _import(api, repo)
    (repo / "README.md").write_text("# unrelated\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "readme")

    resp = await api.post(f"/api/skills/{skill['id']}/preview-update", json={}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    assert resp.json()["unchanged"] is True


async def test_a_skill_deleted_upstream_is_reported_not_guessed(
    api: httpx.AsyncClient, repo: Path
) -> None:
    skill = await _import(api, repo)
    (repo / "packs" / "humanish" / "SKILL.md").write_text(
        SKILL_V1.replace("name: humanish", "name: something-else")
    )
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "renamed")

    resp = await api.post(f"/api/skills/{skill['id']}/preview-update", json={}, headers=CSRF)
    assert resp.status_code == 409, resp.text
    assert resp.json()["error"]["code"] == "gone_upstream"


async def test_renaming_an_imported_skill_locally_keeps_its_link_upstream(
    api: httpx.AsyncClient, repo: Path
) -> None:
    """`skills.name` is editable and the refetch used to match on it, so a local
    rename answered 409 `gone_upstream` forever while the file sat untouched.
    The name recorded at import is what the match keys on."""
    skill = await _import(api, repo)
    renamed = await api.patch(
        f"/api/skills/{skill['id']}",
        json={"content_md": SKILL_V1.replace("name: humanish", "name: our-house-voice")},
        headers=CSRF,
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["name"] == "our-house-voice"

    _commit(repo, SKILL_V2)
    preview = await api.post(f"/api/skills/{skill['id']}/preview-update", json={}, headers=CSRF)
    assert preview.status_code == 200, preview.text
    assert preview.json()["unchanged"] is False

    imported = await api.post(f"/api/skills/{skill['id']}/import-update", json={}, headers=CSRF)
    assert imported.status_code == 200, imported.text
    assert imported.json()["updated"] is True


# -- import-update ---------------------------------------------------------------


async def test_importing_an_update_lands_a_new_version_through_the_funnel(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    skill = await _import(api, repo)
    new_head = _commit(repo, SKILL_V2)

    resp = await api.post(f"/api/skills/{skill['id']}/import-update", json={}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["updated"] is True
    assert body["skill"]["version"] == 2
    assert body["skill"]["content_md"] == SKILL_V2
    assert body["skill"]["source"]["upstream_state"] == "current"

    row = await _ref_row(admin_engine, skill["id"])
    assert row.imported_commit_sha == row.upstream_commit_sha == new_head

    versions = (await api.get(f"/api/skills/{skill['id']}/versions")).json()["items"]
    assert [v["version"] for v in versions] == [2, 1]
    assert (await api.get(f"/api/skills/{skill['id']}/versions/1")).json()["content_md"] == SKILL_V1


async def test_an_update_that_leaks_a_credential_quarantines(
    api: httpx.AsyncClient, repo: Path
) -> None:
    """The feature working, not a bug: upstream content is untrusted every time
    it arrives, not only the first time."""
    skill = await _import(api, repo)
    assert skill["scan_status"] == "clean"
    _commit(repo, LEAKY_SKILL, "oops")

    resp = await api.post(f"/api/skills/{skill['id']}/import-update", json={}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["updated"] is True
    assert body["skill"]["scan_status"] == "quarantined"
    assert any(f["rule"] == "aws_access_key_id" for f in body["skill"]["scan_findings"])
    # the previously clean version is still there for an agent that pinned it
    assert (await api.get(f"/api/skills/{skill['id']}/versions/1")).json()["scan_status"] == "clean"


async def test_an_unchanged_import_refreshes_the_ref_without_a_new_version(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine
) -> None:
    skill = await _import(api, repo)
    (repo / "README.md").write_text("# unrelated\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "readme")
    new_head = _git(repo, "rev-parse", "HEAD")

    resp = await api.post(f"/api/skills/{skill['id']}/import-update", json={}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    assert resp.json()["updated"] is False
    assert resp.json()["skill"]["version"] == 1

    row = await _ref_row(admin_engine, skill["id"])
    assert row.imported_commit_sha == new_head  # caught up without a pointless version
    assert row.upstream_state == "current"

    versions = (await api.get(f"/api/skills/{skill['id']}/versions")).json()["items"]
    assert [v["version"] for v in versions] == [1]
    assert versions[0]["skill_version_id"] == skill["skill_version_id"]


async def test_an_import_that_cannot_name_a_sha_keeps_the_one_it_knew(
    api: httpx.AsyncClient, repo: Path, admin_engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`SkillDocument.source_commit` is best-effort — a source that cannot
    resolve a revision leaves it `None`. Writing that `None` over a known SHA
    would be unrecoverable: with no imported SHA, every later check reports
    `unknown`, and no later import can put one back. The last known SHA stays."""
    skill = await _import(api, repo)
    before = await _ref_row(admin_engine, skill["id"])
    known = before.imported_commit_sha
    assert known

    _commit(repo, SKILL_V2)
    real_fetch = GitSkillSource.fetch

    async def _fetch_without_a_commit(
        self: GitSkillSource, config: dict[str, Any]
    ) -> list[SkillDocument]:
        return [
            document.model_copy(update={"source_commit": None})
            for document in await real_fetch(self, config)
        ]

    monkeypatch.setattr(GitSkillSource, "fetch", _fetch_without_a_commit)

    resp = await api.post(f"/api/skills/{skill['id']}/import-update", json={}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    assert resp.json()["updated"] is True  # the content still landed
    assert resp.json()["skill"]["version"] == 2

    row = await _ref_row(admin_engine, skill["id"])
    assert row.imported_commit_sha == known
    assert row.upstream_commit_sha == before.upstream_commit_sha  # neither column is nulled

    # And the skill is still comparable: a forced check reads a real answer
    # rather than being stuck at `unknown` forever.
    checked = await api.post(
        f"/api/skills/{skill['id']}/check-upstream", json={"force": True}, headers=CSRF
    )
    assert checked.status_code == 200, checked.text
    assert checked.json()["state"] == "update_available"


# -- RLS -------------------------------------------------------------------------


async def test_upstream_routes_are_fenced_by_workspace(ws_app: FastAPI, repo: Path) -> None:
    async def _client(tag: str) -> httpx.AsyncClient:
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=ws_app), base_url="http://test"
        )
        resp = await client.post(
            "/api/auth/register",
            json={
                "name": tag,
                "email": f"{tag}-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert resp.status_code == 201, resp.text
        return client

    alice = await _client("alice")
    bob = await _client("bob")
    try:
        skill = await _import(alice, repo)
        for path in ("check-upstream", "preview-update", "import-update"):
            resp = await bob.post(f"/api/skills/{skill['id']}/{path}", json={}, headers=CSRF)
            assert resp.status_code == 404, f"{path}: {resp.text}"
    finally:
        await alice.aclose()
        await bob.aclose()
