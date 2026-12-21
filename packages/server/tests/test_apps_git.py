"""The git-sync kind: a repository turned into a published version (batch 6).

The third publish route is the only one whose bytes Tamtree fetches rather than
receives, so what these cover is the fetching: that a real clone becomes a real
tree, that the manifest is read from the repository rather than a request body,
that the bounds are bounds, and that the two things which must never travel —
a credential in a URL, a symlink out of the checkout — do not.
"""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from tamtree_server.apps.core import build_context_archive, content_hash
from tamtree_server.apps.git_sync import (
    ALLOW_LOCAL_URLS_ENV,
    GitSyncError,
    fetch_app_source,
)

MANIFEST = """
name: pricing
language: python
entrypoints:
  - price_order
"""


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[Path]:
    """A real repository on disk — the fetch path is a `git clone`, so a fake
    would prove nothing about the thing under test."""
    root = tmp_path / "repo"
    (root / "app").mkdir(parents=True)
    (root / "app" / "tamtree.yaml").write_text(MANIFEST)
    (root / "app" / "main.py").write_text("def price_order(items):\n    return items\n")
    (root / "README.md").write_text("not part of the app\n")
    _git("init", "--quiet", "--initial-branch", "main", cwd=root)
    _git("config", "user.email", "apps@example.com", cwd=root)
    _git("config", "user.name", "Apps Test", cwd=root)
    _git("add", "-A", cwd=root)
    _git("commit", "--quiet", "-m", "first", cwd=root)
    yield root


@pytest.fixture(autouse=True)
def allow_local(monkeypatch: pytest.MonkeyPatch) -> None:
    """The same dev flag the skill importer uses to reach a fixture repo. A
    remote over https is what production clones; there is none in a test."""
    monkeypatch.setenv(ALLOW_LOCAL_URLS_ENV, "1")
    monkeypatch.delenv("TAMTREE_ENV", raising=False)


async def test_a_clone_becomes_a_tree_a_commit_and_a_manifest(repo: Path) -> None:
    source = await fetch_app_source(repo_url=str(repo), ref="main", path="app")
    assert sorted(source.files) == ["main.py", "tamtree.yaml"]
    assert source.manifest["entrypoints"] == ["price_order"]
    # The commit, not the branch: "which code is v3" has to keep its answer
    # after main has moved on.
    assert len(source.commit) == 40


async def test_the_path_narrows_the_context(repo: Path) -> None:
    """`README.md` is beside the App, not in it. A build context that carries
    the whole repository is a slower build and a bigger blast radius."""
    source = await fetch_app_source(repo_url=str(repo), ref="main", path="app")
    assert "README.md" not in source.files


async def test_the_git_directory_is_never_part_of_the_context(repo: Path) -> None:
    """An App published from the repository root still leaves the history
    behind: it is not the source, and it is usually most of the bytes."""
    (repo / "tamtree.yaml").write_text(MANIFEST)
    _git("add", "-A", cwd=repo)
    _git("commit", "--quiet", "-m", "root manifest", cwd=repo)
    source = await fetch_app_source(repo_url=str(repo), ref="main")
    assert not any(path.startswith(".git/") for path in source.files)
    assert "tamtree.yaml" in source.files


async def test_a_missing_manifest_says_what_the_file_is_for(repo: Path) -> None:
    with pytest.raises(GitSyncError, match=r"tamtree\.yaml"):
        await fetch_app_source(repo_url=str(repo), ref="main", path=None)


async def test_a_path_outside_the_repository_is_refused(repo: Path) -> None:
    with pytest.raises(GitSyncError, match="stay inside the repository"):
        await fetch_app_source(repo_url=str(repo), ref="main", path="../..")


async def test_a_symlink_out_of_the_checkout_is_skipped(repo: Path) -> None:
    """A link to `/etc/passwd` is how a repository asks a builder to package the
    host. There is no App that needs one resolved here."""
    (repo / "app" / "escape").symlink_to("/etc/passwd")
    _git("add", "-A", cwd=repo)
    _git("commit", "--quiet", "-m", "link", cwd=repo)
    source = await fetch_app_source(repo_url=str(repo), ref="main", path="app")
    assert "escape" not in source.files


async def test_a_url_carrying_a_credential_is_refused() -> None:
    with pytest.raises(GitSyncError, match="world-readable"):
        await fetch_app_source(repo_url="https://token@example.com/x.git", ref="main")


async def test_a_local_url_is_refused_without_the_dev_flag(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ALLOW_LOCAL_URLS_ENV, raising=False)
    with pytest.raises(GitSyncError, match="https"):
        await fetch_app_source(repo_url=str(repo), ref="main")


async def test_the_dev_flag_is_refused_in_production(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_ENV", "prod")
    with pytest.raises(GitSyncError, match="dev-only"):
        await fetch_app_source(repo_url=str(repo), ref="main")


async def test_a_ref_that_does_not_exist_is_the_callers_problem(repo: Path) -> None:
    with pytest.raises(GitSyncError, match="check the ref"):
        await fetch_app_source(repo_url=str(repo), ref="no-such-branch")


# --- the build context --------------------------------------------------------


def test_the_archive_is_byte_identical_for_the_same_tree() -> None:
    """The key is the content hash, so a second publish of unchanged bytes
    overwrites the first. If the archive carried a timestamp, two identical
    trees would be two different objects at one key, and "are these the bytes v3
    was built from" would stop having an answer."""
    tree = {"main.py": b"print(1)\n", "tamtree.yaml": MANIFEST.encode()}
    assert build_context_archive(tree) == build_context_archive(dict(reversed(list(tree.items()))))


def test_the_archive_carries_every_file() -> None:
    import io
    import tarfile

    tree = {"a/main.py": b"x", "tamtree.yaml": b"y"}
    with tarfile.open(fileobj=io.BytesIO(build_context_archive(tree)), mode="r:gz") as tar:
        assert sorted(tar.getnames()) == ["a/main.py", "tamtree.yaml"]
        for member in tar.getmembers():
            # Zeroed on purpose — see the determinism test above.
            assert member.mtime == 0
            assert member.uid == member.gid == 0


def test_a_different_tree_is_a_different_hash() -> None:
    assert content_hash({"a": b"x"}) != content_hash({"a": b"y"})


def test_git_is_available_in_this_environment() -> None:
    """Every test above shells out to it; a missing git should say so once
    rather than as ten confusing failures."""
    assert subprocess.run(["git", "--version"], capture_output=True).returncode == 0
    assert os.environ.get("PATH")


async def test_a_repository_on_a_private_network_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The clone runs from the API process, so where the URL resolves is
    checked, not only its scheme."""
    monkeypatch.setenv("TAMTREE_EGRESS_BLOCK_PRIVATE", "true")
    with pytest.raises(GitSyncError, match="private network"):
        await fetch_app_source(repo_url="https://127.0.0.1/acme/app.git", ref="main")
