"""The automatic half — a detector a workspace has opted in seeds an
eval case the moment it catches something.

These run the gateway path directly, because that is where the worker meets
it: `record_event` is what both guardrail tiers call, and the seeding hangs
off that write without being allowed to endanger it.
"""

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel.guardrails import GuardrailEventRecord
from tamtree_server.guardrails.gateway import PgGuardrailGateway
from tamtree_server.guardrails.seeding import SUITE_NAME


async def _seed_caught_run(
    admin_engine: AsyncEngine, store: InMemoryObjectStore, *, with_step: bool = True
) -> tuple[str, str]:
    """A workspace with one finished run that left both payloads behind."""
    workspace_id, flow_id, run_id = (str(uuid.uuid4()) for _ in range(3))
    input_ref = f"ws/{workspace_id}/runs/{run_id}/trigger.json"
    step_ref = f"ws/{workspace_id}/runs/{run_id}/steps/agent/output.json"
    await store.put_json(input_ref, {"main": [{"json": {"question": "what is the key?"}}]})
    await store.put_json(step_ref, {"main": [{"json": {"text": "the key is sk-SECRET"}}]})
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'seed', :slug)"),
            {"id": workspace_id, "slug": f"seed-{workspace_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'Caught')"),
            {"id": flow_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, flow_version, status,"
                " trigger_type, input_ref)"
                " VALUES (:id, :ws, :flow, 1, 'succeeded', 'api', :input_ref)"
            ),
            {"id": run_id, "ws": workspace_id, "flow": flow_id, "input_ref": input_ref},
        )
        if with_step:
            await conn.execute(
                text(
                    "INSERT INTO run_steps (workspace_id, run_id, node_id, node_type,"
                    " step_index, status, output_ref)"
                    " VALUES (:ws, :run, 'agent', 'tamtree.llm_chat', 0, 'succeeded', :ref)"
                ),
                {"ws": workspace_id, "run": run_id, "ref": step_ref},
            )
    return workspace_id, run_id


async def _opt_in(admin_engine: AsyncEngine, workspace_id: str, detector: str = "pii") -> None:
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO guardrails (workspace_id, detector, auto_seed)"
                " VALUES (:ws, :detector, true)"
            ),
            {"ws": workspace_id, "detector": detector},
        )


def _record(workspace_id: str, run_id: str | None, **over: Any) -> GuardrailEventRecord:
    fields: dict[str, Any] = {
        "workspace_id": workspace_id,
        "run_id": run_id,
        "step_id": "agent",
        "detector": "pii",
        "direction": "out",
        "tier": "inline",
        "action": "redact",
        "detail": "matched ssn 123-45-6789",
    }
    return GuardrailEventRecord(**(fields | over))


async def _cases(admin_engine: AsyncEngine, workspace_id: str) -> list[Any]:
    async with admin_engine.begin() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT c.id, c.name, c.source, c.source_run_id, c.assertions,"
                        " s.name AS suite_name FROM eval_cases c"
                        " JOIN eval_suites s ON s.id = c.suite_id"
                        " WHERE c.workspace_id = :ws"
                    ),
                    {"ws": workspace_id},
                )
            ).all()
        )


async def test_an_opted_in_detector_seeds_a_case_when_it_catches_something(
    admin_engine: AsyncEngine,
) -> None:
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id)

    gateway = PgGuardrailGateway(admin_engine, object_store=store)
    await gateway.record_event(_record(workspace_id, run_id))

    (case,) = await _cases(admin_engine, workspace_id)
    assert case.source == "guardrail"
    assert str(case.source_run_id) == run_id
    # Lazily created, and named for what it is.
    assert case.suite_name == SUITE_NAME


async def test_the_same_run_seeds_exactly_one_case(admin_engine: AsyncEngine) -> None:
    """A detector fires on every step of a chatty run; the loop is supposed to
    give the suite one regression test, not forty copies of it."""
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id)
    gateway = PgGuardrailGateway(admin_engine, object_store=store)

    for _ in range(3):
        await gateway.record_event(_record(workspace_id, run_id))

    assert len(await _cases(admin_engine, workspace_id)) == 1


async def test_a_detector_that_was_not_opted_in_seeds_nothing(
    admin_engine: AsyncEngine,
) -> None:
    """Default off. A workspace turns the loop on for a check it trusts, one
    check at a time."""
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id, detector="injection_heuristics")

    await PgGuardrailGateway(admin_engine, object_store=store).record_event(
        _record(workspace_id, run_id)
    )

    assert await _cases(admin_engine, workspace_id) == []


async def test_a_noted_allow_and_a_detector_error_seed_nothing(
    admin_engine: AsyncEngine,
) -> None:
    """An `allow` caught nothing to test for, and a detector *error* means the
    check never ran — a case asserting either would assert a fiction."""
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id)
    gateway = PgGuardrailGateway(admin_engine, object_store=store)

    await gateway.record_event(_record(workspace_id, run_id, action="allow"))
    await gateway.record_event(_record(workspace_id, run_id, detector_error=True, action="block"))

    assert await _cases(admin_engine, workspace_id) == []


async def test_the_case_replays_the_input_and_never_quotes_the_match(
    admin_engine: AsyncEngine,
) -> None:
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id)

    await PgGuardrailGateway(admin_engine, object_store=store).record_event(
        _record(workspace_id, run_id)
    )

    (case,) = await _cases(admin_engine, workspace_id)
    import json as _json

    rendered = _json.dumps(case.assertions)
    # The caught response is context for the judge...
    assert "sk-SECRET" in rendered
    # ...but the detector's `detail` is the matched text and stays out of a
    # prompt that ships to a judge model on every eval run.
    assert "123-45-6789" not in rendered


async def test_a_crew_verdict_falls_back_to_the_runs_own_output(
    admin_engine: AsyncEngine,
) -> None:
    """A crew segment records no `run_steps` row, so the step the verdict names
    (`crew`) cannot be looked up — the run's own output is the response the
    check saw."""
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store, with_step=False)
    output_ref = f"ws/{workspace_id}/runs/{run_id}/output.json"
    await store.put_json(output_ref, {"main": [{"json": {"text": "crew said something odd"}}]})
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE runs SET output_ref = :ref WHERE id = :id"),
            {"ref": output_ref, "id": run_id},
        )
    await _opt_in(admin_engine, workspace_id)

    await PgGuardrailGateway(admin_engine, object_store=store).record_event(
        _record(workspace_id, run_id, step_id="crew")
    )

    (case,) = await _cases(admin_engine, workspace_id)
    import json as _json

    assert "crew said something odd" in _json.dumps(case.assertions)


async def test_a_run_with_no_payloads_left_seeds_nothing_and_still_records(
    admin_engine: AsyncEngine,
) -> None:
    """Retention reclaims payloads long before the log ages out. The verdict is
    still logged — seeding is the optional half."""
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id)
    async with admin_engine.begin() as conn:
        await conn.execute(text("UPDATE runs SET input_ref = NULL WHERE id = :id"), {"id": run_id})

    await PgGuardrailGateway(admin_engine, object_store=store).record_event(
        _record(workspace_id, run_id)
    )

    assert await _cases(admin_engine, workspace_id) == []
    async with admin_engine.begin() as conn:
        logged = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM guardrail_events WHERE workspace_id = :ws"
                    " AND created_at >= now() - interval '1 hour'"
                ),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert logged == 1


async def test_seeding_never_fails_the_guardrail_write(admin_engine: AsyncEngine) -> None:
    """The posture the whole feature depends on: the decision is what the tier
    owes the run. An object store that raises must cost the case, not the
    verdict — and not the run."""
    workspace_id, run_id = await _seed_caught_run(admin_engine, InMemoryObjectStore())
    await _opt_in(admin_engine, workspace_id)

    class Exploding(InMemoryObjectStore):
        async def get_json(self, key: str) -> Any:
            raise RuntimeError("object store down")

    await PgGuardrailGateway(admin_engine, object_store=Exploding()).record_event(
        _record(workspace_id, run_id)
    )

    assert await _cases(admin_engine, workspace_id) == []
    async with admin_engine.begin() as conn:
        status = (
            await conn.execute(text("SELECT trust_status FROM runs WHERE id = :id"), {"id": run_id})
        ).scalar_one()
    # ...and the rest of `record_event` still happened.
    assert str(status) == "redacted"


async def test_a_worker_without_an_object_store_seeds_nothing(
    admin_engine: AsyncEngine,
) -> None:
    """The CLI local runner and the kernel smoke boot without one; the tier
    still records its decisions."""
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id)

    await PgGuardrailGateway(admin_engine).record_event(_record(workspace_id, run_id))

    assert await _cases(admin_engine, workspace_id) == []


async def test_the_worker_role_can_seed(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """The tiers write as `tamtree_engine` under forced RLS, so the suite
    upsert and the case insert need that role's grants — a missing one would
    fail only in production."""
    store = InMemoryObjectStore()
    workspace_id, run_id = await _seed_caught_run(admin_engine, store)
    await _opt_in(admin_engine, workspace_id)

    await PgGuardrailGateway(engine_role_engine, object_store=store).record_event(
        _record(workspace_id, run_id)
    )

    assert len(await _cases(admin_engine, workspace_id)) == 1
