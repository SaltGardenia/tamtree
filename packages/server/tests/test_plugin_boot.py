"""Secure registry boot: `TAMTREE_DEV_PLUGINS_DIR` dev installs (prod
refusal) and the `TAMTREE_PLUGINS_ALLOWED` allowlist parse."""

from pathlib import Path

import pytest
from tamtree_server.platform.settings import Settings
from tamtree_server.plugins.boot import (
    DevPluginsRefused,
    dev_plugin_targets,
    install_dev_plugins,
    parse_allowlist,
)


def test_dev_plugin_targets_only_dirs_with_pyproject(tmp_path: Path) -> None:
    (tmp_path / "b-plugin").mkdir()
    (tmp_path / "b-plugin" / "pyproject.toml").write_text("[project]\n")
    (tmp_path / "a-plugin").mkdir()
    (tmp_path / "a-plugin" / "pyproject.toml").write_text("[project]\n")
    (tmp_path / "not-a-plugin").mkdir()  # no pyproject.toml
    (tmp_path / "stray.txt").write_text("not a directory")

    assert dev_plugin_targets(tmp_path) == [tmp_path / "a-plugin", tmp_path / "b-plugin"]


def test_parse_allowlist_splits_strips_and_drops_empties() -> None:
    assert parse_allowlist("a, b ,,c") == frozenset({"a", "b", "c"})


def test_parse_allowlist_empty_means_all_allowed() -> None:
    assert parse_allowlist("") is None
    assert parse_allowlist("   ") is None


def test_install_dev_plugins_refuses_under_prod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The security-critical invariant: a prod boot with the dev-plugins dir
    set MUST fail — never silently ignore it (the allowlist would otherwise
    be bypassable by pointing the dir at arbitrary code)."""
    monkeypatch.setenv("TAMTREE_ENV", "prod")
    monkeypatch.setenv("TAMTREE_DEV_PLUGINS_DIR", str(tmp_path))

    with pytest.raises(DevPluginsRefused, match="refusing to boot"):
        install_dev_plugins(Settings())


def test_install_dev_plugins_noop_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAMTREE_ENV", "dev")
    monkeypatch.delenv("TAMTREE_DEV_PLUGINS_DIR", raising=False)
    calls: list[Path] = []

    assert install_dev_plugins(Settings(), runner=calls.append) == []
    assert calls == []


def test_install_dev_plugins_installs_each_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("one", "two"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "pyproject.toml").write_text("[project]\n")
    (tmp_path / "skipme").mkdir()  # no pyproject.toml — not a plugin checkout
    monkeypatch.setenv("TAMTREE_ENV", "dev")
    monkeypatch.setenv("TAMTREE_DEV_PLUGINS_DIR", str(tmp_path))
    calls: list[Path] = []

    installed = install_dev_plugins(Settings(), runner=calls.append)

    # `install_dev_plugins` resolves the root, so compare resolved paths.
    expected = [(tmp_path / "one").resolve(), (tmp_path / "two").resolve()]
    assert installed == [str(target) for target in expected]
    assert calls == expected


def test_install_dev_plugins_warns_on_missing_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_ENV", "dev")
    monkeypatch.setenv("TAMTREE_DEV_PLUGINS_DIR", str(tmp_path / "does-not-exist"))
    calls: list[Path] = []

    assert install_dev_plugins(Settings(), runner=calls.append) == []
    assert calls == []
