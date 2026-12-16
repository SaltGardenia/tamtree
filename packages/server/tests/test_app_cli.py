"""`tamtree app`: the publisher's half of the App Runtime.

Hermetic. The tree walk and the manifest read are pure, and the publish →
poll loop is driven over `httpx.MockTransport` with an injected `sleep`, the
way `test_eval_run_cli.py` drives `_eval_run_core` — so nothing here waits and
nothing here needs a server.

Three properties are worth the file:

1. **What leaves the laptop is bounded.** A publish is a build context; a
   `.venv` or a symlink out of the tree in it is either megabytes nobody reads
   or a file the author never meant to ship.
2. **The manifest is the tree's, not the flags'.** `packages` can only come
   from `tamtree.yaml`, so a CLI that built the manifest from `--entrypoint`
   alone could not publish an App with a single dependency.
3. **A timeout is not a failure.** `--wait` exists to be wired into CI, and a
   busy build queue failing the merge would teach people to stop using it.
"""

import base64
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from tamtree_server.cli import build_parser
from tamtree_server.cli.apps import _app_collect, _app_manifest, _app_publish_core, _app_wait

_APP = "0192a000-0000-7000-8000-0000000000a1"


def _tree(root: Path, *, manifest: str | None = None, main: str = "def greet(items):\n") -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text(main)
    if manifest is not None:
        (root / "tamtree.yaml").write_text(manifest)
    return root


# -- the tree walk --------------------------------------------------------------


def test_collect_returns_base64_keyed_by_relative_path(tmp_path: Path) -> None:
    root = _tree(tmp_path / "app")
    (root / "pkg").mkdir()
    (root / "pkg" / "helper.py").write_text("X = 1\n")

    files = _app_collect(root)

    assert set(files) == {"main.py", "pkg/helper.py"}
    assert base64.b64decode(files["pkg/helper.py"]).decode() == "X = 1\n"


def test_collect_skips_build_artefacts_and_dotfiles(tmp_path: Path) -> None:
    root = _tree(tmp_path / "app")
    (root / ".venv" / "lib").mkdir(parents=True)
    (root / ".venv" / "lib" / "big.py").write_text("# megabytes\n")
    (root / "__pycache__").mkdir()
    (root / "__pycache__" / "main.cpython-312.pyc").write_bytes(b"\x00")
    (root / ".env").write_text("SECRET=hunter2\n")

    assert set(_app_collect(root)) == {"main.py"}


def test_collect_does_not_follow_symlinks(tmp_path: Path) -> None:
    """A link is a path *out* of the tree, and following one would read a file
    off the publisher's laptop into an image."""
    outside = tmp_path / "outside.txt"
    outside.write_text("id_rsa\n")
    root = _tree(tmp_path / "app")
    (root / "link.txt").symlink_to(outside)

    assert set(_app_collect(root)) == {"main.py"}


def test_collect_refuses_an_empty_tree(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SystemExit, match="no files to publish"):
        _app_collect(empty)


def test_collect_refuses_a_file(tmp_path: Path) -> None:
    lone = tmp_path / "main.py"
    lone.write_text("x = 1\n")
    with pytest.raises(SystemExit, match="is not a directory"):
        _app_collect(lone)


# -- the manifest ---------------------------------------------------------------


def test_manifest_comes_from_tamtree_yaml(tmp_path: Path) -> None:
    root = _tree(
        tmp_path / "app",
        manifest="entrypoints: [greet]\npackages:\n  - name: httpx\n    version: 0.27.0\n",
    )

    manifest = _app_manifest(root, None)

    assert manifest["entrypoints"] == ["greet"]
    assert manifest["packages"] == [{"name": "httpx", "version": "0.27.0"}]


def test_entrypoint_flag_overrides_the_manifest_but_keeps_the_rest(tmp_path: Path) -> None:
    root = _tree(tmp_path / "app", manifest="entrypoints: [stale]\npackages:\n  - name: httpx\n")

    manifest = _app_manifest(root, ["greet", "farewell"])

    assert manifest["entrypoints"] == ["greet", "farewell"]
    assert manifest["packages"] == [{"name": "httpx"}]


def test_manifest_may_be_yml(tmp_path: Path) -> None:
    root = _tree(tmp_path / "app")
    (root / "tamtree.yml").write_text("entrypoints: [greet]\n")

    assert _app_manifest(root, None)["entrypoints"] == ["greet"]


def test_no_manifest_and_no_flag_names_both_ways_out(tmp_path: Path) -> None:
    root = _tree(tmp_path / "app")
    with pytest.raises(SystemExit, match=r"--entrypoint NAME.*tamtree\.yaml"):
        _app_manifest(root, None)


def test_a_manifest_that_is_not_yaml_says_so(tmp_path: Path) -> None:
    root = _tree(tmp_path / "app", manifest="entrypoints: [greet\n")
    with pytest.raises(SystemExit, match="not valid YAML"):
        _app_manifest(root, None)


def test_a_manifest_that_is_not_a_mapping_says_so(tmp_path: Path) -> None:
    root = _tree(tmp_path / "app", manifest="- greet\n")
    with pytest.raises(SystemExit, match="must be a mapping"):
        _app_manifest(root, None)


# -- publish --------------------------------------------------------------------


def _client(handler: "Any") -> httpx.Client:
    return httpx.Client(base_url="http://t.test", transport=httpx.MockTransport(handler))


def test_publish_posts_the_tree_and_the_manifest(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path / "app", manifest="entrypoints: [greet]\npackages:\n  - name: httpx\n")
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/v1/apps/{_APP}/versions"
        seen.update(json.loads(request.content))
        return httpx.Response(201, json={"version": 1, "status": "pending", "created": True})

    with _client(handler) as client:
        rc = _app_publish_core(client, _APP, root, entrypoints=None, label="from main")

    assert rc == 0
    assert seen["manifest"]["entrypoints"] == ["greet"]
    assert seen["manifest"]["packages"] == [{"name": "httpx"}]
    assert set(seen["files"]) == {"main.py", "tamtree.yaml"}
    assert seen["label"] == "from main"
    assert "published v1 — pending" in capsys.readouterr().out


def test_publish_refuses_a_tree_with_no_entry_module(tmp_path: Path) -> None:
    root = tmp_path / "app"
    root.mkdir()
    (root / "helper.py").write_text("X = 1\n")
    (root / "tamtree.yaml").write_text("entrypoints: [greet]\n")

    with (
        _client(lambda request: httpx.Response(201)) as client,
        pytest.raises(SystemExit, match=r"has no main\.py or main\.js"),
    ):
        _app_publish_core(client, _APP, root, entrypoints=None)


def test_publish_wants_main_js_when_the_manifest_says_javascript(tmp_path: Path) -> None:
    root = tmp_path / "app"
    root.mkdir()
    (root / "main.py").write_text("def greet(items): ...\n")
    (root / "tamtree.yaml").write_text("language: javascript\nentrypoints: [greet]\n")

    with (
        _client(lambda request: httpx.Response(201)) as client,
        pytest.raises(SystemExit, match=r"has no main\.js at its root"),
    ):
        _app_publish_core(client, _APP, root, entrypoints=None)


def test_republishing_unchanged_bytes_is_reported_not_celebrated(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The normal outcome of wiring publish to every push."""
    root = _tree(tmp_path / "app")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"version": 4, "status": "ready", "created": False})

    with _client(handler) as client:
        rc = _app_publish_core(client, _APP, root, entrypoints=["greet"], wait=True)

    assert rc == 0
    out = capsys.readouterr().out
    assert "v4 already carries these bytes (ready)" in out
    # `--wait` has nothing to wait for: no version was created.
    assert "ready — " not in out


def test_a_refusal_prints_the_servers_own_sentence(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = _tree(tmp_path / "app")
    body = {
        "error": {
            "code": "entitlement_denied",
            "message": "this workspace's plan does not include the App Runtime",
        }
    }

    with _client(lambda request: httpx.Response(402, json=body)) as client:
        rc = _app_publish_core(client, _APP, root, entrypoints=["greet"])

    assert rc == 1
    assert "does not include the App Runtime" in capsys.readouterr().out


# -- --wait ---------------------------------------------------------------------


def _versions(*statuses: dict[str, Any]) -> "Any":
    remaining = list(statuses)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/v1/apps/{_APP}/versions"
        row = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return httpx.Response(200, json=[{"version": 1, **row}])

    return handler


def test_wait_reports_each_transition_and_the_digest(
    capsys: pytest.CaptureFixture[str],
) -> None:
    handler = _versions(
        {"status": "pending"},
        {"status": "building"},
        {"status": "ready", "image_digest": "sha256:9644dc3a"},
    )
    with _client(handler) as client:
        rc = _app_wait(client, _APP, 1, timeout_s=30.0, sleep=lambda _: None)

    assert rc == 0
    out = capsys.readouterr().out
    assert "pending" in out and "building" in out
    assert "v1 ready — sha256:9644dc3a" in out


def test_wait_fails_on_a_failed_build_with_its_reason(
    capsys: pytest.CaptureFixture[str],
) -> None:
    handler = _versions({"status": "failed", "status_reason": "httpx==9.9.9 does not resolve"})
    with _client(handler) as client:
        rc = _app_wait(client, _APP, 1, timeout_s=30.0, sleep=lambda _: None)

    assert rc == 1
    assert "httpx==9.9.9 does not resolve" in capsys.readouterr().out


def test_a_timeout_is_not_a_failed_publish(capsys: pytest.CaptureFixture[str]) -> None:
    """The row is real and the sweep will get to it — a busy queue must not fail
    the CI step that published."""
    with _client(_versions({"status": "building"})) as client:
        rc = _app_wait(client, _APP, 1, timeout_s=-1.0, sleep=lambda _: None)

    assert rc == 0
    assert "still pending after" in capsys.readouterr().out


# -- the parser -----------------------------------------------------------------


def test_entrypoint_is_optional_because_the_manifest_can_carry_it() -> None:
    args = build_parser().parse_args(["app", "publish", _APP, "./my-app"])
    assert args.entrypoint is None
    assert args.app_command == "publish"


def test_app_needs_a_subcommand() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["app"])
