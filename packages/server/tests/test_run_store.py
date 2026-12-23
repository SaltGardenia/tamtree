"""Acceptance (persistence): status transition tests reject illegal
jumps at the row; step writes are idempotent per (run_id, node_id); the
store operates as the non-owner `tamtree_engine` role under FORCE RLS."""

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import IllegalRunTransition, StepRecord
from tamtree_server.runs.store import PostgresRunStore


@pytest.fixture
def store(engine_role_engine: AsyncEngine) -> PostgresRunStore:
    return PostgresRunStore(engine_role_engine)


@pytest.fixture
async def seeded_run(admin_engine: AsyncEngine) -> tuple[str, str]:
    """(workspace_id, run_id) — a queued run with its workspace/flow, seeded
    as superuser (the API creates queued runs at; the worker never does)."""
    ws_id, flow_id, run_id = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"ws-{ws_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'test flow')"),
            {"id": flow_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'queued', 'api')"
            ),
            {"id": run_id, "ws": ws_id, "flow": flow_id},
        )
    return ws_id, run_id


async def _run_row(admin_engine: AsyncEngine, run_id: str) -> dict[str, object]:
    async with admin_engine.connect() as conn:
        row = (
            (await conn.execute(text("SELECT * FROM runs WHERE id = :id"), {"id": run_id}))
            .mappings()
            .one()
        )
    return dict(row)


async def test_legal_lifecycle_updates_timestamps(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    row = await _run_row(admin_engine, run_id)
    assert row["status"] == "running"
    assert row["started_at"] is not None
    assert row["completed_at"] is None

    await store.transition_run(ws_id, run_id, "awaiting_human")
    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "failed", error={"message": "boom", "node_id": "n1"})
    row = await _run_row(admin_engine, run_id)
    assert row["status"] == "failed"
    assert row["completed_at"] is not None
    assert row["error"] == {"message": "boom", "node_id": "n1"}


async def test_an_engine_stop_says_who_stopped_the_run(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(
        ws_id, run_id, "cancelled", error={"message": "budget_exceeded", "node_id": ""}
    )
    assert (await _run_row(admin_engine, run_id))["stopped_by"] == "budget"


async def test_a_persons_stop_is_kept_and_a_plain_cancel_adds_nobody(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The cancel route writes the person first; finalize must not
    overwrite them, and a cancel with no engine reason invents nobody."""
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "cancelled")
    assert (await _run_row(admin_engine, run_id))["stopped_by"] is None
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET stopped_by = 'user:abc', status = 'running' WHERE id = :id"),
            {"id": run_id},
        )
    await store.transition_run(
        ws_id, run_id, "cancelled", error={"message": "superseded", "node_id": ""}
    )
    assert (await _run_row(admin_engine, run_id))["stopped_by"] == "user:abc"


async def test_illegal_jump_rejected_at_the_row(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    with pytest.raises(IllegalRunTransition):
        await store.transition_run(ws_id, run_id, "succeeded")  # queued -> succeeded
    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "succeeded")
    with pytest.raises(IllegalRunTransition):
        await store.transition_run(ws_id, run_id, "running")  # terminal is final
    assert (await _run_row(admin_engine, run_id))["status"] == "succeeded"


async def test_retry_transition_is_idempotent_noop(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "running")  # at-least-once retry
    assert (await _run_row(admin_engine, run_id))["status"] == "running"


async def test_step_writes_upsert_on_run_and_node(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, run_id = seeded_run
    record = StepRecord(
        run_id=run_id,
        workspace_id=ws_id,
        node_id="emit",
        node_type="test.emit",
        step_index=0,
        status="running",
    )
    await store.record_step(record)
    await store.record_step(
        record.model_copy(update={"status": "succeeded", "output_ref": "ref-1", "duration_ms": 12})
    )
    async with admin_engine.connect() as conn:
        rows = (
            await conn.execute(
                text("SELECT status, output_ref, duration_ms FROM run_steps WHERE run_id = :r"),
                {"r": run_id},
            )
        ).all()
    assert [tuple(row) for row in rows] == [("succeeded", "ref-1", 12)]


async def test_a_terminal_step_write_never_erases_a_count_the_opening_one_measured(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """A step is upserted twice — `running` on the way in, terminal on the
    way out — and the two counts are knowable at different moments. `items_in`
    is known before the node runs; `items_out`/`ports` only after. Plain
    assignment would let whichever write happens second blank what the first
    measured, so `record_step` coalesces: an unset value means "nothing new to
    say", never "set it back to nothing"."""
    ws_id, run_id = seeded_run
    opening = StepRecord(
        run_id=run_id,
        workspace_id=ws_id,
        node_id="branch",
        node_type="tamtree.if",
        step_index=0,
        status="running",
        items_in=5,
    )
    await store.record_step(opening)
    await store.record_step(
        # The terminal write knows the outputs and says nothing about the input.
        opening.model_copy(
            update={
                "status": "succeeded",
                "duration_ms": 9,
                "items_out": 5,
                "ports": {"true": 2, "false": 3},
            }
        )
    )
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, items_in, items_out, ports FROM run_steps"
                    " WHERE run_id = :r AND node_id = 'branch'"
                ),
                {"r": run_id},
            )
        ).one()
    assert row.status == "succeeded"
    assert (row.items_in, row.items_out) == (5, 5)
    # The per-port split is what lets a branch state what it did instead of
    # having the UI guess from whether the downstream step started.
    assert row.ports == {"true": 2, "false": 3}


async def test_an_unmeasured_count_stays_null_rather_than_becoming_zero(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """ "never measured" and "measured nothing" are different answers, and
    the run tree draws them differently (`—` against `0`). Every caller that
    cannot count leaves the column NULL, and nothing downstream may coerce it."""
    ws_id, run_id = seeded_run
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="legacy",
            node_type="tamtree.set",
            step_index=0,
            status="succeeded",
            duration_ms=3,
        )
    )
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT items_in, items_out, ports FROM run_steps"
                    " WHERE run_id = :r AND node_id = 'legacy'"
                ),
                {"r": run_id},
            )
        ).one()
    assert (row.items_in, row.items_out, row.ports) == (None, None, None)


async def test_a_state_snapshot_survives_the_terminal_write(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """`variables` coalesces like the counts, and for the same reason —
    the opening `running` upsert has no state to report, and it must not be able
    to blank what the terminal write stored (or the reverse, on a store that
    ordered them differently)."""
    ws_id, run_id = seeded_run
    opening = StepRecord(
        run_id=run_id,
        workspace_id=ws_id,
        node_id="tally",
        node_type="tamtree.set_variable",
        step_index=0,
        status="running",
    )
    await store.record_step(opening)
    await store.record_step(
        opening.model_copy(
            update={"status": "succeeded", "duration_ms": 4, "variables": {"retries": 3}}
        )
    )
    # A third write that says nothing about state — a later `running` upsert of
    # the same row must not erase what was captured.
    await store.record_step(opening.model_copy(update={"duration_ms": 5}))
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT variables FROM run_steps WHERE run_id = :r AND node_id = 'tally'"),
                {"r": run_id},
            )
        ).one()
    assert row.variables == {"retries": 3}


async def test_state_never_captured_stays_null_rather_than_becoming_empty(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """ "never captured" and "this flow declares no variables" are
    different answers — an earlier row against a flow with none — and every
    layer above renders them differently. Nothing may coerce NULL to `{}`."""
    ws_id, run_id = seeded_run
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="legacy-state",
            node_type="tamtree.set",
            step_index=0,
            status="succeeded",
            duration_ms=3,
        )
    )
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT variables FROM run_steps WHERE run_id = :r AND node_id = 'legacy-state'"
                ),
                {"r": run_id},
            )
        ).one()
    assert row.variables is None


async def test_an_empty_snapshot_is_stored_as_a_measured_nothing(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The other side of the same rule: a flow that declares no variables
    records `{}`, which is a fact the pane can state, not an absence."""
    ws_id, run_id = seeded_run
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="no-vars",
            node_type="tamtree.set",
            step_index=0,
            status="succeeded",
            duration_ms=3,
            variables={},
        )
    )
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT variables FROM run_steps WHERE run_id = :r AND node_id = 'no-vars'"),
                {"r": run_id},
            )
        ).one()
    assert row.variables == {}


async def test_step_logs_survive_the_terminal_write(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """(F): `logs` coalesces like `variables`, and for the same reason — the
    opening `running` upsert has nothing to report and must not be able to blank
    what the terminal write stored."""
    ws_id, run_id = seeded_run
    opening = StepRecord(
        run_id=run_id,
        workspace_id=ws_id,
        node_id="crunch",
        node_type="tamtree.code",
        step_index=0,
        status="running",
    )
    await store.record_step(opening)
    await store.record_step(
        opening.model_copy(
            update={
                "status": "succeeded",
                "duration_ms": 4,
                "logs": ["fetched 3", "done"],
                "findings": [{"level": "warning", "message": "slow"}],
                "output_preview": {"total": 3},
            }
        )
    )
    await store.record_step(opening.model_copy(update={"duration_ms": 5}))
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT logs, findings, output_preview FROM run_steps"
                    " WHERE run_id = :r AND node_id = 'crunch'"
                ),
                {"r": run_id},
            )
        ).one()
    assert row.logs == ["fetched 3", "done"]
    # 2.8.0: findings coalesce the same way.
    assert row.findings == [{"level": "warning", "message": "slow"}]
    # And so does the output preview.
    assert row.output_preview == {"total": 3}


async def test_a_node_that_runs_no_code_leaves_logs_null(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """(F): a Set node has no stdout to have had. NULL is "never captured",
    which is what the run view needs in order not to tell its reader that a step
    which cannot print printed nothing."""
    ws_id, run_id = seeded_run
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="set-a-field",
            node_type="tamtree.set",
            step_index=0,
            status="succeeded",
            duration_ms=3,
        )
    )
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT logs, findings FROM run_steps"
                    " WHERE run_id = :r AND node_id = 'set-a-field'"
                ),
                {"r": run_id},
            )
        ).one()
    assert row.logs is None
    assert row.findings is None


async def test_a_code_step_that_printed_nothing_stores_an_empty_list(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """The other side of the same rule, and the whole reason the column is
    nullable rather than defaulted: `[]` is a Code step whose code ran and
    printed nothing, which is a fact, not an absence."""
    ws_id, run_id = seeded_run
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="quiet-code",
            node_type="tamtree.code",
            step_index=0,
            status="succeeded",
            duration_ms=3,
            logs=[],
        )
    )
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT logs FROM run_steps WHERE run_id = :r AND node_id = 'quiet-code'"),
                {"r": run_id},
            )
        ).one()
    assert row.logs == []


async def test_succeeded_transition_assembles_output_ref_from_last_step(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """Run-level output assembly (was deferred, never built): with no
    `respond_to_webhook` step, `runs.output_ref` falls back to the last step
    that actually wrote a doc — not simply the last step recorded."""
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="n1",
            node_type="tamtree.set",
            step_index=0,
            status="succeeded",
            output_ref="ref-1",
        )
    )
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="n2",
            node_type="tamtree.condition",
            step_index=1,
            status="succeeded",
        )
    )

    returned = await store.transition_run(ws_id, run_id, "succeeded")

    assert returned == "ref-1"
    row = await _run_row(admin_engine, run_id)
    assert row["output_ref"] == "ref-1"


async def test_succeeded_transition_prefers_the_authored_respond_step(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """An explicit `respond_to_webhook` step wins over whatever ran
    after it — mirrors `webhook.py`'s own precedence for the sync-respond
    path, now applied to every run rather than just that one caller."""
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="respond",
            node_type="tamtree.respond_to_webhook",
            step_index=0,
            status="succeeded",
            output_ref="ref-authored",
        )
    )
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="n2",
            node_type="tamtree.set",
            step_index=1,
            status="succeeded",
            output_ref="ref-later",
        )
    )

    returned = await store.transition_run(ws_id, run_id, "succeeded")

    assert returned == "ref-authored"
    row = await _run_row(admin_engine, run_id)
    assert row["output_ref"] == "ref-authored"


async def test_an_explicit_output_ref_wins_over_every_step(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """Chat run grouping: a crew turn's answer is the run's output and no
    step's — a `code_run` step's doc must not be mistaken for what the crew
    said."""
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="crew.code_run:0",
            node_type="crew.code_run",
            step_index=0,
            status="succeeded",
            output_ref="ref-code-run",
        )
    )

    returned = await store.transition_run(ws_id, run_id, "succeeded", output_ref="ref-answer")

    assert returned == "ref-answer"
    row = await _run_row(admin_engine, run_id)
    assert row["output_ref"] == "ref-answer"


async def test_failed_transition_leaves_output_ref_null(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """Only a `succeeded` run gets an assembled output — a failed run's last
    step is not "the result", and a stale ref there would read as one."""
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="n1",
            node_type="tamtree.set",
            step_index=0,
            status="succeeded",
            output_ref="ref-1",
        )
    )

    returned = await store.transition_run(ws_id, run_id, "failed", error={"message": "boom"})

    assert returned is None
    row = await _run_row(admin_engine, run_id)
    assert row["output_ref"] is None


async def test_wrong_workspace_context_sees_no_run(
    store: PostgresRunStore, seeded_run: tuple[str, str]
) -> None:
    _, run_id = seeded_run
    with pytest.raises(LookupError):  # RLS: other-workspace context -> 0 rows
        await store.transition_run(str(uuid.uuid4()), run_id, "running")


async def test_terminal_transition_emits_run_telemetry(
    store: PostgresRunStore, seeded_run: tuple[str, str]
) -> None:
    """The terminal transition rolls per-step usage onto the run row and
    feeds the Prometheus rollup (run counter + duration histogram + token/cost
    counters) from that committed row — proving the RETURNING + emit-after-commit
    wiring, not just the telemetry unit."""
    from decimal import Decimal

    from prometheus_client import REGISTRY
    from tamtree_engine import StepRecord

    def sample(name: str, labels: dict[str, str] | None = None) -> float:
        return REGISTRY.get_sample_value(name, labels) or 0.0

    ws_id, run_id = seeded_run
    before_runs = sample("tamtree_runs_total", {"status": "succeeded"})
    before_in = sample("tamtree_tokens_total", {"direction": "input"})
    before_hist = sample("tamtree_run_duration_seconds_count")

    await store.transition_run(ws_id, run_id, "running")
    await store.record_step(
        StepRecord(
            run_id=run_id,
            workspace_id=ws_id,
            node_id="n1",
            node_type="tamtree.llm_chat",
            step_index=0,
            status="succeeded",
            duration_ms=800,
            tokens_in=70,
            tokens_out=30,
            cost_usd=Decimal("0.25"),
            provider="openai",
            model="gpt-test",
        )
    )
    await store.transition_run(ws_id, run_id, "succeeded")

    assert sample("tamtree_runs_total", {"status": "succeeded"}) == before_runs + 1
    # The counter reads the run-row rollup (SUM over run_steps), not the step.
    assert sample("tamtree_tokens_total", {"direction": "input"}) == before_in + 70
    assert sample("tamtree_run_duration_seconds_count") == before_hist + 1


async def test_the_terminal_span_carries_version_session_and_user(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine, spans: Any
) -> None:
    """End to end: `flow_version` and `conversation_id` come off the run
    row, and the end user off the conversation the run belongs to — all three
    from the terminal `UPDATE ... RETURNING`, because the alternative is extra
    queries on the hot path of every finishing run."""
    ws_id, run_id = seeded_run
    conversation_id, end_user_id = str(uuid.uuid4()), str(uuid.uuid4())
    row = await _run_row(admin_engine, run_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO end_users (id, workspace_id) VALUES (:id, :ws)"),
            {"id": end_user_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO conversations (id, workspace_id, flow_id, end_user_id)"
                " VALUES (:id, :ws, :flow, :user)"
            ),
            {"id": conversation_id, "ws": ws_id, "flow": row["flow_id"], "user": end_user_id},
        )
        await conn.execute(
            text("UPDATE runs SET flow_version = 7, conversation_id = :conv WHERE id = :id"),
            {"conv": conversation_id, "id": run_id},
        )

    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "succeeded")

    span = next(s for s in spans.finished() if s.name == "run")
    assert span.attributes["tamtree.flow_version"] == 7
    assert span.attributes["session.id"] == conversation_id
    assert span.attributes["user.id"] == end_user_id


async def test_the_terminal_span_carries_the_trust_rollup(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine, spans: Any
) -> None:
    """End to end: the rollup rides the same terminal `RETURNING` as the
     attributes — the value as it stands when the run ends. A verdict
    that lands afterwards raises the row but not the span, which is
    why the span is best-effort and the decision log is the record."""
    ws_id, run_id = seeded_run
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET trust_status = 'escalated' WHERE id = :id"), {"id": run_id}
        )

    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "succeeded")

    span = next(s for s in spans.finished() if s.name == "run")
    assert span.attributes["tamtree.trust_status"] == "escalated"
    assert span.attributes["tamtree.status"] == "succeeded"


async def test_an_untouched_run_reports_a_clean_rollup(
    store: PostgresRunStore, seeded_run: tuple[str, str], spans: Any
) -> None:
    """The column defaults to `clean`, so every terminal span carries the
    attribute — "the checks did nothing" is a fact worth exporting."""
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "succeeded")

    span = next(s for s in spans.finished() if s.name == "run")
    assert span.attributes["tamtree.trust_status"] == "clean"


async def test_a_run_with_no_conversation_still_transitions(
    store: PostgresRunStore, seeded_run: tuple[str, str], spans: Any
) -> None:
    """The correlated subselect for the end user must tolerate a null
    `conversation_id` — the common case, since API and schedule triggers have
    no conversation at all."""
    ws_id, run_id = seeded_run
    await store.transition_run(ws_id, run_id, "running")
    await store.transition_run(ws_id, run_id, "succeeded")

    span = next(s for s in spans.finished() if s.name == "run")
    assert "session.id" not in span.attributes
    assert "user.id" not in span.attributes


async def _seed_handler_flow(
    admin_engine: AsyncEngine,
    ws_id: str,
    *,
    flow_type: str = "pipeline",
    published: bool = True,
) -> str:
    """A handler flow for `create_error_run`: optionally published
    (flow_versions row + active_version_id, per the 0031 invariants). The
    name carries the flow id's own suffix — flow names are unique per
    workspace now, and a test seeding several handlers in one workspace
    (unpublished vs. crew vs. pipeline) needs each to get its own."""
    flow_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    definition = (
        f'{{"api_version": "tamtree.dev/v1", "flow_type": "{flow_type}", "nodes": [],'
        ' "connections": [], "nodes_in_order": []}'
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, :ft)"
            ),
            {"id": flow_id, "ws": ws_id, "name": f"handler-{flow_id[:8]}", "ft": flow_type},
        )
        if published:
            await conn.execute(
                text(
                    "INSERT INTO flow_versions (id, workspace_id, flow_id, version,"
                    " definition, status)"
                    " VALUES (:id, :ws, :flow, 1, CAST(:def AS jsonb), 'published')"
                ),
                {"id": version_id, "ws": ws_id, "flow": flow_id, "def": definition},
            )
            await conn.execute(
                text("UPDATE flows SET active_version_id = :vid WHERE id = :id"),
                {"vid": version_id, "id": flow_id},
            )
    return flow_id


async def test_create_error_run_pins_published_version_and_is_idempotent(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, failed_run_id = seeded_run
    handler_id = await _seed_handler_flow(admin_engine, ws_id)
    first = await store.create_error_run(
        ws_id, handler_id, failed_run_id=failed_run_id, idempotency_key=f"errflow:{failed_run_id}"
    )
    assert first is not None
    assert first.flow_version == 1
    row = await _run_row(admin_engine, first.run_id)
    assert row["trigger_type"] == "error"
    assert row["status"] == "queued"
    # A replayed dispatch hands back the original run, never a second one.
    replay = await store.create_error_run(
        ws_id, handler_id, failed_run_id=failed_run_id, idempotency_key=f"errflow:{failed_run_id}"
    )
    assert replay is not None and replay.run_id == first.run_id


async def test_create_error_run_never_cascades(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """A run that was itself started by an error workflow never dispatches
    another handler run — one level, no chains."""
    ws_id, failed_run_id = seeded_run
    handler_id = await _seed_handler_flow(admin_engine, ws_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET trigger_type = 'error' WHERE id = :id"),
            {"id": failed_run_id},
        )
    assert (
        await store.create_error_run(
            ws_id, handler_id, failed_run_id=failed_run_id, idempotency_key="errflow:x"
        )
        is None
    )


async def test_create_error_run_skips_unpublished_and_crew_handlers(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    ws_id, failed_run_id = seeded_run
    unpublished = await _seed_handler_flow(admin_engine, ws_id, published=False)
    crew = await _seed_handler_flow(admin_engine, ws_id, flow_type="crew")
    for handler_id in (unpublished, crew):
        assert (
            await store.create_error_run(
                ws_id,
                handler_id,
                failed_run_id=failed_run_id,
                idempotency_key=f"errflow:{failed_run_id}:{handler_id}",
            )
            is None
        )


async def test_clear_conversation_is_compare_and_swap(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """Finalize_conversation: only the workflow the pointer still
    names may NULL it — a successor's pointer survives a late finalize."""
    ws_id, _ = seeded_run
    conversation_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        flow = (
            await conn.execute(
                text("SELECT flow_id FROM runs WHERE workspace_id = :ws"), {"ws": ws_id}
            )
        ).first()
        assert flow is not None
        await conn.execute(
            text(
                "INSERT INTO conversations (id, workspace_id, flow_id, current_workflow_id)"
                " VALUES (:id, :ws, :flow, 'conv-x-old')"
            ),
            {"id": conversation_id, "ws": ws_id, "flow": str(flow.flow_id)},
        )

    # A finalize from a workflow the pointer no longer names: no-op.
    await store.clear_conversation(ws_id, conversation_id, workflow_id="conv-x-stale")
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT current_workflow_id FROM conversations WHERE id = :id"),
                {"id": conversation_id},
            )
        ).first()
    assert row is not None and row.current_workflow_id == "conv-x-old"

    # The named workflow clears it; a retry is an idempotent no-op.
    await store.clear_conversation(ws_id, conversation_id, workflow_id="conv-x-old")
    await store.clear_conversation(ws_id, conversation_id, workflow_id="conv-x-old")
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT current_workflow_id FROM conversations WHERE id = :id"),
                {"id": conversation_id},
            )
        ).first()
    assert row is not None and row.current_workflow_id is None


async def test_a_step_records_the_model_it_ran_on(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """`run_steps.model` has existed since 0002 and was written by nothing.

    `StepRecord` carried the model the whole way and both statements left the
    column out, so every step row said NULL while its ledger row named the
    model — which is why a step could not be re-priced from itself.

    The terminal write is the one that knows the model (the opening `running`
    write happens before the call), and the opening write is the one that
    *creates* the row, so the UPDATE path has to carry it. An INSERT-only fix
    would have left the column NULL on every real step.
    """
    ws_id, run_id = seeded_run
    opening = StepRecord(
        run_id=run_id,
        workspace_id=ws_id,
        node_id="chat",
        node_type="tamtree.llm_chat",
        step_index=0,
        status="running",
    )
    await store.record_step(opening)
    await store.record_step(
        opening.model_copy(
            update={
                "status": "succeeded",
                "duration_ms": 11,
                "provider": "openrouter",
                "model": "openai/gpt-4o-mini",
                "tokens_in": 935,
                "tokens_out": 538,
            }
        )
    )
    # A later write that knows no model must not blank the one on the row —
    # same COALESCE rule as the counts, and `StepRecord.model` defaults to "".
    await store.record_step(opening.model_copy(update={"status": "succeeded", "duration_ms": 12}))
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT model FROM run_steps WHERE run_id = :r AND node_id = 'chat'"),
                {"r": run_id},
            )
        ).one()
    assert row.model == "openai/gpt-4o-mini"


async def test_run_origin_reads_the_trigger_and_the_end_user(
    store: PostgresRunStore, seeded_run: tuple[str, str], admin_engine: AsyncEngine
) -> None:
    """A crew step asks what started its run; the answer comes off the
    run row, and a missing row says so (the caller fails closed)."""
    ws_id, run_id = seeded_run
    end_user_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO end_users (id, workspace_id) VALUES (:id, :ws)"),
            {"id": end_user_id, "ws": ws_id},
        )
        await conn.execute(
            text("UPDATE runs SET trigger_type = 'webhook', end_user_id = :user WHERE id = :id"),
            {"user": end_user_id, "id": run_id},
        )

    origin = await store.run_origin(ws_id, run_id)
    assert origin is not None
    assert (origin.trigger_type, origin.end_user_id) == ("webhook", end_user_id)
    assert await store.run_origin(ws_id, str(uuid.uuid4())) is None
