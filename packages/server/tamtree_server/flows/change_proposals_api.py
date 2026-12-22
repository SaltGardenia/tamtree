"""Trace-to-fix: `/api/change-proposals` — propose-and-apply instruction
edits raised from a run step.

A proposal captures "this run step went wrong, the instructions should say X
instead" against a flow's **draft**: a string param on a node (`llm_chat`'s
`system_prompt`, …), a crew member's `instructions` inside the Agent root
node's `members` param, or the crew lead itself. Creation resolves the run to
its flow, snapshots the target's current draft value (so apply can detect a
draft that moved, and the UI can render before/after), and — when the crew
root references a standalone agent — records that `agent_id`.

Apply rewrites `flows.draft_definition` only. It never creates or activates a
`flow_versions` row: the edit reaches production exclusively through the
normal `POST /api/flows/{id}/publish` + promotion-gate path.
Agent-managed lead instructions are never machine-applied (409) — agent edits
activate immediately (P-AGENTS) and would bypass the gate, so the human
applies those on the agent page and dismisses the proposal.
"""

import json
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.flowdef import FlowDefinition, NodeInstance
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7

from tamtree_server.auth.authz import AuthzDep, flow_filter, require_on, resolve_ref
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.draft_history import record_draft_revision
from tamtree_server.flows.edit_lock import SESSION_HEADER, check_edit_lock
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.v1.api import (
    ApiError,
    DepsDep,
    V1Deps,
    validate_definition_for_workspace,
)

__all__ = ["change_proposals_router"]

change_proposals_router = APIRouter(
    prefix="/api/change-proposals", dependencies=[Depends(require_workspace)]
)

_AI_ROOT_KIND = "ai_root"


# -- schemas ----------------------------------------------------------------


class ChangeProposalCreate(BaseModel):
    run_id: str
    # None targets the flow's Agent root node (crew runs record synthetic
    # step ids like `delegate:3:researcher`, not flow node ids).
    node_id: str | None = None
    member_name: str | None = None
    param: str = "instructions"
    proposed_value: str = Field(min_length=1)
    rationale: str = ""


class ChangeProposalOut(BaseModel):
    id: str
    flow_id: str
    node_id: str
    param: str
    member_name: str | None
    agent_id: str | None
    run_id: str | None
    current_value: str
    proposed_value: str
    rationale: str
    status: str
    applied_at: datetime | None
    created_at: datetime


class ChangeProposalPage(BaseModel):
    items: list[ChangeProposalOut]


class ApplyProposal(BaseModel):
    # Overrides the 409 when the draft's value moved since the proposal.
    force: bool = False


# -- helpers ----------------------------------------------------------------


_PROPOSAL_COLUMNS = (
    "id, flow_id, node_id, param, member_name, agent_id, run_id,"
    " current_value, proposed_value, rationale, status, applied_at, created_at"
)


def _out(row: Any) -> ChangeProposalOut:
    return ChangeProposalOut(
        id=str(row.id),
        flow_id=str(row.flow_id),
        node_id=str(row.node_id),
        param=str(row.param),
        member_name=str(row.member_name) if row.member_name else None,
        agent_id=str(row.agent_id) if row.agent_id else None,
        run_id=str(row.run_id) if row.run_id else None,
        current_value=str(row.current_value or ""),
        proposed_value=str(row.proposed_value),
        rationale=str(row.rationale or ""),
        status=str(row.status),
        applied_at=row.applied_at,
        created_at=row.created_at,
    )


def _session_user_id(ctx: WorkspaceContext) -> str | None:
    principal = ctx.principal
    return principal.removeprefix("user:") if principal.startswith("user:") else None


async def _load_draft(conn: AsyncConnection, flow_id: str) -> FlowDefinition:
    row = (
        await conn.execute(
            text("SELECT draft_definition FROM flows WHERE id = :id"), {"id": flow_id}
        )
    ).first()
    if row is None or row.draft_definition is None:
        raise ApiError(404, "not_found", f"flow {flow_id} has no draft to edit")
    raw = row.draft_definition
    if isinstance(raw, str):
        raw = json.loads(raw)
    return FlowDefinition.model_validate(raw)


def _resolve_node(definition: FlowDefinition, node_id: str | None, deps: V1Deps) -> NodeInstance:
    """The target node: an explicit flow node id, or — for crew runs, whose
    steps carry synthetic ids — the flow's Agent root node."""
    manifests = {name: impl.manifest for name, impl in deps.registry.nodes().items()}
    if node_id is not None:
        node = next((n for n in definition.nodes if n.id == node_id), None)
        if node is None:
            raise ApiError(
                404, "node_not_found", f"the draft has no node {node_id!r} (was it removed?)"
            )
        return node
    root = next(
        (
            n
            for n in definition.nodes
            if (manifest := manifests.get(n.type)) is not None and manifest.kind == _AI_ROOT_KIND
        ),
        None,
    )
    if root is None:
        raise ApiError(422, "no_agent_root", "this flow has no Agent node to target")
    return root


def _member_entry(node: NodeInstance, member_name: str) -> dict[str, Any]:
    members = node.params.get("members")
    if isinstance(members, list):
        for member in members:
            if isinstance(member, dict) and member.get("name") == member_name:
                return member
    raise ApiError(404, "member_not_found", f"the crew has no member named {member_name!r}")


def _current_value(node: NodeInstance, param: str, member_name: str | None) -> str:
    if member_name is not None:
        return str(_member_entry(node, member_name).get("instructions") or "")
    return str(node.params.get(param) or "")


def _declared_string_param(node: NodeInstance, param: str, deps: V1Deps) -> bool:
    impl = deps.registry.nodes().get(node.type)
    if impl is None:
        return False
    spec = next((p for p in impl.manifest.params if p.name == param), None)
    return spec is not None and spec.type == "string"


# -- routes -----------------------------------------------------------------


@change_proposals_router.post("", status_code=201)
async def create_proposal(
    body: ChangeProposalCreate, ctx: WorkspaceDep, deps: DepsDep, authz: AuthzDep
) -> ChangeProposalOut:
    """Raise a proposal from a run: resolve the run to its flow, snapshot the
    target's current draft value, and record it `open`."""
    proposal_id = str(uuid7())
    async with _tx(deps, ctx.workspace_id) as conn:
        run = (
            await conn.execute(text("SELECT flow_id FROM runs WHERE id = :id"), {"id": body.run_id})
        ).first()
        if run is None:
            raise ApiError(404, "not_found", f"run {body.run_id} not found")
        flow_id = str(run.flow_id)
        # Proposing a change drafts the run's flow.
        require_on(authz, "draft:flows", await resolve_ref(conn, "flow", flow_id))
        definition = await _load_draft(conn, flow_id)
        node = _resolve_node(definition, body.node_id, deps)

        param = body.param
        agent_id: str | None = None
        if body.member_name is not None:
            # Member instructions live in the root node's `members` param —
            # per-flow by design (P-AGENTS decision 1), so always applicable.
            param = "instructions"
            _member_entry(node, body.member_name)
        elif node.params.get("agent_id"):
            # Any node that runs a referenced standalone agent — a crew lead or
            # a pipeline's Agent step — takes its instructions from that agent,
            # not from the flow. Record it; apply refuses and points at the
            # agent page, so the fix lands once for every flow using it.
            if param != "instructions":
                raise ApiError(
                    422,
                    "invalid_param",
                    "only 'instructions' can be proposed on a node that runs a reusable agent",
                )
            agent_id = str(node.params["agent_id"])
        elif not _declared_string_param(node, param, deps):
            raise ApiError(
                422,
                "invalid_param",
                f"{param!r} is not an editable text setting of {node.type!r}",
            )

        current = "" if agent_id else _current_value(node, param, body.member_name)
        if agent_id:
            head = (
                await conn.execute(
                    text(
                        "SELECT v.instructions FROM agents a"
                        " JOIN agent_versions v ON v.id = a.active_version_id"
                        " WHERE a.id = :id"
                    ),
                    {"id": agent_id},
                )
            ).first()
            current = str(head.instructions or "") if head is not None else ""

        row = (
            await conn.execute(
                text(
                    "INSERT INTO change_proposals"
                    " (id, workspace_id, flow_id, node_id, param, member_name, agent_id,"
                    "  run_id, current_value, proposed_value, rationale, created_by)"
                    " VALUES (:id, :ws, :flow_id, :node_id, :param, :member_name, :agent_id,"
                    " :run_id, :current_value, :proposed_value, :rationale, :created_by)"
                    f" RETURNING {_PROPOSAL_COLUMNS}"
                ),
                {
                    "id": proposal_id,
                    "ws": ctx.workspace_id,
                    "flow_id": flow_id,
                    "node_id": node.id,
                    "param": param,
                    "member_name": body.member_name,
                    "agent_id": agent_id,
                    "run_id": body.run_id,
                    "current_value": current,
                    "proposed_value": body.proposed_value,
                    "rationale": body.rationale,
                    "created_by": _session_user_id(ctx),
                },
            )
        ).first()
    assert row is not None
    return _out(row)


@change_proposals_router.get("")
async def list_proposals(
    ctx: WorkspaceDep,
    deps: DepsDep,
    authz: AuthzDep,
    flow_id: str | None = None,
    status: str | None = None,
) -> ChangeProposalPage:
    scope, params = flow_filter(authz, "read:workspace", "flow_id")
    clauses = ["workspace_id = :ws", scope]
    params["ws"] = ctx.workspace_id
    if flow_id is not None:
        clauses.append("flow_id = :flow_id")
        params["flow_id"] = flow_id
    if status is not None:
        clauses.append("status = :status")
        params["status"] = status
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT {_PROPOSAL_COLUMNS} FROM change_proposals"
                    f" WHERE {' AND '.join(clauses)} ORDER BY created_at DESC"
                ),
                params,
            )
        ).all()
    return ChangeProposalPage(items=[_out(row) for row in rows])


@change_proposals_router.get("/{proposal_id}")
async def get_proposal(proposal_id: str, ctx: WorkspaceDep, deps: DepsDep) -> ChangeProposalOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, proposal_id)
    return _out(row)


async def _fetch(conn: AsyncConnection, proposal_id: str) -> Any:
    row = (
        await conn.execute(
            text(f"SELECT {_PROPOSAL_COLUMNS} FROM change_proposals WHERE id = :id"),
            {"id": proposal_id},
        )
    ).first()
    if row is None:
        raise ApiError(404, "not_found", f"change proposal {proposal_id} not found")
    return row


@change_proposals_router.post("/{proposal_id}/apply")
async def apply_proposal(
    proposal_id: str,
    body: ApplyProposal,
    ctx: WorkspaceDep,
    deps: DepsDep,
    edit_session: Annotated[str | None, Header(alias=SESSION_HEADER, max_length=100)] = None,
) -> ChangeProposalOut:
    """Write the proposed value into the flow's draft and mark the proposal
    applied. The draft still has to go through `POST /api/flows/{id}/publish`
    — and its promotion gate — before the change runs in production."""
    async with _tx(deps, ctx.workspace_id) as conn:
        row = await _fetch(conn, proposal_id)
        if row.status != "open":
            raise ApiError(409, "not_open", f"proposal is already {row.status}")
        if row.agent_id:
            raise ApiError(
                409,
                "agent_managed",
                "these instructions live on the referenced agent — apply the edit on the"
                " agent page, then dismiss this proposal",
            )
        # Applying is a draft write, made as the applying tab's session —
        # the lock holder's, or refused (settled 2026-10-25).
        await check_edit_lock(
            conn,
            str(row.flow_id),
            edit_session,
            ctx.principal.removeprefix("user:") if ctx.principal.startswith("user:") else None,
        )
        definition = await _load_draft(conn, str(row.flow_id))
        node = _resolve_node(definition, str(row.node_id), deps)
        member_name = str(row.member_name) if row.member_name else None
        param = str(row.param)

        live = _current_value(node, param, member_name)
        if live != str(row.current_value or "") and not body.force:
            raise ApiError(
                409,
                "draft_changed",
                "the draft changed since this was proposed — review it, then apply again"
                " with force to overwrite",
            )

        if member_name is not None:
            _member_entry(node, member_name)["instructions"] = str(row.proposed_value)
        else:
            node.params[param] = str(row.proposed_value)
        await validate_definition_for_workspace(
            definition, deps.registry, engine=deps.db, workspace_id=ctx.workspace_id
        )

        await record_draft_revision(
            conn,
            workspace_id=ctx.workspace_id,
            flow_id=str(row.flow_id),
            definition=definition.model_dump(mode="json", by_alias=True),
            source="proposal",
            author_id=_session_user_id(ctx),
        )
        await conn.execute(
            text(
                "UPDATE flows SET draft_definition = CAST(:definition AS jsonb),"
                " updated_at = now() WHERE id = :id"
            ),
            {
                "definition": json.dumps(definition.model_dump(mode="json", by_alias=True)),
                "id": str(row.flow_id),
            },
        )
        updated = (
            await conn.execute(
                text(
                    "UPDATE change_proposals SET status = 'applied', applied_at = now(),"
                    " updated_at = now() WHERE id = :id"
                    f" RETURNING {_PROPOSAL_COLUMNS}"
                ),
                {"id": proposal_id},
            )
        ).first()
    assert updated is not None
    return _out(updated)


@change_proposals_router.post("/{proposal_id}/dismiss")
async def dismiss_proposal(proposal_id: str, ctx: WorkspaceDep, deps: DepsDep) -> ChangeProposalOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        row = (
            await conn.execute(
                text(
                    "UPDATE change_proposals SET status = 'dismissed', updated_at = now()"
                    " WHERE id = :id AND status = 'open'"
                    f" RETURNING {_PROPOSAL_COLUMNS}"
                ),
                {"id": proposal_id},
            )
        ).first()
        if row is None:
            existing = await _fetch(conn, proposal_id)
            raise ApiError(409, "not_open", f"proposal is already {existing.status}")
    return _out(row)
