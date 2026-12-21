"""`tamtree new tool --mcp` scaffold generator + CLI.

The end-to-end acceptance (the scaffolded project's own tests pass in a fresh
venv, and the server lists its tool over stdio) runs in CI/the example journey;
here we assert the rendered artifacts are well-formed and the CLI writes them.
"""

import json
import tomllib
from pathlib import Path

import pytest
from tamtree_server.cli import main
from tamtree_server.plugins.scaffold import (
    ScaffoldError,
    render_mcp_tool_scaffold,
    slug_to_package,
)


def test_render_produces_expected_layout() -> None:
    files = render_mcp_tool_scaffold("orders-mcp")
    assert set(files) == {
        "pyproject.toml",
        "README.md",
        "src/orders_mcp/__init__.py",
        "src/orders_mcp/tools.py",
        "src/orders_mcp/server.py",
        "tests/__init__.py",
        "tests/test_tools.py",
        "tests/test_server.py",
        ".vscode/launch.json",
        ".gitignore",
    }


def test_pyproject_parses_and_names_are_substituted() -> None:
    files = render_mcp_tool_scaffold("orders-mcp")
    data = tomllib.loads(files["pyproject.toml"])
    assert data["project"]["name"] == "orders-mcp"
    assert data["project"]["scripts"]["orders-mcp"] == "orders_mcp.server:main"
    assert data["project"]["dependencies"] == ["mcp>=1.0"]
    # no un-substituted placeholders anywhere
    for content in files.values():
        assert "__NAME__" not in content
        assert "__PKG__" not in content


def test_launch_json_is_valid_and_debugpy() -> None:
    files = render_mcp_tool_scaffold("orders-mcp")
    launch = json.loads(files[".vscode/launch.json"])
    config = launch["configurations"][0]
    assert config["type"] == "debugpy"
    assert config["module"] == "orders_mcp.server"


def test_sample_tool_logic_is_importable_and_correct() -> None:
    files = render_mcp_tool_scaffold("orders-mcp")
    namespace: dict[str, object] = {}
    exec(files["src/orders_mcp/tools.py"], namespace)  # trusted template
    greet = namespace["greet"]
    assert greet("Ada").message == "Hello, Ada."  # type: ignore[operator]
    assert greet("Ada", excited=True).message == "Hello, Ada!"  # type: ignore[operator]


def test_slug_to_package() -> None:
    assert slug_to_package("orders-mcp") == "orders_mcp"
    assert slug_to_package("orders") == "orders"


@pytest.mark.parametrize("bad", ["Orders", "1orders", "orders_mcp", "orders-", "-orders", ""])
def test_invalid_names_rejected(bad: str) -> None:
    with pytest.raises(ScaffoldError):
        render_mcp_tool_scaffold(bad)


def test_cli_writes_project(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "orders-mcp"
    rc = main(["new", "tool", "--mcp", "orders-mcp", "--dir", str(target)])
    assert rc == 0
    assert (target / "pyproject.toml").is_file()
    assert (target / "src/orders_mcp/server.py").is_file()


def test_cli_refuses_non_empty_dir(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    target = tmp_path / "orders-mcp"
    target.mkdir()
    (target / "keep.txt").write_text("mine")
    rc = main(["new", "tool", "--mcp", "orders-mcp", "--dir", str(target)])
    assert rc == 2
    assert "not empty" in capsys.readouterr().err


def test_cli_requires_mcp_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc = main(["new", "tool", "orders-mcp", "--dir", str(tmp_path / "x")])
    assert rc == 2
    assert "--mcp" in capsys.readouterr().err
