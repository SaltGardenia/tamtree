"""`error_reports` against a real Postgres.

Four things only a real database can answer: that the worker role can write a
report and *cannot* read one back, that the boundary's classifier recognizes
the actual driver exception types (the SDK tests spoof `__module__` on purpose,
so something has to pin the real strings), that the retention sweep expires
what it should, and that the operator's read resolves a reference to the whole
capture the tenant was spared.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import ErrorReport
from tamtree_kernel.errors import classify
from tamtree_server.runs.error_store import PostgresErrorReporter, PostgresErrorReportReader

pytestmark = pytest.mark.asyncio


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
        "traceback": "Traceback (most recent call last):\n  ...\n",
        "context": {"chain": ["sqlalchemy.exc.ProgrammingError"]},
    }
    return ErrorReport.model_validate(base | overrides)


async def _refs(engine: AsyncEngine) -> list[str]:
    async with engine.begin() as conn:
        rows = (await conn.execute(text("SELECT ref FROM error_reports"))).all()
    return [row.ref for row in rows]


# -- the capture path ---------------------------------------------------------


async def test_a_report_round_trips(admin_engine: AsyncEngine) -> None:
    report = _report()
    await PostgresErrorReporter(admin_engine).report(report)

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT * FROM error_reports WHERE ref = :ref"), {"ref": report.ref}
            )
        ).one()
    assert row.code == "platform.schema_drift"
    assert row.exception_class == "asyncpg.exceptions.UndefinedColumnError"
    assert "allow_autonomous" in row.message
    assert "Traceback" in row.traceback
    assert row.context == {"chain": ["sqlalchemy.exc.ProgrammingError"]}


async def test_a_redelivered_attempt_does_not_crash(admin_engine: AsyncEngine) -> None:
    """At-least-once: the same attempt can be redelivered after its insert
    already committed."""
    reporter = PostgresErrorReporter(admin_engine)
    report = _report()
    await reporter.report(report)
    await reporter.report(report)
    assert (await _refs(admin_engine)).count(report.ref) == 1


async def test_non_uuid_coordinates_do_not_lose_the_report(admin_engine: AsyncEngine) -> None:
    """Coordinates are context, not keys. A payload whose run id is not a uuid
    must still leave a report — dropping the column beats dropping the row."""
    report = _report(run_id="not-a-uuid", workspace_id="also-not")
    await PostgresErrorReporter(admin_engine).report(report)

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT run_id, workspace_id, message FROM error_reports WHERE ref = :ref"),
                {"ref": report.ref},
            )
        ).one()
    assert row.run_id is None
    assert row.workspace_id is None
    assert "allow_autonomous" in row.message


# -- the access rule ---------------------------------------------------


async def test_the_worker_role_can_write_a_report(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The worker holds INSERT and nothing else — it writes the capture, the
    operator reads it."""
    report = _report()
    await PostgresErrorReporter(engine_role_engine).report(report)
    assert report.ref in await _refs(admin_engine)


async def test_the_worker_role_cannot_read_a_traceback_back(
    engine_role_engine: AsyncEngine,
) -> None:
    """The rows hold tenant data (the incident's traceback carried the failing
    SQL's parameters). Capture is write-only; reads are the operator's."""
    from sqlalchemy.exc import ProgrammingError

    with pytest.raises(ProgrammingError) as raised:
        async with engine_role_engine.begin() as conn:
            await conn.execute(text("SELECT traceback FROM error_reports LIMIT 1"))
    assert "permission denied" in str(raised.value).lower()


async def test_the_api_role_has_no_access_at_all(app_engine: AsyncEngine) -> None:
    """`tamtree_app` serves tenant requests, so it must not be able to reach a
    traceback even by accident."""
    from sqlalchemy.exc import ProgrammingError

    with pytest.raises(ProgrammingError):
        async with app_engine.begin() as conn:
            await conn.execute(text("SELECT 1 FROM error_reports LIMIT 1"))


# -- the operator's read ----------------------------------------------


async def test_a_ref_resolves_to_the_whole_capture(admin_engine: AsyncEngine) -> None:
    """What `tamtree errors show` is for: the reference on a tenant's banner
    leads an operator to everything the banner withheld."""
    report = _report()
    await PostgresErrorReporter(admin_engine).report(report)

    found = await PostgresErrorReportReader(admin_engine).get(report.ref)
    assert found is not None
    assert found.exception_class == "asyncpg.exceptions.UndefinedColumnError"
    assert "allow_autonomous" in found.message
    assert "Traceback" in found.traceback
    assert found.context == {"chain": ["sqlalchemy.exc.ProgrammingError"]}
    assert found.created_at is not None


async def test_an_unknown_ref_is_absence_not_an_error(admin_engine: AsyncEngine) -> None:
    """A ref can legitimately be gone — swept by the retention window. The
    caller decides what to say about it; the reader does not raise."""
    assert await PostgresErrorReportReader(admin_engine).get("ERR-nothing") is None


async def test_details_prefer_the_ref_the_tenant_was_given(
    admin_engine: AsyncEngine,
) -> None:
    """A transient that flapped leaves one row per attempt. The banner names
    the attempt that ended the run, so the join must land on *that* capture and
    not merely the newest thing sharing the run id."""
    reporter = PostgresErrorReporter(admin_engine)
    run_id = str(uuid.uuid4())
    first = _report(run_id=run_id, attempt=1, message="attempt one")
    last = _report(run_id=run_id, attempt=2, message="attempt two")
    await reporter.report(first)
    await reporter.report(last)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE error_reports SET created_at = now() - interval '1 hour' WHERE ref = :r"),
            {"r": first.ref},
        )

    reader = PostgresErrorReportReader(admin_engine)
    picked = await reader.for_run(run_id, ref=first.ref)
    assert picked is not None and picked.message == "attempt one"

    # No ref (a failure recorded before the taxonomy shipped): newest wins,
    # because some capture beats none.
    fallback = await reader.for_run(run_id)
    assert fallback is not None and fallback.message == "attempt two"


async def test_a_run_with_no_capture_details_to_nothing(admin_engine: AsyncEngine) -> None:
    reader = PostgresErrorReportReader(admin_engine)
    assert await reader.for_run(str(uuid.uuid4())) is None
    # A run id that is not a uuid cannot match a uuid column — and must not
    # reach the database as a cast that errors.
    assert await reader.for_run("draft-run") is None


async def test_triage_filters_narrow_to_the_incident(admin_engine: AsyncEngine) -> None:
    """`tamtree errors list --workspace … --category platform --since …`: the
    filters are the two indexes migration 0083 built."""
    reporter = PostgresErrorReporter(admin_engine)
    workspace = str(uuid.uuid4())
    ours = _report(workspace_id=workspace, category="platform", code="platform.schema_drift")
    theirs = _report(
        workspace_id=workspace, category="workflow", code="workflow.invalid_expression"
    )
    elsewhere = _report(category="platform")
    for report in (ours, theirs, elsewhere):
        await reporter.report(report)

    reader = PostgresErrorReportReader(admin_engine)
    scoped = await reader.search(workspace_id=workspace, category="platform")
    assert [r.ref for r in scoped] == [ours.ref]

    by_run = await reader.search(run_id=str(ours.run_id))
    assert [r.ref for r in by_run] == [ours.ref]

    stale = await reader.search(
        workspace_id=workspace, since=datetime.now(UTC) + timedelta(minutes=1)
    )
    assert stale == []


async def test_triage_is_newest_first_and_bounded(admin_engine: AsyncEngine) -> None:
    """Triage reads a page, not a table — an incident can leave one row per
    attempt per run, and the operator wants the most recent of them."""
    reporter = PostgresErrorReporter(admin_engine)
    workspace = str(uuid.uuid4())
    reports = [_report(workspace_id=workspace) for _ in range(3)]
    for offset, report in enumerate(reports):
        await reporter.report(report)
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE error_reports SET created_at = now() -"
                    " make_interval(mins => :offset) WHERE ref = :ref"
                ),
                {"offset": offset, "ref": report.ref},
            )

    page = await PostgresErrorReportReader(admin_engine).search(workspace_id=workspace, limit=2)
    assert [r.ref for r in page] == [reports[0].ref, reports[1].ref]


# -- retention --------------------------------------------------------


async def test_expired_reports_are_swept(admin_engine: AsyncEngine) -> None:
    reporter = PostgresErrorReporter(admin_engine)
    fresh, stale = _report(), _report()
    await reporter.report(fresh)
    await reporter.report(stale)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE error_reports SET created_at = now() - interval '120 days' WHERE ref = :ref"
            ),
            {"ref": stale.ref},
        )

    deleted = await reporter.purge_expired(now=datetime.now(UTC), retention_days=90)
    assert deleted >= 1
    refs = await _refs(admin_engine)
    assert stale.ref not in refs
    assert fresh.ref in refs


async def test_the_worker_role_can_run_the_sweep(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine
) -> None:
    """The sweep runs as the worker, not the owner. Its DELETE reads
    `created_at` and `ref`, which needs SELECT on those columns (1793600000);
    without it every nightly purge failed with "permission denied"."""
    stale = _report()
    await PostgresErrorReporter(admin_engine).report(stale)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE error_reports SET created_at = now() - interval '120 days' WHERE ref = :ref"
            ),
            {"ref": stale.ref},
        )

    reporter = PostgresErrorReporter(engine_role_engine)
    assert await reporter.purge_expired(now=datetime.now(UTC), retention_days=90) >= 1
    assert stale.ref not in await _refs(admin_engine)


async def test_both_worker_roles_read_only_the_sweep_columns(admin_engine: AsyncEngine) -> None:
    """The AI worker holds the same grant, and neither worker can read the
    capture itself."""
    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT r.role, c.col,"
                    " has_column_privilege(r.role, 'error_reports', c.col, 'SELECT') AS can"
                    " FROM (VALUES ('tamtree_engine'), ('tamtree_ai')) AS r(role),"
                    " (VALUES ('ref'), ('created_at'), ('traceback'), ('message'), ('context'))"
                    " AS c(col)"
                )
            )
        ).all()
    readable = {(row.role, row.col) for row in rows if row.can}
    assert readable == {
        (role, col) for role in ("tamtree_engine", "tamtree_ai") for col in ("ref", "created_at")
    }


async def test_a_zero_day_window_is_clamped_to_one(admin_engine: AsyncEngine) -> None:
    """A misconfigured retention of 0 must not delete the report a support
    ticket was opened about five minutes ago."""
    reporter = PostgresErrorReporter(admin_engine)
    report = _report()
    await reporter.report(report)
    await reporter.purge_expired(now=datetime.now(UTC), retention_days=0)
    assert report.ref in await _refs(admin_engine)


async def test_the_sweep_cutoff_is_absolute(admin_engine: AsyncEngine) -> None:
    """Idempotent under retry: the cutoff is a timestamp, not a count, so a
    replayed tick simply deletes nothing more."""
    reporter = PostgresErrorReporter(admin_engine)
    now = datetime.now(UTC)
    first = await reporter.purge_expired(now=now, retention_days=90)
    second = await reporter.purge_expired(now=now, retention_days=90)
    assert second <= first


# -- The classifier against the real driver types (the other half) ---------


async def test_the_real_undefined_column_error_is_schema_drift(
    admin_engine: AsyncEngine,
) -> None:
    """The SDK classifies by module-name *string* so it never imports a
    driver. Something has to check those strings against reality; this is it —
    the motivating incident, reproduced against Postgres."""
    from sqlalchemy.exc import ProgrammingError

    with pytest.raises(ProgrammingError) as raised:
        async with admin_engine.begin() as conn:
            await conn.execute(text("SELECT no_such_column FROM workspaces"))

    error = classify(raised.value)
    assert error.code == "platform.schema_drift"
    assert error.retryable is False
    assert "no_such_column" not in error.message
    assert error.ref in error.message


async def test_a_missing_table_is_also_schema_drift(admin_engine: AsyncEngine) -> None:
    from sqlalchemy.exc import ProgrammingError

    with pytest.raises(ProgrammingError) as raised:
        async with admin_engine.begin() as conn:
            await conn.execute(text("SELECT 1 FROM no_such_table"))
    assert classify(raised.value).code == "platform.schema_drift"


async def test_a_permission_error_is_ours_not_the_tenants(
    engine_role_engine: AsyncEngine,
) -> None:
    """A grant we forgot is a platform bug, and retrying cannot fix it."""
    from sqlalchemy.exc import ProgrammingError

    with pytest.raises(ProgrammingError) as raised:
        async with engine_role_engine.begin() as conn:
            await conn.execute(text("SELECT traceback FROM error_reports LIMIT 1"))

    error = classify(raised.value)
    assert error.category == "platform"
    assert error.retryable is False


async def test_a_dead_connection_is_transient(admin_engine: AsyncEngine) -> None:
    """The other side of the split: an unreachable database is worth another
    attempt, so it must not be classified as a deterministic bug."""
    from tamtree_server.db import create_engine

    unreachable = create_engine("postgresql+asyncpg://nobody:nobody@127.0.0.1:1/none")
    try:
        with pytest.raises(Exception) as raised:
            async with unreachable.begin() as conn:
                await conn.execute(text("SELECT 1"))
    finally:
        await unreachable.dispose()

    # A refused socket arrives as a bare `ConnectionRefusedError` with no
    # driver wrapper at all, so `transient.network` is the honest code — what
    # matters is that it stays retryable.
    error = classify(raised.value)
    assert error.retryable is True
    assert error.code == "transient.network"


async def test_retention_default_is_ninety_days() -> None:
    from tamtree_engine import EngineSettings

    assert EngineSettings().error_report_retention_days == 90


async def test_retention_window_is_operator_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    """`TAMTREE_ERROR_REPORT_RETENTION_DAYS` (migration 0083) is only a
    documented knob if actually reads it."""
    from tamtree_server.platform.settings import Settings

    monkeypatch.setenv("TAMTREE_ERROR_REPORT_RETENTION_DAYS", "7")
    assert Settings().error_report_retention_days == 7


async def test_every_shared_knob_reaches_the_worker() -> None:
    """…and only if it is *handed to the engine*: `EngineSettings` is built by
    hand in `cli/runtime.py:_engine_settings`, so a knob added to both models but left
    out of that call is read at boot and silently ignored — which is how the
    retention window sat at the hardcoded default. Any field the two models
    name identically must appear in the call.
    """
    import ast
    import inspect

    from tamtree_engine import EngineSettings
    from tamtree_server.cli.runtime import _engine_settings
    from tamtree_server.platform.settings import Settings

    tree = ast.parse(inspect.getsource(_engine_settings))
    passed = {
        keyword.arg
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "EngineSettings"
        for keyword in node.keywords
    }
    shared = set(EngineSettings.model_fields) & set(Settings.model_fields)
    assert shared <= passed, f"read from the environment but never handed over: {shared - passed}"


async def test_a_long_traceback_is_truncated_before_it_is_stored() -> None:
    """A runaway recursion must not be able to fill the table."""
    from tamtree_engine.activities.boundary import _traceback_of

    try:
        raise RuntimeError("x" * 100_000)
    except RuntimeError as exc:
        rendered = _traceback_of(exc)
    assert len(rendered) < 21_000
    assert rendered.endswith("truncated …")
