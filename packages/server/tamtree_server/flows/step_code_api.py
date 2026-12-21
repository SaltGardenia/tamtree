"""Studio flow surface: a step's packages, contract, webhook capture, and the code step's test,
generate, propose, explain and output-schema routes.
"""

import contextlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import FlowDefinition, WorkspaceContext
from tamtree_plugin_sdk import ToolLimits, ToolSpec

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.code.gen import (
    CodeGenIn,
    CodeGenOut,
    apply_redactor,
    build_messages,
    parse_reply,
    redact_sample,
)
from tamtree_server.code.run import (
    CodeTestIn,
    CodeTestOut,
    resolve_inputs,
    sanitize_error,
    strip_control,
)
from tamtree_server.flows.bench_agent import (
    ExplainIn,
    ExplainOut,
    ProposeIn,
    ProposeOut,
    explain_messages,
    parse_proposal,
    propose_messages,
)
from tamtree_server.flows.schema_gen import (
    SchemaGenIn,
    SchemaGenOut,
    build_schema_messages,
    parse_schema_reply,
)
from tamtree_server.flows.step_contract import (
    StepContractOut,
    observed_items,
    resolve_step_contract,
)
from tamtree_server.flows.studio_shared import _check_code_run_rate, _code_run_scope, _fetch_flow
from tamtree_server.models.usage_ledger import (
    NS_CODEGEN,
    NS_SCHEMA_INFER,
    record_usage,
)
from tamtree_server.models.usage_ledger import node_id as node_id_for
from tamtree_server.platform.deps import workspace_tx
from tamtree_server.platform.ratelimit import KeyLimits, RateLimited
from tamtree_server.platform.settings import Settings
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    V1Deps,
    check_budget,
)
from tamtree_server.webhooks.capture import (
    arm_capture,
    capture_url,
    read_capture,
    release_capture,
)

step_code_router = APIRouter(prefix="/api", dependencies=[Depends(require_workspace)])

logger = logging.getLogger(__name__)

_tx = workspace_tx


# -- in-editor Run Code -------------------------------------------


async def _studio_tool_runtime(request: Request, deps: V1Deps) -> Any:
    """The composite ToolRuntime — the *same* wiring the worker and the tools
    Inspector use (one execution path). Built once per process, cached on
    app state alongside the tools-API cache so a Run Code test can never drift
    onto a weaker sandbox than a real run."""
    runtime = getattr(request.app.state, "tool_runtime", None)
    if runtime is not None:
        return runtime
    if deps.crypto is None:
        raise ApiError(503, "unavailable", "Running code is not available here")
    from tamtree_server.tools.runtime_wiring import build_tool_runtime

    runtime = build_tool_runtime(db_engine=deps.db, registry=deps.registry, crypto=deps.crypto)
    request.app.state.tool_runtime = runtime
    return runtime


class PackageOut(BaseModel):
    """One declared package and what it resolved to."""

    name: str
    version: str | None = None
    resolved_version: str | None = None


class PackageSetOut(BaseModel):
    """A Code node's package set and where its resolution got to.

    `status` drives the editor's chip: still working, ready, or failed with a
    reason the author can act on."""

    node_id: str
    language: str
    status: Literal["resolving", "ready", "failed"]
    error: str | None = None
    packages: list[PackageOut] = []


class PackageSetPage(BaseModel):
    items: list[PackageSetOut] = []


@step_code_router.get("/flows/{flow_id}/packages")
async def flow_packages(flow_id: str, ctx: WorkspaceDep, deps: DepsDep) -> PackageSetPage:
    """Package-set status for every Code node in the flow's draft.

    Polled by the editor while a set resolves. Reads the *draft*, so what the
    panel shows is what the author is editing rather than what was last
    published."""
    from tamtree_server.code.packages import node_package_sets

    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        definition = row.draft_definition
        if not definition:
            return PackageSetPage()
        try:
            refs = node_package_sets(FlowDefinition.model_validate(definition))
        except ValueError:
            # An invalid declaration can't have a set; the save path is what
            # reports why, not this status read.
            return PackageSetPage()
        if not refs:
            return PackageSetPage()
        rows = (
            await conn.execute(
                text(
                    "SELECT set_hash, language, status, error, resolved"
                    " FROM code_package_sets WHERE set_hash = ANY(:hashes)"
                ),
                {"hashes": [ref.hash for ref in refs]},
            )
        ).all()

    by_key = {(str(r.language), str(r.set_hash)): r for r in rows}
    items: list[PackageSetOut] = []
    for ref in refs:
        found = by_key.get((ref.language, ref.hash))
        resolved = {
            str(entry.get("name")): str(entry.get("version"))
            for entry in (list(found.resolved or []) if found is not None else [])
        }
        raw_status = str(found.status) if found is not None else "resolving"
        # A row we haven't seen means the save that creates it hasn't landed
        # yet — "resolving" is the honest state, not an error.
        status: Literal["resolving", "ready", "failed"] = "resolving"
        if raw_status == "ready":
            status = "ready"
        elif raw_status == "failed":
            status = "failed"
        items.append(
            PackageSetOut(
                node_id=ref.node_id,
                language=ref.language,
                status=status,
                error=str(found.error) if found is not None and found.error else None,
                packages=[
                    PackageOut(
                        name=spec.name,
                        version=spec.version,
                        resolved_version=resolved.get(spec.name),
                    )
                    for spec in ref.specs
                ],
            )
        )
    return PackageSetPage(items=items)


#: How far back a step's last output is looked for. `run_steps` is partitioned by
#: `created_at`, so an unbounded scan reads every partition on a route the editor
#: calls on every node select; a month is well past the point where "the shape it
#: produced last time" is the shape anyone is still mapping against.
_OBSERVED_WINDOW_DAYS = 30


async def _last_step_output(
    conn: AsyncConnection,
    workspace_id: str,
    flow_id: str,
    node_id: str,
    run_id: str | None,
) -> tuple[str, str] | None:
    """`(run_id, output_ref)` of the most recent run that produced output for
    this node — the observed provenance's source. `None` when it has never run
    inside the window, which is the normal state of a flow being built."""
    if run_id:
        row = (
            await conn.execute(
                text(
                    "SELECT run_id, output_ref FROM run_steps"
                    " WHERE workspace_id = :ws AND run_id = :run AND node_id = :node"
                    " AND run_id IN (SELECT id FROM runs WHERE id = :run AND flow_id = :flow)"
                    " AND output_ref IS NOT NULL"
                    " ORDER BY created_at DESC LIMIT 1"
                ),
                {"ws": workspace_id, "run": run_id, "node": node_id, "flow": flow_id},
            )
        ).first()
    else:
        row = (
            await conn.execute(
                text(
                    "SELECT s.run_id, s.output_ref FROM run_steps s"
                    " JOIN runs r ON r.id = s.run_id AND r.workspace_id = s.workspace_id"
                    " WHERE s.workspace_id = :ws AND r.flow_id = :flow AND s.node_id = :node"
                    " AND s.output_ref IS NOT NULL AND s.created_at >= :floor"
                    " ORDER BY s.created_at DESC LIMIT 1"
                ),
                {
                    "ws": workspace_id,
                    "flow": flow_id,
                    "node": node_id,
                    "floor": datetime.now(UTC) - timedelta(days=_OBSERVED_WINDOW_DAYS),
                },
            )
        ).first()
    if row is None or not row.output_ref:
        return None
    return str(row.run_id), str(row.output_ref)


async def _trigger_sample(
    conn: AsyncConnection, flow_id: str, node_id: str
) -> dict[str, Any] | None:
    """A trigger's last *real* fire, as a port payload.

    A trigger is the one step a test run tells you nothing about — it is handed
    an empty item — so without this the first step of a flow has a contract
    built from a payload nobody ever sent. `trigger_state.last_sample` is the
    real delivery, stored as `{item: {...}}`; an oversized one is stored as a
    `{truncated: true, bytes: n}` marker instead, which describes the storage
    rather than the payload and is skipped for the reason `fieldsFromSample`
    skips it — offering `truncated` and `bytes` as fields is worse than
    offering none.
    """
    row = (
        await conn.execute(
            text(
                "SELECT ts.last_sample FROM triggers t"
                " JOIN trigger_state ts ON ts.trigger_id = t.id"
                " WHERE t.flow_id = :flow AND t.config->>'node_id' = :node"
                " AND ts.last_sample IS NOT NULL LIMIT 1"
            ),
            {"flow": flow_id, "node": node_id},
        )
    ).first()
    sample = row.last_sample if row is not None else None
    if not isinstance(sample, dict) or not isinstance(sample.get("item"), dict):
        return None
    return {"main": [{"json": sample["item"]}]}


@step_code_router.get("/flows/{flow_id}/steps/{node_id}/contract")
async def step_contract(
    flow_id: str,
    node_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    port: str = Query("main", description="Which output port to describe"),
    run_id: str | None = Query(None, description="Read samples from this run, not the latest"),
) -> StepContractOut:
    """What this step emits — one contract merged from every provenance
    there is (`step_contract.py` holds the precedence and the reasoning).

    Read against the **draft**, like every other editor read here: the shape
    being mapped is the one the author is editing, not the one last published.

    Degrades rather than fails. A node with no declaration, no author-typed
    schema and no run yields an empty contract, which is honestly "nothing is
    known about this step yet" — the state the editor was permanently in before
    this route existed."""
    from tamtree_server.plugins.declarative import resolve_node_manifests

    async with _tx(deps, ctx.workspace_id) as conn:
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
        definition: FlowDefinition | None = None
        if flow.draft_definition:
            # A draft that no longer parses is a draft mid-edit; the save path
            # is what reports why, not a read the panel makes on every click.
            with contextlib.suppress(Exception):
                definition = FlowDefinition.model_validate(flow.draft_definition)
        node = next((n for n in (definition.nodes if definition else []) if n.id == node_id), None)
        if definition is not None and node is None:
            raise ApiError(404, "not_found", f"flow {flow_id} has no step {node_id}")
        found = await _last_step_output(conn, ctx.workspace_id, flow_id, node_id, run_id)
        # Only when no run answered: a real delivery describes the trigger, but
        # a run this author just watched describes what they are working on.
        fired = (
            await _trigger_sample(conn, flow_id, node_id)
            if found is None and run_id is None
            else None
        )

    # Object-store read outside the transaction, as the output drawer's does.
    payload: dict[str, Any] | None = fired
    observed_run_id: str | None = None
    if found is not None and deps.object_store is not None:
        observed_run_id, output_ref = found
        stored = await deps.object_store.get_json(output_ref)
        if isinstance(stored, dict):
            payload = stored
    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=ctx.workspace_id, engine=deps.db
    )
    items, sample_source = observed_items(
        definition, node_id, payload, port, "trigger" if fired is not None else "run"
    )
    return resolve_step_contract(
        node_id=node_id,
        port=port,
        node=node,
        manifest=manifests.get(node.type) if node is not None else None,
        items=items,
        sample_source=sample_source,
        run_id=observed_run_id,
    )


class WebhookCaptureOut(BaseModel):
    """The state of one step's "listen for a test event" window."""

    #: False when nothing is armed — the resting state, and not an error.
    armed: bool
    #: Where a sender should post. `None` once nothing is armed.
    url: str | None = None
    expires_at: str | None = None
    #: True once the window has closed with nothing caught — a different
    #: sentence from "not armed", and the one the author needs.
    expired: bool = False
    captured_at: str | None = None
    #: The delivery, as JSON. `None` until one arrives.
    payload: Any | None = None


def _capture_out(row: dict[str, Any] | None, public_url: str) -> WebhookCaptureOut:
    if row is None:
        return WebhookCaptureOut(armed=False)
    expires_at = row["expires_at"]
    captured_at = row["captured_at"]
    expired = captured_at is None and expires_at is not None and expires_at <= datetime.now(UTC)
    return WebhookCaptureOut(
        armed=True,
        url=capture_url(public_url, str(row["token"])),
        expires_at=expires_at.isoformat() if expires_at else None,
        expired=expired,
        captured_at=captured_at.isoformat() if captured_at else None,
        payload=row["payload"],
    )


@step_code_router.post("/flows/{flow_id}/steps/{node_id}/webhook-capture")
async def arm_webhook_capture(
    flow_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> WebhookCaptureOut:
    """Start listening for one test delivery, on a disposable URL.

    Editor-only and draft-only by design — the whole point is to describe a
    payload *before* the flow is published. Nothing here registers a webhook,
    and a delivery to this URL never starts a run
    (`webhook_capture.py` carries the reasoning and the two product calls).

    Editor role is enforced centrally by `enforce_studio_authz` via the route's
    `ROUTE_TABLE` entry, like every other write here."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = await arm_capture(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, node_id=node_id
        )
    return _capture_out(row, Settings().webhook_url())


@step_code_router.get("/flows/{flow_id}/steps/{node_id}/webhook-capture")
async def get_webhook_capture(
    flow_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> WebhookCaptureOut:
    """Has anything arrived yet? Polled by the editor while a window is
    open; answers `armed: false` for a step that never armed one, which is the
    resting state rather than a 404."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        row = await read_capture(
            conn, workspace_id=ctx.workspace_id, flow_id=flow_id, node_id=node_id
        )
    return _capture_out(row, Settings().webhook_url())


@step_code_router.delete("/flows/{flow_id}/steps/{node_id}/webhook-capture", status_code=204)
async def stop_webhook_capture(
    flow_id: str, node_id: str, ctx: WorkspaceDep, deps: DepsDep
) -> Response:
    """Stop listening, and drop what was caught. Deleting the payload is
    the point, not a side effect — a webhook body is usually somebody's real
    data, and "I'm done with this" has to mean it is gone."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _fetch_flow(conn, ctx.workspace_id, flow_id)
        await release_capture(conn, workspace_id=ctx.workspace_id, flow_id=flow_id, node_id=node_id)
    return Response(status_code=204)


@step_code_router.post("/flows/{flow_id}/nodes/{node_id}/test-code")
async def test_code(
    flow_id: str,
    node_id: str,
    body: CodeTestIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> CodeTestOut:
    """Run Code: execute one Code node's code against sample input through
    the shared runtime, behind the same authz + budget + rate gates as
    `test-run`. Editor tooling only — no run row, no Temporal, no idempotency
    ledger (code tools are not side-effecting) — but audited (`code.test`).

    Code execution is built in: this runs in the app's own sandbox on every
    deployment profile, the same driver a published Code step uses, and
    never in the App Runtime.

    Editor role is enforced centrally by `enforce_studio_authz` via the route's
    `ROUTE_TABLE` entry (viewers get a 403 before the handler runs)."""
    if body.language not in ("python", "javascript"):
        raise ApiError(422, "validation_error", f"unknown language {body.language!r}")

    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # 402 before executing
    await _check_code_run_rate(request, ctx.workspace_id)  # 429 at the cap

    node_items, sample_items, variables = await _code_run_scope(
        deps, ctx.workspace_id, flow_id, node_id, body.sample_items, body.run_id
    )
    try:
        inputs = resolve_inputs(
            body.input_data,
            sample_items=sample_items,
            node_items=node_items,
            variables=variables,
        )
    except ValueError as error:  # bad expression / row — plain-language, no leak
        message = sanitize_error(str(error))
        # `logs` stays **absent**, and that is the signal, not an oversight: the
        # sandbox was never created, so there is nothing that could have been
        # printed. The executed paths below always send a list (empty when the
        # code printed nothing), which lets the pane tell "ran and printed
        # nothing" from "never ran" and stop answering the second with "add
        # print() to your code" — advice an author whose print is on line 1 can
        # only read as the product not listening.
        return CodeTestOut(ok=False, error=message, detail=message, variables=variables)

    runtime = await _studio_tool_runtime(request, deps)
    # Same helpers the node uses, so the editor and a real run resolve an egress
    # level identically (applied to configuration, not just execution).
    from tamtree_nodes.code import build_hosts, resolve_network_level

    from tamtree_server.code.egress import PolicyViolation, check_egress, load_policy

    try:
        network = resolve_network_level(body.network, body.allow_network)
        hosts = build_hosts(body.network_hosts)
    except ValueError as error:
        raise ApiError(422, "validation_error", str(error)) from error
    # The same workspace bound flow-save enforces. Without it, Run Code
    # would be a way to exercise egress the workspace forbids on a saved flow.
    async with _tx(deps, ctx.workspace_id) as conn:
        try:
            check_egress(await load_policy(conn), network, hosts)
        except PolicyViolation as error:
            raise ApiError(422, "validation_error", str(error)) from error
    limits = ToolLimits(
        timeout_s=min(int(body.timeout_s or 30), 30),
        network=network,
        egress_allowlist=hosts,
    )
    result = await runtime.execute(
        ToolSpec(id=f"code:{node_id}", kind="code"),
        {
            "language": body.language,
            "code": body.code,
            "items": sample_items,
            "inputs": inputs,
            # The same `variables` the Inputs rows above resolved against,
            # so `variables['x']` in the code and `{{ $vars['x'] }}` in a row
            # cannot answer differently in the one surface built to compare
            # them. `_code_run_scope` already computed it from the flow's
            # declared defaults (architect).
            "variables": variables,
        },
        workspace_id=ctx.workspace_id,
        idempotency_key=None,
        limits=limits,
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action="code.test",
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
        )

    if not result.ok:
        message = sanitize_error(result.error or "code failed")
        failed_logs = (result.output or {}).get("logs", []) or []
        reported_line = (result.output or {}).get("error_line")
        return CodeTestOut(
            ok=False,
            error=message,
            detail=message,
            error_line=reported_line if isinstance(reported_line, int) else None,
            # Whatever the code printed before it failed. The runtime recovers
            # these from the launcher's stderr; this branch used to send none at
            # all, so the Logs pane offered "Nothing logged. Add print() to your
            # code" to an author whose prints had run and been discarded — the
            # one instruction guaranteed not to help. Same treatment as the
            # success path: control-stripped before it reaches the browser.
            logs=[strip_control(str(line)) for line in failed_logs],
            duration_ms=result.duration_ms,
            variables=variables,
            # Reported on a failure too. "What did `inputs['x']` actually
            # hold" is the first question a KeyError asks, and the row that fed
            # it is on screen next to the error.
            inputs=inputs,
        )
    output = result.output or {}
    raw_logs = output.get("logs", []) or []
    return CodeTestOut(
        ok=True,
        items=output.get("items", []),
        logs=[strip_control(str(line)) for line in raw_logs],  # Before render
        duration_ms=result.duration_ms,
        # Reported on every outcome, failures included: "which starting values
        # did this run against" is asked hardest when the code did not work.
        variables=variables,
        # The Inputs rows as resolved, so the card can print the value
        # between a row's `{{ }}` and the `inputs['name']` its code reads.
        inputs=inputs,
    )


async def _check_code_gen_rate(request: Request, workspace_id: str) -> None:
    """the codegen arm: a lower per-workspace cap than Run Code's, because
    each call spends provider money. Same limiter, same fail-open posture."""
    limiter = getattr(request.app.state, "rate_limiter", None)
    rpm = Settings().code_gen_rate_per_min
    if limiter is None or rpm <= 0:
        return
    limits = KeyLimits(key_ref=f"codegen:{workspace_id}", rate_limit_rpm=rpm)
    try:
        await limiter.acquire(limits)
    except RateLimited as error:
        detail = {"retry_after_s": error.retry_after_s} if error.retry_after_s is not None else None
        raise ApiError(429, error.code, error.message, detail=detail) from error


async def _code_node_context(
    deps: V1Deps, workspace_id: str, flow_id: str, node_id: str
) -> tuple[list[str], list[str]]:
    """The node's Inputs row **names** and its declared package names, read
    from the draft. Names only — a row's value can hold live customer data
    pulled through `{{ }}`, and the author does not expect the editor to
    forward it to a model provider."""
    async with _tx(deps, workspace_id) as conn:
        flow = await _fetch_flow(conn, workspace_id, flow_id)
    if not flow.draft_definition:
        return [], []
    try:
        definition = FlowDefinition.model_validate(flow.draft_definition)
    except Exception:  # a malformed draft must not block generation
        return [], []
    node = next((n for n in definition.nodes if n.id == node_id), None)
    if node is None:
        return [], []
    names = [
        str(row.get("name"))
        for row in (node.params.get("input_data") or [])
        if isinstance(row, dict) and row.get("name")
    ]
    packages: list[str] = []
    for entry in node.params.get("packages") or []:
        if isinstance(entry, dict) and entry.get("name"):
            version = entry.get("version")
            packages.append(f"{entry['name']}=={version}" if version else str(entry["name"]))
    return names, packages


@step_code_router.post("/flows/{flow_id}/nodes/{node_id}/generate-code")
async def generate_code(
    flow_id: str,
    node_id: str,
    body: CodeGenIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> CodeGenOut:
    """Codegen: one server-side model call that returns code for the
    author to preview. Gate order copies `test-code` — authz (centrally, via
    `ROUTE_TABLE`) → budget → rate limit → the call.

    This endpoint **never executes anything**. It returns text; show it
    as a diff the user applies by hand, and applying it is an ordinary param
    edit. That is what keeps the injection risk tolerable: prompt injection through upstream
    sample data can at worst produce code the user reads, discards, or runs in
    exactly the sandbox hand-written code runs in (ST-7).

    Not gated on the hosted profile: generation is a control-plane call, not code
    execution. The *result* still cannot be run there, because refuses
    execution in the runtime."""
    if body.language not in ("python", "javascript"):
        raise ApiError(422, "validation_error", f"unknown language {body.language!r}")
    if body.mode not in ("write", "modify", "fix"):
        raise ApiError(422, "validation_error", f"unknown mode {body.mode!r}")
    if not body.prompt.strip():
        raise ApiError(422, "validation_error", "Describe what you want the step to do.")

    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # 402 before spending
    await _check_code_gen_rate(request, ctx.workspace_id)  # 429 at the cap

    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI generation isn't configured on this deployment.")
    from tamtree_server.models.resolver import PostgresModelResolver

    resolver = PostgresModelResolver(deps.db, deps.crypto)
    raw = await resolver.resolve_profile(ctx.workspace_id, body.model_profile)
    if raw is None:
        raise ApiError(
            422,
            "validation_error",
            "No model is set up for this workspace yet. Add one under Models first.",
        )

    input_names, packages = await _code_node_context(deps, ctx.workspace_id, flow_id, node_id)
    _, sample_items, _ = await _code_run_scope(deps, ctx.workspace_id, flow_id, node_id, None)
    # Sample values are redacted before they leave the deployment, and the
    # slot is dropped entirely when no PII detector is wired (fail closed).
    sample = await apply_redactor(
        redact_sample(sample_items),
        deps.registry.guardrails().get("pii"),
        ctx.workspace_id,
    )
    messages = build_messages(body, input_names=input_names, packages=packages, sample=sample)

    from tamtree_ai.providers.models import ModelProfile, billed_cost_of_response, build_router

    profile = ModelProfile.model_validate(raw)
    try:
        # `cast`: LiteLLM types `messages` as a union of provider TypedDicts;
        # plain role/content dicts are what it actually accepts and what every
        # other call site here passes.
        response = await build_router([profile]).acompletion(
            model=profile.name, messages=cast(Any, messages)
        )
    except Exception as error:  # A provider error must not carry its payload
        logger.warning("code.generate provider call failed", exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error

    code, summary = parse_reply(str(response.choices[0].message.content or ""))
    raw_usage = getattr(response, "usage", None)
    usage = {
        "tokens_in": int(getattr(raw_usage, "prompt_tokens", 0) or 0),
        "tokens_out": int(getattr(raw_usage, "completion_tokens", 0) or 0),
    }
    # These counts used to go only into the audit-log metadata below —
    # measured, recorded somewhere useless for cost, and never billed to
    # anyone. `code.generate` is authoring spend, so it ledgers with a NULL
    # `run_id` like knowledge ingest; the flow node is what makes the row
    # dedupe and what makes it explicable to a user reading their bill.
    await record_usage(
        deps.db,
        workspace_id=ctx.workspace_id,
        node_id=node_id_for(NS_CODEGEN, flow_id, node_id),
        provider=profile.provider,
        model=profile.model,
        tokens_in=usage["tokens_in"],
        tokens_out=usage["tokens_out"],
        # The provider's own figure, off the same response the token counts
        # came from. Without it this row fell through to the estimated
        # `catalog` rung for spend the provider had already priced.
        cost_usd=billed_cost_of_response(response),
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action="code.ai_generate",  # Who, which node, which mode, which profile
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
            metadata={
                "mode": body.mode,
                "language": body.language,
                "model_profile_id": raw.get("id"),
                **usage,
            },
        )

    return CodeGenOut(
        code=code,
        summary=sanitize_error(summary) if summary else "",
        model_profile_id=str(raw.get("id")) if raw.get("id") else None,
        usage=usage,
    )


# -- Step Workbench Phase 9: the agent on the bench ------------------------------


async def _bench_model_call(
    request: Request,
    ctx: WorkspaceContext,
    deps: V1Deps,
    *,
    flow_id: str,
    node_id: str,
    model_profile: str | None,
    input_sample: list[dict[str, Any]] | None,
    build: Any,
    action: str,
) -> tuple[str, Any, dict[str, int]]:
    """One bench model call (9.1/9.3), gated like code generation: authz
    (centrally) → budget → rate limit → redacted sample → the call → ledger →
    audit. Returns the reply text, the step's manifest and the usage."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)
        flow = await _fetch_flow(conn, ctx.workspace_id, flow_id)
    await _check_code_gen_rate(request, ctx.workspace_id)
    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI help isn't configured on this deployment.")
    node_type = next(
        (
            str(n.get("type"))
            for n in (flow.draft_definition or {}).get("nodes", [])
            if isinstance(n, dict) and n.get("id") == node_id
        ),
        None,
    )
    if node_type is None:
        raise ApiError(404, "not_found", f"step {node_id!r} is not in this workflow")
    from tamtree_server.models.resolver import PostgresModelResolver
    from tamtree_server.plugins.declarative import resolve_node_manifests

    manifests = await resolve_node_manifests(
        deps.registry, workspace_id=ctx.workspace_id, engine=deps.db
    )
    manifest = manifests.get(node_type)
    raw = await PostgresModelResolver(deps.db, deps.crypto).resolve_profile(
        ctx.workspace_id, model_profile
    )
    if raw is None:
        raise ApiError(
            422,
            "validation_error",
            "No model is set up for this workspace yet. Add one under Models first.",
        )
    sample = await apply_redactor(
        redact_sample(input_sample), deps.registry.guardrails().get("pii"), ctx.workspace_id
    )
    messages = build(node_type=node_type, manifest=manifest, sample=sample)

    from tamtree_ai.providers.models import ModelProfile, billed_cost_of_response, build_router

    profile = ModelProfile.model_validate(raw)
    try:
        response = await build_router([profile]).acompletion(
            model=profile.name, messages=cast(Any, messages)
        )
    except Exception as error:  # A provider error must not carry its payload
        logger.warning("%s provider call failed", action, exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error
    raw_usage = getattr(response, "usage", None)
    usage = {
        "tokens_in": int(getattr(raw_usage, "prompt_tokens", 0) or 0),
        "tokens_out": int(getattr(raw_usage, "completion_tokens", 0) or 0),
    }
    await record_usage(
        deps.db,
        workspace_id=ctx.workspace_id,
        node_id=node_id_for(NS_CODEGEN, flow_id, node_id, action),
        provider=profile.provider,
        model=profile.model,
        tokens_in=usage["tokens_in"],
        tokens_out=usage["tokens_out"],
        cost_usd=billed_cost_of_response(response),
    )
    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            action=action,
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
            metadata={"model_profile_id": raw.get("id"), **usage},
        )
    return str(response.choices[0].message.content or ""), manifest, usage


@step_code_router.post("/flows/{flow_id}/nodes/{node_id}/propose")
async def propose_step_change(
    flow_id: str,
    node_id: str,
    body: ProposeIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> ProposeOut:
    """9.1 "Make the output look like this": new params for the step. Runs
    nothing — the editor tests the proposal against the flow's cases before
    it shows it, and accepting it is an ordinary, undoable edit."""
    reply, manifest, usage = await _bench_model_call(
        request,
        ctx,
        deps,
        flow_id=flow_id,
        node_id=node_id,
        model_profile=body.model_profile,
        input_sample=body.input_sample,
        build=lambda **kwargs: propose_messages(body=body, **kwargs),
        action="step.ai_propose",
    )
    try:
        params, summary = parse_proposal(reply, manifest)
    except (ValueError, json.JSONDecodeError) as error:
        raise ApiError(502, "upstream_error", f"The proposal could not be used: {error}") from error
    return ProposeOut(
        params=params, summary=sanitize_error(summary) if summary else "", usage=usage
    )


@step_code_router.post("/flows/{flow_id}/nodes/{node_id}/explain")
async def explain_step(
    flow_id: str,
    node_id: str,
    body: ExplainIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> ExplainOut:
    """9.3 Explain this step, or its failure, from the attempt's input, what
    it sent and what came back."""
    reply, _, usage = await _bench_model_call(
        request,
        ctx,
        deps,
        flow_id=flow_id,
        node_id=node_id,
        model_profile=body.model_profile,
        input_sample=body.input_sample,
        build=lambda **kwargs: explain_messages(body=body, **kwargs),
        action="step.ai_explain",
    )
    return ExplainOut(explanation=strip_control(reply).strip(), usage=usage)


@step_code_router.post("/flows/{flow_id}/nodes/{node_id}/infer-output-schema")
async def infer_output_schema(
    flow_id: str,
    node_id: str,
    body: SchemaGenIn,
    request: Request,
    ctx: WorkspaceDep,
    deps: DepsDep,
) -> SchemaGenOut:
    """(AI half): guess what a Code step produces by reading its source.

    The deterministic half is the better answer whenever it applies — run the
    step and adopt the shape that actually came out. This is the fallback for a
    step with no run to adopt: one needing a credential nobody has wired, one
    with side effects, one written before its upstream exists.

    Gate order is `generate_code`'s, for the same reason — it is the same kind of
    call: authz (centrally, via `ROUTE_TABLE`) → budget → rate limit →
    resolve profile → the call. It shares the codegen rate bucket deliberately:
    the cap exists because each call spends provider money, and a second endpoint
    with its own allowance would just widen the hole.

    Executes nothing, so — like `generate_code` and unlike `test-code` — it is
    not refused on the hosted profile. The result is a *param value*, not code."""
    if body.language not in ("python", "javascript"):
        raise ApiError(422, "validation_error", f"unknown language {body.language!r}")
    if not body.code.strip():
        raise ApiError(422, "validation_error", "Write some code first — there's nothing to read.")

    async with _tx(deps, ctx.workspace_id) as conn:
        await check_budget(conn, ctx.workspace_id)  # 402 before spending
    await _check_code_gen_rate(request, ctx.workspace_id)  # 429 at the cap

    if deps.crypto is None:
        raise ApiError(503, "unavailable", "AI generation isn't configured on this deployment.")
    from tamtree_server.models.resolver import PostgresModelResolver

    resolver = PostgresModelResolver(deps.db, deps.crypto)
    raw = await resolver.resolve_profile(ctx.workspace_id, body.model_profile)
    if raw is None:
        raise ApiError(
            422,
            "validation_error",
            "No model is set up for this workspace yet. Add one under Models first.",
        )

    input_names, _packages = await _code_node_context(deps, ctx.workspace_id, flow_id, node_id)
    _, sample_items, _ = await _code_run_scope(deps, ctx.workspace_id, flow_id, node_id, None)
    # exactly as codegen: the sample is redacted before it leaves the
    # deployment, and the slot is dropped entirely when no PII detector is wired.
    sample = await apply_redactor(
        redact_sample(sample_items),
        deps.registry.guardrails().get("pii"),
        ctx.workspace_id,
    )
    messages = build_schema_messages(
        body.code, language=body.language, input_names=input_names, sample=sample
    )

    from tamtree_ai.providers.models import ModelProfile, billed_cost_of_response, build_router

    profile = ModelProfile.model_validate(raw)
    try:
        # `cast` for the same reason as `generate_code`: LiteLLM types `messages`
        # as a union of provider TypedDicts.
        response = await build_router([profile]).acompletion(
            model=profile.name, messages=cast(Any, messages)
        )
    except Exception as error:  # A provider error must not carry its payload
        logger.warning("schema.infer provider call failed", exc_info=True)
        raise ApiError(
            502, "upstream_error", "The model couldn't be reached. Try again in a moment."
        ) from error

    schema, summary = parse_schema_reply(str(response.choices[0].message.content or ""))
    raw_usage = getattr(response, "usage", None)
    usage = {
        "tokens_in": int(getattr(raw_usage, "prompt_tokens", 0) or 0),
        "tokens_out": int(getattr(raw_usage, "completion_tokens", 0) or 0),
    }
    # These counts used to go only into the audit-log metadata below —
    # measured, recorded somewhere useless for cost, and never billed to
    # anyone. `schema.infer` is authoring spend, so it ledgers with a NULL
    # `run_id` like knowledge ingest; the flow node is what makes the row
    # dedupe and what makes it explicable to a user reading their bill.
    await record_usage(
        deps.db,
        workspace_id=ctx.workspace_id,
        node_id=node_id_for(NS_SCHEMA_INFER, flow_id, node_id),
        provider=profile.provider,
        model=profile.model,
        tokens_in=usage["tokens_in"],
        tokens_out=usage["tokens_out"],
        # As in `code.generate` above — the billed figure is on the
        # response, and dropping it estimated spend that was already priced.
        cost_usd=billed_cost_of_response(response),
    )

    async with _tx(deps, ctx.workspace_id) as conn:
        await record_audit(
            conn,
            ctx,
            # `found` rather than the schema itself: the audit log is not
            # where a param value belongs, and whether the assist produced
            # anything is the part worth being able to ask about later.
            action="schema.ai_infer",
            target_type="flow_node",
            target_id=f"{flow_id}:{node_id}",
            metadata={
                "language": body.language,
                "model_profile_id": raw.get("id"),
                "found": schema is not None,
                **usage,
            },
        )

    return SchemaGenOut(
        json_schema=schema,
        summary=sanitize_error(summary) if summary else "",
        model_profile_id=str(raw.get("id")) if raw.get("id") else None,
        usage=usage,
    )
