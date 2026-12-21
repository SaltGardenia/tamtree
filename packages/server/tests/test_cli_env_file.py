"""The `tamtree` console script loads a working-directory `.env`.

Nothing did, before this: `Settings` declares no `env_file`, the `Makefile`
never sourced one and `uv run` does not load one by default -- while
`.env.example` and `https://docs.tamtree.io/get-started/try-it/` both tell an operator to
create it. A
bare-metal `TAMTREE_ROOT_KEY` therefore went unread, `resolve_root_key` fell
through to its ephemeral dev branch, and every restart silently orphaned every
stored credential (the api and worker holding *different* keys meanwhile).

The two properties worth locking down are the ones that keep this invisible to a
real deployment: real environment variables still win, and the load happens in
`run` rather than `main`, so the ~55 tests that call `main` directly can never
pick up a developer's `.env`.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

from _pytest.monkeypatch import MonkeyPatch
from tamtree_server import cli
from tamtree_server.platform.settings import Settings

SERVER_PYPROJECT = Path(cli.__file__).parents[2] / "pyproject.toml"


def test_a_value_only_in_the_env_file_reaches_settings(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text("TAMTREE_ROOT_KEY=from-the-env-file\n")
    monkeypatch.delenv("TAMTREE_ROOT_KEY", raising=False)
    monkeypatch.chdir(tmp_path)

    assert cli._load_env_file() is True
    assert Settings().root_key == "from-the-env-file"


def test_a_real_environment_variable_wins(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    # This is the whole production safety argument: Compose `environment:`, a
    # Helm Secret and TAMTREE_ROOT_KEY_FILE are all real environment, so a `.env`
    # that somehow reached a deployment could not override any of them.
    (tmp_path / ".env").write_text("TAMTREE_ROOT_KEY=from-the-env-file\n")
    monkeypatch.setenv("TAMTREE_ROOT_KEY", "from-the-environment")
    monkeypatch.chdir(tmp_path)

    cli._load_env_file()

    assert Settings().root_key == "from-the-environment"


def test_no_env_file_is_not_an_error(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    # A fresh clone has no `.env`. `uv run --env-file` -- the alternative
    # considered -- hard-errors here, which would have broken `make dev`.
    monkeypatch.chdir(tmp_path)

    assert cli._load_env_file() is False


def test_run_loads_the_env_file_and_dispatches(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("TAMTREE_ROOT_KEY=loaded-by-run\n")
    monkeypatch.delenv("TAMTREE_ROOT_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    seen: dict[str, str | None] = {}

    def fake_db_upgrade() -> int:
        seen["root_key"] = Settings().root_key
        return 0

    monkeypatch.setattr(cli, "_db_upgrade", fake_db_upgrade)

    assert cli.run(["db", "upgrade"]) == 0
    assert seen["root_key"] == "loaded-by-run"


def test_main_does_not_load_the_env_file(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    # The reason `run` is a separate wrapper. If this ever regresses, a
    # developer's `.env` starts steering the tests that call `main` directly --
    # they would pass in CI and fail only on that machine.
    (tmp_path / ".env").write_text("TAMTREE_ROOT_KEY=must-not-be-loaded\n")
    monkeypatch.delenv("TAMTREE_ROOT_KEY", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_db_upgrade", lambda: 0)

    assert cli.main(["db", "upgrade"]) == 0
    assert Settings().root_key == ""


def test_the_console_script_points_at_run() -> None:
    # The entry point is the only thing that makes any of the above load: point
    # `tamtree` back at `main` and the fix is silently gone with tests green.
    scripts = tomllib.loads(SERVER_PYPROJECT.read_text())["project"]["scripts"]

    assert scripts["tamtree"] == "tamtree_server.cli:run"
