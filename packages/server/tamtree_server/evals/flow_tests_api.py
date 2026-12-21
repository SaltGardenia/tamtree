"""A flow's own tests: `/api/flows/{flow_id}/eval-suites` and `/test-cases/…`.

The per-flow view of the eval suites in `evals.api`: the flow's suite (made on
first use), its cases with their last results, a case template, and new cases
by hand, from a run or from pinned step outputs.
"""

from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_evals import (
    FixtureMock,
    FixtureScope,
    FixtureTrigger,
    FlowFixture,
)
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.authz import AuthzDep
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.evals.api import (
    _CASE_COLUMNS,
    EvalCaseCreate,
    EvalCaseOut,
    EvalSuiteOut,
    FlowDraft,
    SeededEvalCaseOut,
    SeedFromRun,
    _as_json,
    _case_out,
    _fetch_suite,
    _flow_draft,
    _manifests,
    _require_flow,
    create_case,
    seed_case_from_run,
)
from tamtree_server.evals.case_template import case_template, template_filename
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import ApiError, DepsDep

__all__ = ["ensure_flow_suite", "flow_tests_router"]


# -- A flow's own tests ------------------------------------

flow_tests_router = APIRouter(prefix="/api/flows", dependencies=[Depends(require_workspace)])


class CaseLastResult(BaseModel):
    eval_run_id: str
    passed: bool
    detail: str | None = None
    #: The first failing check's detail, for the bench's "first failing check".
    first_failure: str | None = None
    #: What the verdict ran on — a published version, or
    #: 0 for the draft — so a result never reads as the draft's when it isn't.
    flow_version: int = 0


class FlowCaseOut(EvalCaseOut):
    last: CaseLastResult | None = None


class FlowSuiteOut(BaseModel):
    suite: EvalSuiteOut
    cases: list[FlowCaseOut] = Field(default_factory=list)
    #: A shared gate suite is run-only in the editor; its payloads can be
    #: copied into the flow's own suite.
    run_only: bool = False
    threshold: float | None = None


class FlowSuitesOut(BaseModel):
    #: The flow's `flow_tests` suite, or null until it saves its first case.
    own: FlowSuiteOut | None = None
    gates: list[FlowSuiteOut] = Field(default_factory=list)


async def _last_results(conn: AsyncConnection, suite_id: str) -> dict[str, CaseLastResult]:
    """Each case's verdict in the suite's newest finished eval run that ran it
    (a run on a subset only speaks for its cases)."""
    rows = (
        await conn.execute(
            text(
                "SELECT id, flow_version, results FROM eval_runs"
                " WHERE suite_id = :id AND status = 'succeeded'"
                " ORDER BY id DESC LIMIT 20"
            ),
            {"id": suite_id},
        )
    ).all()
    last: dict[str, CaseLastResult] = {}
    for row in rows:
        for outcome in _as_json(row.results, []):
            if not isinstance(outcome, dict) or outcome.get("case_id") in last:
                continue
            failing = next((r for r in outcome.get("results") or [] if not r.get("passed")), None)
            last[str(outcome.get("case_id"))] = CaseLastResult(
                eval_run_id=str(row.id),
                passed=bool(outcome.get("passed")),
                detail=outcome.get("detail"),
                first_failure=(failing or {}).get("detail") if failing else outcome.get("detail"),
                flow_version=int(row.flow_version),
            )
    return last


async def _flow_suite(
    conn: AsyncConnection, suite_id: str, draft: FlowDraft | None, **extra: Any
) -> FlowSuiteOut:
    suite = await _fetch_suite(conn, suite_id)
    rows = (
        await conn.execute(
            text(
                f"SELECT {_CASE_COLUMNS} FROM eval_cases WHERE suite_id = :id ORDER BY created_at"
            ),
            {"id": suite_id},
        )
    ).all()
    last = await _last_results(conn, suite_id)
    cases = [
        FlowCaseOut(**_case_out(row, draft).model_dump(), last=last.get(str(row.id)))
        for row in rows
    ]
    return FlowSuiteOut(suite=suite, cases=cases, **extra)


@flow_tests_router.get("/{flow_id}/eval-suites")
async def list_flow_suites(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> FlowSuitesOut:
    """Everything the editor's Test with menu and case strip read (2.5): the
    flow's own suite with each case's last result, and the shared suites that
    gate its publish (run-only here)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_flow(conn, flow_id)
        draft = await _flow_draft(conn, flow_id, _manifests(deps))
        own_id = (
            await conn.execute(
                text("SELECT id FROM eval_suites WHERE flow_id = :id AND kind = 'flow_tests'"),
                {"id": flow_id},
            )
        ).scalar_one_or_none()
        own = await _flow_suite(conn, str(own_id), draft) if own_id is not None else None
        gate_rows = (
            await conn.execute(
                text(
                    "SELECT suite_id, threshold FROM promotion_gates WHERE flow_id = :id"
                    " ORDER BY created_at"
                ),
                {"id": flow_id},
            )
        ).all()
        gates = [
            await _flow_suite(
                conn,
                str(gate.suite_id),
                None,
                run_only=str(gate.suite_id) != str(own_id),
                threshold=float(gate.threshold),
            )
            for gate in gate_rows
        ]
    return FlowSuitesOut(own=own, gates=gates)


async def ensure_flow_suite(conn: AsyncConnection, workspace_id: str, flow_id: str) -> str:
    """The flow's `flow_tests` suite id, created on first use ("Tests · <flow>")."""
    flow = await _require_flow(conn, flow_id)
    await conn.execute(
        text(
            "INSERT INTO eval_suites (id, workspace_id, name, description, kind, flow_id)"
            " VALUES (:id, :ws, :name, '', 'flow_tests', :flow_id)"
            " ON CONFLICT (flow_id) WHERE kind = 'flow_tests' DO NOTHING"
        ),
        {
            "id": str(uuid7()),
            "ws": workspace_id,
            "name": f"Tests · {flow.name}",
            "flow_id": flow_id,
        },
    )
    suite_id = (
        await conn.execute(
            text("SELECT id FROM eval_suites WHERE flow_id = :id AND kind = 'flow_tests'"),
            {"id": flow_id},
        )
    ).scalar_one()
    return str(suite_id)


@flow_tests_router.get("/{flow_id}/test-cases/template")
async def flow_case_template(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """A YAML template for writing this flow's test cases by hand: an
    `EvalSuite` with one example case, its steps and variables named in
    comments, stamped with the draft it was written from."""
    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _require_flow(conn, flow_id)
        draft = await _flow_draft(conn, flow_id, _manifests(deps))
    if draft is None or draft.definition is None:
        raise ApiError(
            409, "conflict", "the flow's draft doesn't validate, so no template can be made"
        )
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    body = case_template(str(flow.name), draft.definition, manifests)
    return Response(
        content=body,
        media_type="application/yaml",
        headers={
            "Content-Disposition": f'attachment; filename="{template_filename(str(flow.name))}"'
        },
    )


@flow_tests_router.post("/{flow_id}/test-cases", status_code=201)
async def create_flow_case(
    flow_id: str, body: EvalCaseCreate, ctx: WorkspaceDep, deps: DepsDep
) -> EvalCaseOut:
    """Save a test case to the flow's own suite, creating the suite the first
    time (2.5; Save as test case always writes here)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        suite_id = await ensure_flow_suite(conn, ctx.workspace_id, flow_id)
    return await create_case(suite_id, body, ctx, deps)


@flow_tests_router.post("/{flow_id}/test-cases/from-run/{run_id}", status_code=201)
async def create_flow_case_from_run(
    flow_id: str,
    run_id: str,
    body: SeedFromRun,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
) -> SeededEvalCaseOut:
    """5.2 Save as test case from a run open in the editor (or the run
    drawer), into the flow's own suite. A workflow case, a missing `scope`
    being the whole flow — except a crew's: a
    crew has no steps to scope, so its case is a turn's message, the turns
    before it and a check on the reply."""
    async with _tx(deps, ctx.workspace_id) as conn:
        suite_id = await ensure_flow_suite(conn, ctx.workspace_id, flow_id)
        flow_type = (
            await conn.execute(text("SELECT flow_type FROM flows WHERE id = :id"), {"id": flow_id})
        ).scalar()
    if body.scope is None and flow_type != "crew":
        body = body.model_copy(update={"scope": {"kind": "flow"}})
    return await seed_case_from_run(suite_id, run_id, body, ctx, deps, authz)


class PinsToDefault(BaseModel):
    """A flow's draft pins, to become its Default case."""

    #: node id -> pinned items.
    pins: dict[str, list[dict[str, Any]]]
    #: Which pinned steps are triggers: their pin is the run's input.
    triggers: list[str] = Field(default_factory=list)
    #: The port a non-trigger pin lands on (`true` for an If); default `main`.
    ports: dict[str, str] = Field(default_factory=dict)


DEFAULT_CASE_NAME = "Default"


@flow_tests_router.post("/{flow_id}/test-cases/default-from-pins")
async def default_case_from_pins(
    flow_id: str, body: PinsToDefault, ctx: WorkspaceDep, deps: DepsDep
) -> EvalCaseOut:
    """Move a flow's draft pins into its **Default**
    test case — trigger pins become the trigger's items, every other pin a
    mock on its port — creating the case (and the suite) on first use and
    merging into it after. The client then clears the pins from the draft as
    one undo entry; the engine still reads `pinned_data` for one release."""
    async with _tx(deps, ctx.workspace_id) as conn:
        suite_id = await ensure_flow_suite(conn, ctx.workspace_id, flow_id)
        existing = (
            await conn.execute(
                text(
                    f"SELECT {_CASE_COLUMNS} FROM eval_cases"
                    " WHERE suite_id = :s AND name = :name ORDER BY created_at LIMIT 1"
                ),
                {"s": suite_id, "name": DEFAULT_CASE_NAME},
            )
        ).first()
        current = _as_json(existing.fixture, None) if existing is not None else None
        fixture = (
            FlowFixture.model_validate(current)
            if isinstance(current, dict)
            else FlowFixture(scope=FixtureScope(kind="flow"), trigger=FixtureTrigger(items=[]))
        )
        mocks = dict(fixture.mocks)
        trigger = fixture.trigger or FixtureTrigger(items=[])
        for node_id, items in body.pins.items():
            if node_id in body.triggers:
                trigger = FixtureTrigger(node=trigger.node or node_id, items=items)
            else:
                mocks[node_id] = FixtureMock(port=body.ports.get(node_id, "main"), items=items)
        merged = fixture.model_copy(update={"mocks": mocks, "trigger": trigger})
        if existing is not None:
            row = (
                await conn.execute(
                    text(
                        "UPDATE eval_cases SET fixture = CAST(:fixture AS jsonb),"
                        f" updated_at = now() WHERE id = :id RETURNING {_CASE_COLUMNS}"
                    ),
                    {"id": str(existing.id), "fixture": merged.model_dump_json()},
                )
            ).first()
        else:
            row = (
                await conn.execute(
                    text(
                        "INSERT INTO eval_cases (id, workspace_id, suite_id, name, input,"
                        " assertions, weight, source, fixture)"
                        " VALUES (:id, :ws, :s, :name, '{}'::jsonb, '[]'::jsonb, 1, 'manual',"
                        f" CAST(:fixture AS jsonb)) RETURNING {_CASE_COLUMNS}"
                    ),
                    {
                        "id": str(uuid7()),
                        "ws": ctx.workspace_id,
                        "s": suite_id,
                        "name": DEFAULT_CASE_NAME,
                        "fixture": merged.model_dump_json(),
                    },
                )
            ).first()
        draft = await _flow_draft(conn, flow_id, _manifests(deps))
    assert row is not None
    return _case_out(row, draft)
