"""Shared publish core (versioning, rollback).

One implementation of "copy the draft into an immutable `flow_versions` row
through the promotion gate", used by every publish surface: the studio
`POST /api/flows/{id}/publish`, the studio rollback (republish an older
version), and the programmatic `POST /v1/flows/{id}/publish`.

`stage_publish` does all the DB work inside the caller's workspace-scoped
transaction: validate the draft, re-check skill/agent attachments (a scan may
have flipped since the draft was saved), strip pinned data,
collect the gate suites, and insert the candidate version. With no gates the
candidate activates inline (moves `active_version_id`, re-registers an active
flow's triggers). With gates it lands `pending_gate` with one staged
`eval_runs` row per suite — the caller then calls `dispatch_promotion`
**after its transaction commits** so the tamtree-system `PromotionWorkflow`
never races an uncommitted candidate row.

Layering: this module deliberately imports the `tamtree_server.v1.api` helpers at
call time (the `attach_checks` precedent) so `v1.py` can import it at module
level without a cycle.
"""

import json
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine import (
    TQ_DEFAULT,
    PromotionGateItem,
    PromotionInput,
    PromotionWorkflow,
    check_crew_agents,
)
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7
from temporalio.client import Client as TemporalClient

from tamtree_server.agents.pins import pin_agent_versions
from tamtree_server.runs.triggers import rearm_published_triggers

if TYPE_CHECKING:
    from tamtree_server.auth.authz import Authz

__all__ = ["StagedPublish", "dispatch_promotion", "gate_suites", "stage_publish"]


@dataclass
class StagedPublish:
    """What `stage_publish` left in the DB: the candidate `flow_versions` row
    and — when gated — the staged eval runs `dispatch_promotion` hands to the
    `PromotionWorkflow`."""

    workspace_id: str
    flow_id: str
    version_id: str
    version: int
    status: Literal["published", "pending_gate"]
    gates: list[PromotionGateItem] = field(default_factory=list)


async def gate_suites(
    conn: AsyncConnection, workspace_id: str, flow_id: str
) -> list[tuple[str, float]]:
    """The eval suites gating this flow's publish: explicitly attached
    `promotion_gates`, plus — when the workspace has a mandatory governance
    policy — every `policy_compliance` suite (default threshold 0.9).
    Empty suites are skipped: an eval run of a suite with no cases scores 0.0
    and would block every publish. An explicit attachment's threshold wins
    over the policy default for the same suite."""
    gates: dict[str, float] = {}
    rows = (
        await conn.execute(
            text(
                "SELECT g.suite_id, g.threshold FROM promotion_gates g"
                " JOIN eval_suites s ON s.id = g.suite_id"
                " WHERE g.flow_id = :flow_id"
                " AND EXISTS (SELECT 1 FROM eval_cases c WHERE c.suite_id = s.id)"
            ),
            {"flow_id": flow_id},
        )
    ).all()
    for row in rows:
        gates[str(row.suite_id)] = float(row.threshold)
    has_mandatory = (
        await conn.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM policies"
                # Switched off (0073) — not enforced, so it does not force
                # the policy_compliance suite onto this publish.
                " WHERE workspace_id = :ws AND enforcement = 'mandatory' AND enabled)"
            ),
            {"ws": workspace_id},
        )
    ).scalar_one()
    if has_mandatory:
        compliance = (
            await conn.execute(
                text(
                    "SELECT s.id FROM eval_suites s WHERE s.kind = 'policy_compliance'"
                    " AND EXISTS (SELECT 1 FROM eval_cases c WHERE c.suite_id = s.id)"
                )
            )
        ).all()
        for row in compliance:
            gates.setdefault(str(row.id), 0.9)
    return sorted(gates.items())


async def stage_publish(
    conn: AsyncConnection,
    *,
    ctx: WorkspaceContext,
    db: AsyncEngine,
    registry: PluginRegistry,
    temporal: TemporalClient | None,
    workspace_id: str,
    flow_id: str,
    published_by: str | None = None,
    note: str | None = None,
    keep_agent_pins_from: FlowDefinition | None = None,
    authz: "Authz | None" = None,
) -> StagedPublish:
    """Copy the flow's draft into an immutable candidate `flow_versions` row.

    Runs inside the caller's workspace-scoped transaction. Ungated: the row
    lands `published` and activates inline (`temporal` re-registers an active
    flow's triggers). Gated: the row lands `pending_gate` with one staged
    `eval_runs` row per suite — call `dispatch_promotion` after commit.

    `note` is the publisher's "What changed?", kept on the
    version and as immutable as its definition; blank reads as none.

    Every agent the flow names is pinned to its active version in the
    snapshot (`agent_pins`), so the version runs what it was published with.
    `keep_agent_pins_from` is a rollback's target: its pins are kept.

    `authz`: the publisher. Under a resource-scoped policy every flow
    the definition reaches must be one they may run; a trigger or schedule
    has no principal, so this publish-time check is their gate."""
    # Call-time import: these helpers live in v1.py, which imports this module.
    from tamtree_server.v1.api import (
        ApiError,
        FlowValidationApiError,
        _check_skill_attachments,
        check_budget,
        check_compute_entitlements,
        validate_definition_for_workspace,
    )

    flow = (
        await conn.execute(
            text(
                "SELECT id, draft_definition, is_active FROM flows"
                " WHERE id = :id AND workspace_id = :ws"
            ),
            {"id": flow_id, "ws": workspace_id},
        )
    ).first()
    if flow is None:
        raise ApiError(404, "not_found", f"flow {flow_id} not found")
    draft = flow.draft_definition or None
    if not draft:
        raise ApiError(409, "conflict", f"flow {flow_id} has no draft definition")
    definition = FlowDefinition.model_validate(draft)
    await validate_definition_for_workspace(
        definition, registry, engine=db, workspace_id=workspace_id
    )
    from tamtree_server.flows.refs import check_flow_references

    await check_flow_references(conn, authz, definition)
    # Publish only — a draft may still be choosing its agents.
    if issues := check_crew_agents(definition):
        raise FlowValidationApiError(issues)
    # Refuse to publish a Code-node flow the workspace tier forbids
    # before it can be triggered on shared compute (core default allows all).
    await check_compute_entitlements(db, ctx, registry=registry, definition=definition)
    # A skill scan may have flipped since the draft was saved.
    await _check_skill_attachments(conn, definition, registry)
    # Pinned data is a draft-only authoring aid — stripped on publish,
    # so triggered runs always execute every node for real.
    definition = definition.model_copy(
        update={
            "pinned_data": {},
            # Provenance describes the fixture, so it leaves with it — a
            # published definition claiming "from run #x" for a fixture that is
            # no longer there would be a statement about nothing.
            "settings": definition.settings.model_copy(update={"test_data_sources": {}}),
        }
    )
    definition = await pin_agent_versions(
        conn, workspace_id, definition, keep_from=keep_agent_pins_from
    )

    gates = await gate_suites(conn, workspace_id, flow_id)
    if gates:  # eval runs spend real tokens
        await check_budget(conn, workspace_id)

    # Serialize concurrent publishes of the same flow (UNIQUE(flow_id, version)).
    await conn.execute(text("SELECT id FROM flows WHERE id = :id FOR UPDATE"), {"id": flow_id})
    latest = (
        await conn.execute(
            text("SELECT COALESCE(MAX(version), 0) FROM flow_versions WHERE flow_id = :id"),
            {"id": flow_id},
        )
    ).scalar_one()
    candidate_version = int(latest) + 1
    version_id = str(uuid7())
    status: Literal["published", "pending_gate"] = "pending_gate" if gates else "published"
    await conn.execute(
        text(
            "INSERT INTO flow_versions"
            " (id, workspace_id, flow_id, version, definition, status, published_by, note)"
            " VALUES (:id, :ws, :flow_id, :version, CAST(:definition AS jsonb),"
            " :status, :published_by, :note)"
        ),
        {
            "id": version_id,
            "ws": workspace_id,
            "flow_id": flow_id,
            "version": candidate_version,
            "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
            "status": status,
            "published_by": published_by,
            "note": note.strip() or None if note else None,
        },
    )

    if not gates:
        # No gate: activate inline (earlier publish semantics).
        await conn.execute(
            text(
                "UPDATE flows SET active_version_id = :version_id, updated_at = now()"
                " WHERE id = :id"
            ),
            {"version_id": version_id, "id": flow_id},
        )
        if flow.is_active:
            await rearm_published_triggers(
                conn,
                workspace_id=workspace_id,
                flow_id=flow_id,
                definition=definition,
                temporal=temporal,
            )
        return StagedPublish(
            workspace_id=workspace_id,
            flow_id=flow_id,
            version_id=version_id,
            version=candidate_version,
            status="published",
        )

    # Gated: stage one eval run per suite against the candidate version; the
    # promotion workflow (dispatched post-commit) runs + finalizes them.
    gate_items: list[PromotionGateItem] = []
    for suite_id, threshold in gates:
        eval_run_id = str(uuid7())
        await conn.execute(
            text(
                "INSERT INTO eval_runs (id, workspace_id, suite_id, flow_id, flow_version)"
                " VALUES (:id, :ws, :suite_id, :flow_id, :version)"
            ),
            {
                "id": eval_run_id,
                "ws": workspace_id,
                "suite_id": suite_id,
                "flow_id": flow_id,
                "version": candidate_version,
            },
        )
        gate_items.append(
            PromotionGateItem(eval_run_id=eval_run_id, suite_id=suite_id, threshold=threshold)
        )
    return StagedPublish(
        workspace_id=workspace_id,
        flow_id=flow_id,
        version_id=version_id,
        version=candidate_version,
        status="pending_gate",
        gates=gate_items,
    )


async def dispatch_promotion(temporal_system: TemporalClient | None, staged: StagedPublish) -> None:
    """Start the `PromotionWorkflow` for a gated publish. Call after the
    staging transaction commits. No-op for an ungated (already activated)
    publish."""
    from tamtree_server.v1.api import ApiError

    if staged.status != "pending_gate":
        return
    if temporal_system is None:
        raise ApiError(500, "internal", "temporal is unavailable")
    await temporal_system.start_workflow(
        PromotionWorkflow.run,
        PromotionInput(
            workspace_id=staged.workspace_id,
            flow_id=staged.flow_id,
            version_id=staged.version_id,
            candidate_version=staged.version,
            gates=staged.gates,
        ),
        id=f"promotion-{staged.version_id}",
        task_queue=TQ_DEFAULT,
    )
