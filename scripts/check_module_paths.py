"""Module path check: every module named in a string exists.

Some code names a module in a string rather than importing it: entry points in
`pyproject.toml` and `tamtree-plugin.toml`, the app paths uvicorn is given, and
`mock.patch("tamtree_server.x.y")` in tests. No import, type or lint check sees
these, so moving or renaming a module breaks them silently, and the failure
shows up only when that plugin loads, that server starts, or that test runs.

This reads every tracked Python file with `ast` (nothing is imported) and
finds each string that is a whole `tamtree_*` dotted path or `module:attr`
reference, plus every entry-point value in `pyproject.toml` and
`tamtree-plugin.toml`. Each must name a module in this tree, and the rest of
the path must be defined at that module's top level (a function, class,
assignment or import), or a submodule. It also fails when a package's
`tamtree-plugin.toml` and its `pyproject.toml` disagree: the manifest holds one
entry point per group, so each one it lists must be declared in the
`pyproject.toml`, and each `tamtree.*` group there must appear in the manifest.

Strings passed to `logging.getLogger` are logger names, not module paths, and
are skipped. A `tamtree_*` package that is not in this tree (a plugin installed
from elsewhere, test data) is skipped too.

Prefer forms a type checker follows where you can: `mock.patch.object(module,
"attr")` over a string path, and an app path built from the imported module
(`f"{app_module.__name__}:app"`).

Run from the repository root: `python3 scripts/check_module_paths.py`.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

PATH_RE = re.compile(r"tamtree_\w+(?:\.\w+)*(?::\w+(?:\.\w+)*)?")


@dataclass
class Module:
    path: PurePosixPath
    names: set[str] = field(default_factory=set)
    open_ended: bool = False  # `from x import *` or a module `__getattr__`
    parsed: bool = False


def tracked(*patterns: str) -> list[PurePosixPath]:
    out = subprocess.run(
        ["git", "ls-files", *patterns], capture_output=True, text=True, check=True
    ).stdout
    return [PurePosixPath(line) for line in out.splitlines() if line]


def module_index(py_files: list[PurePosixPath]) -> dict[str, Module]:
    """Dotted module name -> its file, for every package rooted at a `tamtree_*` folder."""
    # Packages under tests/ are test data with made-up names: not indexed, so
    # references to them are skipped like any package not in this tree.
    py_files = [path for path in py_files if "tests" not in path.parts]
    files = set(py_files)
    index: dict[str, Module] = {}
    for path in py_files:
        parts = list(path.parts)
        # Walk up to the outermost folder that is still a package.
        top = len(parts) - 1
        while top > 0 and PurePosixPath(*parts[:top], "__init__.py") in files:
            top -= 1
        # `top` is now the index of the outermost package folder.
        dotted = parts[top:] if path.name != "__init__.py" else parts[top:-1]
        if not dotted:
            continue
        if path.name != "__init__.py":
            dotted[-1] = path.stem
        if not dotted[0].startswith("tamtree_"):
            continue
        index[".".join(dotted)] = Module(path)
    return index


def bind(module: Module, node: ast.stmt) -> list[ast.stmt]:
    """Record the names one top-level statement binds; return nested statements to visit."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        module.names.add(node.name)
        module.open_ended |= node.name == "__getattr__"
    elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        module.names.update(
            sub.id for target in targets for sub in ast.walk(target) if isinstance(sub, ast.Name)
        )
    elif isinstance(node, ast.Import):
        module.names.update(a.asname or a.name.split(".")[0] for a in node.names)
    elif isinstance(node, ast.ImportFrom):
        module.open_ended |= any(a.name == "*" for a in node.names)
        module.names.update(a.asname or a.name for a in node.names)
    elif isinstance(node, (ast.If, ast.Try, ast.With)):
        nested: list[ast.stmt] = []
        for block in ("body", "orelse", "finalbody"):
            nested.extend(getattr(node, block, []))
        for handler in getattr(node, "handlers", []):
            nested.extend(handler.body)
        return nested
    return []


def top_level_names(module: Module) -> None:
    if module.parsed:
        return
    module.parsed = True
    stack: list[ast.stmt] = list(ast.parse(Path(module.path).read_text(encoding="utf-8")).body)
    while stack:
        stack.extend(bind(module, stack.pop()))


def resolve(reference: str, index: dict[str, Module]) -> str | None:
    """None when the reference resolves; otherwise why it does not."""
    module_part, _, attr_part = reference.partition(":")
    parts = module_part.split(".")
    if parts[0] not in index:
        return None  # a package not in this tree: skipped
    # Longest prefix that is a module.
    for cut in range(len(parts), 0, -1):
        name = ".".join(parts[:cut])
        if name in index:
            break
    rest = parts[cut:]
    if attr_part:
        if rest:
            return f"no module {'.'.join(parts[: cut + 1])}"
        rest = attr_part.split(".")
    if not rest:
        return None
    module = index[name]
    top_level_names(module)
    if module.open_ended or rest[0] in module.names:
        return None
    return f"{name} defines no {rest[0]}"


def python_references(path: PurePosixPath) -> list[tuple[int, str]]:
    tree = ast.parse(Path(path).read_text(encoding="utf-8"), filename=str(path))
    skip: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute | ast.Name)
            and (node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id)
            == "getLogger"
        ):
            skip.update(id(arg) for arg in node.args)
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in skip
            and PATH_RE.fullmatch(node.value)
        ):
            found.append((node.lineno, node.value))
    return found


def pyproject_entry_points(path: PurePosixPath) -> dict[str, set[str]]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    groups = data.get("project", {}).get("entry-points", {})
    return {group: set(values.values()) for group, values in groups.items()}


def plugin_entry_points(path: PurePosixPath) -> dict[str, set[str]]:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    groups: dict[str, set[str]] = {}
    for group, value in data.get("entry_points", {}).items():
        values = value if isinstance(value, list) else [value]
        if isinstance(value, dict):
            values = list(value.values())
        groups[group] = set(values)
    return groups


def manifest_disagreements(
    manifest: PurePosixPath, pyproject: PurePosixPath, declared: dict[str, set[str]]
) -> list[str]:
    errors: list[str] = []
    manifest_groups = plugin_entry_points(manifest)
    for group in sorted(set(declared) - set(manifest_groups)):
        errors.append(f"{manifest}: no [entry_points] {group!r}, which {pyproject} declares")
    for group, values in sorted(manifest_groups.items()):
        for value in sorted(values - declared.get(group, set())):
            errors.append(f"{manifest}: {group} = {value!r} is not in {pyproject}")
    return errors


def references() -> tuple[list[tuple[str, str]], list[str]]:
    """Every (where, reference) to resolve, and the manifest disagreements."""
    found: list[tuple[str, str]] = []
    errors: list[str] = []
    for path in tracked("*.py"):
        found.extend((f"{path}:{line}", ref) for line, ref in python_references(path))
    manifests = {p.parent.parent: p for p in tracked("*tamtree-plugin.toml")}
    for pyproject in tracked("*pyproject.toml"):
        declared = pyproject_entry_points(pyproject)
        found.extend(
            (f"{pyproject} [{group}]", value)
            for group, values in declared.items()
            for value in sorted(values)
        )
        tamtree_groups = {g: v for g, v in declared.items() if g.startswith("tamtree.")}
        manifest = manifests.get(pyproject.parent)
        if manifest is not None and tamtree_groups:
            errors.extend(manifest_disagreements(manifest, pyproject, tamtree_groups))
    for manifest in manifests.values():
        found.extend(
            (f"{manifest} [{group}]", value)
            for group, values in plugin_entry_points(manifest).items()
            for value in sorted(values)
        )
    return found, errors


def main() -> int:
    index = module_index(tracked("*.py"))
    found, errors = references()
    for where, reference in found:
        why = resolve(reference, index)
        if why:
            errors.append(f"{where}: {reference!r}: {why}")
    if errors:
        print("module path check failed: a string names a module or attribute that is not there.")
        for error in errors:
            print(f"  {error}")
        return 1
    print(f"module path check passed ({len(index)} modules, {len(found)} references).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
