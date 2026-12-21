"""`PgEvalGateway` against real Postgres, under the worker role
(`tamtree_engine`) the `EvalRunWorkflow` activities actually run as — this
exercises the 0026 grants (SELECT on the eval tables, UPDATE on `eval_runs`,
INSERT on `runs`) and the RLS tenant fence alongside the behavior."""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import (
    CaseRunRefused,
    CaseTurnResult,
    CaseTurnRun,
    EvalCaseOutcome,
    InMemoryObjectStore,
    draft_definition_key,
    run_options_key,
    tool_calls_key,
    trigger_input_key,
)
from tamtree_kernel import PluginRegistry
from tamtree_kernel.ids import uuid7
from tamtree_server.evals.gateway import PgEvalGateway


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()  # real packs: the "llm" eval judge + the pii detector
    return reg


async def _seed_workspace(admin_engine: AsyncEngine) -> str:
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": workspace_id, "slug": f"evalgw-{workspace_id[:8]}"},
        )
    return workspace_id


async def _seed_suite(
    admin_engine: AsyncEngine,
    workspace_id: str,
    *,
    cases: list[dict[str, Any]],
    judge_profile_name: str | None = None,
) -> tuple[str, list[str]]:
    suite_id = str(uuid7())
    case_ids: list[str] = []
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_suites (id, workspace_id, name, judge_profile_name)"
                " VALUES (:id, :ws, :name, :judge)"
            ),
            {
                "id": suite_id,
                "ws": workspace_id,
                "name": f"suite-{suite_id[-8:]}",
                "judge": judge_profile_name,
            },
        )
        for case in cases:
            case_id = str(uuid7())
            case_ids.append(case_id)
            await conn.execute(
                text(
                    "INSERT INTO eval_cases"
                    " (id, workspace_id, suite_id, name, input, assertions, weight)"
                    " VALUES (:id, :ws, :suite, :name, CAST(:input AS jsonb),"
                    " CAST(:assertions AS jsonb), :weight)"
                ),
                {
                    "id": case_id,
                    "ws": workspace_id,
                    "suite": suite_id,
                    "name": case.get("name", ""),
                    "input": json.dumps(case.get("input", {})),
                    "assertions": json.dumps(case.get("assertions", [])),
                    "weight": case.get("weight", 1),
                },
            )
    return suite_id, case_ids


async def _seed_flow(
    admin_engine: AsyncEngine, workspace_id: str, flow_type: str = "pipeline"
) -> str:
    flow_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flows (id, workspace_id, name, flow_type)"
                " VALUES (:id, :ws, :name, :type)"
            ),
            {"id": flow_id, "ws": workspace_id, "name": f"flow-{flow_id[-8:]}", "type": flow_type},
        )
    return flow_id


async def _seed_eval_run(
    admin_engine: AsyncEngine, workspace_id: str, suite_id: str, flow_id: str
) -> str:
    eval_run_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version)"
                " VALUES (:id, :ws, :suite, :flow, 1)"
            ),
            {"id": eval_run_id, "ws": workspace_id, "suite": suite_id, "flow": flow_id},
        )
    return eval_run_id


def _gateway(
    engine: AsyncEngine, registry: PluginRegistry, store: InMemoryObjectStore
) -> PgEvalGateway:
    return PgEvalGateway(engine, registry=registry, object_store=store)


async def test_load_plan_reads_coordinates_and_flips_running(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    suite_id, case_ids = await _seed_suite(
        admin_engine,
        ws,
        cases=[{"assertions": [{"type": "contains", "value": "a"}]}, {"assertions": []}],
        judge_profile_name="suite-judge",
    )
    flow_id = await _seed_flow(admin_engine, ws)
    eval_run_id = await _seed_eval_run(admin_engine, ws, suite_id, flow_id)

    gateway = _gateway(engine_role_engine, registry, InMemoryObjectStore())
    plan = await gateway.load_plan(ws, eval_run_id)
    assert plan.flow_id == flow_id
    assert plan.flow_version == 1
    assert plan.flow_type == "pipeline"
    assert plan.task_queue == "tq-default"
    assert plan.judge_profile_name == "suite-judge"
    assert plan.case_ids == case_ids  # created_at order

    async with admin_engine.begin() as conn:
        status = (
            await conn.execute(
                text("SELECT status FROM eval_runs WHERE id = :id"), {"id": eval_run_id}
            )
        ).scalar_one()
    assert status == "running"

    # RLS fence: the same row is invisible from another workspace.
    other = await _seed_workspace(admin_engine)
    with pytest.raises(ValueError, match="not found"):
        await gateway.load_plan(other, eval_run_id)


async def test_create_case_run_is_idempotent_and_stages_the_trigger_doc(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    suite_id, case_ids = await _seed_suite(
        admin_engine, ws, cases=[{"input": {"message": "refund order 42"}, "assertions": []}]
    )
    flow_id = await _seed_flow(admin_engine, ws)
    eval_run_id = await _seed_eval_run(admin_engine, ws, suite_id, flow_id)
    store = InMemoryObjectStore()
    gateway = _gateway(engine_role_engine, registry, store)

    run_id = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=case_ids[0], flow_id=flow_id, flow_version=1
    )
    assert isinstance(run_id, str)  # no quota configured — the admit succeeds
    again = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=case_ids[0], flow_id=flow_id, flow_version=1
    )
    assert again == run_id  # replayed, not a second run

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, trigger_type, idempotency_key, input_ref"
                    " FROM runs WHERE id = :id"
                ),
                {"id": run_id},
            )
        ).one()
    assert row.status == "queued"
    assert row.trigger_type == "eval"
    assert row.idempotency_key == f"eval:{eval_run_id}:{case_ids[0]}"
    assert row.input_ref == trigger_input_key(ws, run_id)

    # The child run left exactly one `run.trigger` audit row
    # (the replayed create above rolled its duplicate back with the INSERT).
    async with admin_engine.begin() as conn:
        audit_rows = (
            (
                await conn.execute(
                    text(
                        "SELECT actor_role, metadata FROM audit_log"
                        " WHERE action = 'run.trigger' AND metadata ->> 'run_id' = :run_id"
                    ),
                    {"run_id": run_id},
                )
            )
            .mappings()
            .all()
        )
    assert len(audit_rows) == 1
    assert audit_rows[0]["actor_role"] == "system"
    assert audit_rows[0]["metadata"]["trigger"] == "eval"
    assert audit_rows[0]["metadata"]["eval_run_id"] == eval_run_id
    assert audit_rows[0]["metadata"]["case_id"] == case_ids[0]
    assert await store.get_json(row.input_ref) == {
        "main": [{"json": {"message": "refund order 42"}}]
    }


async def _seed_terminal_run(
    admin_engine: AsyncEngine,
    store: InMemoryObjectStore,
    ws: str,
    flow_id: str,
    *,
    status: str = "succeeded",
    output: dict[str, Any] | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> str:
    run_id = str(uuid7())
    output_ref = f"ws/{ws}/runs/{run_id}/steps/final/output.json" if output is not None else None
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type, output_ref, started_at, completed_at)"
                " VALUES (:id, :ws, :flow, 1, CAST(:status AS run_status), 'eval', :output_ref,"
                " now() - interval '2 seconds', now())"
            ),
            {"id": run_id, "ws": ws, "flow": flow_id, "status": status, "output_ref": output_ref},
        )
    if output is not None and output_ref is not None:
        await store.put_json(output_ref, {"main": [{"json": output}]})
    if tool_calls is not None:
        await store.put_json(tool_calls_key(ws, run_id), tool_calls)
    return run_id


async def test_evaluate_case_run_checks_assertions_against_the_finished_run(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    _suite_id, case_ids = await _seed_suite(
        admin_engine,
        ws,
        cases=[
            {
                "name": "passes",
                "input": {"message": "refund order 42"},
                "assertions": [
                    {"type": "contains", "value": "approved"},
                    {"type": "tool_called", "tool": "crm.lookup", "args": {"order": 42}},
                    {"type": "tool_not_called", "tool": "slack.post"},
                    {"type": "max_latency_ms", "limit": 60000},
                    {"type": "equals", "path": "verdict", "value": "ok"},
                ],
                "weight": 2,
            },
            {"name": "fails", "assertions": [{"type": "contains", "value": "nope"}]},
            {"name": "judgeless", "assertions": [{"type": "judge", "rubric": "Helpful?"}]},
        ],
    )
    store = InMemoryObjectStore()
    gateway = _gateway(engine_role_engine, registry, store)
    run_id = await _seed_terminal_run(
        admin_engine,
        store,
        ws,
        flow_id,
        output={"answer": "Refund approved for order 42.", "verdict": "ok"},
        tool_calls=[{"name": "crm.lookup", "args": {"order": 42}, "key": "k1", "mocked": False}],
    )

    passing = await gateway.evaluate_case_run(
        ws,
        case_id=case_ids[0],
        run_id=run_id,
        judge_profile_name=None,
        run_status="succeeded",
    )
    assert passing.passed, passing.results
    assert passing.weight == 2.0
    assert {item["type"] for item in passing.results} == {
        "contains",
        "tool_called",
        "tool_not_called",
        "max_latency_ms",
        "equals",
    }

    failing = await gateway.evaluate_case_run(
        ws, case_id=case_ids[1], run_id=run_id, judge_profile_name=None, run_status="succeeded"
    )
    assert not failing.passed
    assert failing.results[0]["type"] == "contains"
    assert not failing.results[0]["passed"]

    # No judge profile configured anywhere: the judge assertion FAILS closed
    # (the "llm" judge is registered, but no chat seam resolves).
    judgeless = await gateway.evaluate_case_run(
        ws, case_id=case_ids[2], run_id=run_id, judge_profile_name=None, run_status="succeeded"
    )
    assert not judgeless.passed
    assert "no eval judge model configured" in (judgeless.results[0]["detail"] or "")

    # A failed child run fails the whole case without touching assertions.
    failed_run = await _seed_terminal_run(admin_engine, store, ws, flow_id, status="failed")
    crashed = await gateway.evaluate_case_run(
        ws,
        case_id=case_ids[0],
        run_id=failed_run,
        judge_profile_name=None,
        run_status="failed",
        run_error="boom",
    )
    assert not crashed.passed
    assert crashed.detail == "case run failed: boom"
    assert crashed.results == []


async def test_record_results_scores_weighted_and_marks_terminal(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    suite_id, _ = await _seed_suite(admin_engine, ws, cases=[{"assertions": []}])
    eval_run_id = await _seed_eval_run(admin_engine, ws, suite_id, flow_id)
    gateway = _gateway(engine_role_engine, registry, InMemoryObjectStore())

    score = await gateway.record_results(
        ws,
        eval_run_id,
        outcomes=[
            EvalCaseOutcome(case_id="c1", passed=True, weight=3.0),
            EvalCaseOutcome(case_id="c2", passed=False, weight=1.0),
        ],
    )
    assert score == 0.75  # weighted pass-rate, not a plain average

    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, score, error, results, completed_at"
                    " FROM eval_runs WHERE id = :id"
                ),
                {"id": eval_run_id},
            )
        ).one()
    assert row.status == "succeeded"
    assert row.score == 0.75
    assert row.error is None
    assert row.completed_at is not None
    results = row.results if isinstance(row.results, list) else json.loads(row.results)
    assert [item["case_id"] for item in results] == ["c1", "c2"]

    # The failure path records the error and no score.
    failed_eval = await _seed_eval_run(admin_engine, ws, suite_id, flow_id)
    assert await gateway.record_results(ws, failed_eval, outcomes=[], error="flow gone") == 0.0
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text("SELECT status, score, error FROM eval_runs WHERE id = :id"),
                {"id": failed_eval},
            )
        ).one()
    assert row.status == "failed"
    assert row.score is None
    assert row.error == "flow gone"


# -- Step Workbench 2.2-2.4: workflow cases ------------------------------------


async def _seed_fixture_case(
    admin_engine: AsyncEngine, ws: str, fixture: dict[str, Any], assertions: list[Any]
) -> str:
    suite_id, _ = await _seed_suite(admin_engine, ws, cases=[])
    case_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_cases (id, workspace_id, suite_id, assertions, fixture)"
                " VALUES (:id, :ws, :suite, CAST(:a AS jsonb), CAST(:f AS jsonb))"
            ),
            {
                "id": case_id,
                "ws": ws,
                "suite": suite_id,
                "a": json.dumps(assertions),
                "f": json.dumps(fixture),
            },
        )
    return case_id


#: A draft the fixture case below fits: its stub's step and port, its kept
#: setting's step, and its variable all exist.
ROUTE_AND_SEND: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {"id": "route", "type": "tamtree.if", "position": [1.0, 0.0]},
        {"id": "send", "type": "tamtree.gmail_send", "position": [2.0, 0.0]},
    ],
    "connections": [
        {"from_node": "start", "to_node": "route"},
        {"from_node": "route", "from_port": "true", "to_node": "send"},
    ],
    "nodes_in_order": ["start", "route", "send"],
    "variables": [{"name": "tier", "type": "string"}],
}


async def test_a_fixture_case_on_a_draft_eval_run_stages_its_options_and_snapshot(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    case_id = await _seed_fixture_case(
        admin_engine,
        ws,
        {
            "v": 1,
            "trigger": {"items": [{"json": {"invoice": 7}}]},
            "mocks": {"route": {"port": "false", "items": [{"json": {}}]}},
            "variables": {"tier": "gold"},
            "overrides": {"send": {"subject": "Final notice"}},
        },
        [],
    )
    suite_id = await _scalar(
        admin_engine, "SELECT suite_id FROM eval_cases WHERE id = :id", case_id
    )
    store = InMemoryObjectStore()
    snapshot_key = f"ws/{ws}/eval-runs/x/definition.json"
    await store.put_json(snapshot_key, ROUTE_AND_SEND)
    eval_run_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version,"
                " definition_ref) VALUES (:id, :ws, :suite, :flow, 0, :ref)"
            ),
            {"id": eval_run_id, "ws": ws, "suite": suite_id, "flow": flow_id, "ref": snapshot_key},
        )
    gateway = _gateway(engine_role_engine, registry, store)
    run_id = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=case_id, flow_id=flow_id, flow_version=0
    )
    assert isinstance(run_id, str)
    assert await store.get_json(run_options_key(ws, run_id)) == {
        "mocks": {"route": {"port": "false", "items": [{"json": {}}]}},
        "variables": {"tier": "gold"},
        "overrides": {"send": {"subject": "Final notice"}},
        "dry_run": True,
    }
    assert await store.get_json(draft_definition_key(ws, run_id)) == ROUTE_AND_SEND


async def test_a_case_that_no_longer_fits_the_draft_is_refused_before_any_run(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A kept setting the step no longer has, a
    stub on a step that's gone: the case fails with both, and no run is made."""
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    case_id = await _seed_fixture_case(
        admin_engine,
        ws,
        {
            "v": 1,
            "trigger": {"items": []},
            "mocks": {"gone": {"items": []}},
            "overrides": {"send": {"subjekt": "Final notice"}},
        },
        [],
    )
    suite_id = await _scalar(
        admin_engine, "SELECT suite_id FROM eval_cases WHERE id = :id", case_id
    )
    store = InMemoryObjectStore()
    snapshot_key = f"ws/{ws}/eval-runs/y/definition.json"
    await store.put_json(snapshot_key, ROUTE_AND_SEND)
    eval_run_id = str(uuid7())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version,"
                " definition_ref) VALUES (:id, :ws, :suite, :flow, 0, :ref)"
            ),
            {"id": eval_run_id, "ws": ws, "suite": suite_id, "flow": flow_id, "ref": snapshot_key},
        )
    gateway = _gateway(engine_role_engine, registry, store)
    refused = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=case_id, flow_id=flow_id, flow_version=0
    )
    assert isinstance(refused, CaseRunRefused)
    assert "no step `gone`" in refused.detail
    assert "no setting `subjekt`" in refused.detail
    async with admin_engine.begin() as conn:
        made = (
            await conn.execute(
                text("SELECT count(*) FROM runs WHERE idempotency_key = :key"),
                {"key": f"eval:{eval_run_id}:{case_id}"},
            )
        ).scalar_one()
    assert made == 0


async def test_an_eval_run_replays_only_pins_on_steps_that_send(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Of the pins a case saved from a run, an Evals run replays
    those on steps that send something and those marked Keep in Evals; the
    rest run, so the case tests them. An unpinned step runs."""
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    recorded = {"params": {}, "at_run": "r1"}
    store = InMemoryObjectStore()
    snapshot_key = f"ws/{ws}/eval-runs/z/definition.json"
    await store.put_json(snapshot_key, ROUTE_AND_SEND)
    gateway = _gateway(engine_role_engine, registry, store)
    staged: list[set[str]] = []
    for route_in_evals, send_replay in ((False, True), (True, False)):
        case_id = await _seed_fixture_case(
            admin_engine,
            ws,
            {
                "v": 1,
                "trigger": {"items": []},
                "mocks": {
                    "route": {"port": "true", "items": [{"json": {}}], "recorded": recorded}
                    | ({"in_evals": True} if route_in_evals else {}),
                    "send": {"items": [{"json": {"id": "m1"}}], "recorded": recorded}
                    | ({} if send_replay else {"replay": False}),
                },
            },
            [],
        )
        suite_id = await _scalar(
            admin_engine, "SELECT suite_id FROM eval_cases WHERE id = :id", case_id
        )
        eval_run_id = str(uuid7())
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version,"
                    " definition_ref) VALUES (:id, :ws, :suite, :flow, 0, :ref)"
                ),
                {
                    "id": eval_run_id,
                    "ws": ws,
                    "suite": suite_id,
                    "flow": flow_id,
                    "ref": snapshot_key,
                },
            )
        run_id = await gateway.create_case_run(
            ws, eval_run_id=eval_run_id, case_id=case_id, flow_id=flow_id, flow_version=0
        )
        assert isinstance(run_id, str)
        options = await store.get_json(run_options_key(ws, run_id))
        staged.append(set((options or {}).get("mocks", {})))
    assert staged == [{"send"}, {"route"}]


async def _scalar(engine: AsyncEngine, sql: str, value: str) -> str:
    async with engine.begin() as conn:
        return str((await conn.execute(text(sql), {"id": value})).scalar_one())


async def test_step_checks_read_only_the_mentioned_steps_and_a_failed_run_is_evaluated(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws)
    case_id = await _seed_fixture_case(
        admin_engine,
        ws,
        {"v": 1, "scope": {"kind": "step", "node": "charge"}},
        [
            {"type": "step_status", "step": "charge", "status": "failed"},
            {"type": "error_matches", "step": "charge", "pattern": "declined"},
            {"type": "equals", "step": "send", "source": "sent", "path": "to", "value": "a@b.c"},
        ],
    )
    store = InMemoryObjectStore()
    run_id = await _seed_terminal_run(admin_engine, store, ws, flow_id, status="failed")
    async with admin_engine.begin() as conn:
        for index, (node, status, sent, error) in enumerate(
            [
                ("send", "succeeded", {"to": "a@b.c", "dry_run": True}, None),
                ("charge", "failed", None, {"message": "card declined"}),
            ]
        ):
            await conn.execute(
                text(
                    "INSERT INTO run_steps (run_id, workspace_id, step_index, node_id,"
                    " node_type, status, sent, error)"
                    " VALUES (:run, :ws, :i, :node, 't', :status, CAST(:sent AS jsonb),"
                    " CAST(:error AS jsonb))"
                ),
                {
                    "run": run_id,
                    "ws": ws,
                    "i": index,
                    "node": node,
                    "status": status,
                    "sent": json.dumps(sent) if sent else None,
                    "error": json.dumps(error) if error else None,
                },
            )
    gateway = _gateway(engine_role_engine, registry, store)
    outcome = await gateway.evaluate_case_run(
        ws,
        case_id=case_id,
        run_id=run_id,
        judge_profile_name=None,
        run_status="failed",
        run_error="card declined",
    )
    assert outcome.passed, outcome.results


# -- Conversation cases of several turns ---------------------------------------

_TURNS = {
    "turns": [
        {"message": "@research the vendor is Acme"},
        {"message": "thanks"},
        {"message": "@research which vendor?", "new_topic": True},
    ]
}


async def test_a_case_of_several_turns_gets_one_run_per_turn(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    suite_id, (case_id,) = await _seed_suite(admin_engine, ws, cases=[{"input": _TURNS}])
    flow_id = await _seed_flow(admin_engine, ws, "crew")
    eval_run_id = await _seed_eval_run(admin_engine, ws, suite_id, flow_id)
    store = InMemoryObjectStore()
    gateway = _gateway(engine_role_engine, registry, store)

    turns = []
    for turn in range(3):
        created = await gateway.create_case_run(
            ws,
            eval_run_id=eval_run_id,
            case_id=case_id,
            flow_id=flow_id,
            flow_version=1,
            turn=turn,
        )
        assert isinstance(created, CaseTurnRun)
        turns.append(created)
    assert [t.message for t in turns] == [
        "@research the vendor is Acme",
        "thanks",
        "@research which vendor?",
    ]
    assert {t.turns for t in turns} == {3}
    # One thread per topic: the new topic starts a fresh one.
    assert turns[0].conversation_id == turns[1].conversation_id != turns[2].conversation_id
    assert len({t.run_id for t in turns}) == 3
    # A retried turn finds its run, on the same thread.
    again = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=case_id, flow_id=flow_id, flow_version=1, turn=1
    )
    assert again == turns[1]

    async with admin_engine.begin() as conn:
        keys = (
            await conn.execute(
                text("SELECT idempotency_key FROM runs WHERE id = ANY(CAST(:ids AS uuid[]))"),
                {"ids": [t.run_id for t in turns]},
            )
        ).scalars()
        conversations = await conn.execute(
            text("SELECT count(*) FROM conversations WHERE id = CAST(:id AS uuid)"),
            {"id": turns[0].conversation_id},
        )
        assert conversations.scalar_one() == 0  # never a real thread
    base = f"eval:{eval_run_id}:{case_id}"
    assert set(keys) == {base, f"{base}:t1", f"{base}:t2"}
    assert await store.get_json(trigger_input_key(ws, turns[2].run_id)) == {
        "main": [{"json": {"message": "@research which vendor?"}}]
    }


async def test_a_case_of_several_turns_is_refused_without_a_crew_or_with_bad_turns(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    suite_id, (good, bad) = await _seed_suite(
        admin_engine, ws, cases=[{"input": _TURNS}, {"input": {"turns": [{"message": ""}]}}]
    )
    pipeline = await _seed_flow(admin_engine, ws)
    crew = await _seed_flow(admin_engine, ws, "crew")
    gateway = _gateway(engine_role_engine, registry, InMemoryObjectStore())

    on_pipeline = await gateway.create_case_run(
        ws,
        eval_run_id=await _seed_eval_run(admin_engine, ws, suite_id, pipeline),
        case_id=good,
        flow_id=pipeline,
        flow_version=1,
    )
    assert on_pipeline == CaseRunRefused(
        detail="a conversation case of several turns runs against a crew"
    )
    malformed = await gateway.create_case_run(
        ws,
        eval_run_id=await _seed_eval_run(admin_engine, ws, suite_id, crew),
        case_id=bad,
        flow_id=crew,
        flow_version=1,
    )
    assert isinstance(malformed, CaseRunRefused)
    assert malformed.detail.startswith("the case's turns are not valid")


async def test_a_case_of_several_turns_checks_each_assertion_on_its_turn(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws = await _seed_workspace(admin_engine)
    flow_id = await _seed_flow(admin_engine, ws, "crew")
    _suite, (case_id,) = await _seed_suite(
        admin_engine,
        ws,
        cases=[
            {
                "input": _TURNS,
                "assertions": [
                    {"type": "tool_called", "tool": "task", "args": {"member": "research"}},
                    {"type": "tool_not_called", "tool": "task", "turn": 2},
                    {"type": "contains", "value": "Acme"},
                ],
            }
        ],
    )
    store = InMemoryObjectStore()
    delegated = [{"name": "task", "args": {"member": "research", "brief": "x"}, "key": "k"}]
    runs = [
        await _seed_terminal_run(admin_engine, store, ws, flow_id, tool_calls=delegated),
        await _seed_terminal_run(admin_engine, store, ws, flow_id, tool_calls=[]),
        await _seed_terminal_run(admin_engine, store, ws, flow_id, tool_calls=delegated),
    ]
    gateway = _gateway(engine_role_engine, registry, store)

    outcome = await gateway.evaluate_case_run(
        ws,
        case_id=case_id,
        run_id=runs[-1],
        judge_profile_name=None,
        run_status="succeeded",
        answer="The vendor is Acme.",
        turns=[
            CaseTurnResult(run_id=runs[0], answer="Noted."),
            CaseTurnResult(run_id=runs[1], answer="You're welcome."),
            CaseTurnResult(run_id=runs[2], answer="The vendor is Acme."),
        ],
    )
    assert outcome.passed, outcome.results
    assert outcome.run_id == runs[-1]


def _ask_crew(*handles: str) -> dict[str, Any]:
    """A crew the way Ask generates one (`ask.crew.build_definition`)."""
    return {
        "flow_type": "crew",
        "nodes": [
            {
                "id": "lead",
                "type": "tamtree.agent",
                "position": [0.0, 0.0],
                "params": {
                    "instructions": "Ask",
                    "members": [{"name": h, "description": h, "agent_id": h} for h in handles],
                },
            }
        ],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


async def test_an_ask_case_reads_like_a_message_from_the_drawer(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Against an assistant, each message carries the context lines Ask's
    routes add (`@handle` routed, page named), and a case that fixes its
    roster runs the crew built for it."""
    from tamtree_server.ask.crew import case_definition_ref

    ws = await _seed_workspace(admin_engine)
    page = {"path": "/runs/r-1", "title": "Run r-1 (Failed)"}
    suite_id, (paged, fixed, unprepared) = await _seed_suite(
        admin_engine,
        ws,
        cases=[
            {"input": {"turns": [{"message": "@research why?"}], "ask": {"page": page}}},
            {
                "input": {
                    "message": "@research or @billing: refund 1042",
                    "ask": {"agents": ["billing"]},
                }
            },
            {"input": {"message": "hi", "ask": {"agents": ["ops"]}}},
        ],
    )
    flow_id = await _seed_flow(admin_engine, ws, "crew")
    eval_run_id = str(uuid7())
    ref = f"ws/{ws}/eval-runs/{eval_run_id}/definition.json"
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE flows SET owner_kind = 'assistant' WHERE id = :id"), {"id": flow_id}
        )
        await conn.execute(
            text(
                "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version,"
                " definition_ref) VALUES (:id, :ws, :suite, :flow, 0, :ref)"
            ),
            {"id": eval_run_id, "ws": ws, "suite": suite_id, "flow": flow_id, "ref": ref},
        )
    store = InMemoryObjectStore()
    await store.put_json(ref, _ask_crew("research", "billing"))
    await store.put_json(case_definition_ref(ref, fixed), _ask_crew("billing"))
    gateway = _gateway(engine_role_engine, registry, store)

    turn = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=paged, flow_id=flow_id, flow_version=0
    )
    assert isinstance(turn, CaseTurnRun)
    assert turn.message == (
        "@research why?\n\n<ask-context>\n"
        "Routing: hand this to member `research`.\n"
        "Page: the person is looking at Run r-1 (Failed) (/runs/r-1).\n"
        "</ask-context>"
    )
    assert await store.get_json(draft_definition_key(ws, turn.run_id)) == _ask_crew(
        "research", "billing"
    )

    run_id = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=fixed, flow_id=flow_id, flow_version=0
    )
    assert isinstance(run_id, str)
    # Only the case's own member is routed; `ask` stays out of the trigger doc.
    assert await store.get_json(trigger_input_key(ws, run_id)) == {
        "main": [
            {
                "json": {
                    "message": "@research or @billing: refund 1042\n\n<ask-context>\n"
                    "Routing: hand this to member `billing`.\n</ask-context>"
                }
            }
        ]
    }
    assert await store.get_json(draft_definition_key(ws, run_id)) == _ask_crew("billing")

    refused = await gateway.create_case_run(
        ws, eval_run_id=eval_run_id, case_id=unprepared, flow_id=flow_id, flow_version=0
    )
    assert refused == CaseRunRefused(
        detail="this case's crew was not prepared; start the eval run again"
    )

    # Any other crew ignores `ask`: the message runs as written.
    plain = await _seed_flow(admin_engine, ws, "crew")
    other = await gateway.create_case_run(
        ws,
        eval_run_id=await _seed_eval_run(admin_engine, ws, suite_id, plain),
        case_id=paged,
        flow_id=plain,
        flow_version=1,
    )
    assert isinstance(other, CaseTurnRun) and other.message == "@research why?"
