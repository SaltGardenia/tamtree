"""SQL composition check: values are bound, never pasted into SQL text.

Every `text(...)` call in non-test source is read with `ast` (nothing is
imported). Its SQL may be a string literal, or a string built from parts that
are fixed when the code is written:

- an UPPER_CASE name (`_SELECT`, `_COLUMNS`, `self._TABLE`), a module constant;
- `", ".join(<UPPER_CASE name>)`;
- a call to one of `SAFE_HELPERS`, which build SQL text from fixed parts;
- a local variable whose every assignment in the function is one of the above.

Anything else put into the SQL (a parameter, a request value, a variable built
at run time) is a hit, because nothing here can prove it is not user input.
So is any part put inside a SQL string literal (`'{STATUS}'`), constant or not:
it is a value, and values are always bound, so only identifiers are ever put in.
Bind it as a parameter instead (`:name` plus `.bindparams()` or the execute
parameters). Where the value really is an identifier chosen by the code, the
function can be listed in `scripts/sql_composition_allow.txt` as
`path:function  reason`, with a one-line reason a reviewer can check.

The allow-list only shrinks: an entry that no longer matches a hit fails the
check, so it cannot go stale.

Landed migrations (`migrations/versions/`) are not scanned: they never change,
and their SQL runs once, from fixed text, at upgrade time.

Run from the repository root: `python3 scripts/check_sql_composition.py`.
`--list` prints every hit in allow-list form, to seed or audit the file.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

ROOTS = (Path("packages"), Path("plugins"))
ALLOW_FILE = Path("scripts/sql_composition_allow.txt")

# Functions that return SQL text built only from fixed parts. A call to one of
# these may be put into SQL. Add a helper here only with a test that shows it
# never puts a value into the text.
SAFE_HELPERS: frozenset[str] = frozenset()

# Modules that name `sqlalchemy` under another name in `<alias>.text(...)`.
SQLALCHEMY_ALIASES = frozenset({"sa", "sqlalchemy"})


def is_test_path(path: Path) -> bool:
    return "tests" in path.parts or path.name.startswith("test_") or path.name == "conftest.py"


def is_landed_migration(path: Path) -> bool:
    parts = path.parts
    return any(
        parts[i] == "migrations" and parts[i + 1] == "versions" for i in range(len(parts) - 1)
    )


def source_files() -> Iterator[Path]:
    for root in ROOTS:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*.py")):
            if any(part in {"node_modules", ".venv"} for part in path.parts):
                continue
            if is_test_path(path) or is_landed_migration(path):
                continue
            yield path


def is_constant_name(name: str) -> bool:
    bare = name.lstrip("_")
    return bool(bare) and bare.upper() == bare and any(c.isalpha() for c in bare)


def sqlalchemy_text_names(tree: ast.Module) -> frozenset[str]:
    """Local names bound to `sqlalchemy.text` by a `from sqlalchemy... import text`."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("sqlalchemy"):
            for alias in node.names:
                if alias.name == "text":
                    names.add(alias.asname or alias.name)
    return frozenset(names)


def is_text_call(node: ast.Call, text_names: frozenset[str]) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in text_names
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "text"
        and isinstance(func.value, ast.Name)
        and func.value.id in SQLALCHEMY_ALIASES
    )


def call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def quoted(values: list[ast.expr], index: int) -> bool:
    """Whether the part at `index` sits inside a SQL string literal: `'{X}'`."""
    before = values[index - 1] if index > 0 else None
    after = values[index + 1] if index + 1 < len(values) else None
    return (
        isinstance(before, ast.Constant)
        and isinstance(before.value, str)
        and before.value.endswith("'")
        and isinstance(after, ast.Constant)
        and isinstance(after.value, str)
        and after.value.startswith("'")
    )


@dataclass
class Hit:
    path: Path
    function: str
    line: int
    snippet: str

    @property
    def key(self) -> str:
        return f"{self.path.as_posix()}:{self.function}"


class Scope:
    """Assignments to each local name in one function (or the module)."""

    MUTATORS = frozenset({"append", "extend", "insert"})

    def __init__(self, body: ast.AST) -> None:
        self.assigned: dict[str, list[ast.expr]] = {}
        for node in walk_own(body):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        self.assigned.setdefault(target.id, []).append(node.value)
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                if isinstance(node.target, ast.Name):
                    self.assigned.setdefault(node.target.id, []).append(node.value)
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                self.assigned.setdefault(node.target.id, []).append(node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor)) and isinstance(node.target, ast.Name):
                # `for name in X`: name is fixed exactly when X's items are.
                self.assigned.setdefault(node.target.id, []).append(
                    ast.Subscript(value=node.iter, slice=ast.Constant(0), ctx=ast.Load())
                )
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.attr in self.MUTATORS
                and node.args
            ):
                # `parts.append(x)` puts x into whatever `parts` is joined into.
                added = node.args[-1]
                if node.func.attr == "extend":
                    self.assigned.setdefault(node.func.value.id, []).append(added)
                else:
                    self.assigned.setdefault(node.func.value.id, []).append(
                        ast.List(elts=[added], ctx=ast.Load())
                    )


def walk_own(node: ast.AST) -> Iterator[ast.AST]:
    """Walk a function's body without entering nested functions or classes."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        child = stack.pop()
        yield child
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        stack.extend(ast.iter_child_nodes(child))


class Checker:
    def __init__(self, path: Path, source: str, text_names: frozenset[str]) -> None:
        self.path = path
        self.source = source
        self.text_names = text_names
        self.hits: list[Hit] = []

    def snippet(self, node: ast.AST) -> str:
        text = ast.get_source_segment(self.source, node) or ast.dump(node)
        text = " ".join(text.split())
        return text if len(text) <= 70 else text[:67] + "..."

    # A part put into the SQL text: must be fixed when the code is written.
    def fixed_part(self, node: ast.expr, scope: Scope, seen: frozenset[str]) -> ast.expr | None:
        """Return the offending node, or None when the part is fixed."""
        if isinstance(node, ast.Constant):
            return None
        if isinstance(node, ast.Name):
            if is_constant_name(node.id):
                return None
            return self.local_sql(node, scope, seen)
        if isinstance(node, ast.Attribute) and is_constant_name(node.attr):
            return None
        if isinstance(node, ast.Subscript) and (
            self.is_constant_ref(node.value)
            or (
                isinstance(node.value, (ast.List, ast.Tuple))
                and self.fixed_part(node.value, scope, seen) is None
            )
        ):
            # A lookup in a constant mapping yields one of the code's own values.
            return None
        if isinstance(node, ast.Call):
            name = call_name(node)
            if name in SAFE_HELPERS:
                return None
            if isinstance(node.func, ast.Name) and name == "int":
                return None  # an int cannot carry SQL
            if name == "format":
                return self.sql_text(node, scope, seen)
            if (
                name == "join"
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Constant)
                and len(node.args) == 1
                and not node.keywords
            ):
                return self.fixed_part(node.args[0], scope, seen)
            return node
        if isinstance(node, (ast.List, ast.Tuple)):
            for element in node.elts:
                bad = self.fixed_part(element, scope, seen)
                if bad is not None:
                    return bad
            return None
        if isinstance(node, (ast.JoinedStr, ast.BinOp, ast.IfExp)):
            return self.sql_text(node, scope, seen)
        return node

    @staticmethod
    def is_constant_ref(node: ast.expr) -> bool:
        if isinstance(node, ast.Name):
            return is_constant_name(node.id)
        return isinstance(node, ast.Attribute) and is_constant_name(node.attr)

    def local_sql(self, node: ast.Name, scope: Scope, seen: frozenset[str]) -> ast.expr | None:
        if node.id in seen:
            return None
        values = scope.assigned.get(node.id)
        if not values:
            return node  # a parameter or a name from elsewhere
        for value in values:
            bad = self.fixed_part(value, scope, seen | {node.id})
            if bad is not None:
                return bad
        return None

    # The SQL text itself: a literal, or a composition of fixed parts.
    def sql_text(self, node: ast.expr, scope: Scope, seen: frozenset[str]) -> ast.expr | None:
        if isinstance(node, ast.Constant):
            return None
        if isinstance(node, ast.JoinedStr):
            for index, value in enumerate(node.values):
                if isinstance(value, ast.FormattedValue):
                    if quoted(node.values, index):
                        return value.value  # a value, even a constant one: bind it
                    bad = self.fixed_part(value.value, scope, seen)
                    if bad is not None:
                        return bad
            return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.sql_text(node.left, scope, seen) or self.sql_text(node.right, scope, seen)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod):
            return self.sql_text(node.left, scope, seen) or self.fixed_part(node.right, scope, seen)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "format"
        ):
            bad = self.sql_text(node.func.value, scope, seen)
            if bad is not None:
                return bad
            for arg in [*node.args, *(k.value for k in node.keywords)]:
                bad = self.fixed_part(arg, scope, seen)
                if bad is not None:
                    return bad
            return None
        if isinstance(node, ast.IfExp):
            return self.sql_text(node.body, scope, seen) or self.sql_text(node.orelse, scope, seen)
        if isinstance(node, (ast.Name, ast.Attribute, ast.Call, ast.List, ast.Tuple)):
            return self.fixed_part(node, scope, seen)
        return node

    def visit(self, node: ast.AST, qualname: list[str], scope: Scope) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.visit(child, [*qualname, child.name], Scope(child))
                continue
            if isinstance(child, ast.ClassDef):
                self.visit(child, [*qualname, child.name], scope)
                continue
            if isinstance(child, ast.Call) and is_text_call(child, self.text_names):
                sql = child.args[0] if child.args else None
                if sql is None:
                    for keyword in child.keywords:
                        if keyword.arg == "text":
                            sql = keyword.value
                if sql is not None:
                    bad = self.sql_text(sql, scope, frozenset())
                    if bad is not None:
                        self.hits.append(
                            Hit(
                                path=self.path,
                                function=".".join(qualname) or "<module>",
                                line=child.lineno,
                                snippet=self.snippet(bad),
                            )
                        )
            self.visit(child, qualname, scope)


def find_hits() -> list[Hit]:
    hits: list[Hit] = []
    for path in source_files():
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        checker = Checker(path, source, sqlalchemy_text_names(tree))
        checker.visit(tree, [], Scope(tree))
        hits.extend(checker.hits)
    return hits


def read_allow_list() -> dict[str, str]:
    entries: dict[str, str] = {}
    if not ALLOW_FILE.exists():
        return entries
    for raw in ALLOW_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, reason = line.partition(" ")
        entries[key] = reason.strip()
    return entries


def main(argv: list[str]) -> int:
    hits = find_hits()
    if "--list" in argv:
        for key in sorted({hit.key for hit in hits}):
            print(key)
        return 0

    allowed = read_allow_list()
    errors: list[str] = []
    for key, reason in sorted(allowed.items()):
        if not reason:
            errors.append(f"{ALLOW_FILE}: {key} has no reason")
    seen_keys = {hit.key for hit in hits}
    for hit in hits:
        if hit.key not in allowed:
            errors.append(f"{hit.path}:{hit.line} in {hit.function}: puts {hit.snippet} into SQL")
    for key in sorted(set(allowed) - seen_keys):
        errors.append(f"{ALLOW_FILE}: stale entry {key} matches nothing, remove it")

    if errors:
        print(
            "SQL composition check failed: a value that is not fixed in code is put into SQL text."
        )
        for error in errors:
            print(f"  {error}")
        print(
            "Bind the value as a parameter (`:name`). If it is an identifier chosen by the code, "
            f"use an UPPER_CASE constant, or list the function in {ALLOW_FILE} with a reason. "
            "A part inside quotes ('{X}') is a value even when X is a constant: bind it."
        )
        return 1
    print(f"SQL composition check passed ({len(hits)} allow-listed hits).")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
