"""Evals surface (`/api/eval-suites`) — suite + case CRUD.

A suite is a named bundle of cases; a case is an input plus a list of
assertions from the catalog. Assertions are validated against
`tamtree_evals`'s discriminated union (`parse_assertions`) at the API layer
and the *normalized* form is stored in jsonb. The suite's judge model comes
from its own `judge_profile_name` (overriding the workspace-wide
`eval_judge_model_profile` setting, managed here via
`GET/PUT /api/eval-suites/judge-profile`, mirroring the guardrails surface).

Cases can be seeded from a real run
(`POST /api/eval-suites/{suite}/cases/from-run/{run}`): the run's input
payload becomes the case input and its rendered answer becomes the reference
for a default `judge` assertion.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_engine import step_output_key
from tamtree_evals import (
    FixtureMock,
    FixtureScope,
    FixtureTrigger,
    FlowFixture,
    case_turns,
    parse_assertions,
)
from tamtree_kernel import FlowDefinition
from tamtree_kernel.ids import uuid7
from tamtree_plugin_sdk import NodeManifest

from tamtree_server.auth import WorkspaceDep, require_workspace
from tamtree_server.authz import Authz, AuthzDep, flow_filter, require_on, resolve_ref
from tamtree_server.case_files import CaseFileError, export_suite, parse_suite_file, suite_slug
from tamtree_server.case_issues import CaseIssue, case_issues, stale_issues
from tamtree_server.case_seeding import (
    KeepConfig,
    MockChoice,
    SeedError,
    checked_step,
    definition_hash,
    emitted_port,
    fixture_from_run,
    kept_config,
    load_run_definition,
    merge_assertions,
    replayed_in_evals,
    suggest_flow_checks,
)
from tamtree_server.case_template import case_template, template_filename
from tamtree_server.crew_turns import crew_turn_input
from tamtree_server.deps import workspace_tx as _tx
from tamtree_server.keyset import PageLimit, keyset
from tamtree_server.v1 import ApiError, DepsDep, V1Deps, check_budget

__all__ = ["ensure_flow_suite", "evals_router", "flow_tests_router"]

evals_router = APIRouter(prefix="/api/eval-suites", dependencies=[Depends(require_workspace)])

_JUDGE_SETTING = "eval_judge_model_profile"
ONLINE_SAMPLE_PCT_SETTING = "online_eval_sample_pct"
ONLINE_DRIFT_DELTA_SETTING = "online_eval_drift_delta"


# -- schemas ----------------------------------------------------------------


class EvalSuiteOut(BaseModel):
    id: str
    name: str
    description: str
    judge_profile_name: str | None
    case_count: int
    # 'standard' | 'policy_compliance' (0027). A policy suite is what the
    # publish gate auto-attaches once the workspace has a mandatory policy —
    # and only if it has cases, since `gate_suites` skips empty suites. The
    # policy detail page reads both to state the real gate status.
    kind: str = "standard"
    # Set for a flow's own `flow_tests` suite.
    flow_id: str | None = None


class EvalSuitePage(BaseModel):
    items: list[EvalSuiteOut]


class EvalSuiteCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    judge_profile_name: str | None = None


class EvalSuiteUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = None
    judge_profile_name: str | None = None


class EvalCaseOut(BaseModel):
    id: str
    suite_id: str
    name: str
    input: dict[str, Any]
    assertions: list[Any]
    weight: float
    source: str
    source_run_id: str | None
    # A workflow case's `FlowFixture` (NULL for a
    # conversation case), and the step ids it names that the flow's draft no
    # longer has — a stale case runs and fails with that reason.
    fixture: dict[str, Any] | None = None
    stale: list[str] = Field(default_factory=list)
    #: Variables the fixture sets that the draft no
    #: longer declares, and whether the draft has changed since the version
    #: the case was written against (`fixture.basis`; null with no basis).
    stale_variables: list[str] = Field(default_factory=list)
    basis_changed: bool | None = None
    #: Every way the case doesn't fit the draft,
    #: each with its fix. Any issue blocks a run. `stale` and
    #: `stale_variables` are the `step_removed` / `variable_undeclared` ones.
    issues: list[CaseIssue] = Field(default_factory=list)


class EvalCasePage(BaseModel):
    items: list[EvalCaseOut]
    #: Set when `limit` cut the page short; pass it back as `cursor`.
    next_cursor: str | None = None


class EvalCaseCreate(BaseModel):
    name: str = ""
    input: dict[str, Any] = Field(default_factory=dict)
    assertions: list[Any] = Field(default_factory=list)
    weight: float = Field(default=1, gt=0)
    fixture: dict[str, Any] | None = None
    #: `manual` unless the editor says where the case came from.
    source: str = "manual"


class EvalCaseUpdate(BaseModel):
    name: str | None = None
    input: dict[str, Any] | None = None
    assertions: list[Any] | None = None
    weight: float | None = Field(default=None, gt=0)
    fixture: dict[str, Any] | None = None


class SeedFromRun(BaseModel):
    name: str = ""
    assertions: list[Any] | None = None
    # Per-step seeding: judge against this run step's output instead of
    # the run's final output (steps are keyed by (run_id, node_id)).
    node_id: str | None = None
    # With a `scope`, the case is a workflow case — a
    # `FlowFixture` built from the run (trigger items, mocks on the port each
    # step emitted on, `$vars` before the scope) instead of a conversation
    # input. `mock` picks which steps inside the scope are mocked.
    scope: dict[str, Any] | None = None
    #: Every step that succeeded is pinned, with the settings
    #: that made its output recorded beside it.
    mock: MockChoice = "all"
    #: Which of the run's step settings the case
    #: keeps as overrides — none (the default since: the pins'
    #: records say what ran), all of them, those that differ from the
    #: workflow's, or per step.
    keep_config: KeepConfig = "none"
    suggest_checks: bool = False
    #: Update this case instead of creating one ("Update <case>").
    case_id: str | None = None


class SeededEvalCaseOut(EvalCaseOut):
    #: Proposed checks, not saved: the editor shows them for confirmation.
    suggested_checks: list[dict[str, Any]] = Field(default_factory=list)
    #: The step that produced the run's final output, and the step the
    #: suggested checks read — the same unless the first is stubbed in the
    #: case, when they read the nearest step before it that really runs
    #: (null: every step before it is stubbed, nothing is under test).
    output_step: str | None = None
    checked_step: str | None = None
    #: Each step's settings where the run differs from the workflow now
    #: (kept or not), and the steps whose settings couldn't be kept (the
    #: workflow no longer has them, or they are another kind of step now).
    config_differences: dict[str, list[str]] = Field(default_factory=dict)
    config_not_kept: list[str] = Field(default_factory=list)
    #: Every step's settings as the run ran them, what the
    #: save dialog offers to keep as overrides (none are by default).
    config_ran: dict[str, dict[str, Any]] = Field(default_factory=dict)


class JudgeProfileOut(BaseModel):
    profile_name: str | None


class OnlineEvalConfig(BaseModel):
    sample_pct: float = Field(default=0, ge=0, le=100)
    drift_delta: float = Field(default=0.1, gt=0, le=1)


class EvalRunCreate(BaseModel):
    flow_id: str
    # Run against the flow's current draft (a snapshot,
    # `flow_version = 0`) rather than its published version, and optionally
    # only some cases. A gate run stays on the published version.
    draft: bool = False
    case_ids: list[str] | None = None
    #: With `draft`: the editor's definition as it is now, so an edit autosave
    #: has not stored yet is what runs. Absent: the stored draft.
    definition: dict[str, Any] | None = None
    #: Run a chosen published version rather than the live
    #: one. Exclusive with `draft`. Child flows still run their *current* live
    #: version (no child pinning yet), so this pins the parent only.
    flow_version: int | None = Field(default=None, ge=1)


def require_one_target(body: EvalRunCreate) -> None:
    """`draft` and `flow_version` name two different definitions."""
    if body.draft and body.flow_version is not None:
        raise ApiError(422, "validation_error", "pass either `draft` or `flow_version`, not both")


class EvalRunOut(BaseModel):
    id: str
    suite_id: str
    flow_id: str
    flow_version: int
    status: str
    score: float | None
    error: str | None
    created_at: datetime
    completed_at: datetime | None


class EvalRunDetail(EvalRunOut):
    results: list[Any] = Field(default_factory=list)


class EvalRunPage(BaseModel):
    items: list[EvalRunOut]
    #: Set when `limit` cut the page short; pass it back as `cursor`.
    next_cursor: str | None = None


# -- helpers ----------------------------------------------------------------


_SUITE_SELECT = (
    "SELECT s.id, s.name, s.description, s.judge_profile_name, s.kind, s.flow_id,"
    " COUNT(c.id) AS case_count"
    " FROM eval_suites s LEFT JOIN eval_cases c ON c.suite_id = s.id"
)

_CASE_COLUMNS = "id, suite_id, name, input, assertions, weight, source, source_run_id, fixture"

#: Where a case may say it came from on create (`run` and `guardrail` are
#: written by their own routes).
_CREATE_SOURCES = frozenset({"manual", "attempt", "synthetic"})


def _as_json(value: Any, default: Any) -> Any:
    if isinstance(value, str):
        return json.loads(value)
    return value if value is not None else default


@dataclass(frozen=True)
class FlowDraft:
    """What a case is read against (2.2): the draft's step ids and
    declared variables, and its `definition_hash` — null while the draft
    doesn't validate, so a half-edited draft reads as "unknown", not changed."""

    node_ids: set[str]
    variables: set[str]
    definition: FlowDefinition | None
    definition_hash: str | None
    #: The node manifests a case's kept settings are checked against.
    manifests: Mapping[str, NodeManifest] = field(default_factory=dict)


def _suite_out(row: Any) -> EvalSuiteOut:
    return EvalSuiteOut(
        id=str(row.id),
        name=str(row.name),
        description=str(row.description or ""),
        judge_profile_name=str(row.judge_profile_name) if row.judge_profile_name else None,
        case_count=int(row.case_count),
        kind=str(row.kind),
        flow_id=str(row.flow_id) if getattr(row, "flow_id", None) else None,
    )


def _case_out(row: Any, draft: FlowDraft | None = None) -> EvalCaseOut:
    fixture = _as_json(getattr(row, "fixture", None), None)
    stale: list[str] = []
    stale_vars: list[str] = []
    issues: list[CaseIssue] = []
    basis_changed: bool | None = None
    if isinstance(fixture, dict) and draft is not None:
        try:
            parsed = FlowFixture.model_validate(fixture)
        except ValidationError:
            parsed = None
        if parsed is not None:
            issues = (
                case_issues(parsed, draft.definition, draft.manifests)
                if draft.definition is not None
                else stale_issues(parsed, draft.node_ids, draft.variables)
            )
            stale = sorted({i.step for i in issues if i.kind == "step_removed" and i.step})
            stale_vars = [i.variable for i in issues if i.variable is not None]
            if parsed.basis is not None and draft.definition_hash is not None:
                basis_changed = parsed.basis.definition_hash != draft.definition_hash
    return EvalCaseOut(
        fixture=fixture if isinstance(fixture, dict) else None,
        stale=stale,
        stale_variables=stale_vars,
        basis_changed=basis_changed,
        issues=issues,
        id=str(row.id),
        suite_id=str(row.suite_id),
        name=str(row.name or ""),
        input=_as_json(row.input, {}),
        assertions=_as_json(row.assertions, []),
        weight=float(row.weight),
        source=str(row.source),
        source_run_id=str(row.source_run_id) if row.source_run_id else None,
    )


async def _require_profile(conn: AsyncConnection, name: str) -> None:
    exists = (
        await conn.execute(text("SELECT 1 FROM model_profiles WHERE name = :name"), {"name": name})
    ).first()
    if exists is None:
        raise ApiError(422, "unknown_profile", f"no such model profile: {name}")


async def _fetch_suite(conn: AsyncConnection, suite_id: str) -> EvalSuiteOut:
    row = (
        await conn.execute(
            text(f"{_SUITE_SELECT} WHERE s.id = :id GROUP BY s.id"), {"id": suite_id}
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"eval suite {suite_id} not found")
    return _suite_out(row)


async def _require_suite(conn: AsyncConnection, suite_id: str) -> Any:
    """The suite's `kind` and `flow_id`, or 404."""
    row = (
        await conn.execute(
            text("SELECT kind, flow_id FROM eval_suites WHERE id = :id"), {"id": suite_id}
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"eval suite {suite_id} not found")
    return row


async def _crew_suite(conn: AsyncConnection, suite: Any) -> bool:
    """Whether the suite tests a crew. A crew has no steps to scope, stub or
    configure, so its case is a turn (`{message, history}`) with no fixture —
    as one saved from a turn is."""
    if suite.flow_id is None:
        return False
    flow_type = (
        await conn.execute(
            text("SELECT flow_type FROM flows WHERE id = :id"), {"id": suite.flow_id}
        )
    ).scalar()
    return bool(flow_type == "crew")


def _manifests(deps: V1Deps) -> dict[str, NodeManifest]:
    return {name: impl.manifest for name, impl in deps.registry.nodes().items()}


async def _flow_draft(
    conn: AsyncConnection, flow_id: Any, manifests: Mapping[str, NodeManifest] | None = None
) -> FlowDraft | None:
    if flow_id is None:
        return None
    row = (
        await conn.execute(
            text("SELECT draft_definition FROM flows WHERE id = :id"), {"id": str(flow_id)}
        )
    ).first()
    draft = _as_json(row.draft_definition, {}) if row is not None else {}
    if not isinstance(draft, dict):
        draft = {}
    nodes = draft.get("nodes")
    declared = draft.get("variables")
    try:
        definition: FlowDefinition | None = FlowDefinition.model_validate(draft)
    except ValidationError:
        definition = None
    return FlowDraft(
        node_ids={str(n.get("id")) for n in nodes or [] if isinstance(n, dict)},
        variables={str(v.get("name")) for v in declared or [] if isinstance(v, dict)},
        definition=definition,
        definition_hash=definition_hash(definition) if definition is not None else None,
        manifests=manifests or {},
    )


def _normalize_fixture(raw: dict[str, Any] | None) -> str | None:
    """Validate a `FlowFixture` and return its jsonb text (422 on rejection)."""
    if raw is None:
        return None
    try:
        fixture = FlowFixture.model_validate(raw)
    except ValidationError as exc:
        raise ApiError(422, "invalid_fixture", str(exc.errors()[0].get("msg", exc))) from exc
    return fixture.model_dump_json()


def _checked_input(raw: dict[str, Any]) -> str:
    """A case's input as jsonb text, its `turns` checked when it has them."""
    try:
        case_turns(raw)
    except ValidationError as exc:
        raise ApiError(422, "invalid_input", str(exc.errors()[0].get("msg", exc))) from exc
    return json.dumps(raw)


def _normalize_assertions(raw: Any) -> str:
    """Validate against the catalog and return the normalized jsonb text.

    Raises `ApiError(422, "invalid_assertions", ...)` on any catalog rejection
    (unknown type, bad params), surfacing the first pydantic error message.
    """
    try:
        parsed = parse_assertions(raw)
    except ValidationError as exc:
        raise ApiError(422, "invalid_assertions", str(exc.errors()[0].get("msg", exc))) from exc
    normalized = [_compact(a.model_dump(by_alias=True, exclude_none=True)) for a in parsed]
    return json.dumps(normalized)


#: Targeting fields at their defaults. Stored only when an
#: assertion names a `step`, so every case written before stays byte-identical.
_TARGET_DEFAULTS = {"port": "main", "items": "first", "source": "output"}


def _compact(assertion: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in assertion.items()
        if key not in _TARGET_DEFAULTS or _TARGET_DEFAULTS[key] != value
    }


def _case_input_from_doc(doc: Any) -> dict[str, Any]:
    """A run's stored trigger input as an eval case input. Trigger inputs are
    an items envelope `{"main": [{"json": {...}}]}`; unwrap it when present,
    else use the doc itself if it is a dict."""
    if isinstance(doc, dict):
        main = doc.get("main")
        if isinstance(main, list) and main and isinstance(main[0], dict):
            payload = main[0].get("json")
            if isinstance(payload, dict):
                return payload
        return doc
    return {}


def _longest_text(doc: Any) -> str:
    """The rendered answer of an output document: its longest string leaf
    (mirrors `_document_texts` in the guardrails activity)."""
    leaves: list[str] = []

    def _walk(value: Any) -> None:
        if isinstance(value, str):
            if value:
                leaves.append(value)
        elif isinstance(value, dict):
            for child in value.values():
                _walk(child)
        elif isinstance(value, list):
            for child in value:
                _walk(child)

    _walk(doc)
    return max(leaves, key=len) if leaves else ""


# -- suites -----------------------------------------------------------------


@evals_router.get("")
async def list_suites(ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep) -> EvalSuitePage:
    # A suite with no flow is shared; a flow's suite is in the flow's project.
    scope, params = flow_filter(authz, "read:workspace", "s.flow_id")
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    f"{_SUITE_SELECT} WHERE (s.flow_id IS NULL OR {scope})"
                    " GROUP BY s.id ORDER BY s.name"
                ),
                params,
            )
        ).all()
    return EvalSuitePage(items=[_suite_out(row) for row in rows])


@evals_router.post("", status_code=201)
async def create_suite(body: EvalSuiteCreate, ctx: WorkspaceDep, deps: DepsDep) -> EvalSuiteOut:
    suite_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        if body.judge_profile_name is not None:
            await _require_profile(conn, body.judge_profile_name)
        try:
            await conn.execute(
                text(
                    "INSERT INTO eval_suites"
                    " (id, workspace_id, name, description, judge_profile_name)"
                    " VALUES (:id, :ws, :name, :description, :judge_profile_name)"
                ),
                {
                    "id": suite_id,
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "description": body.description,
                    "judge_profile_name": body.judge_profile_name,
                },
            )
        except IntegrityError as exc:
            raise ApiError(
                409, "duplicate_name", f"an eval suite named {body.name!r} already exists"
            ) from exc
        return await _fetch_suite(conn, suite_id)


# Declared before the parameterized /{suite_id} routes so "judge-profile"
# never matches the path parameter.
@evals_router.get("/judge-profile")
async def get_judge_profile(ctx: WorkspaceDep, deps: DepsDep) -> JudgeProfileOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT settings->>:key AS profile_name FROM workspaces"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"key": _JUDGE_SETTING},
            )
        ).first()
    return JudgeProfileOut(profile_name=row.profile_name if row is not None else None)


@evals_router.put("/judge-profile")
async def put_judge_profile(
    body: JudgeProfileOut, ctx: WorkspaceDep, deps: DepsDep
) -> JudgeProfileOut:
    """Set (or clear, with null) the workspace's eval judge model profile."""
    async with _tx(deps, ctx.workspace_id) as conn:
        if body.profile_name:
            await _require_profile(conn, body.profile_name)
            await conn.execute(
                text(
                    "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                    " to_jsonb(CAST(:value AS text)), true), updated_at = now()"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"path": [_JUDGE_SETTING], "value": body.profile_name},
            )
        else:
            await conn.execute(
                text(
                    "UPDATE workspaces SET settings = settings - :key, updated_at = now()"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"key": _JUDGE_SETTING},
            )
    return JudgeProfileOut(profile_name=body.profile_name or None)


# Declared before /{suite_id} for the same path-precedence reason as
# judge-profile. The online-eval sampler reads these from the workspace
# settings: what fraction of prod runs to judge, and how far the 7-day score
# may drift below the promotion-gate score before a drift alert fires.
@evals_router.get("/online-config")
async def get_online_config(ctx: WorkspaceDep, deps: DepsDep) -> OnlineEvalConfig:
    defaults = OnlineEvalConfig()
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT settings->>:pct_key AS sample_pct,"
                    " settings->>:delta_key AS drift_delta FROM workspaces"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"pct_key": ONLINE_SAMPLE_PCT_SETTING, "delta_key": ONLINE_DRIFT_DELTA_SETTING},
            )
        ).first()
    if row is None:
        return defaults
    return OnlineEvalConfig(
        sample_pct=float(row.sample_pct) if row.sample_pct is not None else defaults.sample_pct,
        drift_delta=float(row.drift_delta) if row.drift_delta is not None else defaults.drift_delta,
    )


@evals_router.put("/online-config")
async def put_online_config(
    body: OnlineEvalConfig, ctx: WorkspaceDep, deps: DepsDep
) -> OnlineEvalConfig:
    """Persist the online-eval sampling percentage and drift delta. Numeric
    values go through `to_jsonb(CAST(... AS double precision))` — asyncpg would
    otherwise bind the bare number as text and store a JSON string."""
    async with _tx(deps, ctx.workspace_id) as conn:
        for setting, value in (
            (ONLINE_SAMPLE_PCT_SETTING, body.sample_pct),
            (ONLINE_DRIFT_DELTA_SETTING, body.drift_delta),
        ):
            await conn.execute(
                text(
                    "UPDATE workspaces SET settings = jsonb_set(settings, :path,"
                    " to_jsonb(CAST(:value AS double precision)), true), updated_at = now()"
                    " WHERE id = NULLIF(current_setting('app.workspace_id', true), '')::uuid"
                ),
                {"path": [setting], "value": value},
            )
    return body


@evals_router.get("/{suite_id}")
async def get_suite(suite_id: str, ctx: WorkspaceDep, deps: DepsDep) -> EvalSuiteOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _fetch_suite(conn, suite_id)


@evals_router.patch("/{suite_id}")
async def update_suite(
    suite_id: str, body: EvalSuiteUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> EvalSuiteOut:
    fields = body.model_fields_set
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_suite(conn, suite_id)
        sets: list[str] = []
        params: dict[str, Any] = {"id": suite_id}
        if "name" in fields:
            if body.name is None:
                raise ApiError(422, "invalid_field", "name cannot be null")
            sets.append("name = :name")
            params["name"] = body.name
        if "description" in fields:
            if body.description is None:
                raise ApiError(422, "invalid_field", "description cannot be null")
            sets.append("description = :description")
            params["description"] = body.description
        if "judge_profile_name" in fields:
            if body.judge_profile_name is not None:
                await _require_profile(conn, body.judge_profile_name)
            sets.append("judge_profile_name = :judge_profile_name")
            params["judge_profile_name"] = body.judge_profile_name
        sets.append("updated_at = now()")
        try:
            await conn.execute(
                text(f"UPDATE eval_suites SET {', '.join(sets)} WHERE id = :id"), params
            )
        except IntegrityError as exc:
            raise ApiError(
                409, "duplicate_name", f"an eval suite named {body.name!r} already exists"
            ) from exc
        return await _fetch_suite(conn, suite_id)


@evals_router.delete("/{suite_id}", status_code=204, response_class=Response)
async def delete_suite(suite_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        result = await conn.execute(
            text("DELETE FROM eval_suites WHERE id = :id"), {"id": suite_id}
        )
        if result.rowcount == 0:
            raise ApiError(404, "not_found", f"eval suite {suite_id} not found")
    return Response(status_code=204)


# -- cases ------------------------------------------------------------------


@evals_router.get("/{suite_id}/cases")
async def list_cases(
    suite_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: PageLimit = None,
    cursor: str | None = None,
) -> EvalCasePage:
    """Oldest first.: `limit` pages it (keyset on created_at, id)."""
    ks = keyset(cursor, limit, key="created_at", row_id="id", descending=False)
    async with _tx(deps, ctx.workspace_id) as conn:
        suite = await _require_suite(conn, suite_id)
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_CASE_COLUMNS}, created_at FROM eval_cases"
                    f" WHERE suite_id = :suite_id{ks.where}{ks.order}"
                ),
                {"suite_id": suite_id, **ks.params},
            )
        ).all()
        rows, next_cursor = ks.page(rows, "created_at")
        draft = await _flow_draft(conn, suite.flow_id, _manifests(deps))
    return EvalCasePage(items=[_case_out(row, draft) for row in rows], next_cursor=next_cursor)


@evals_router.post("/{suite_id}/cases", status_code=201)
async def create_case(
    suite_id: str, body: EvalCaseCreate, ctx: WorkspaceDep, deps: DepsDep
) -> EvalCaseOut:
    assertions_json = _normalize_assertions(body.assertions)
    fixture_json = _normalize_fixture(body.fixture)
    if body.source not in _CREATE_SOURCES:
        raise ApiError(422, "invalid_field", f"source must be one of {sorted(_CREATE_SOURCES)}")
    case_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        suite = await _require_suite(conn, suite_id)
        if (
            suite.kind == "flow_tests"
            and fixture_json is None
            and not await _crew_suite(conn, suite)
        ):
            raise ApiError(422, "fixture_required", "a case in a flow's test suite needs a fixture")
        row = (
            await conn.execute(
                text(
                    "INSERT INTO eval_cases (id, workspace_id, suite_id, name, input,"
                    " assertions, weight, source, fixture)"
                    " VALUES (:id, :ws, :suite_id, :name, CAST(:input AS jsonb),"
                    " CAST(:assertions AS jsonb), :weight, :source, CAST(:fixture AS jsonb))"
                    f" RETURNING {_CASE_COLUMNS}"
                ),
                {
                    "id": case_id,
                    "ws": ctx.workspace_id,
                    "suite_id": suite_id,
                    "name": body.name,
                    "input": _checked_input(body.input),
                    "assertions": assertions_json,
                    "weight": body.weight,
                    "source": body.source,
                    "fixture": fixture_json,
                },
            )
        ).first()
        draft = await _flow_draft(conn, suite.flow_id, _manifests(deps))
    assert row is not None
    return _case_out(row, draft)


@evals_router.patch("/{suite_id}/cases/{case_id}")
async def update_case(
    suite_id: str, case_id: str, body: EvalCaseUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> EvalCaseOut:
    fields = body.model_fields_set
    sets: list[str] = []
    params: dict[str, Any] = {"id": case_id, "suite_id": suite_id}
    if "name" in fields:
        sets.append("name = :name")
        params["name"] = body.name
    if "input" in fields:
        sets.append("input = CAST(:input AS jsonb)")
        params["input"] = _checked_input(body.input) if body.input is not None else json.dumps(None)
    if "assertions" in fields:
        sets.append("assertions = CAST(:assertions AS jsonb)")
        params["assertions"] = _normalize_assertions(body.assertions)
    if "weight" in fields:
        sets.append("weight = :weight")
        params["weight"] = body.weight
    if "fixture" in fields:
        sets.append("fixture = CAST(:fixture AS jsonb)")
        params["fixture"] = _normalize_fixture(body.fixture)
    sets.append("updated_at = now()")
    async with _tx(deps, ctx.workspace_id) as conn:
        suite = await _require_suite(conn, suite_id)
        if (
            suite.kind == "flow_tests"
            and "fixture" in fields
            and body.fixture is None
            and not await _crew_suite(conn, suite)
        ):
            raise ApiError(422, "fixture_required", "a case in a flow's test suite needs a fixture")
        row = (
            await conn.execute(
                text(
                    f"UPDATE eval_cases SET {', '.join(sets)}"
                    " WHERE id = :id AND suite_id = :suite_id"
                    f" RETURNING {_CASE_COLUMNS}"
                ),
                params,
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"eval case {case_id} not found")
        draft = await _flow_draft(conn, suite.flow_id, _manifests(deps))
    return _case_out(row, draft)


@evals_router.delete("/{suite_id}/cases/{case_id}", status_code=204, response_class=Response)
async def delete_case(suite_id: str, case_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    async with _tx(deps, ctx.workspace_id) as conn:
        result = await conn.execute(
            text("DELETE FROM eval_cases WHERE id = :id AND suite_id = :suite_id"),
            {"id": case_id, "suite_id": suite_id},
        )
        if result.rowcount == 0:
            raise ApiError(404, "not_found", f"eval case {case_id} not found")
    return Response(status_code=204)


async def _require_readable_run(deps: V1Deps, workspace_id: str, authz: Authz, run_id: str) -> None:
    async with _tx(deps, workspace_id) as conn:
        require_on(authz, "read:runs", await resolve_ref(conn, "run", run_id))


@evals_router.post("/{suite_id}/cases/from-run/{run_id}", status_code=201)
async def seed_case_from_run(
    suite_id: str,
    run_id: str,
    body: SeedFromRun,
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
) -> SeededEvalCaseOut:
    """Seed a case from a real run: its input payload becomes the case input,
    and its rendered answer seeds a default `judge` assertion (unless explicit
    assertions are supplied). With `node_id` (trace-to-fix), the
    reference answer comes from that step's recorded output instead — the
    case input stays the run's trigger input, since steps don't record their
    own inputs.

    With a `scope` it builds a workflow case instead:
    see `case_seeding`.

    The run is a second resource in the path; only the suite (or flow) was
    checked at the gate, so the run is checked here
    (section 9): a case may copy a run's input and output only from a run the
    caller may read."""
    await _require_readable_run(deps, ctx.workspace_id, authz, run_id)
    if body.scope is not None:
        return await _seed_workflow_case_from_run(suite_id, run_id, body, ctx, deps)
    case_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_suite(conn, suite_id)
        run = (
            await conn.execute(
                text(
                    "SELECT r.input_ref, r.output_ref, r.conversation_id, f.flow_type"
                    " FROM runs r JOIN flows f ON f.id = r.flow_id WHERE r.id = :run_id"
                ),
                {"run_id": run_id},
            )
        ).first()
        if run is None:
            raise ApiError(404, "not_found", f"run {run_id} not found")

        case_input: dict[str, Any] = {}
        input_read = False
        # A crew's chat turn is its message and the
        # turns before it (the try replays them), not the run's trigger doc.
        crew_turn = (
            await crew_turn_input(conn, deps.object_store, run_id, str(run.conversation_id))
            if run.flow_type == "crew" and run.conversation_id is not None
            else None
        )
        if crew_turn is not None:
            case_input, input_read = crew_turn, True
        elif run.input_ref and deps.object_store is not None:
            doc = await deps.object_store.get_json(run.input_ref)
            if doc is not None:
                input_read = True
                case_input = _case_input_from_doc(doc)

        if body.node_id is not None:
            step = (
                await conn.execute(
                    text(
                        "SELECT output_ref FROM run_steps"
                        " WHERE run_id = :run_id AND node_id = :node_id"
                    ),
                    {"run_id": run_id, "node_id": body.node_id},
                )
            ).first()
            if step is None:
                raise ApiError(404, "step_not_found", f"run {run_id} has no step {body.node_id!r}")
            output_ref = step.output_ref
        else:
            output_ref = run.output_ref
            if output_ref is None:
                step = (
                    await conn.execute(
                        text(
                            "SELECT output_ref FROM run_steps"
                            " WHERE run_id = :run_id AND output_ref IS NOT NULL"
                            " ORDER BY step_index DESC LIMIT 1"
                        ),
                        {"run_id": run_id},
                    )
                ).first()
                output_ref = step.output_ref if step is not None else None

        reference_text = ""
        output_read = False
        if output_ref and deps.object_store is not None:
            out_doc = await deps.object_store.get_json(output_ref)
            if out_doc is not None:
                output_read = True
                reference_text = _longest_text(out_doc)

        if not input_read and not output_read:
            raise ApiError(
                422, "run_has_no_payloads", f"run {run_id} has no input or output payload to seed"
            )

        default_name = f"run {run_id[:8]}"
        if body.node_id:
            default_name += f" · {body.node_id}"

        if body.assertions is not None:
            assertions_json = _normalize_assertions(body.assertions)
        else:
            if reference_text:
                rubric = (
                    "The response fulfils the user's request at least as well as the"
                    " reference response.\n\nREFERENCE RESPONSE:\n" + reference_text
                )
            else:
                rubric = "The response fulfils the user's request."
            assertions_json = _normalize_assertions(
                [{"type": "judge", "rubric": rubric, "threshold": 3.5}]
            )

        row = (
            await conn.execute(
                text(
                    "INSERT INTO eval_cases"
                    " (id, workspace_id, suite_id, name, input, assertions, weight, source,"
                    "  source_run_id)"
                    " VALUES (:id, :ws, :suite_id, :name, CAST(:input AS jsonb),"
                    " CAST(:assertions AS jsonb), 1, 'run', :source_run_id)"
                    f" RETURNING {_CASE_COLUMNS}"
                ),
                {
                    "id": case_id,
                    "ws": ctx.workspace_id,
                    "suite_id": suite_id,
                    "name": body.name or default_name,
                    "input": json.dumps(case_input),
                    "assertions": assertions_json,
                    "source_run_id": run_id,
                },
            )
        ).first()
    assert row is not None
    return SeededEvalCaseOut(**_case_out(row).model_dump())


async def _write_workflow_case(
    conn: AsyncConnection,
    *,
    workspace_id: str,
    suite_id: str,
    case_id: str | None,
    name: str,
    fixture: FlowFixture,
    assertions: list[dict[str, Any]] | None,
    node_id: str | None,
    source: str,
    source_run_id: str | None,
    keep_fixture: bool = False,
) -> Any:
    """Insert a new workflow case, or update an existing one in place: its
    fixture is replaced (unless `keep_fixture`) and its checks on the scoped
    step are replaced."""
    fixture_json = fixture.model_dump_json()
    if case_id is not None:
        existing = (
            await conn.execute(
                text("SELECT assertions FROM eval_cases WHERE id = :id AND suite_id = :s"),
                {"id": case_id, "s": suite_id},
            )
        ).first()
        if existing is None:
            raise ApiError(404, "not_found", f"eval case {case_id} not found")
        merged = (
            merge_assertions(_as_json(existing.assertions, []), node_id, assertions)
            if assertions is not None
            else _as_json(existing.assertions, [])
        )
        return (
            await conn.execute(
                text(
                    "UPDATE eval_cases SET"
                    + ("" if keep_fixture else " fixture = CAST(:fixture AS jsonb),")
                    + " assertions = CAST(:assertions AS jsonb), updated_at = now()"
                    f" WHERE id = :id RETURNING {_CASE_COLUMNS}"
                ),
                {
                    "id": case_id,
                    "fixture": fixture_json,
                    "assertions": _normalize_assertions(merged),
                },
            )
        ).first()
    return (
        await conn.execute(
            text(
                "INSERT INTO eval_cases (id, workspace_id, suite_id, name, input, assertions,"
                " weight, source, source_run_id, fixture)"
                " VALUES (:id, :ws, :suite_id, :name, '{}'::jsonb, CAST(:assertions AS jsonb),"
                " 1, :source, :source_run_id, CAST(:fixture AS jsonb))"
                f" RETURNING {_CASE_COLUMNS}"
            ),
            {
                "id": str(uuid7()),
                "ws": workspace_id,
                "suite_id": suite_id,
                "name": name,
                "assertions": _normalize_assertions(assertions or []),
                "source": source,
                "source_run_id": source_run_id,
                "fixture": fixture_json,
            },
        )
    ).first()


async def _seed_workflow_case_from_run(
    suite_id: str, run_id: str, body: SeedFromRun, ctx: Any, deps: V1Deps
) -> SeededEvalCaseOut:
    if deps.object_store is None:
        raise ApiError(500, "internal", "object store is unavailable")
    try:
        scope = FixtureScope.model_validate(body.scope)
    except ValidationError as exc:
        raise ApiError(422, "invalid_fixture", str(exc.errors()[0].get("msg", exc))) from exc
    if scope.kind != "flow":
        raise ApiError(
            422, "invalid_fixture", "a test case tests the whole flow: its scope must be 'flow'"
        )
    manifests = _manifests(deps)
    async with _tx(deps, ctx.workspace_id) as conn:
        suite = await _require_suite(conn, suite_id)
        draft = await _flow_draft(conn, suite.flow_id, manifests)
        try:
            _, definition = await load_run_definition(
                conn, deps.object_store, ctx.workspace_id, run_id
            )
            # The settings the run ran with, as the user chose to keep
            # them, compared with the workflow the case will run against.
            kept = kept_config(
                definition,
                draft.definition if draft is not None else None,
                manifests,
                body.keep_config,
            )
            ran = (
                kept
                if body.keep_config == "all"
                else kept_config(
                    definition,
                    draft.definition if draft is not None else None,
                    manifests,
                    "all",
                )
            )
            fixture = await fixture_from_run(
                conn,
                deps.object_store,
                workspace_id=ctx.workspace_id,
                run_id=run_id,
                definition=definition,
                manifests=manifests,
                scope=scope,
                mock=body.mock,
                overrides=kept.overrides,
            )
        except SeedError as error:
            raise ApiError(error.status, error.code, str(error), detail=error.detail) from error
        suggested: list[dict[str, Any]] = []
        output_step: str | None = None
        reads: str | None = None
        if body.suggest_checks:
            # The step that produced the flow's final output: its last step
            # with a stored output (as the eval gateway reads it when the run
            # has no output of its own).
            last = (
                await conn.execute(
                    text(
                        "SELECT r.output_ref AS run_ref, s.node_id, s.output_ref FROM runs r"
                        " LEFT JOIN LATERAL (SELECT node_id, output_ref FROM run_steps"
                        " WHERE run_id = r.id AND output_ref IS NOT NULL"
                        " ORDER BY step_index DESC LIMIT 1) s ON TRUE WHERE r.id = :r"
                    ),
                    {"r": run_id},
                )
            ).first()
            output_step = str(last.node_id) if last is not None and last.node_id else None
            reads = (
                checked_step(
                    definition,
                    manifests,
                    output_step,
                    replayed_in_evals(fixture, definition, manifests),
                )
                if output_step is not None
                else None
            )
            if output_step is None or reads == output_step:
                output_ref = (last.run_ref or last.output_ref) if last is not None else None
                output = await deps.object_store.get_json(str(output_ref)) if output_ref else None
                suggested = suggest_flow_checks(output if isinstance(output, dict) else None)
            elif reads is not None:
                # The output step is a stub in this case, so a check on it
                # would compare the stub with itself. Check the nearest step
                # that really runs, by the output it recorded in this run.
                doc = await deps.object_store.get_json(
                    step_output_key(ctx.workspace_id, run_id, reads)
                )
                if isinstance(doc, dict):
                    port, items = emitted_port(doc)
                    suggested = [
                        {**check, "step": reads, **({"port": port} if port != "main" else {})}
                        for check in suggest_flow_checks({"main": items})
                    ]
        row = await _write_workflow_case(
            conn,
            workspace_id=ctx.workspace_id,
            suite_id=suite_id,
            case_id=body.case_id,
            name=body.name or f"run {run_id[:8]}" + (f" · {scope.node}" if scope.node else ""),
            fixture=fixture,
            assertions=body.assertions,
            node_id=scope.node,
            source="run",
            source_run_id=run_id,
        )
    assert row is not None
    return SeededEvalCaseOut(
        **_case_out(row, draft).model_dump(),
        suggested_checks=suggested,
        output_step=output_step,
        checked_step=reads,
        config_differences=kept.differences,
        config_not_kept=kept.not_kept,
        config_ran=ran.overrides,
    )


# -- eval runs ---------------------------------------------------------


_EVAL_RUN_COLUMNS = (
    "id, suite_id, flow_id, flow_version, status, score, error, created_at, completed_at"
)


def _eval_run_out(row: Any) -> EvalRunOut:
    return EvalRunOut(
        id=str(row.id),
        suite_id=str(row.suite_id),
        flow_id=str(row.flow_id),
        flow_version=int(row.flow_version),
        status=str(row.status),
        score=float(row.score) if row.score is not None else None,
        error=str(row.error) if row.error else None,
        created_at=row.created_at,
        completed_at=row.completed_at,
    )


# -- Export / import ------------------------------


@evals_router.get("/{suite_id}/export")
async def export_suite_cases(
    suite_id: str, ctx: WorkspaceDep, deps: DepsDep, case_id: str | None = None
) -> Response:
    """The suite's cases — or one, with `case_id` — as an `EvalSuite` YAML
    file. Refused (422) when it looks like it holds a secret."""
    async with _tx(deps, ctx.workspace_id) as conn:
        suite = await _fetch_suite(conn, suite_id)
        flow_name = str((await _require_flow(conn, suite.flow_id)).name) if suite.flow_id else None
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_CASE_COLUMNS} FROM eval_cases WHERE suite_id = :id"
                    + (" AND id = :case_id" if case_id else "")
                    + " ORDER BY created_at"
                ),
                {"id": suite_id, **({"case_id": case_id} if case_id else {})},
            )
        ).all()
    if case_id and not rows:
        raise ApiError(404, "not_found", f"eval case {case_id} not found")
    cases = [_case_out(row).model_dump() for row in rows]
    try:
        body = export_suite(
            suite_name=suite.name,
            suite_kind=suite.kind,
            description=suite.description,
            flow_name=flow_name,
            cases=cases,
        )
    except CaseFileError as error:
        raise ApiError(422, error.code, str(error), detail=error.detail) from error
    filename = suite_slug(flow_name or suite.name) + (
        f"-{suite_slug(cases[0]['name'] or 'case')}" if case_id else "-tests"
    )
    return Response(
        content=body,
        media_type="application/yaml",
        headers={"Content-Disposition": f'attachment; filename="{filename}.yaml"'},
    )


class SuiteImport(BaseModel):
    #: The YAML file's text.
    content: str
    #: Check the file and say what would change, writing nothing.
    dry_run: bool = False


class SuiteImportOut(BaseModel):
    created: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    dry_run: bool = False
    #: By case name, the ways a case doesn't fit the workflow. Such a case
    #: still imports, so it can be fixed in the editor, but won't run until it is.
    issues: dict[str, list[CaseIssue]] = Field(default_factory=dict)


@evals_router.post("/{suite_id}/import")
async def import_suite_cases(
    suite_id: str, body: SuiteImport, ctx: WorkspaceDep, deps: DepsDep
) -> SuiteImportOut:
    """Import an `EvalSuite` YAML file into this suite: a case with the
    name of an existing one replaces its input, fixture, checks and weight;
    any other is added (`source = 'manual'`). Cases the file doesn't name
    stay. The whole file is checked first — any problem and nothing is
    written (422, every problem in `detail`)."""
    async with _tx(deps, ctx.workspace_id) as conn:
        suite = await _require_suite(conn, suite_id)
        flow_slug = (
            suite_slug(str((await _require_flow(conn, str(suite.flow_id))).name))
            if suite.flow_id
            else None
        )
        draft = await _flow_draft(conn, suite.flow_id, _manifests(deps))
        try:
            parsed = parse_suite_file(
                body.content,
                suite_kind=str(suite.kind),
                flow_slug=flow_slug,
                draft_hash=draft.definition_hash if draft is not None else None,
            )
        except CaseFileError as error:
            raise ApiError(422, error.code, str(error), detail=error.detail) from error
        existing: dict[str, str] = {}
        for row in (
            await conn.execute(
                text("SELECT id, name FROM eval_cases WHERE suite_id = :id ORDER BY created_at"),
                {"id": suite_id},
            )
        ).all():
            existing.setdefault(str(row.name), str(row.id))  # the oldest of a repeated name
        out = SuiteImportOut(warnings=parsed.warnings, dry_run=body.dry_run)
        for case in parsed.cases:
            (out.updated if case.name in existing else out.created).append(case.name)
            if case.fixture is not None and draft is not None:
                found = (
                    case_issues(case.fixture, draft.definition, draft.manifests)
                    if draft.definition is not None
                    else stale_issues(case.fixture, draft.node_ids, draft.variables)
                )
                if found:
                    out.issues[case.name] = found
        if out.issues:
            out.warnings.append(
                "Some cases don't fit the workflow and won't run until they're fixed: "
                + ", ".join(out.issues)
            )
        if body.dry_run:
            return out
        for case in parsed.cases:
            params = {
                "name": case.name,
                "input": json.dumps(case.input),
                "assertions": _normalize_assertions(case.assertions),
                "weight": case.weight,
                "fixture": case.fixture.model_dump_json() if case.fixture is not None else None,
            }
            if case.name in existing:
                await conn.execute(
                    text(
                        "UPDATE eval_cases SET input = CAST(:input AS jsonb),"
                        " assertions = CAST(:assertions AS jsonb), weight = :weight,"
                        " fixture = CAST(:fixture AS jsonb), updated_at = now() WHERE id = :id"
                    ),
                    {**params, "id": existing[case.name]},
                )
            else:
                await conn.execute(
                    text(
                        "INSERT INTO eval_cases (id, workspace_id, suite_id, name, input,"
                        " assertions, weight, source, fixture)"
                        " VALUES (:id, :ws, :suite_id, :name, CAST(:input AS jsonb),"
                        " CAST(:assertions AS jsonb), :weight, 'manual', CAST(:fixture AS jsonb))"
                    ),
                    {**params, "id": str(uuid7()), "ws": ctx.workspace_id, "suite_id": suite_id},
                )
    return out


async def eval_target_version(conn: AsyncConnection, flow_id: str, version: int) -> int:
    """The version an eval run pinned to `flow_version` runs — 404 when the
    flow has no such version, 409 when it never passed its gate (a blocked or
    still-gating candidate is not something a test should report on as if it
    were published). The definition is read by the eval gateway from the run's
    `flow_version`, the same way a gate run reads its candidate."""
    row = (
        await conn.execute(
            text("SELECT status FROM flow_versions WHERE flow_id = :fid AND version = :ver"),
            {"fid": flow_id, "ver": version},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no version {version}")
    if row.status not in ("published", "archived"):
        raise ApiError(
            409,
            "conflict",
            f"version {version} never passed its gate; run its tests on the draft instead",
        )
    return version


@evals_router.post("/{suite_id}/run", status_code=202)
async def trigger_eval_run(
    suite_id: str, body: EvalRunCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> EvalRunOut:
    """Run the suite against a flow's live version — or its draft (`draft`), or
    a chosen published version (`flow_version`): every case fans out as a
    child run in simulate mode through the tamtree-system `EvalRunWorkflow`.
    Returns 202 with the queued eval run, which records the version it ran."""
    require_one_target(body)
    if deps.temporal_system is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    eval_run_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        await require_runnable_cases(conn, suite_id, body.case_ids)
        flow = (
            await conn.execute(
                text(
                    "SELECT f.id, f.draft_definition, f.owner_kind, v.version FROM flows f"
                    " LEFT JOIN flow_versions v ON v.id = f.active_version_id"
                    " WHERE f.id = :id"
                ),
                {"id": body.flow_id},
            )
        ).first()
        if flow is None or flow.owner_kind == "assistant":
            # An assistant's flow is run only by its owner, through
            # `/api/assistant/evals/run`.
            raise ApiError(404, "not_found", f"flow {body.flow_id} not found")
        # The suite was checked at the gate; the flow it runs is in the body.
        require_on(authz, "run:flow", await resolve_ref(conn, "flow", str(body.flow_id)))
        definition_ref: str | None = None
        if body.draft:
            if not flow.draft_definition or deps.object_store is None:
                raise ApiError(409, "conflict", f"flow {body.flow_id} has no draft to run")
            snapshot = _as_json(flow.draft_definition, {})
            if body.definition is not None:
                try:
                    snapshot = FlowDefinition.model_validate(body.definition).model_dump(
                        mode="json", by_alias=True
                    )
                except ValidationError as error:
                    raise ApiError(422, "validation_error", str(error)) from error
            definition_ref = await store_definition(deps, ctx.workspace_id, eval_run_id, snapshot)
        elif body.flow_version is not None:
            await eval_target_version(conn, body.flow_id, body.flow_version)
        elif flow.version is None:
            raise ApiError(409, "conflict", f"flow {body.flow_id} has no published version")
        version = (
            0
            if body.draft
            else body.flow_version
            if body.flow_version is not None
            else int(flow.version)
        )
        row = await insert_eval_run(
            conn,
            ctx.workspace_id,
            eval_run_id,
            suite_id=suite_id,
            flow_id=body.flow_id,
            version=version,
            definition_ref=definition_ref,
            case_ids=body.case_ids,
        )
    await start_eval_run(deps, ctx.workspace_id, eval_run_id)
    return row


# -- shared with `/api/assistant/evals/run` -----------------------------------


async def require_runnable_cases(
    conn: AsyncConnection, suite_id: str, case_ids: list[str] | None
) -> None:
    """404 without the suite, 422 when it (or the picked subset) has no case."""
    await _require_suite(conn, suite_id)
    cases = (
        await conn.execute(
            text(
                "SELECT COUNT(*) AS n FROM eval_cases WHERE suite_id = :id"
                " AND (CAST(:ids AS uuid[]) IS NULL OR id = ANY(CAST(:ids AS uuid[])))"
            ),
            {"id": suite_id, "ids": case_ids},
        )
    ).scalar_one()
    if not int(cases):
        raise ApiError(422, "suite_has_no_cases", "add at least one case before running")


async def store_definition(
    deps: V1Deps, workspace_id: str, eval_run_id: str, snapshot: dict[str, Any]
) -> str:
    """Store the definition a draft eval run runs, so a later edit cannot
    change it mid-run. Returns its object-store key."""
    assert deps.object_store is not None
    ref = f"ws/{workspace_id}/eval-runs/{eval_run_id}/definition.json"
    await deps.object_store.put_json(ref, snapshot)
    return ref


async def insert_eval_run(
    conn: AsyncConnection,
    workspace_id: str,
    eval_run_id: str,
    *,
    suite_id: str,
    flow_id: str,
    version: int,
    definition_ref: str | None,
    case_ids: list[str] | None,
) -> EvalRunOut:
    """Queue the eval run's row, after the budget check (it spends real tokens)."""
    await check_budget(conn, workspace_id)
    row = (
        await conn.execute(
            text(
                "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version,"
                " definition_ref, case_ids)"
                " VALUES (:id, :ws, :suite_id, :flow_id, :version, :definition_ref,"
                " CAST(:case_ids AS uuid[]))"
                f" RETURNING {_EVAL_RUN_COLUMNS}"
            ),
            {
                "id": eval_run_id,
                "ws": workspace_id,
                "suite_id": suite_id,
                "flow_id": flow_id,
                "version": version,
                "definition_ref": definition_ref,
                "case_ids": case_ids,
            },
        )
    ).first()
    assert row is not None
    return _eval_run_out(row)


async def start_eval_run(deps: V1Deps, workspace_id: str, eval_run_id: str) -> None:
    """Start the system workflow that fans the cases out, once the row is committed."""
    from tamtree_engine import TQ_DEFAULT, EvalRunInput
    from tamtree_engine.workflows import EvalRunWorkflow

    assert deps.temporal_system is not None
    await deps.temporal_system.start_workflow(
        EvalRunWorkflow.run,
        EvalRunInput(workspace_id=workspace_id, eval_run_id=eval_run_id),
        id=f"eval-run-{eval_run_id}",
        task_queue=TQ_DEFAULT,
    )


@evals_router.get("/{suite_id}/runs")
async def list_eval_runs(
    suite_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: PageLimit = None,
    cursor: str | None = None,
) -> EvalRunPage:
    """Newest first.: `limit` pages it (keyset on created_at, id). The
    order used to be `id DESC`, which over random UUIDs is no order at all."""
    ks = keyset(cursor, limit, key="created_at", row_id="id", descending=True)
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_suite(conn, suite_id)
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_EVAL_RUN_COLUMNS} FROM eval_runs"
                    f" WHERE suite_id = :id{ks.where}{ks.order}"
                ),
                {"id": suite_id, **ks.params},
            )
        ).all()
    rows, next_cursor = ks.page(rows, "created_at")
    return EvalRunPage(items=[_eval_run_out(row) for row in rows], next_cursor=next_cursor)


@evals_router.get("/{suite_id}/runs/{eval_run_id}")
async def get_eval_run(
    suite_id: str, eval_run_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> EvalRunDetail:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    f"SELECT {_EVAL_RUN_COLUMNS}, results FROM eval_runs"
                    " WHERE id = :id AND suite_id = :suite_id"
                ),
                {"id": eval_run_id, "suite_id": suite_id},
            )
        ).first()
    if row is None:
        raise ApiError(404, "not_found", f"eval run {eval_run_id} not found")
    base = _eval_run_out(row)
    results = row.results
    if isinstance(results, str):
        results = json.loads(results)
    return EvalRunDetail(**base.model_dump(), results=results if isinstance(results, list) else [])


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


async def _require_flow(conn: AsyncConnection, flow_id: str) -> Any:
    row = (
        await conn.execute(text("SELECT id, name FROM flows WHERE id = :id"), {"id": flow_id})
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"flow {flow_id} not found")
    return row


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
