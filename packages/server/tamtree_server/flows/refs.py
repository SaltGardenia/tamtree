"""Which flows a flow definition reaches, and the check on them (authz).

A definition reaches another flow four ways: a sub-workflow node and a loop
node name one in `params.flow_id`, a crew node in `params.crew_flow_id`, and
the definition's `settings.error_flow_id`. It also reaches one through a
shared agent: an agent the definition names may carry a tool that runs a flow
(`tools.flow_id`, `pipeline_call`). Agents are shared, so that is how a
flow in project A could call one in project B.

`referenced_flows` is the one walk of the definition, used by the template
exporter as well; `check_flow_references` is the gate on draft save, publish
and run for a principal holding `run:flow` on some projects only.
"""

from collections.abc import Iterable
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel import FlowDefinition

from tamtree_server.auth.authz import Authz, resolve_ref
from tamtree_server.v1.api import ApiError

__all__ = ["ERROR_FLOW", "check_flow_references", "referenced_agents", "referenced_flows"]

#: Node type -> the param naming the flow it runs.
_FLOW_PARAMS: dict[str, str] = {
    "tamtree.subworkflow": "flow_id",
    "tamtree.loop": "flow_id",
    "tamtree.crew": "crew_flow_id",
}

#: Where a reference came from when it is not a node.
ERROR_FLOW = "settings.error_flow_id"


def referenced_flows(definition: FlowDefinition) -> dict[str, str]:
    """Flow id -> the id of the first node naming it (or `ERROR_FLOW`), in
    definition order. The definition's own id is not filtered out."""
    found: dict[str, str] = {}
    for node in definition.nodes:
        param = _FLOW_PARAMS.get(node.type)
        if param is not None and node.params.get(param):
            found.setdefault(str(node.params[param]), node.id)
    if definition.settings.error_flow_id:
        found.setdefault(str(definition.settings.error_flow_id), ERROR_FLOW)
    return found


def referenced_agents(definition: FlowDefinition) -> dict[str, str]:
    """Agent id -> the id of the first node naming it: a node's `agent_id`, or
    a crew member's."""
    found: dict[str, str] = {}
    for node in definition.nodes:
        refs: list[Any] = [node.params.get("agent_id")]
        members = node.params.get("members")
        if isinstance(members, list):
            refs += [m.get("agent_id") for m in members if isinstance(m, dict)]
        for ref in refs:
            if ref:
                found.setdefault(str(ref), node.id)
    return found


async def _agent_flow_tools(conn: AsyncConnection, agent_ids: Iterable[str]) -> dict[str, str]:
    """Flow id -> agent id, for the flow-backed tools on each agent's live
    version."""
    ids = list(agent_ids)
    if not ids:
        return {}
    rows = await conn.execute(
        text(
            "SELECT DISTINCT a.id AS agent_id, t.flow_id FROM agents a"
            " JOIN agent_tools at ON at.agent_version_id = a.active_version_id"
            " JOIN tools t ON t.id = at.tool_id"
            " WHERE a.id::text = ANY(:ids) AND t.flow_id IS NOT NULL"
        ),
        {"ids": ids},
    )
    found: dict[str, str] = {}
    for row in rows:
        found.setdefault(str(row.flow_id), str(row.agent_id))
    return found


async def check_flow_references(
    conn: AsyncConnection, authz: Authz | None, definition: FlowDefinition
) -> None:
    """422 naming the node when the definition reaches a flow the principal
    may not run. A no-op without a principal, under a policy whose grants never
    vary by project, and for a workspace-wide `run:flow` holder: nothing to
    check, and no query.

    A trigger or schedule has no principal; the publish-time check is the gate
    for them. A flow moved to another project after its caller was published
    keeps working."""
    if authz is None or not authz.resource_scoped or authz.wide("run:flow"):
        return
    direct = referenced_flows(definition)
    agents = referenced_agents(definition)
    via_agent = await _agent_flow_tools(conn, agents)
    targets: dict[str, str] = dict(direct)
    for flow_id, agent_id in via_agent.items():
        targets.setdefault(flow_id, agents[agent_id])
    for flow_id, node_id in targets.items():
        ref = await resolve_ref(conn, "flow", flow_id)
        if not authz.can_on("run:flow", ref):
            where = "the error workflow setting" if node_id == ERROR_FLOW else f"step {node_id!r}"
            raise ApiError(
                422,
                "validation_error",
                f"{where} runs a workflow you cannot run here",
                detail={"node_id": node_id, "flow_id": flow_id},
            )
