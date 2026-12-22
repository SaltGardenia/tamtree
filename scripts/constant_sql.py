"""Collect every `text(...)` SQL statement whose text is fixed in the source.

Reads the source with `ast` (nothing is imported) and resolves a statement
only when every part of it is known: string literals, f-strings and `+` over
UPPER_CASE constants (in the same module, or imported with `from x import NAME`
from a first-party module), and `"sep".join(CONSTANT_TUPLE)`. Anything else (a
local variable, a helper call, an attribute) makes the statement unresolved;
it is counted, not guessed.

`packages/server/tests/test_constant_sql.py` prepares each resolved statement
against a freshly migrated database, so a misspelled table, column, function or
cast fails CI before the query ever runs.

`python3 scripts/constant_sql.py` prints the counts and the unresolved sites.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_sql_composition import is_text_call, source_files, sqlalchemy_text_names

ROOT = Path(__file__).resolve().parents[1]
# The bind syntax SQLAlchemy's `text()` reads (`TextClause._bind_params_regex`).
BIND = re.compile(r"(?<![:\w\\]):(\w+)(?!:)")
PREPARABLE = re.compile(r"^\s*\(?\s*(SELECT|INSERT|UPDATE|DELETE|WITH|VALUES|MERGE)\b", re.I)


class Unresolved(Exception):
    pass


@dataclass(frozen=True)
class Statement:
    path: str
    line: int
    sql: str

    def numbered(self) -> tuple[str, list[str]]:
        """The SQL with `:name` binds as `$1..$n`, and the names in order."""
        names: list[str] = []

        def number(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in names:
                names.append(name)
            return f"${names.index(name) + 1}"

        return BIND.sub(number, self.sql).replace("\\:", ":"), names

    @property
    def preparable(self) -> bool:
        return bool(PREPARABLE.match(self.sql))


class Module:
    """One source file's module-level constants, resolved on demand."""

    cache: ClassVar[dict[Path, Module]] = {}

    def __init__(self, path: Path) -> None:
        self.path = path
        self.tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        self.values: dict[str, ast.expr] = {}
        self.imports: dict[str, tuple[str, str]] = {}
        for node in self.tree.body:
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
                if isinstance(target, ast.Name):
                    self.values[target.id] = node.value
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                if isinstance(node.target, ast.Name):
                    self.values[node.target.id] = node.value
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                for alias in node.names:
                    self.imports[alias.asname or alias.name] = (node.module, alias.name)

    @classmethod
    def load(cls, path: Path) -> Module:
        path = path.resolve()
        if path not in cls.cache:
            cls.cache[path] = cls(path)
        return cls.cache[path]

    def constant(self, name: str, seen: frozenset[tuple[Path, str]]) -> str | tuple[str, ...]:
        key = (self.path, name)
        if key in seen:
            raise Unresolved(name)
        if name in self.values:
            return self.resolve(self.values[name], seen | {key})
        if name in self.imports:
            module, attr = self.imports[name]
            path = module_path(module)
            if path is None:
                raise Unresolved(name)
            return Module.load(path).constant(attr, seen | {key})
        raise Unresolved(name)

    def resolve(self, node: ast.expr, seen: frozenset[tuple[Path, str]]) -> str | tuple[str, ...]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name) and node.id.lstrip("_").isupper():
            return self.constant(node.id, seen)
        if isinstance(node, ast.JoinedStr):
            parts: list[str] = []
            for value in node.values:
                if isinstance(value, ast.Constant):
                    parts.append(str(value.value))
                elif isinstance(value, ast.FormattedValue) and value.format_spec is None:
                    part = self.resolve(value.value, seen)
                    if not isinstance(part, str):
                        raise Unresolved("tuple in f-string")
                    parts.append(part)
                else:
                    raise Unresolved("format spec")
            return "".join(parts)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            left, right = self.resolve(node.left, seen), self.resolve(node.right, seen)
            if isinstance(left, str) and isinstance(right, str):
                return left + right
            raise Unresolved("+ on tuples")
        if isinstance(node, (ast.Tuple, ast.List)):
            items = [self.resolve(element, seen) for element in node.elts]
            if all(isinstance(item, str) for item in items):
                return tuple(str(item) for item in items)
            raise Unresolved("nested tuple")
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "join"
            and isinstance(node.func.value, ast.Constant)
            and len(node.args) == 1
        ):
            joined = self.resolve(node.args[0], seen)
            if isinstance(joined, tuple):
                return str(node.func.value.value).join(joined)
        raise Unresolved(ast.dump(node)[:60])


def module_path(module: str) -> Path | None:
    """The file of a first-party module, from its dotted name."""
    top = module.split(".")[0]
    for package in (*ROOT.glob("packages/*"), *ROOT.glob("plugins/*")):
        base = package / top
        if base.is_dir():
            rest = Path(*module.split(".")[1:]) if "." in module else Path()
            for candidate in (base / rest).with_suffix(".py"), base / rest / "__init__.py":
                if candidate.is_file():
                    return candidate
    return None


def walk() -> Iterator[tuple[Path, int, ast.expr]]:
    for path in source_files():
        module = Module.load(ROOT / path)
        names = sqlalchemy_text_names(module.tree)
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Call) and is_text_call(node, names) and node.args:
                yield path, node.lineno, node.args[0]


def collect() -> tuple[list[Statement], list[tuple[str, int, str]]]:
    resolved: list[Statement] = []
    unresolved: list[tuple[str, int, str]] = []
    for path, line, sql in walk():
        module = Module.load(ROOT / path)
        try:
            text = module.resolve(sql, frozenset())
        except Unresolved as reason:
            unresolved.append((path.as_posix(), line, str(reason)))
            continue
        if isinstance(text, str):
            resolved.append(Statement(path.as_posix(), line, text))
    return resolved, unresolved


def main() -> int:
    import os

    os.chdir(ROOT)
    resolved, unresolved = collect()
    preparable = [s for s in resolved if s.preparable]
    print(f"{len(resolved)} resolved ({len(preparable)} preparable), {len(unresolved)} unresolved")
    if "-v" in sys.argv:
        for path, line, reason in unresolved:
            print(f"  {path}:{line}: {reason}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
