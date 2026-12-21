"""Online-quality slice of `PgEvalGateway` against real Postgres, under
the worker role (`tamtree_engine`) the `OnlineEvalWorkflow` activities run as
— this exercises the 0028 grants (INSERT on `online_eval_samples`,
INSERT/UPDATE on `quality_rollups`, INSERT on `audit_log`) and the RLS fence
alongside the behavior: settings-driven target listing, the sampler's
filters + anti-join, fail-soft judging, and the rollup/drift-alert pass."""

import json
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.evals.gateway import PgEvalGateway


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()  # real packs: the "llm" eval judge
    return reg


class ScriptedJudgeGateway(PgEvalGateway):
    """`PgEvalGateway` with the judge chat seam scripted: profile resolution
    is covered by the gateway tests; these tests exercise everything
    downstream of a resolved judge."""

    def __init__(self, *args: object, reply: str = "", **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.reply = reply
        self.judge_calls: list[tuple[str, str]] = []

    async def _judge_chat(
        self, workspace_id: str, judge_profile_name: str | None, *, scope: str = "online"
    ) -> Callable[[str, str], Awaitable[str]] | None:
        if not self.reply:
            return None

        async def _chat(system: str, user: str) -> str:
            self.judge_calls.append((system, user))
            return self.reply

        return _chat


async def _seed_workspace(
    admin_engine: AsyncEngine, *, settings: dict[str, Any] | None = None
) -> str:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO workspaces (id, name, slug, settings)"
                " VALUES (:id, :slug, :slug, CAST(:settings AS jsonb))"
            ),
            {
                "id": workspace_id,
                "slug": f"online-{workspace_id[:8]}",
                "settings": json.dumps(settings or {}),
            },
        )
    return workspace_id


async def _seed_flow(admin_engine: AsyncEngine, ws: str, *, eval_score: float | None = None) -> str:
    flow_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, 'pipeline')"
            ),
            {"id": flow_id, "ws": ws, "name": f"flow-{flow_id[-8:]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO flow_versions"
                " (id, workspace_id, flow_id, version, definition, eval_score)"
                " VALUES (:id, :ws, :flow, 1, '{}'::jsonb, :score)"
            ),
            {"id": str(uuid7()), "ws": ws, "flow": flow_id, "score": eval_score},
        )
    return flow_id


async def _seed_run(
    admin_engine: AsyncEngine,
    ws: str,
    flow_id: str,
    *,
    status: str = "succeeded",
    trigger: str = "api",
    flow_version: int = 1,
    completed: str = "now()",
    output_ref: str | None = None,
) -> str:
    run_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type, output_ref, started_at, completed_at)"
                " VALUES (:id, :ws, :flow, :version, CAST(:status AS run_status),"
                f" CAST(:trigger AS trigger_kind), :output_ref, now(), {completed})"
            ),
            {
                "id": run_id,
                "ws": ws,
                "flow": flow_id,
                "version": flow_version,
                "status": status,
                "trigger": trigger,
                "output_ref": output_ref,
            },
        )
    return run_id


async def _sample_rows(admin_engine: AsyncEngine, ws: str) -> list[Any]:
    async with admin_engine.begin() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT run_id, score, rationale, error FROM online_eval_samples"
                        " WHERE workspace_id = :ws ORDER BY created_at"
                    ),
                    {"ws": ws},
                )
            ).all()
        )


async def test_list_online_targets_reads_settings_and_clamps(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    enabled = await _seed_workspace(
        admin_engine, settings={"online_eval_sample_pct": 20, "online_eval_drift_delta": 0.25}
    )
    over = await _seed_workspace(admin_engine, settings={"online_eval_sample_pct": 150})
    disabled = await _seed_workspace(admin_engine)

    gateway = PgEvalGateway(
        engine_role_engine, registry=registry, object_store=InMemoryObjectStore()
    )
    targets = {t.workspace_id: t for t in await gateway.list_online_targets()}

    assert enabled in targets
    assert targets[enabled].sample_pct == 20.0
    assert targets[enabled].drift_delta == 0.25
    assert over in targets
    assert targets[over].sample_pct == 100.0  # clamped
    assert targets[over].drift_delta == 0.1  # default
    assert disabled not in targets


async def test_sample_online_runs_filters_window_and_anti_joins(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    eligible = await _seed_run(admin_engine, ws, flow_id)
    await _seed_run(admin_engine, ws, flow_id, status="failed")
    await _seed_run(admin_engine, ws, flow_id, trigger="eval")
    await _seed_run(admin_engine, ws, flow_id, flow_version=0)  # editor test run
    await _seed_run(admin_engine, ws, flow_id, completed="now() - interval '3 hours'")
    sampled_already = await _seed_run(admin_engine, ws, flow_id)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO online_eval_samples"
                " (workspace_id, run_id, flow_id, flow_version, score)"
                " VALUES (:ws, :run, :flow, 1, 0.5)"
            ),
            {"ws": ws, "run": sampled_already, "flow": flow_id},
        )
    # RLS fence: another workspace's eligible run must stay invisible.
    other = await _seed_workspace(admin_engine)
    other_flow = await _seed_flow(admin_engine, other)
    await _seed_run(admin_engine, other, other_flow)

    gateway = PgEvalGateway(
        engine_role_engine, registry=registry, object_store=InMemoryObjectStore()
    )
    runs = await gateway.sample_online_runs(ws, sample_pct=100.0, lookback_hours=2.0)

    assert [run.run_id for run in runs] == [eligible]
    assert runs[0].flow_id == flow_id
    assert runs[0].flow_version == 1

    # pct 0 samples nothing even with eligible runs present.
    assert await gateway.sample_online_runs(ws, sample_pct=0.0, lookback_hours=2.0) == []


async def test_judge_online_sample_scores_records_and_replays(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    store = InMemoryObjectStore()
    output_ref = f"ws/{ws}/runs/out/output.json"
    await store.put_json(output_ref, {"main": [{"json": {"text": "Here is your full answer."}}]})
    run_id = await _seed_run(admin_engine, ws, flow_id, output_ref=output_ref)

    gateway = ScriptedJudgeGateway(
        engine_role_engine,
        registry=registry,
        object_store=store,
        reply='{"score": 4, "rationale": "solid answer"}',
    )
    outcome = await gateway.judge_online_sample(ws, run_id=run_id, flow_id=flow_id, flow_version=1)
    assert outcome.score == pytest.approx(0.75)  # (4 - 1) / 4
    assert outcome.error is None

    rows = await _sample_rows(admin_engine, ws)
    assert len(rows) == 1
    assert rows[0].score == pytest.approx(0.75)
    assert rows[0].rationale == "solid answer"
    assert rows[0].error is None

    # Idempotent: a retry replays the recorded row, never re-judges.
    calls = len(gateway.judge_calls)
    again = await gateway.judge_online_sample(ws, run_id=run_id, flow_id=flow_id, flow_version=1)
    assert again.score == pytest.approx(0.75)
    assert len(gateway.judge_calls) == calls
    assert len(await _sample_rows(admin_engine, ws)) == 1


async def test_judge_online_sample_fails_soft_to_error_rows(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    store = InMemoryObjectStore()
    output_ref = f"ws/{ws}/runs/out2/output.json"
    await store.put_json(output_ref, {"main": [{"json": {"text": "answer text"}}]})

    # No judge configured: error row, never a score, never a raise.
    unjudged = await _seed_run(admin_engine, ws, flow_id, output_ref=output_ref)
    gateway = ScriptedJudgeGateway(
        engine_role_engine, registry=registry, object_store=store, reply=""
    )
    outcome = await gateway.judge_online_sample(
        ws, run_id=unjudged, flow_id=flow_id, flow_version=1
    )
    assert outcome.score is None
    assert "no eval judge model configured" in (outcome.error or "")

    # No readable output: consumed with an error, not judged.
    silent = await _seed_run(admin_engine, ws, flow_id)
    outcome = await gateway.judge_online_sample(ws, run_id=silent, flow_id=flow_id, flow_version=1)
    assert outcome.score is None
    assert "no readable output" in (outcome.error or "")

    # A judge that returns garbage fails soft the same way.
    garbled = await _seed_run(admin_engine, ws, flow_id, output_ref=output_ref)
    gateway.reply = "I refuse to answer in JSON"
    outcome = await gateway.judge_online_sample(ws, run_id=garbled, flow_id=flow_id, flow_version=1)
    assert outcome.score is None
    assert "judge failed" in (outcome.error or "")

    rows = await _sample_rows(admin_engine, ws)
    assert len(rows) == 3
    assert all(row.score is None and row.error for row in rows)


async def _seed_samples(
    admin_engine: AsyncEngine, ws: str, flow_id: str, *, version: int, scores: list[float]
) -> None:
    async with admin_engine.begin() as conn:
        for score in scores:
            await conn.execute(
                text(
                    "INSERT INTO online_eval_samples"
                    " (workspace_id, run_id, flow_id, flow_version, score)"
                    " VALUES (:ws, :run, :flow, :version, :score)"
                ),
                {
                    "ws": ws,
                    "run": str(uuid7()),
                    "flow": flow_id,
                    "version": version,
                    "score": score,
                },
            )


async def test_rollup_flags_drift_once_and_audits(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    drifting = await _seed_flow(admin_engine, ws, eval_score=0.9)
    await _seed_samples(admin_engine, ws, drifting, version=1, scores=[0.5] * 6)

    gateway = PgEvalGateway(
        engine_role_engine, registry=registry, object_store=InMemoryObjectStore()
    )
    result = await gateway.rollup_quality(ws, drift_delta=0.1)

    assert result.rollups == 1
    assert result.drift_alerts == [f"{drifting}:1"]
    async with admin_engine.begin() as conn:
        rollup = (
            await conn.execute(
                text(
                    "SELECT sample_count, avg_score, drift_alert FROM quality_rollups"
                    " WHERE workspace_id = :ws AND flow_id = :flow"
                ),
                {"ws": ws, "flow": drifting},
            )
        ).one()
        audits = (
            await conn.execute(
                text(
                    "SELECT metadata FROM audit_log WHERE workspace_id = :ws"
                    " AND action = 'online_eval.drift_alert' AND target_id = :flow"
                ),
                {"ws": ws, "flow": drifting},
            )
        ).all()
    assert rollup.sample_count == 6
    assert rollup.avg_score == pytest.approx(0.5)
    assert rollup.drift_alert is True
    assert len(audits) == 1
    metadata = audits[0].metadata
    if isinstance(metadata, str):
        metadata = json.loads(metadata)
    assert metadata["flow_version"] == 1
    assert metadata["baseline_score"] == pytest.approx(0.9)
    assert metadata["rolling_score"] == pytest.approx(0.5)

    # Edge-triggered: a second tick while still drifting adds no audit row.
    again = await gateway.rollup_quality(ws, drift_delta=0.1)
    assert again.drift_alerts == []
    async with admin_engine.begin() as conn:
        count = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM audit_log WHERE workspace_id = :ws"
                    " AND action = 'online_eval.drift_alert'"
                ),
                {"ws": ws},
            )
        ).scalar_one()
    assert count == 1


async def test_rollup_needs_baseline_and_minimum_samples(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    # Low score but too few samples: noise, never an alert.
    sparse = await _seed_flow(admin_engine, ws, eval_score=0.9)
    await _seed_samples(admin_engine, ws, sparse, version=1, scores=[0.2] * 3)
    # Low score but no gate baseline (ungated publish): no drift signal.
    ungated = await _seed_flow(admin_engine, ws, eval_score=None)
    await _seed_samples(admin_engine, ws, ungated, version=1, scores=[0.2] * 6)
    # Healthy version well within the delta: rollup lands, no alert.
    healthy = await _seed_flow(admin_engine, ws, eval_score=0.9)
    await _seed_samples(admin_engine, ws, healthy, version=1, scores=[0.85] * 6)

    gateway = PgEvalGateway(
        engine_role_engine, registry=registry, object_store=InMemoryObjectStore()
    )
    result = await gateway.rollup_quality(ws, drift_delta=0.1)

    assert result.rollups == 3
    assert result.drift_alerts == []
    async with admin_engine.begin() as conn:
        flagged = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM quality_rollups WHERE workspace_id = :ws AND drift_alert"
                ),
                {"ws": ws},
            )
        ).scalar_one()
    assert flagged == 0
