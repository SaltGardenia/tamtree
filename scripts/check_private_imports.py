"""Private import check: a leading underscore stays private.

A name with a leading underscore (`_manifest`) is private to its module, and a
module with one (`tamtree_nodes._support`) is private to its package. Code that
imports one from elsewhere couples itself to something its owner may change
without notice, and nothing says the helper is shared. When a helper is used
by several modules, lift it to a shared module under a public name; a
package-internal shared module (leading underscore on the module) is the
usual home.

Ruff's private-import rule does not report imports inside one package, so this
reads the source with `ast` and fails on, in the packages in `SCOPE`:

- `from <module> import _name`, from any module but the importing one (a
  dunder such as `__version__` is not private);
- an import of a private module (`x._support`) from outside its top package.

Tests are not checked: a test may reach into what it tests.

Exceptions go in `scripts/private_imports_allow.txt` as
`path:module:name  reason`. The list only shrinks: an entry that no longer
matches fails the check. `SCOPE` widens package by package as each is clean.

Run from the repository root: `python3 scripts/check_private_imports.py`.
`--all` reports every package, in scope or not, to plan the next one.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

ALLOW_FILE = Path("scripts/private_imports_allow.txt")

# Source trees the check enforces. Widen as each package is made clean.
SCOPE = (Path("packages/nodes/tamtree_nodes"),)

ALL_ROOTS = (Path("packages"), Path("plugins"))


def is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def is_test_path(path: Path) -> bool:
    return "tests" in path.parts or path.name.startswith("test_") or path.name == "conftest.py"


def module_name(path: Path) -> list[str]:
    """Dotted name of a source file, from its outermost package folder."""
    parts = list(path.with_suffix("").parts)
    top = len(parts) - 1
    while top > 0 and (Path(*parts[:top]) / "__init__.py").exists():
        top -= 1
    dotted = parts[top:]  # `top` is now the outermost package folder
    if dotted and dotted[-1] == "__init__":
        dotted = dotted[:-1]
    return dotted


def source_files(roots: tuple[Path, ...]) -> Iterator[Path]:
    for root in roots:
        for path in sorted(root.rglob("*.py")):
            if ".venv" in path.parts or "node_modules" in path.parts or is_test_path(path):
                continue
            yield path


def resolve_from(node: ast.ImportFrom, here: list[str], is_package: bool) -> str:
    if node.level == 0:
        return node.module or ""
    base = here if is_package else here[:-1]
    base = base[: len(base) - (node.level - 1)] if node.level > 1 else base
    return ".".join([*base, *([node.module] if node.module else [])])


def hits_in(path: Path) -> Iterator[tuple[int, str, str]]:
    """(line, module, name) for each private import in one file."""
    here = module_name(path)
    own = ".".join(here)
    top = here[0] if here else ""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = resolve_from(node, here, path.name == "__init__.py")
            if module == own:
                continue
            for alias in node.names:
                if is_private(alias.name):
                    yield node.lineno, module, alias.name
            yield from private_module(node.lineno, module, top)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield from private_module(node.lineno, alias.name, top)


def private_module(line: int, module: str, top: str) -> Iterator[tuple[int, str, str]]:
    parts = module.split(".")
    if parts[0] == top:
        return
    for part in parts[1:]:
        if is_private(part):
            yield line, module, "*"
            return


def read_allow_list() -> dict[str, str]:
    entries: dict[str, str] = {}
    if not ALLOW_FILE.exists():
        return entries
    for raw in ALLOW_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            key, _, reason = line.partition(" ")
            entries[key] = reason.strip()
    return entries


def main(argv: list[str]) -> int:
    roots = ALL_ROOTS if "--all" in argv else SCOPE
    found: list[tuple[str, str]] = []
    for path in source_files(roots):
        for line, module, name in hits_in(path):
            found.append((f"{path.as_posix()}:{module}:{name}", f"{path}:{line}"))
    if "--all" in argv:
        for key, _ in sorted(found):
            print(key)
        print(f"{len(found)} private imports outside the check's scope or allow-list.")
        return 0

    allowed = read_allow_list()
    keys = {key for key, _ in found}
    errors = [
        f"{where}: imports private {key.rsplit(':', 2)[2]} from {key.rsplit(':', 2)[1]}"
        for key, where in found
        if key not in allowed
    ]
    errors += [f"{ALLOW_FILE}: {key} has no reason" for key, why in allowed.items() if not why]
    errors += [
        f"{ALLOW_FILE}: stale entry {key} matches nothing, remove it"
        for key in sorted(set(allowed) - keys)
    ]
    if errors:
        print("private import check failed: a private name is used outside its module.")
        for error in errors:
            print(f"  {error}")
        print("Lift the helper to a shared module under a public name.")
        return 1
    print(f"private import check passed ({len(SCOPE)} packages in scope).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
