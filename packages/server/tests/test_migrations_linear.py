"""The packaged migration history is one unbranched chain, and stays that way.

Two branches that each add "the next" migration merge clean — the files have
different names — and the damage only shows up later: a duplicate revision id
makes the whole chain unloadable for everyone, and a second head makes
`alembic upgrade head` error while the boot preflight deliberately
warns-and-skips. Neither is caught by review, because neither diff looks wrong
on its own.

This module is the gate that catches it before the merge: CI already runs
pytest for this package, so a forked history goes red on the PR that forked it.
Nothing here needs a database.
"""

import re
from pathlib import Path

import pytest
import tamtree_server
from alembic.config import Config
from alembic.script import ScriptDirectory
from tamtree_server.cli import db as cli_db
from tamtree_server.cli import main
from tamtree_server.db._heads import HEADS
from tamtree_server.db.preflight import packaged_heads

MIGRATIONS_DIR = Path(tamtree_server.__file__).parent / "migrations"

_REVISION_TEMPLATE = """\
revision = "{revision}"
down_revision = {down_revision}
branch_labels = None
depends_on = None


def upgrade() -> None: ...


def downgrade() -> None: ...
"""


def _script_dir(path: Path) -> ScriptDirectory:
    config = Config()
    config.set_main_option("script_location", str(path))
    return ScriptDirectory.from_config(config)


def _write_revision(versions: Path, revision: str, down_revision: str | None) -> None:
    """One minimal migration file. `ScriptDirectory` reads only `versions/`, so
    a fixture tree needs no `env.py` or `script.py.mako` beside it."""
    versions.mkdir(parents=True, exist_ok=True)
    parent = "None" if down_revision is None else f'"{down_revision}"'
    (versions / f"{revision}_x.py").write_text(
        _REVISION_TEMPLATE.format(revision=revision, down_revision=parent)
    )


@pytest.fixture
def two_heads(tmp_path: Path) -> Path:
    """A history where two migrations hang off the same parent — what two
    branches produce when each adds "the next" migration."""
    versions = tmp_path / "versions"
    _write_revision(versions, "20990101000000", None)
    _write_revision(versions, "20990101000001", "20990101000000")
    _write_revision(versions, "20990101000002", "20990101000000")
    return tmp_path


# -- the packaged chain -------------------------------------------------------


def test_the_packaged_migrations_have_exactly_one_head() -> None:
    heads = _script_dir(MIGRATIONS_DIR).get_heads()
    assert len(heads) == 1, (
        f"the migration history has forked into {len(heads)} heads ({', '.join(sorted(heads))}). "
        "Re-point the newer branch's `down_revision` at the head already on main; "
        "never resolve this with `alembic merge` — the schema preflight assumes one chain."
    )


def test_the_packaged_migrations_are_a_single_unbranched_chain() -> None:
    """Walking head → root must visit every file exactly once.

    Stronger than the head count: an orphaned migration, or a fork that happens
    to rejoin, can leave one head while still not being the chain the preflight
    and `upgrade head` assume.
    """
    scripts = _script_dir(MIGRATIONS_DIR)
    on_disk = {path.stem for path in (MIGRATIONS_DIR / "versions").glob("*.py")}

    walked: list[str] = []
    revision: str | None = scripts.get_heads()[0]
    while revision is not None:
        script = scripts.get_revision(revision)
        walked.append(script.revision)
        parent = script.down_revision
        # A non-str parent is a merge point (alembic hands back a sequence).
        assert parent is None or isinstance(parent, str), (
            f"{script.revision} has multiple parents — history must stay linear "
            "(no `alembic merge`)"
        )
        revision = parent

    assert len(walked) == len(set(walked)), "the walk revisited a revision"
    assert len(walked) == len(on_disk), (
        f"the chain from the head visits {len(walked)} revisions but {len(on_disk)} migration "
        f"files exist — one is orphaned or on a fork: {sorted(on_disk - set(walked))}"
    )


# -- packaged_heads: the read that tells the two faults apart -----------------


def test_packaged_heads_reads_the_real_chain() -> None:
    assert packaged_heads(MIGRATIONS_DIR) == tuple(_script_dir(MIGRATIONS_DIR).get_heads())
    assert len(packaged_heads(MIGRATIONS_DIR) or ()) == 1


def test_packaged_heads_reports_every_head_of_a_forked_history(two_heads: Path) -> None:
    heads = packaged_heads(two_heads)
    assert heads is not None
    assert sorted(heads) == ["20990101000001", "20990101000002"]


def test_packaged_heads_is_none_when_the_scripts_cannot_be_read(tmp_path: Path) -> None:
    """Unreadable is not "no heads" — the caller must not conclude anything."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "broken.py").write_text("this is not valid python(\n")

    assert packaged_heads(tmp_path) is None
    assert packaged_heads(Path("/nonexistent/migrations")) is None


def test_duplicate_revision_ids_surface_as_a_repeated_head(tmp_path: Path) -> None:
    """Alembic only *warns* about a duplicate id and hands back the same head
    once per file. The CLI leans on that shape to name the right fault, so pin
    it — if a future alembic raises instead, `packaged_heads` returns None and
    the message below silently stops being reachable."""
    versions = tmp_path / "versions"
    _write_revision(versions, "0084", None)
    _write_revision(versions, "0085", "0084")
    (versions / "0085_again.py").write_text(
        _REVISION_TEMPLATE.format(revision="0085", down_revision='"0084"')
    )

    assert packaged_heads(tmp_path) == ("0085", "0085")


# -- the CLI gate -------------------------------------------------------------


def test_db_upgrade_refuses_a_forked_history_without_touching_a_database(
    two_heads: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No TAMTREE_DATABASE_URL is set: the check must run before `Settings()`,
    so the failure is the fork rather than a confusing config error."""
    monkeypatch.delenv("TAMTREE_DATABASE_URL", raising=False)
    monkeypatch.setattr(cli_db, "MIGRATIONS_DIR", two_heads)

    assert main(["db", "upgrade"]) == 1

    stderr = capsys.readouterr().err
    assert "2 migration heads" in stderr
    assert "20990101000001" in stderr
    assert "20990101000002" in stderr
    assert "down_revision" in stderr


def test_db_upgrade_names_a_duplicate_id_as_such(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A duplicate id also yields >1 head, but re-pointing a `down_revision`
    would not fix it — the advice has to differ."""
    versions = tmp_path / "versions"
    _write_revision(versions, "0084", None)
    _write_revision(versions, "0085", "0084")
    (versions / "0085_again.py").write_text(
        _REVISION_TEMPLATE.format(revision="0085", down_revision='"0084"')
    )
    monkeypatch.delenv("TAMTREE_DATABASE_URL", raising=False)
    monkeypatch.setattr(cli_db, "MIGRATIONS_DIR", tmp_path)

    assert main(["db", "upgrade"]) == 1

    stderr = capsys.readouterr().err
    assert "duplicate migration revision id(s): 0085" in stderr
    assert "make migration" in stderr


# -- The generated heads the boot preflight reads -------------------------


def test_migration_heads_are_current() -> None:
    """`db/_heads.py` must name exactly the heads the scripts declare. If this
    fails, run `make migration-heads` and commit the result."""
    assert tuple(sorted(_script_dir(MIGRATIONS_DIR).get_heads())) == HEADS


# -- Release-safety lint ----------------------
#
# Two rules for every migration written after this gate landed (older ones
# are history: they have already run everywhere, and 118 of 160 would fail).
#
# 1. The two-release rule. A release's migration must work with the previous
#    release's code still running, because old pods finish their work during a
#    rollout and `helm rollback` returns old code to the new schema. So a
#    release may add; the release after may remove. A statement that drops,
#    renames, retypes or tightens something says on a `# two-release:` line why
#    the previous release no longer reads it (or why it is safe anyway).
# 2. An index on a hot table is built `CONCURRENTLY` (inside
#    `op.get_context().autocommit_block()`), so a release does not block every
#    run start for as long as the build takes.

#: The newest migration when the gate landed; everything after it is linted.
LINT_AFTER = 1795300000

HOT_TABLES = (
    "runs",
    "run_steps",
    "run_events",
    "usage_ledger",
    "conversations",
    "conversation_messages",
    "kb_documents",
    "audit_log",
    "flows",
    "search_documents",
)
_BREAKING = re.compile(
    r"DROP\s+COLUMN|RENAME\s+COLUMN|RENAME\s+TO|DROP\s+TABLE|ALTER\s+COLUMN\s+\S+\s+(SET\s+DATA\s+)?TYPE|SET\s+NOT\s+NULL",
    re.IGNORECASE,
)
_HOT_INDEX = re.compile(
    r"CREATE\s+(UNIQUE\s+)?INDEX\s+(?!CONCURRENTLY)(IF\s+NOT\s+EXISTS\s+)?\S*\s+ON\s+(ONLY\s+)?("
    + "|".join(HOT_TABLES)
    + r")\b",
    re.IGNORECASE,
)


def release_safety_problems(path: Path) -> list[str]:
    """What the rules find in one migration file's `upgrade()`."""
    source = path.read_text()
    upgrade = source.split("def downgrade", 1)[0]
    problems: list[str] = []
    if _BREAKING.search(upgrade) and "# two-release:" not in upgrade:
        problems.append(
            f"{path.name}: drops, renames, retypes or tightens without a '# two-release:' line"
        )
    for match in _HOT_INDEX.finditer(upgrade):
        problems.append(f"{path.name}: index on {match.group(4)} is not CONCURRENTLY")
    return problems


def _revision_number(path: Path) -> int | None:
    head = path.name.split("_", 1)[0]
    return int(head) if head.isdigit() else None


def test_new_migrations_follow_the_release_safety_rules() -> None:
    problems = [
        problem
        for path in sorted((MIGRATIONS_DIR / "versions").glob("*.py"))
        if (number := _revision_number(path)) is not None and number > LINT_AFTER
        for problem in release_safety_problems(path)
    ]
    assert not problems, "\n".join(problems)


def _migration(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "1799000000_x.py"
    path.write_text(f"def upgrade() -> None:\n{body}\n\n\ndef downgrade() -> None:\n    pass\n")
    return path


def test_the_lint_catches_a_drop_without_a_reason(tmp_path: Path) -> None:
    flagged = _migration(tmp_path, '    op.execute("ALTER TABLE flows DROP COLUMN legacy")')
    assert release_safety_problems(flagged)
    explained = _migration(
        tmp_path,
        "    # two-release: 1.4 stopped reading legacy; this is 1.5.\n"
        '    op.execute("ALTER TABLE flows DROP COLUMN legacy")',
    )
    assert release_safety_problems(explained) == []


def test_the_lint_catches_a_blocking_index_on_a_hot_table(tmp_path: Path) -> None:
    blocking = _migration(tmp_path, '    op.execute("CREATE INDEX runs_x ON runs (flow_id)")')
    assert release_safety_problems(blocking) == [
        "1799000000_x.py: index on runs is not CONCURRENTLY"
    ]
    concurrent = _migration(
        tmp_path, '    op.execute("CREATE INDEX CONCURRENTLY runs_x ON runs (flow_id)")'
    )
    assert release_safety_problems(concurrent) == []
    cold = _migration(tmp_path, '    op.execute("CREATE INDEX t_x ON tags (name)")')
    assert release_safety_problems(cold) == []


def test_a_downgrade_may_drop_freely(tmp_path: Path) -> None:
    path = tmp_path / "1799000000_x.py"
    path.write_text(
        "def upgrade() -> None:\n    pass\n\n\n"
        'def downgrade() -> None:\n    op.execute("DROP TABLE things")\n'
    )
    assert release_safety_problems(path) == []


def test_the_lock_timeout_setting_cannot_carry_sql() -> None:
    from pydantic import ValidationError
    from tamtree_server.platform.settings import Settings

    assert Settings.model_validate({"TAMTREE_MIGRATION_LOCK_TIMEOUT": "1min"})
    with pytest.raises(ValidationError):
        Settings.model_validate({"TAMTREE_MIGRATION_LOCK_TIMEOUT": "10s'; DROP TABLE runs; --"})
