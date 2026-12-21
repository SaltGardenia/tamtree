"""Draft history: `flow_draft_revisions`
and `record_draft_revision` — the checkpoint rule (coalescing, the removal
split, a different author, a quiet gap), the `baseline`, retention, and that
both draft-writing roles hold the grants and stay inside their workspace."""

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_server.flows.draft_history import (
    prune_draft_revisions,
    record_draft_revision,
    removes_anything,
    summarize,
)


def _definition(**params: Any) -> dict[str, Any]:
    """Two steps, `start` → `seed`, with `params` on `seed`."""
    return {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0], "params": {}},
            {"id": "seed", "type": "tamtree.set", "position": [1.0, 0.0], "params": params},
        ],
        "connections": [{"from_node": "start", "to_node": "seed"}],
        "nodes_in_order": ["start", "seed"],
    }


# -- removal + summary (pure) -------------------------------------------------------


def test_adding_or_changing_is_not_a_removal() -> None:
    before = _definition(fields=[{"name": "a", "value": "1"}])
    assert not removes_anything(before, _definition(fields=[{"name": "a", "value": "2"}]))
    assert not removes_anything(
        before, _definition(fields=[{"name": "a", "value": "1"}, {"name": "b", "value": "2"}])
    )
    moved = _definition(fields=[{"name": "a", "value": "1"}])
    moved["nodes"][1]["position"] = [5.0, 5.0]
    assert not removes_anything(before, moved)


@pytest.mark.parametrize(
    "after",
    [
        _definition(),  # param key gone
        _definition(fields=[]),  # list emptied
        _definition(fields=[{"name": "a", "value": ""}]),  # a value cleared
        {**_definition(fields=[{"name": "a", "value": "1"}]), "connections": []},
    ],
    ids=["key", "list", "value", "connection"],
)
def test_removals_are_detected(after: dict[str, Any]) -> None:
    assert removes_anything(_definition(fields=[{"name": "a", "value": "1"}]), after)


def test_deleting_a_step_is_a_removal() -> None:
    before = _definition(x="1")
    after = {**before, "nodes": before["nodes"][:1], "connections": [], "nodes_in_order": ["start"]}
    assert removes_anything(before, after)
    assert summarize(before, after) == {"nodes_removed": ["seed"], "connections_removed": 1}


def test_summary_counts_removed_params_per_step() -> None:
    before = _definition(a="1", b="2", c="3")
    assert summarize(before, _definition(c="3")) == {
        "nodes_changed": ["seed"],
        "params_removed": {"seed": 2},
    }
    assert summarize(None, before) == {"initial": True, "nodes": 2}


# -- on Postgres ---------------------------------------------------------------------


async def _workspace(admin_engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"ws-{ws[:8]}"},
        )
    return ws


async def _user(admin_engine: AsyncEngine) -> str:
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, 'x', 'Editor') RETURNING id"
                ),
                {"email": f"{uuid.uuid4().hex[:10]}@example.com"},
            )
        ).one()
    return str(row.id)


async def _flow(admin_engine: AsyncEngine, ws: str, draft: dict[str, Any] | None = None) -> str:
    flow_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, draft_definition)"
                " VALUES (:id, :ws, :name, CAST(:draft AS jsonb))"
            ),
            {
                "id": flow_id,
                "ws": ws,
                "name": f"flow-{flow_id[:8]}",
                "draft": json.dumps(draft or {}),
            },
        )
    return flow_id


@asynccontextmanager
async def _tx(engine: AsyncEngine, ws: str) -> AsyncIterator[AsyncConnection]:
    async with engine.begin() as conn:
        await conn.execute(text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": ws})
        yield conn


async def _save(
    engine: AsyncEngine,
    ws: str,
    flow_id: str,
    definition: dict[str, Any],
    *,
    source: Any = "editor",
    author: str | None = None,
) -> str | None:
    async with _tx(engine, ws) as conn:
        return await record_draft_revision(
            conn,
            workspace_id=ws,
            flow_id=flow_id,
            definition=definition,
            source=source,
            author_id=author,
        )


async def _revisions(admin_engine: AsyncEngine, flow_id: str) -> list[Any]:
    async with admin_engine.connect() as conn:
        result = await conn.execute(
            text(
                "SELECT id, source, definition, summary, author_id FROM flow_draft_revisions"
                " WHERE flow_id = :fid ORDER BY id"
            ),
            {"fid": flow_id},
        )
        return list(result.all())


async def test_editor_saves_coalesce_into_one_checkpoint(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws, user = await _workspace(admin_engine), await _user(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    first = await _save(engine_role_engine, ws, flow_id, _definition(a="1"), author=user)
    second = await _save(engine_role_engine, ws, flow_id, _definition(a="12"), author=user)
    third = await _save(engine_role_engine, ws, flow_id, _definition(a="12", b="x"), author=user)
    assert first == second == third
    [row] = await _revisions(admin_engine, flow_id)
    assert row.source == "editor" and row.definition == _definition(a="12", b="x")
    assert str(row.author_id) == user


async def test_unchanged_save_records_nothing(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws, user = await _workspace(admin_engine), await _user(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    await _save(engine_role_engine, ws, flow_id, _definition(a="1"), author=user)
    assert await _save(engine_role_engine, ws, flow_id, _definition(a="1"), source="push") is None
    assert len(await _revisions(admin_engine, flow_id)) == 1


async def test_a_removal_keeps_the_state_before_it(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws, user = await _workspace(admin_engine), await _user(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    await _save(engine_role_engine, ws, flow_id, _definition(a="1", b="2"), author=user)
    await _save(engine_role_engine, ws, flow_id, _definition(), author=user)  # cleared
    before, after = await _revisions(admin_engine, flow_id)
    assert before.definition == _definition(a="1", b="2")
    assert after.definition == _definition()
    assert after.summary["params_removed"] == {"seed": 2}


async def test_another_author_or_a_quiet_gap_starts_a_checkpoint(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    alice, bob = await _user(admin_engine), await _user(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    await _save(engine_role_engine, ws, flow_id, _definition(a="1"), author=alice)
    await _save(engine_role_engine, ws, flow_id, _definition(a="1", b="2"), author=bob)
    assert len(await _revisions(admin_engine, flow_id)) == 2

    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE flow_draft_revisions SET updated_at = now() - interval '6 minutes'"
                " WHERE flow_id = :fid"
            ),
            {"fid": flow_id},
        )
    await _save(engine_role_engine, ws, flow_id, _definition(a="1", b="2", c="3"), author=bob)
    assert len(await _revisions(admin_engine, flow_id)) == 3


async def test_other_sources_always_insert(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws, user = await _workspace(admin_engine), await _user(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    await _save(engine_role_engine, ws, flow_id, _definition(a="1"), author=user)
    await _save(engine_role_engine, ws, flow_id, _definition(a="2"), source="proposal", author=user)
    await _save(engine_role_engine, ws, flow_id, _definition(a="3"), author=user)
    assert [r.source for r in await _revisions(admin_engine, flow_id)] == [
        "editor",
        "proposal",
        "editor",
    ]


async def test_first_write_keeps_the_existing_draft_as_baseline(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    flow_id = await _flow(admin_engine, ws, _definition(a="old"))
    # The app role is the git-sync / template-import writer (0037).
    await _save(app_engine, ws, flow_id, _definition(a="new"), source="push")
    baseline, push = await _revisions(admin_engine, flow_id)
    assert (baseline.source, baseline.definition) == ("baseline", _definition(a="old"))
    assert (push.source, push.definition) == ("push", _definition(a="new"))


async def test_a_foreign_workspace_records_nothing(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws, other = await _workspace(admin_engine), await _workspace(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    assert await _save(engine_role_engine, other, flow_id, _definition(a="1")) is None
    assert await _revisions(admin_engine, flow_id) == []
    await _save(engine_role_engine, ws, flow_id, _definition(a="1"))
    async with _tx(engine_role_engine, other) as conn:
        seen = (await conn.execute(text("SELECT count(*) FROM flow_draft_revisions"))).scalar()
    assert seen == 0


async def test_retention_keeps_30_days_then_one_a_day_to_90(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    for n in range(7):
        await _save(engine_role_engine, ws, flow_id, _definition(a=str(n)), source="push")
    ids = [r.id for r in await _revisions(admin_engine, flow_id)]
    # Oldest first: two on day -100, two on day -45, one on day -10, then two today.
    ages = [100, 100, 45, 45, 10, 0, 0]
    async with admin_engine.begin() as conn:
        for revision_id, age in zip(ids, ages, strict=True):
            await conn.execute(
                text(
                    "UPDATE flow_draft_revisions"
                    " SET created_at = now() - make_interval(days => :age) WHERE id = :id"
                ),
                {"id": revision_id, "age": age},
            )
    async with _tx(engine_role_engine, ws) as conn:
        assert await prune_draft_revisions(conn, ws, flow_id) == 3
    kept = [r.id for r in await _revisions(admin_engine, flow_id)]
    assert kept == [ids[3], ids[4], ids[5], ids[6]]


async def test_the_newest_revision_is_never_pruned(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    ws = await _workspace(admin_engine)
    flow_id = await _flow(admin_engine, ws)
    await _save(engine_role_engine, ws, flow_id, _definition(a="1"), source="push")
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE flow_draft_revisions SET created_at = now() - interval '1 year'"
                " WHERE flow_id = :fid"
            ),
            {"fid": flow_id},
        )
    async with _tx(engine_role_engine, ws) as conn:
        assert await prune_draft_revisions(conn, ws, flow_id) == 0
