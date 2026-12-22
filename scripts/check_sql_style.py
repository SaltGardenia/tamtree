"""SQL style check: one way to write SQL in Python source.

The rules are in CONTRIBUTING.md ("Writing SQL"). This script enforces the ones
the source alone can show, for the SQL given to `text(...)` and for module or
class constants that hold SQL (an UPPER_CASE name ending in `_SQL`, `_SELECT`,
`_COLUMNS` or `_QUERY`):

- **cast**: a bound value is cast with `CAST(:x AS type)`, never `:x::type`.
  SQLAlchemy does not see `:x` as a parameter when `::` follows it.
- **triple-quoted**: multi-line SQL is adjacent string literals, one clause per
  line, each after the first starting with a space; never a triple-quoted string.
- **keyword case**: SQL keywords are upper case (`SELECT`, `FROM`, `WHERE`, ...).
  Quoted literals, quoted identifiers and `:binds` are skipped.
- **constant name**: a SQL constant names its table: `_APP_SELECT`,
  `_RUN_COLUMNS`, never a bare `_SELECT` or `_COLUMNS`.

Same files as `check_sql_composition.py`: non-test source under `packages/`
and `plugins/`, landed migrations excluded. No allow-list: fix the hit.

Run from the repository root: `python3 scripts/check_sql_style.py`.
"""

from __future__ import annotations

import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_sql_composition import (
    is_constant_name,
    is_text_call,
    source_files,
    sqlalchemy_text_names,
)

SQL_CONSTANT = re.compile(r"_(SQL|SELECT|COLUMNS|QUERY)$")
BARE_CONSTANT = frozenset({"SQL", "SELECT", "COLUMNS", "QUERY"})
TRIPLE_QUOTED = re.compile(r"^[rRbBuUfF]*(\"\"\"|''')")
COLON_CAST = re.compile(r"(?<![:\w]):\w+::")
KEYWORDS = re.compile(
    r"\b(select|from|where|insert\s+into|update|delete\s+from|join|order\s+by|group\s+by"
    r"|having|returning|on\s+conflict|limit|offset|values)\b"
)
# Removed before looking for lower-case keywords: values, identifiers, binds.
NOT_KEYWORDS = re.compile(r"'[^']*'|\"[^\"]*\"|:\w+|\.\w+")


@dataclass
class Hit:
    path: Path
    line: int
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.path.as_posix()}:{self.line}: {self.rule}: {self.detail}"


def fragments(node: ast.expr) -> Iterator[str]:
    """The literal text of an SQL expression: string constants and f-string parts."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        yield node.value
    elif isinstance(node, ast.JoinedStr):
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                yield value.value
    elif isinstance(node, ast.BinOp):
        yield from fragments(node.left)
        yield from fragments(node.right)
    elif isinstance(node, ast.IfExp):
        yield from fragments(node.body)
        yield from fragments(node.orelse)


def string_nodes(node: ast.expr) -> Iterator[ast.expr]:
    """The string literals an SQL expression is written with."""
    if isinstance(node, (ast.Constant, ast.JoinedStr)):
        yield node
    elif isinstance(node, ast.BinOp):
        yield from string_nodes(node.left)
        yield from string_nodes(node.right)
    elif isinstance(node, ast.IfExp):
        yield from string_nodes(node.body)
        yield from string_nodes(node.orelse)


class Checker:
    def __init__(self, path: Path, source: str) -> None:
        self.path = path
        self.source = source
        self.hits: list[Hit] = []

    def hit(self, node: ast.AST, rule: str, detail: str) -> None:
        self.hits.append(Hit(self.path, getattr(node, "lineno", 0), rule, detail))

    def check_sql(self, node: ast.expr) -> None:
        for literal in string_nodes(node):
            segment = ast.get_source_segment(self.source, literal) or ""
            if TRIPLE_QUOTED.match(segment):
                self.hit(literal, "triple-quoted", "write adjacent literals, one clause a line")
        for text in fragments(node):
            cast = COLON_CAST.search(text)
            if cast:
                self.hit(node, "cast", f"`{cast.group(0)}`: write CAST(:x AS type)")
            keyword = KEYWORDS.search(NOT_KEYWORDS.sub(" ", text))
            if keyword:
                self.hit(node, "keyword case", f"`{keyword.group(0)}`: SQL keywords are upper case")

    def check_constant(self, target: ast.expr, value: ast.expr) -> None:
        if not isinstance(target, ast.Name) or not is_constant_name(target.id):
            return
        if target.id.lstrip("_") in BARE_CONSTANT:
            self.hit(target, "constant name", f"`{target.id}`: name the table (`_APP_SELECT`)")
        if SQL_CONSTANT.search(target.id) or target.id.lstrip("_") in BARE_CONSTANT:
            self.check_sql(value)

    def visit_body(self, body: list[ast.stmt]) -> None:
        """Constants at module or class level (not inside functions)."""
        for statement in body:
            if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
                self.check_constant(statement.targets[0], statement.value)
            elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
                self.check_constant(statement.target, statement.value)
            elif isinstance(statement, ast.ClassDef):
                self.visit_body(statement.body)

    def run(self, tree: ast.Module) -> list[Hit]:
        self.visit_body(tree.body)
        text_names = sqlalchemy_text_names(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and is_text_call(node, text_names):
                sql = node.args[0] if node.args else None
                for keyword in node.keywords:
                    if keyword.arg == "text":
                        sql = keyword.value
                if sql is not None:
                    self.check_sql(sql)
        return self.hits


def check_source(path: Path, source: str) -> list[Hit]:
    return Checker(path, source).run(ast.parse(source, filename=str(path)))


def main() -> int:
    hits: list[Hit] = []
    for path in source_files():
        hits.extend(check_source(path, path.read_text(encoding="utf-8")))
    for hit in hits:
        print(hit)
    if hits:
        print(f"\n{len(hits)} SQL style hit(s). The rules: CONTRIBUTING.md, 'Writing SQL'.")
        return 1
    print("SQL style: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
