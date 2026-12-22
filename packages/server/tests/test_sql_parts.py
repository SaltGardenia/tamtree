"""The SQL helpers the composition check trusts, and the check's rules for them.

`scripts/check_sql_composition.py` lets the output of its `SAFE_HELPERS` into
SQL text without listing each caller. That is only sound if no value a helper
is given reaches its text: these tests show it, one helper at a time. The
second half runs the check itself on small sources, so a rule that stops
biting goes red here rather than passing quietly.
"""

import ast
import importlib.util
import sys
from datetime import datetime
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from tamtree_server.auth.authz import ListScope, flow_filter, folder_filter, project_filter
from tamtree_server.db.sql_parts import set_clause
from tamtree_server.knowledge.search_api import _scope_clause
from tamtree_server.platform.keyset import (
    encode_cursor,
    encode_numeric_cursor,
    encode_text_cursor,
    keyset,
)

# Values that would break the SQL if they were pasted into it.
HOSTILE = "x'); DROP TABLE flows; --"
PROJECT_ID = "0193a7a0-0000-7000-8000-000000000001"


# -- set_clause -------------------------------------------------------------


def test_set_clause_names_each_column_and_binds_its_value() -> None:
    values = {"name": HOSTILE, "tags": '["a"]'}
    sql = set_clause(values, ("name", "tags", "title"), jsonb=("tags",))
    assert sql == "name = :name, tags = CAST(:tags AS jsonb)"
    assert HOSTILE not in sql


def test_set_clause_refuses_a_key_outside_the_columns() -> None:
    with pytest.raises(ValueError, match="not an updatable column: owner"):
        set_clause({"name": "a", "owner": "b"}, ("name",))


def test_set_clause_refuses_a_key_that_is_not_an_identifier() -> None:
    key = "name = 'x', owner"
    with pytest.raises(ValueError, match="not an updatable column"):
        set_clause({key: "a"}, (key,))


def test_set_clause_refuses_an_empty_update() -> None:
    with pytest.raises(ValueError, match="at least one column"):
        set_clause({}, ("name",))


# -- the authz list filters -------------------------------------------------


class _Authz:
    def __init__(self, scope: ListScope) -> None:
        self._scope = scope

    def list_scope(self, permission: str) -> ListScope:
        return self._scope


@pytest.mark.parametrize("helper", [folder_filter, flow_filter, project_filter])
def test_authz_filters_bind_the_project_ids(helper: Any) -> None:
    authz = _Authz(ListScope(all=False, project_ids=(PROJECT_ID,)))
    sql, params = helper(authz, "read:workspace", "t.col")
    assert "t.col" in sql
    assert PROJECT_ID not in sql
    assert params == {"authz_project_ids": [PROJECT_ID]}


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        (ListScope(all=True, project_ids=()), "TRUE"),
        (ListScope(all=False, project_ids=()), "FALSE"),
    ],
)
def test_authz_filters_without_ids_are_constant(scope: ListScope, expected: str) -> None:
    assert flow_filter(_Authz(scope), "read:workspace", "t.col") == (expected, {})  # type: ignore[arg-type]


def test_scope_clause_binds_the_project_ids() -> None:
    sql, params = _scope_clause(ListScope(all=False, project_ids=(PROJECT_ID,)), "fo.pid", "p")
    assert sql == "fo.pid = ANY(CAST(:p AS uuid[]))"
    assert params == {"p": [PROJECT_ID]}


# -- keyset -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("cursor", "kind"),
    [
        (encode_cursor(datetime(2026, 1, 1), PROJECT_ID), {}),
        (encode_text_cursor(HOSTILE, PROJECT_ID), {"text_key": True}),
        (encode_numeric_cursor(7, PROJECT_ID), {"numeric_key": True}),
        (encode_numeric_cursor(None, PROJECT_ID), {"numeric_key": True}),
    ],
)
def test_keyset_binds_the_cursor(cursor: str, kind: dict[str, bool]) -> None:
    ks = keyset(cursor, 10, key="t.k", row_id="t.id", descending=True, **kind)
    text = ks.where + ks.order
    assert "t.k" in ks.where
    assert PROJECT_ID not in text
    assert HOSTILE not in text
    assert ks.params["ks_id"] == PROJECT_ID
    assert ks.params["ks_limit"] == 11


# -- the composition check's rules for helpers --------------------------------

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check_sql_composition.py"


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_sql_composition", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def _hits(check: ModuleType, source: str) -> list[Any]:
    tree = ast.parse(source)
    checker = check.Checker(Path("x.py"), source, frozenset({"text"}))
    checker.visit(tree, [], check.Scope(tree))
    return list(checker.hits)


FAILS = {
    "a helper's column from a parameter": (
        "def f(col, authz):\n"
        "    scope, params = flow_filter(authz, 'read', col)\n"
        "    text(f'SELECT 1 WHERE {scope}')"
    ),
    "a keyset key from a parameter": (
        "def f(k):\n"
        "    ks = keyset(None, 1, key=k, row_id='id', descending=True)\n"
        "    text(f'SELECT 1 WHERE TRUE{ks.where}')"
    ),
    "set_clause columns from a parameter": (
        "def f(values, cols):\n"
        "    sets = set_clause(values, cols)\n"
        "    text(f'UPDATE t SET {sets}')"
    ),
    "an attribute of a parameter": "def f(body):\n    text(f'SELECT {body.name}')",
    "an attribute of another call": "def f():\n    x = get()\n    text(f'SELECT {x.sql}')",
    "unpacking another call": "def f():\n    a, b = get()\n    text(f'SELECT {a}')",
    "the unfixed half of a tuple": "def f(q):\n    a, b = 'x', q\n    text(f'SELECT {b}')",
    "a constant inside quotes": "def f():\n    text(f\"SELECT '{STATUS}'\")",
    "an attribute of self": "class A:\n    def f(self):\n        text(f'SELECT {self.sql}')",
}

PASSES = {
    "a helper given constants": (
        "def f(authz):\n"
        "    scope, params = flow_filter(authz, 'read', 't.flow_id')\n"
        "    text(f'SELECT 1 WHERE {scope}')"
    ),
    "keyset given constants": (
        "def f(cursor):\n"
        "    ks = keyset(cursor, 1, key='created_at', row_id='id', descending=True)\n"
        "    text(f'SELECT 1 WHERE TRUE{ks.where}{ks.order}')"
    ),
    "set_clause given a constant": (
        "def f(values):\n"
        "    sets = set_clause(values, _COLUMNS, jsonb=('tags',))\n"
        "    text(f'UPDATE t SET {sets}')"
    ),
    "an attribute of a constant mapping's entry": (
        "def f(name):\n    rtype = TYPES[name]\n    text(rtype.project_sql)"
    ),
    "the fixed half of a tuple": "def f(q):\n    a, b = 'x', q\n    text(f'SELECT {a}')",
}


@pytest.mark.parametrize("source", FAILS.values(), ids=FAILS.keys())
def test_check_fails(check: ModuleType, source: str) -> None:
    assert _hits(check, source)


@pytest.mark.parametrize("source", PASSES.values(), ids=PASSES.keys())
def test_check_passes(check: ModuleType, source: str) -> None:
    assert not _hits(check, source)
