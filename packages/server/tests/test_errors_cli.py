"""`tamtree errors show|list`, the operator's side.

The interesting assertions are not the formatting: they are that a reference
off a tenant's banner resolves to the capture behind it, that a missing one
exits non-zero rather than printing an empty frame, and that the traceback the
tenant never saw is present here — this is the surface where it belongs.
"""

import asyncio
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import ErrorReport
from tamtree_server.cli import main
from tamtree_server.cli.admin import _parse_since
from tamtree_server.runs.error_store import PostgresErrorReporter

TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "agents/resolver.py", line 214, in resolve\n'
    "asyncpg.exceptions.UndefinedColumnError: column at.allow_autonomous does not exist\n"
)


def _report(**overrides: object) -> ErrorReport:
    base: dict[str, object] = {
        "ref": f"ERR-{uuid.uuid4().hex}",
        "code": "platform.schema_drift",
        "category": "platform",
        "workspace_id": str(uuid.uuid4()),
        "run_id": str(uuid.uuid4()),
        "activity": "run_crew_segment",
        "attempt": 1,
        "exception_class": "asyncpg.exceptions.UndefinedColumnError",
        "message": "column at.allow_autonomous does not exist",
        "traceback": TRACEBACK,
        "context": {"chain": ["sqlalchemy.exc.ProgrammingError"]},
    }
    return ErrorReport.model_validate(base | overrides)


async def _cli(argv: list[str]) -> int:
    """`main` owns its event loop (`asyncio.run`), which is right for a command
    line and impossible to call from inside this test's loop — so it runs on a
    thread of its own, exactly as a shell would give it."""
    return await asyncio.to_thread(main, argv)


@pytest.fixture
def owner_env(migrated_db: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """The CLI reads through the owner URL — no runtime role can SELECT this
    table at all, which is the access control."""
    monkeypatch.setenv("TAMTREE_DATABASE_URL", migrated_db)


async def test_show_resolves_a_ref_to_the_capture_behind_it(
    owner_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    report = _report()
    await PostgresErrorReporter(admin_engine).report(report)

    assert await _cli(["errors", "show", report.ref]) == 0
    printed = capsys.readouterr().out
    # The coordinates first — which run, in which workspace…
    assert report.ref in printed
    assert str(report.run_id) in printed
    assert str(report.workspace_id) in printed
    assert "run_crew_segment" in printed
    # …then the things the tenant's banner deliberately withheld.
    assert "platform.schema_drift" in printed
    assert "asyncpg.exceptions.UndefinedColumnError" in printed
    assert "column at.allow_autonomous does not exist" in printed
    assert "Traceback (most recent call last)" in printed
    assert "sqlalchemy.exc.ProgrammingError" in printed  # the chain, from context


async def test_show_of_an_expired_ref_exits_nonzero(
    owner_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    """A ref that resolves to nothing is a real answer — retention swept it —
    but it is not success, or a script cannot tell the two apart."""
    assert await _cli(["errors", "show", "ERR-does-not-exist"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "retention window" in captured.err


async def test_list_triages_by_workspace_category_and_window(
    owner_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    reporter = PostgresErrorReporter(admin_engine)
    workspace = str(uuid.uuid4())
    ours = _report(workspace_id=workspace)
    theirs = _report(
        workspace_id=workspace,
        category="workflow",
        code="workflow.invalid_expression",
        message="the expression {{ nope }} does not resolve",
    )
    for report in (ours, theirs):
        await reporter.report(report)

    assert await _cli(["errors", "list", "--workspace", workspace, "--category", "platform"]) == 0
    printed = capsys.readouterr().out
    assert ours.ref in printed
    assert theirs.ref not in printed
    # One line per report: a list is for spotting the shape of an incident.
    assert len([line for line in printed.splitlines() if line.strip()]) == 1


async def test_list_says_so_when_nothing_matched(
    owner_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    """An empty triage query is a normal outcome — "no platform faults today"
    is the answer an operator hoped for, not an error."""
    await PostgresErrorReporter(admin_engine).report(_report())
    assert await _cli(["errors", "list", "--workspace", str(uuid.uuid4())]) == 0
    assert "no reports matched" in capsys.readouterr().out


async def test_list_scopes_to_one_runs_retry_history(
    owner_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    """The other triage question: everything that happened to *this* run,
    including the attempts that flapped and left no trace anywhere else."""
    reporter = PostgresErrorReporter(admin_engine)
    run_id = str(uuid.uuid4())
    attempts = [
        _report(run_id=run_id, attempt=1, code="transient.database"),
        _report(run_id=run_id, attempt=2, code="transient.database"),
    ]
    for report in attempts:
        await reporter.report(report)
    await reporter.report(_report())  # another run's failure, same window

    assert await _cli(["errors", "list", "--run", run_id]) == 0
    printed = capsys.readouterr().out
    assert all(report.ref in printed for report in attempts)
    assert len([line for line in printed.splitlines() if line.strip()]) == 2


async def test_the_window_bounds_the_query(
    owner_env: None, admin_engine: AsyncEngine, capsys: pytest.CaptureFixture[str]
) -> None:
    reporter = PostgresErrorReporter(admin_engine)
    workspace = str(uuid.uuid4())
    recent, old = _report(workspace_id=workspace), _report(workspace_id=workspace)
    await reporter.report(recent)
    await reporter.report(old)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE error_reports SET created_at = now() - interval '3 days' WHERE ref = :r"),
            {"r": old.ref},
        )

    assert await _cli(["errors", "list", "--workspace", workspace, "--since", "2h"]) == 0
    printed = capsys.readouterr().out
    assert recent.ref in printed
    assert old.ref not in printed


# -- `--since`, parsed before anything connects -------------------------------


def test_a_window_can_be_written_the_way_an_operator_thinks_of_it() -> None:
    now = datetime.now(UTC)
    assert timedelta(minutes=29) < now - _parse_since("30m") < timedelta(minutes=31)
    assert timedelta(hours=1, minutes=59) < now - _parse_since("2h") < timedelta(hours=2, minutes=1)
    assert timedelta(days=6) < now - _parse_since("7d") < timedelta(days=8)
    assert timedelta(days=6) < now - _parse_since("7") < timedelta(days=8)  # bare = days


def test_an_iso_timestamp_without_a_zone_is_read_as_utc() -> None:
    """The alternative is a naive datetime compared against a `timestamptz`,
    which is an error at the driver rather than an off-by-a-timezone."""
    parsed = _parse_since("2026-08-01")
    assert parsed.tzinfo is not None
    assert parsed == datetime(2026, 8, 1, tzinfo=UTC)


def test_an_unparseable_window_is_a_usage_error_not_a_round_trip() -> None:
    with pytest.raises(SystemExit, match="neither a window"):
        _parse_since("last tuesday")
