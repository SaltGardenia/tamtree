"""Codemod: point every import of a plugin-surface name at `tamtree_plugin_sdk`.

Driven by `scripts/sdk_split.toml` (the classification, signed off
2026-09-27), which is the one place the split is decided. For each name the
table says where it lives, and this rewrites the import to match:

- `from tamtree_kernel import X` / `from tamtree_plugin_sdk import X` go to the
  top level of whichever package owns X, the same for `.testing`;
- `from tamtree_kernel.<mod> import X` follows `<mod>`: a whole-module move
  rewrites the module, a split module is resolved name by name (the table's
  `kernel` list, then where the name is actually defined on disk);
- a string literal that is *only* a dotted path (`monkeypatch.setattr` and
  `mock.patch` targets, entry-point values) is rewritten the same way.

It only rewrites what resolves to a different place, so it is rerunnable: run it
again after rebasing a parallel branch and it touches only the new imports.
`tamtree_sdk`, the kernel's name until renamed it `tamtree_kernel`, is read as
the kernel, so a branch cut before either change converges in one run. Run
`ruff check --select I --fix` and `ruff format` on what it prints afterwards.

    uv run python scripts/codemod_sdk_split.py [--check] [paths...]
    uv run python scripts/codemod_sdk_split.py ~/src/my-plugin   # an out-of-tree plugin

`--check` rewrites nothing and exits 1 if anything would change.
"""

from __future__ import annotations

import argparse
import ast
import io
import re
import subprocess
import sys
import tokenize
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TABLE = ROOT / "scripts" / "sdk_split.toml"
KERNEL, PLUGIN = "tamtree_kernel", "tamtree_plugin_sdk"
# The kernel's name before: accepted as input, never written.
LEGACY_KERNEL = "tamtree_sdk"
SOURCES = {
    KERNEL: ROOT / "packages" / "kernel" / "tamtree_kernel",
    PLUGIN: ROOT / "packages" / "plugin-sdk" / "tamtree_plugin_sdk",
}
# Namespaces that re-export names from several modules: `from tamtree_kernel import X`.
NAMESPACES = ("", "testing")
_DOTTED = re.compile(r"(?:tamtree_kernel|tamtree_sdk|tamtree_plugin_sdk)(?:\.\w+)+(?::\w+)?")


class Unresolved(Exception):
    pass


def _defined(path: Path) -> set[str]:
    """Top-level names a module *defines* (not ones it merely imports)."""
    if not path.exists():
        return set()
    names: set[str] = set()
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, ast.TypeAlias):
            names.add(node.name.id)
    return names


@dataclass
class Table:
    modules: dict[str, dict[str, object]]
    new: dict[str, dict[str, object]]

    @classmethod
    def load(cls) -> Table:
        data = tomllib.loads(TABLE.read_text())
        return cls(modules=data["module"], new=data.get("new", {}))

    def module_side(self, mod: str) -> str:
        """`plugin`, `kernel` or `split` for a module path relative to the root."""
        entry = self.modules.get(mod)
        if entry is not None:
            return str(entry["to"])
        for spec in self.new.values():
            if spec["module"] == mod:
                return str(spec["to"])
        # A module the table does not list and that exists only in the kernel
        # (e.g. born after the split, on this side) stays where it is.
        if _module_path(KERNEL, mod).exists() and not _module_path(PLUGIN, mod).exists():
            return "kernel"
        if _module_path(PLUGIN, mod).exists() and not _module_path(KERNEL, mod).exists():
            return "plugin"
        raise Unresolved(f"module {mod!r} is not in {TABLE.name}")

    def name_side(self, mod: str, name: str) -> str:
        # A name the table says is *born* in a module (`[new.X]`) lives where it
        # says, even when a module of the same path moved whole the other way:
        # the kernel's `testing.fakes` holds `FakeRunContext`, the plugin's the rest.
        spec = self.new.get(name)
        if spec is not None and spec["module"] == mod:
            return str(spec["to"])
        side = self.module_side(mod)
        if side != "split":
            if side == "exec":
                raise Unresolved(f"{mod}.{name} moved to tamtree_exec in the SDK split")
            return side
        entry = self.modules[mod]
        if name in entry.get("kernel", []):  # type: ignore[operator]
            return "kernel"
        in_plugin = name in _defined(_module_path(PLUGIN, mod))
        in_kernel = name in _defined(_module_path(KERNEL, mod))
        if in_plugin != in_kernel:
            return "plugin" if in_plugin else "kernel"
        if name in entry.get("exports", []):  # type: ignore[operator]
            return str(entry["split_default"])
        raise Unresolved(
            f"cannot place {mod}.{name}: defined on {'both' if in_plugin else 'neither'} side"
        )

    def namespace_home(self, namespace: str, name: str) -> str:
        """Which package's `namespace` (top level or `testing`) exports `name`."""
        if not namespace and name == "__version__":
            return "plugin"  # the distribution version is CONTRACTS_VERSION's
        prefix = f"{namespace}." if namespace else ""
        for mod, entry in self.modules.items():
            in_ns = mod.startswith(prefix) and "." not in mod[len(prefix) :]
            if in_ns and name in entry.get("exports", []):  # type: ignore[operator]
                return self.name_side(mod, name)
        for new_name, spec in self.new.items():
            mod = str(spec["module"])
            if new_name == name and mod.startswith(prefix):
                return str(spec["to"])
        raise Unresolved(f"{name!r} is not exported from any {namespace or 'top-level'} module")


def _module_path(package: str, mod: str) -> Path:
    base = SOURCES[package] / mod.replace(".", "/")
    return base.with_suffix(".py") if base.with_suffix(".py").exists() else base / "__init__.py"


def _package(side: str) -> str:
    return PLUGIN if side == "plugin" else KERNEL


def _split_module(dotted: str) -> tuple[str, str] | None:
    for pkg in (PLUGIN, KERNEL, LEGACY_KERNEL):
        if dotted == pkg:
            return pkg, ""
        if dotted.startswith(pkg + "."):
            return pkg, dotted[len(pkg) + 1 :]
    return None


def resolve(table: Table, dotted: str, name: str) -> str:
    """The module `name` should be imported from, given it was from `dotted`."""
    parts = _split_module(dotted)
    assert parts is not None
    _, mod = parts
    if mod in NAMESPACES:
        side = table.namespace_home(mod, name)
        return _package(side) + (f".{mod}" if mod else "")
    return f"{_package(table.name_side(mod, name))}.{mod}"


def _alias(a: ast.alias) -> str:
    return f"{a.name} as {a.asname}" if a.asname else a.name


def rewrite_imports(table: Table, source: str, where: str) -> str:  # noqa: C901
    tree = ast.parse(source)
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))

    def pos(lineno: int, col: int) -> int:
        # ast columns are UTF-8 byte offsets.
        line = lines[lineno - 1]
        return offsets[lineno - 1] + len(line.encode()[:col].decode())

    edits: list[tuple[int, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            if _split_module(node.module) is None:
                continue
            groups: dict[str, list[str]] = {}
            for a in node.names:
                if a.name == "*":
                    raise Unresolved(f"{where}:{node.lineno}: star import from {node.module}")
                try:
                    target = resolve(table, node.module, a.name)
                except Unresolved as exc:
                    raise Unresolved(f"{where}:{node.lineno}: {exc}") from None
                groups.setdefault(target, []).append(_alias(a))
            if list(groups) == [node.module]:
                continue
            indent = lines[node.lineno - 1][: node.col_offset]
            if indent.strip():
                raise Unresolved(f"{where}:{node.lineno}: import shares its line; fix by hand")
            text = f"\n{indent}".join(
                f"from {mod} import {', '.join(names)}" for mod, names in groups.items()
            )
            start = pos(node.lineno, node.col_offset)
            end = pos(node.end_lineno or node.lineno, node.end_col_offset or 0)
            if "#" in source[start:end]:
                print(f"warning: {where}:{node.lineno}: comment inside a rewritten import dropped")
            edits.append((start, end, text))
        elif isinstance(node, ast.Import):
            for a in node.names:
                parts = _split_module(a.name)
                if parts is None or parts[1] in NAMESPACES:
                    continue
                side = table.module_side(parts[1])
                if side in ("plugin", "kernel") and _package(side) != parts[0]:
                    raise Unresolved(f"{where}:{node.lineno}: `import {a.name}`; fix by hand")
    for start, end, text in sorted(edits, reverse=True):
        source = source[:start] + text + source[end:]
    return source


def _rewrite_dotted(table: Table, literal: str) -> str:
    """`tamtree_sdk.http_client.httpx` -> `tamtree_plugin_sdk.http_client.httpx`,
    `tamtree_sdk.registry.X` -> `tamtree_kernel.registry.X`."""
    path, _, attr = literal.partition(":")
    parts = _split_module(path)
    assert parts is not None
    _, rest = parts
    segments = rest.split(".")
    # The longest prefix that is a module the table knows decides the side.
    for i in range(len(segments), 0, -1):
        mod = ".".join(segments[:i])
        try:
            side = table.module_side(mod)
        except Unresolved:
            continue
        if side == "split":
            if i == len(segments):  # the module itself: leave it where it was
                return literal
            side = table.name_side(mod, segments[i])
        if side not in ("plugin", "kernel"):
            return literal
        new = ".".join([_package(side), *segments])
        return new + (f":{attr}" if attr else "")
    return literal


def rewrite_strings(table: Table, source: str) -> str:
    out: list[tuple[int, int, str]] = []
    lines = source.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type != tokenize.STRING:
            continue
        body = tok.string
        quote = body[-1]
        inner = body[body.index(quote) + 1 : -1]
        if not _DOTTED.fullmatch(inner):
            continue
        new = _rewrite_dotted(table, inner)
        if new != inner:
            start = offsets[tok.start[0] - 1] + tok.start[1]
            end = offsets[tok.end[0] - 1] + tok.end[1]
            out.append((start, end, body.replace(inner, new)))
    for start, end, text in sorted(out, reverse=True):
        source = source[:start] + text + source[end:]
    return source


def _outside(path: str) -> Path | None:
    """A directory outside this repo (an out-of-tree plugin), or None."""
    resolved = Path(path).expanduser().resolve()
    if resolved.is_dir() and not resolved.is_relative_to(ROOT):
        return resolved
    return None


def _tracked_python(paths: Iterable[str]) -> list[Path]:
    paths = list(paths)
    outside = [d for d in map(_outside, paths) if d is not None]
    inside = [p for p in paths if _outside(p) is None]
    found = [
        py
        for directory in outside
        for py in sorted(directory.rglob("*.py"))
        if not {".venv", "venv", "build", "dist", "site-packages"} & set(py.parts)
    ]
    if outside and not inside:
        return found
    cmd = ["git", "ls-files", "--", *(inside or ["."])]
    files = subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True).stdout
    skip = ("site/", "clients/", "scripts/codemod_sdk_split.py")
    tracked = [ROOT / f for f in files.split() if f.endswith(".py") and not f.startswith(skip)]
    return tracked + found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("paths", nargs="*")
    args = parser.parse_args(argv)
    table = Table.load()
    changed, failed = [], []
    for path in _tracked_python(args.paths):
        if not path.exists():
            continue
        source = path.read_text()
        if not any(pkg in source for pkg in (KERNEL, LEGACY_KERNEL, PLUGIN)):
            continue
        rel = str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path)
        try:
            new = rewrite_strings(table, rewrite_imports(table, source, rel))
        except Unresolved as exc:
            failed.append(str(exc))
            continue
        if new != source:
            changed.append(rel)
            if not args.check:
                path.write_text(new)
        if not path.is_relative_to(ROOT):
            # An out-of-tree plugin cannot import the kernel: it is never
            # published. What lands here is what the migration guide covers by
            # hand (`PluginRegistry` -> `PluginRegistrar`, application hooks).
            for number, line in enumerate(new.splitlines(), 1):
                if f"from {KERNEL}" in line or f"import {KERNEL}" in line:
                    where = f"{rel}:{number}"
                    print(f"warning: {where}: a plugin cannot import the kernel: {line.strip()}")
    for line in failed:
        print(f"error: {line}", file=sys.stderr)
    print("\n".join(changed))
    if failed:
        return 2
    return 1 if (args.check and changed) else 0


if __name__ == "__main__":
    sys.exit(main())
