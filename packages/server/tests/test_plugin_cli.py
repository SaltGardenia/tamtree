"""`tamtree plugin test`: manifest discovery + validation, and
the CLI's exit codes (2 = invalid manifest, else pytest's exit code)."""

from pathlib import Path

import pytest
from tamtree_plugin_sdk.plugin_manifest import PluginManifest, PluginManifestError
from tamtree_server.cli import main
from tamtree_server.cli.plugins import _find_and_validate_manifest

GOOD_MANIFEST = """\
[plugin]
name = "acme-guardrails"
version = "0.1.0"
kinds = ["guardrail"]

[contracts]
sdk = "^2.0"
"""

BROKEN_MANIFEST = "[plugin\nname = oops"  # not valid TOML


def test_find_and_validate_manifest_returns_manifest(tmp_path: Path) -> None:
    package_dir = tmp_path / "pkg"
    package_dir.mkdir()
    (package_dir / "tamtree-plugin.toml").write_text(GOOD_MANIFEST)

    manifest = _find_and_validate_manifest(tmp_path)

    assert isinstance(manifest, PluginManifest)
    assert manifest.name == "acme-guardrails"
    assert manifest.contracts.sdk == "^2.0"


def test_find_and_validate_manifest_prefers_shallowest(tmp_path: Path) -> None:
    deep = tmp_path / "pkg" / "vendored"
    deep.mkdir(parents=True)
    (deep / "tamtree-plugin.toml").write_text(GOOD_MANIFEST.replace("acme", "vendored"))
    (tmp_path / "tamtree-plugin.toml").write_text(GOOD_MANIFEST)

    assert _find_and_validate_manifest(tmp_path).name == "acme-guardrails"


def test_find_and_validate_manifest_skips_venv_trees(tmp_path: Path) -> None:
    venv_dir = tmp_path / ".venv" / "lib"
    venv_dir.mkdir(parents=True)
    (venv_dir / "tamtree-plugin.toml").write_text(GOOD_MANIFEST)

    with pytest.raises(FileNotFoundError, match=r"no tamtree-plugin\.toml found"):
        _find_and_validate_manifest(tmp_path)


def test_find_and_validate_manifest_rejects_broken_toml(tmp_path: Path) -> None:
    (tmp_path / "tamtree-plugin.toml").write_text(BROKEN_MANIFEST)

    with pytest.raises(PluginManifestError):
        _find_and_validate_manifest(tmp_path)


def test_plugin_test_happy_path_runs_pytest_on_tests_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "tamtree-plugin.toml").write_text(GOOD_MANIFEST)
    (tmp_path / "tests").mkdir()
    calls: dict[str, object] = {}

    def fake_run_pytest(tests_dir: Path, cwd: Path, env: dict[str, str]) -> int:
        calls.update(tests_dir=tests_dir, cwd=cwd, env=env)
        return 0

    monkeypatch.setattr("tamtree_server.cli.plugins._run_pytest", fake_run_pytest)

    assert main(["plugin", "test", str(tmp_path)]) == 0

    resolved = tmp_path.resolve()
    assert calls["tests_dir"] == resolved / "tests"
    assert calls["cwd"] == resolved
    env = calls["env"]
    assert isinstance(env, dict)
    assert str(env["PYTHONPATH"]).startswith(str(resolved))
    out = capsys.readouterr().out
    assert "manifest OK: acme-guardrails 0.1.0" in out


def test_plugin_test_broken_manifest_exits_2_without_running_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "tamtree-plugin.toml").write_text(BROKEN_MANIFEST)

    def never_called(tests_dir: Path, cwd: Path, env: dict[str, str]) -> int:
        raise AssertionError("pytest must not run when the manifest is invalid")

    monkeypatch.setattr("tamtree_server.cli.plugins._run_pytest", never_called)

    assert main(["plugin", "test", str(tmp_path)]) == 2
    assert "plugin manifest invalid" in capsys.readouterr().err
