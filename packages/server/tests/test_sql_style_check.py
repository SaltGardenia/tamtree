"""`scripts/check_sql_style.py` on small sources: each rule bites, and the
style the code base writes passes, so a rule that stops biting goes red here."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "check_sql_style.py"


@pytest.fixture(scope="module")
def check() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_sql_style", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def _rules(check: ModuleType, source: str) -> list[str]:
    return [hit.rule for hit in check.check_source(Path("x.py"), source)]


def test_the_house_style_passes(check: ModuleType) -> None:
    source = (
        "from sqlalchemy import text\n"
        "_APP_COLUMNS = 'id, name, \"limit\", created_at'\n"
        "_APP_SELECT = (\n"
        "    f'SELECT {_APP_COLUMNS}'\n"
        "    ' FROM apps a'\n"
        "    \" WHERE a.workspace_id = CAST(:ws AS uuid) AND a.note <> 'select from'\"\n"
        ")\n"
        "q = text(f'{_APP_SELECT} ORDER BY a.id LIMIT :limit')\n"
        "r = text('UPDATE apps SET meta = CAST(:meta AS jsonb), n = t.limit::int')\n"
    )
    assert _rules(check, source) == []


def test_a_colon_cast_on_a_bind_is_a_hit(check: ModuleType) -> None:
    source = "from sqlalchemy import text\nq = text('SELECT * FROM apps WHERE id = :id::uuid')\n"
    assert _rules(check, source) == ["cast"]


def test_triple_quoted_sql_is_a_hit_in_text_and_in_a_constant(check: ModuleType) -> None:
    source = (
        "from sqlalchemy import text\n"
        'q = text("""\n    SELECT id\n    FROM apps\n""")\n'
        '_PRUNE_SQL = """\nDELETE FROM apps\n"""\n'
    )
    assert _rules(check, source) == ["triple-quoted", "triple-quoted"]


def test_a_lower_case_keyword_is_a_hit(check: ModuleType) -> None:
    source = "from sqlalchemy import text\nq = text('SELECT id from apps')\n"
    assert _rules(check, source) == ["keyword case"]


def test_a_bare_constant_name_is_a_hit(check: ModuleType) -> None:
    source = "_SELECT = 'SELECT id FROM apps'\nclass Store:\n    COLUMNS = 'id, name'\n"
    assert _rules(check, source) == ["constant name", "constant name"]
