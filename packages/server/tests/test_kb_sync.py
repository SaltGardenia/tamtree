"""Scheduled re-sync scan: which knowledge bases come back due, and
which of their documents the sweep will actually re-fetch.

`now` is a parameter of `scan_due` rather than read from the clock, so the
due/not-due matrix is exercised against fixed instants with no freezing library
and no sleeping. Runs on the NOBYPASSRLS `tamtree_engine` role, which is what
makes the cross-workspace assertions mean something.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel import PluginRegistry
from tamtree_server.knowledge.sync import PgKbSyncScanner, is_re_syncable

NOW = datetime(2026, 8, 2, 12, 0, tzinfo=UTC)


@pytest.fixture
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    return reg


async def _workspace(admin: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _kb(
    admin: AsyncEngine,
    workspace_id: str,
    *,
    frequency: str,
    last_synced_at: datetime | None = None,
    name: str | None = None,
) -> str:
    kb = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, embed_profile,"
                " sync_frequency, last_synced_at)"
                " VALUES (:id, :ws, :name, 'fake', :freq, :synced)"
            ),
            {
                "id": kb,
                "ws": workspace_id,
                "name": name or f"KB-{kb[:8]}",
                "freq": frequency,
                "synced": last_synced_at,
            },
        )
    return kb


async def _document(
    admin: AsyncEngine,
    workspace_id: str,
    kb_id: str,
    *,
    source_kind: str = "url",
    status: str = "ready",
) -> str:
    doc = str(uuid.uuid4())
    async with admin.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO kb_documents (id, workspace_id, kb_id, source_kind,"
                " source_config, status)"
                " VALUES (:id, :ws, :kb, :kind, CAST(:cfg AS jsonb), :status)"
            ),
            {
                "id": doc,
                "ws": workspace_id,
                "kb": kb_id,
                "kind": source_kind,
                "cfg": '{"url": "https://example.test/doc"}',
                "status": status,
            },
        )
    return doc


def _scanner(engine: AsyncEngine, registry: PluginRegistry) -> PgKbSyncScanner:
    return PgKbSyncScanner(engine, registry)


# -- the due/not-due matrix ---------------------------------------------------


@pytest.mark.parametrize(
    ("frequency", "synced_hours_ago", "due"),
    [
        # `manual` is the default and the opt-out: never due, however stale.
        ("manual", None, False),
        ("manual", 24 * 365, False),
        # NULL last_synced_at reads as "never swept", which is due immediately —
        # the alternative would delay a KB's first sync by a whole period and
        # look like the setting not working.
        ("6h", None, True),
        ("daily", None, True),
        ("weekly", None, True),
        # Just inside the period: not yet.
        ("6h", 5, False),
        ("daily", 23, False),
        ("weekly", 24 * 6, False),
        # Just past it: due.
        ("6h", 7, True),
        ("daily", 25, True),
        ("weekly", 24 * 8, True),
    ],
)
async def test_due_matrix(
    engine_role_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    registry: PluginRegistry,
    frequency: str,
    synced_hours_ago: int | None,
    due: bool,
) -> None:
    ws = await _workspace(admin_engine)
    last = None if synced_hours_ago is None else NOW - timedelta(hours=synced_hours_ago)
    kb = await _kb(admin_engine, ws, frequency=frequency, last_synced_at=last)
    await _document(admin_engine, ws, kb)

    found = await _scanner(engine_role_engine, registry).scan_due(now=NOW, limit=50)

    assert [entry.kb_id for entry in found if entry.workspace_id == ws] == ([kb] if due else [])


async def test_upload_documents_are_not_re_syncable(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """An upload's bytes came from the user and sit immutable in the object
    store, so re-fetching one could never detect a change. A KB holding nothing
    else is dropped from the scan entirely rather than returned with an empty
    document list — enqueuing nothing and then stamping `last_synced_at` would
    record a sync that did not happen."""
    ws = await _workspace(admin_engine)
    uploads_only = await _kb(admin_engine, ws, frequency="daily")
    await _document(admin_engine, ws, uploads_only, source_kind="upload")

    mixed = await _kb(admin_engine, ws, frequency="daily")
    upload = await _document(admin_engine, ws, mixed, source_kind="upload")
    url = await _document(admin_engine, ws, mixed, source_kind="url")

    found = await _scanner(engine_role_engine, registry).scan_due(now=NOW, limit=50)
    by_kb = {entry.kb_id: entry for entry in found if entry.workspace_id == ws}

    assert uploads_only not in by_kb
    assert by_kb[mixed].document_ids == [url]
    assert upload not in by_kb[mixed].document_ids


async def test_documents_already_ingesting_are_left_alone(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Two concurrent ingests of one document would both rewrite its chunks, so
    the sweep stays off whatever is already in flight."""
    ws = await _workspace(admin_engine)
    kb = await _kb(admin_engine, ws, frequency="daily")
    await _document(admin_engine, ws, kb, status="ingesting")
    idle = await _document(admin_engine, ws, kb, status="ready")

    found = await _scanner(engine_role_engine, registry).scan_due(now=NOW, limit=50)
    by_kb = {entry.kb_id: entry for entry in found if entry.workspace_id == ws}

    assert by_kb[kb].document_ids == [idle]


async def test_unknown_source_kind_is_skipped_not_raised(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A plugin uninstalled while its documents remain must not stop the sweep
    for every other workspace on the box."""
    ws = await _workspace(admin_engine)
    kb = await _kb(admin_engine, ws, frequency="daily")
    await _document(admin_engine, ws, kb, source_kind="acme-uninstalled")
    url = await _document(admin_engine, ws, kb, source_kind="url")

    found = await _scanner(engine_role_engine, registry).scan_due(now=NOW, limit=50)
    by_kb = {entry.kb_id: entry for entry in found if entry.workspace_id == ws}

    assert by_kb[kb].document_ids == [url]


# -- ordering, capping and stamping -------------------------------------------


async def test_most_overdue_first_and_capped(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The cap is applied after a global sort, so a KB starved by one tick is
    the first thing the next one picks up rather than being starved again."""
    ws = await _workspace(admin_engine)
    never = await _kb(admin_engine, ws, frequency="daily")
    await _document(admin_engine, ws, never)
    old = await _kb(admin_engine, ws, frequency="daily", last_synced_at=NOW - timedelta(days=10))
    await _document(admin_engine, ws, old)
    recent = await _kb(admin_engine, ws, frequency="daily", last_synced_at=NOW - timedelta(days=2))
    await _document(admin_engine, ws, recent)

    scanner = _scanner(engine_role_engine, registry)
    ordered = [e.kb_id for e in await scanner.scan_due(now=NOW, limit=99) if e.workspace_id == ws]
    assert ordered == [never, old, recent]

    # The cap is asserted by size only. `scan_due` is deliberately global — it
    # is the one knowledge read with no tenant in scope — so which KB wins a cap
    # of 1 depends on every other workspace on the box, including the ones this
    # module's other tests created. Ordering is proved above, where the
    # workspace filter makes it deterministic.
    assert len(await scanner.scan_due(now=NOW, limit=1)) == 1
    assert len(await scanner.scan_due(now=NOW, limit=2)) == 2


async def test_mark_synced_stamps_and_clears_the_due_state(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _workspace(admin_engine)
    kb = await _kb(admin_engine, ws, frequency="daily")
    await _document(admin_engine, ws, kb)
    scanner = _scanner(engine_role_engine, registry)

    due = [e for e in await scanner.scan_due(now=NOW, limit=50) if e.workspace_id == ws]
    assert len(due) == 1
    assert await scanner.mark_synced(now=NOW, kbs=due) == 1

    # Same instant, and now nothing is due — the stamp is what ends the period.
    assert [e for e in await scanner.scan_due(now=NOW, limit=50) if e.workspace_id == ws] == []
    # …and it comes back when the next period has elapsed.
    later = [
        e
        for e in await scanner.scan_due(now=NOW + timedelta(days=1, minutes=1), limit=50)
        if e.workspace_id == ws
    ]
    assert [entry.kb_id for entry in later] == [kb]


async def test_scan_spans_workspaces_and_keeps_them_separate(
    engine_role_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """The sweep is the one knowledge path with no tenant in scope, so it
    must see every workspace *and* attribute each row to the right one — a KB
    returned under the wrong workspace_id would be ingested against the wrong
    tenant's RLS scope."""
    first = await _workspace(admin_engine)
    second = await _workspace(admin_engine)
    kb_first = await _kb(admin_engine, first, frequency="daily")
    await _document(admin_engine, first, kb_first)
    kb_second = await _kb(admin_engine, second, frequency="daily")
    await _document(admin_engine, second, kb_second)

    found = await _scanner(engine_role_engine, registry).scan_due(now=NOW, limit=50)
    owners = {entry.kb_id: entry.workspace_id for entry in found}

    assert owners[kb_first] == first
    assert owners[kb_second] == second


# -- the capability read itself -----------------------------------------------


def test_re_syncable_defaults_to_true() -> None:
    """The default is what lets a `connectors/` source be swept with no change
    to core. A source that declares nothing is re-syncable."""

    class Undeclared:
        pass

    class OptedOut:
        re_syncable = False

    assert is_re_syncable(Undeclared())
    assert not is_re_syncable(OptedOut())


def test_upload_source_declares_itself_unsyncable() -> None:
    from tamtree_nodes.knowledge.sources import UploadKnowledgeSource, UrlKnowledgeSource

    assert not is_re_syncable(UploadKnowledgeSource())
    assert is_re_syncable(UrlKnowledgeSource())
