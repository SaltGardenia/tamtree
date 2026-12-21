"""`tamtree new crew --python` scaffold + the compile determinism gate.

This suite lives in the server package's tests (outside the `tamtree_server`
import graph), so it may import both the renderer and `tamtree_authoring` — the
one place the two meet. The key acceptance: the shipped `dist/` is byte-identical
to a fresh `compile_project` of the scaffold, so `tamtree compile && git diff
--exit-code dist/` passes on the untouched project (guardrail 4).
"""

import tomllib
from pathlib import Path

import pytest
import yaml
from tamtree_authoring.project import compile_project
from tamtree_server.cli import main
from tamtree_server.plugins.scaffold import ScaffoldError, render_python_crew_scaffold


def test_render_produces_expected_layout() -> None:
    files = render_python_crew_scaffold("support-crew")
    assert set(files) == {
        "pyproject.toml",
        "README.md",
        "tamtree.yaml",
        "src/support_crew/__init__.py",
        "src/support_crew/crew.py",
        "dist/flows/support-crew.yaml",
        "tests/test_crew.py",
        ".gitignore",
    }
    for content in files.values():
        assert "__NAME__" not in content
        assert "__PKG__" not in content


def test_manifest_and_pyproject_parse() -> None:
    files = render_python_crew_scaffold("support-crew")
    data = tomllib.loads(files["pyproject.toml"])
    assert data["project"]["name"] == "support-crew"
    assert data["project"]["dependencies"] == ["tamtree-authoring"]

    manifest = yaml.safe_load(files["tamtree.yaml"])
    assert manifest["name"] == "support-crew"
    assert manifest["build"] == [{"name": "support-crew", "entrypoint": "support_crew.crew:build"}]


def test_bad_name_rejected() -> None:
    with pytest.raises(ScaffoldError):
        render_python_crew_scaffold("Bad Name")


def _write_scaffold(root: Path, name: str) -> None:
    for rel, content in render_python_crew_scaffold(name).items():
        dest = root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)


def test_scaffold_compiles_to_shipped_dist(tmp_path: Path) -> None:
    """The determinism gate: compiling the untouched scaffold reproduces the
    committed `dist/` byte-for-byte."""
    name = "support-crew"
    _write_scaffold(tmp_path, name)
    shipped = (tmp_path / "dist" / "flows" / f"{name}.yaml").read_text()

    outputs = compile_project(tmp_path)

    assert outputs == {f"flows/{name}.yaml": shipped}


def test_cli_new_crew_writes_project(tmp_path: Path) -> None:
    target = tmp_path / "support-crew"
    code = main(["new", "crew", "--python", "support-crew", "--dir", str(target)])
    assert code == 0
    assert (target / "tamtree.yaml").is_file()
    assert (target / "dist" / "flows" / "support-crew.yaml").is_file()


def test_cli_new_crew_requires_python_flag(tmp_path: Path) -> None:
    code = main(["new", "crew", "support-crew", "--dir", str(tmp_path / "x")])
    assert code == 2


def test_cli_compile_regenerates_dist(tmp_path: Path) -> None:
    """`tamtree compile` (subprocess boundary to the authoring CLI) rewrites
    dist/ identically for the untouched scaffold."""
    target = tmp_path / "support-crew"
    assert main(["new", "crew", "--python", "support-crew", "--dir", str(target)]) == 0
    before = (target / "dist" / "flows" / "support-crew.yaml").read_text()

    assert main(["compile", str(target)]) == 0

    after = (target / "dist" / "flows" / "support-crew.yaml").read_text()
    assert after == before
