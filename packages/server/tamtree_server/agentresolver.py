"""Worker-side agent source: the harness `AgentSource` seam backed
by `agents`/`agent_versions`.

When a crew's Agent root node references a standalone `agent_id`, the worker
resolves its active version into a `CrewConfig`-shaped dict at graph build:
instructions + model-profile name + persona/policy content (joined through
their active versions) + skill-version pins + tool specs. `members` is never
part of this — crew composition stays per-flow (decision 1). Lives in
`packages/server` (never `packages/ai`) for the same import-linter reason as
`PostgresSkillResolver`.
"""

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.builtin_tools import BUILTIN_TOOL_IDS

from tamtree_server.ask_tools import ask_tool_specs
from tamtree_server.db.tenant import set_tenant

__all__ = ["PostgresAgentResolver"]

_HEAD_COLUMNS = (
    "SELECT v.id AS version_id, v.instructions, v.allow_general_subagents,"
    " v.memory_mode,"
    " v.model_tier, v.builtin_tools,"
    " mp.name AS model_profile_name,"
    " pv.content_md AS persona_content,"
    " v.policy_ids"
    " FROM agents a"
)
_HEAD_JOINS = (
    " LEFT JOIN model_profiles mp ON mp.id = v.model_profile_id"
    " LEFT JOIN personas p ON p.id = v.persona_id"
    " LEFT JOIN persona_versions pv ON pv.id = p.active_version_id"
    " WHERE a.id = :agent_id"
)
_HEAD_SQL = text(
    _HEAD_COLUMNS + " JOIN agent_versions v ON v.id = a.active_version_id" + _HEAD_JOINS
)
# A published flow's pinned version. `v.agent_id = a.id` keeps a pin from
# naming another agent's version.
_PINNED_HEAD_SQL = text(
    _HEAD_COLUMNS
    + " JOIN agent_versions v ON v.id = CAST(:version_id AS uuid) AND v.agent_id = a.id"
    + _HEAD_JOINS
)

_SKILLS_SQL = text(
    "SELECT skill_version_id FROM agent_skills WHERE agent_version_id = :vid ORDER BY attach_order"
)

# The knowledge bases attached to an agent version, joined through
# to the bases themselves so the agent learns their *names* rather than a list of
# uuids it cannot reason about. The join also filters implicitly: a base that is
# gone contributes nothing, so a stale attachment can never widen the allowlist.
# (`agent_knowledge.knowledge_base_id` cascades on delete, so the row is normally
# gone too — this makes the guarantee local rather than dependent on that.)
_KNOWLEDGE_SQL = text(
    "SELECT kb.id, kb.name, kb.description"
    " FROM agent_knowledge k JOIN knowledge_bases kb ON kb.id = k.knowledge_base_id"
    " WHERE k.agent_version_id = :vid ORDER BY k.attach_order"
)

_TOOLS_SQL = text(
    "SELECT t.id, t.kind::text AS kind, t.side_effecting, t.endpoint, t.entrypoint,"
    " t.mcp_tool_name, t.mcp_server_id, t.description, t.input_schema,"
    " at.allow_autonomous"
    " FROM agent_tools at JOIN tools t ON t.id = at.tool_id"
    " WHERE at.agent_version_id = :vid ORDER BY at.attach_order"
)

# CW-MC 1.2: the same projection as `_TOOLS_SQL`, but keyed by a caller-supplied
# id list instead of an agent version — this is how a crew member's `tool_ids`
# become specs. `attach_order` is replaced by the given id order (WITH
# ORDINALITY), matching the `_POLICIES_SQL` pattern. Ids with no `tools` row
# simply produce no output row, which is the documented "skip unknown" contract.
#
# The explicit workspace filter is NOT redundant with RLS here: unlike every
# other query in this module, the id list arrives from user-editable flow JSON,
# so a crafted `tool_ids` could name a tool in another workspace. RLS already
# blocks it; this makes the guarantee local and testable.
_TOOLS_BY_ID_SQL = text(
    "SELECT t.id, t.kind::text AS kind, t.side_effecting, t.endpoint, t.entrypoint,"
    " t.mcp_tool_name, t.mcp_server_id, t.description, t.input_schema"
    " FROM unnest(CAST(:tool_ids AS uuid[])) WITH ORDINALITY AS tid(id, ord)"
    " JOIN tools t ON t.id = tid.id"
    " WHERE t.workspace_id = :ws"
    " ORDER BY tid.ord"
)

# CW-MC 2.3: persona/policy content by id, for crew members' prompt slots ①②.
# Keyed lookups (not order-preserving like `_POLICIES_SQL`) because the caller
# re-orders per member — one batched query serves every member in the crew.
_PERSONAS_BY_ID_SQL = text(
    "SELECT p.id, pv.content_md"
    " FROM unnest(CAST(:persona_ids AS uuid[])) AS pid(id)"
    " JOIN personas p ON p.id = pid.id"
    " LEFT JOIN persona_versions pv ON pv.id = p.active_version_id"
    " WHERE p.workspace_id = :ws"
)

# A switched-off policy (0073) resolves to nothing: it stays attached, and
# its markdown simply never reaches slot (1) of the assembled prompt.
_POLICIES_BY_ID_SQL = text(
    "SELECT pol.id, pvv.content_md"
    " FROM unnest(CAST(:policy_ids AS uuid[])) AS pid(id)"
    " JOIN policies pol ON pol.id = pid.id"
    " LEFT JOIN policy_versions pvv ON pvv.id = pol.active_version_id"
    " WHERE pol.workspace_id = :ws AND pol.enabled"
)

# Policies resolve to their active version's markdown, array order preserved.
_POLICIES_SQL = text(
    "SELECT pvv.content_md"
    " FROM unnest(CAST(:policy_ids AS uuid[])) WITH ORDINALITY AS pid(id, ord)"
    " JOIN policies pol ON pol.id = pid.id"
    " LEFT JOIN policy_versions pvv ON pvv.id = pol.active_version_id"
    " WHERE pol.enabled"
    " ORDER BY pid.ord"
)

# Governance: every mandatory policy auto-attaches to every workspace
# agent — no per-agent opt-out. The explicit workspace filter is defense in
# depth on top of RLS (worker roles are RLS-scoped anyway).
#
# `pol.enabled` (0073) is not an opt-out reopened: it is workspace-wide, not
# per-agent, and switching a mandatory policy off is owner/admin-only and
# audited (`policies_api`) — the same governance the downgrade path carries.
_MANDATORY_POLICIES_SQL = text(
    "SELECT pol.id, pvv.content_md"
    " FROM policies pol"
    " JOIN policy_versions pvv ON pvv.id = pol.active_version_id"
    " WHERE pol.workspace_id = :ws AND pol.enforcement = 'mandatory' AND pol.enabled"
    " ORDER BY pol.name"
)


def _canonical_ids(raw_ids: list[str]) -> list[str]:
    """User-supplied ids → canonical UUID strings, dropping anything that is not
    a well-formed UUID and collapsing duplicates (order preserved).

    This is the contract, shared by every by-id lookup in this module:
    these ids arrive from hand-editable flow JSON, so a typo reaching
    `CAST(... AS uuid[])` would raise a DataError and fail the entire graph
    build instead of skipping one unknown id."""
    canonical: list[str] = []
    seen: set[str] = set()
    for raw in raw_ids:
        try:
            value = str(uuid.UUID(str(raw)))
        except (AttributeError, TypeError, ValueError):
            continue
        if value not in seen:
            seen.add(value)
            canonical.append(value)
    return canonical


def _tool_spec(row: Any) -> dict[str, Any]:
    """One `tools` row -> a `ToolSpec`-shaped dict (shared by the agent-version
    and the by-id member paths, so both stay identical field-for-field).

    `allow_autonomous` only exists on `_TOOLS_SQL`'s row (the `agent_tools`
    attachment column, scoping decision) — `_TOOLS_BY_ID_SQL`'s row has
    no such column, so `getattr` with a `False` default is what lets the
    by-id/crew-member path share this same builder instead of raising."""
    return {
        "id": str(row.id),
        "kind": row.kind,
        "side_effecting": bool(row.side_effecting),
        "allow_autonomous": bool(getattr(row, "allow_autonomous", False)),
        "endpoint": row.endpoint,
        "entrypoint": row.entrypoint or row.mcp_tool_name,
        "mcp_server_id": str(row.mcp_server_id) if row.mcp_server_id else None,
        # Contracts 1.33.0: the catalog's own description and JSON Schema, which
        # is what the model is shown. Both projections carry them, so a crew
        # member and an agent's own attachment advertise the same tool the same
        # way. `input_schema` is NOT NULL defaulting to `{}`, and a `native`
        # tool simply has nothing there — `ToolSpec.advertised_input_schema`
        # falls back for it.
        "description": row.description or "",
        "input_schema": row.input_schema if isinstance(row.input_schema, dict) else {},
    }


# The synthetic attachment's `ToolSpec.id`, which is also the name the model
# calls it by (`runtime_tool` binds `name=spec.id`). A stable slug rather than a
# uuid because there is no catalog row behind it — and it must stay in the
# `[A-Za-z0-9_-]` alphabet every provider accepts, which is why it is not simply
# the entrypoint `knowledge.search`.
KNOWLEDGE_TOOL_ID = "knowledge_search"
KNOWLEDGE_ENTRYPOINT = "knowledge.search"
#: Turns of the conversation the knowledge tool reads, for `condense`.
KNOWLEDGE_HISTORY_TURNS = 6


def _knowledge_tool_spec(bases: list[dict[str, str]]) -> dict[str, Any]:
    """The synthetic `knowledge.search` attachment for an agent with knowledge
    bases.

    Synthetic because there is nothing to attach: `agent_knowledge` names bases,
    not tools, and the runtime it dispatches to is managed rather than
    catalogued. Rather than seed a `tools` row per workspace and hope it stays,
    the resolver builds the spec at graph-build time from what the version
    actually has attached — so detaching a base takes effect on the next run
    with no cleanup anywhere.

    `config.kb_ids` is the allowlist the runtime enforces; `config.kbs` carries
    the names, which is what makes the refusal message and the instructions
    addendum readable. Neither is per-call `input`, deliberately: the model
    supplies that, so an allowlist there would be one the model can rewrite.

    `kb_ids` (an array of the attached ids, all of them
    when left out) replaced the single `kb_id` enum, so one call can search
    several bases as one ranked list; the runtime still accepts `kb_id`.

    Contracts 1.33.0: the spec now also declares what it takes. `kb_id` and
    `query` are what `KnowledgeSearchRuntime` requires and refuses without, and
    until this existed the only place a model could learn either name was the
    instructions addendum — a sentence it had to reverse-engineer an argument
    shape from. The `kb_id` enum is the same allowlist restated where the model
    can see it, so it picks a legal base instead of being refused for guessing
    one; the runtime still enforces it, because a schema is a hint and the gate
    has to hold against a model that ignores it. `mode`, `threshold` and the
    other retrieval knobs are deliberately left off: each falls back to the
    base's own configuration, which is a better default than a model's guess,
    and naming them would invite it to guess."""
    kb_ids = [base["id"] for base in bases]
    return {
        "id": KNOWLEDGE_TOOL_ID,
        "kind": "native",
        "side_effecting": False,
        "endpoint": None,
        "entrypoint": KNOWLEDGE_ENTRYPOINT,
        "mcp_server_id": None,
        # `history_turns` asks the harness for the last turns of the
        # conversation, so a follow-up ("and the second one?") can be condensed
        # into a question that searches well.
        # `cites` asks the harness to number the passages this tool returns
        # and resolve the answer's `[n]` markers against them.
        "config": {
            "kb_ids": kb_ids,
            "kbs": bases,
            "history_turns": KNOWLEDGE_HISTORY_TURNS,
            "cites": True,
            # The run's end user, for restricted bases.
            "pass_principal": True,
        },
        "description": (
            "Search the attached knowledge bases and return the matching passages,"
            " each with its document id, metadata and citation so you can cite it."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "What to search for, in natural language.",
                },
                "kb_ids": {
                    "type": "array",
                    "items": {"type": "string", "enum": kb_ids},
                    "description": (
                        "Which attached knowledge bases to search. Leave it out to search"
                        " all of them."
                    ),
                },
                "k": {
                    "type": "integer",
                    "description": "How many passages to return. Defaults to the base's setting.",
                },
            },
            "required": ["query"],
        },
    }


def _knowledge_addendum(bases: list[dict[str, str]]) -> str:
    """One line appended to the agent's instructions naming what it can search.

    A line, not the chunks: the point of retrieval is that the agent fetches
    what it needs when it needs it, and stuffing every attached base into the
    prompt would be the thing RAG exists to avoid. What the model cannot infer
    on its own is which base to *pick*: since contracts 1.33.0 the tool's schema
    enumerates the legal ids, but an id is not a subject, and choosing between
    two bases needs their names. So that is exactly what this says and all it
    says — the pairing of id to name, and nothing about the shape of the call,
    which the schema now carries."""
    listed = ", ".join(f"{base['name']} ({base['id']})" for base in bases)
    return (
        f"You can search these knowledge bases with the {KNOWLEDGE_TOOL_ID} tool: {listed}."
        " Leave kb_ids out to search all of them at once. Each passage it returns has a"
        " number n; when you use a passage, cite it as [n] right after what it supports."
    )


class PostgresAgentResolver:
    def __init__(self, db: AsyncEngine) -> None:
        self._db = db

    async def resolve_tools(self, workspace_id: str, tool_ids: list[str]) -> list[dict[str, Any]]:
        """CW-MC 1.2: catalog-authoritative tool resolution for crew members.
        Returns `ToolSpec`-shaped dicts in the given id order; ids with no row
        in this workspace's catalog are skipped (the caller records the
        warning). Because `side_effecting` is read fresh here on every graph
        build, flipping a tool to side-effecting in the catalog re-arms the
         approval gate for every member that references it — no flow edit.

        Ids are canonicalized and anything that is not a well-formed UUID is
        dropped *before* the query. That is what makes "skip unknown" total:
        these ids come from hand-editable flow JSON, so a typo'd id would
        otherwise reach `CAST(... AS uuid[])` and fail the whole graph build
        with a DataError instead of skipping. Duplicates collapse to their
        first occurrence — the agent path can't produce them (unique attach
        rows), but a hand-written list can, and binding one tool twice makes
        tool-call routing ambiguous."""
        # Ask's own tools are synthetic, like `knowledge_search`: no catalog
        # row, so they are matched by id before the uuid filter drops them.
        # Listing them grants nothing: their runtime checks every call's run.
        synthetic = ask_tool_specs(tool_ids)
        wanted = _canonical_ids(tool_ids)
        if not wanted:
            return synthetic
        async with self._db.begin() as conn:
            await set_tenant(conn, workspace_id)
            rows = (
                await conn.execute(_TOOLS_BY_ID_SQL, {"tool_ids": wanted, "ws": workspace_id})
            ).all()
        return [_tool_spec(row) for row in rows] + synthetic

    async def resolve_prompt_parts(
        self, workspace_id: str, persona_ids: list[str], policy_ids: list[str]
    ) -> dict[str, Any]:
        """CW-MC 2.3: persona/policy markdown by id for crew members, plus every
         mandatory policy in the workspace.

        `mandatory` is returned unconditionally — a member is bound by it
        whether or not it attached anything, which is what "no per-agent
        opt-out" means. Ids are canonicalized and non-UUIDs dropped before the
        query for the same reason as `resolve_tools`: these come from
        hand-editable flow JSON, and one typo must not fail the graph build.
        Unknown or unpublished ids are simply absent from the returned maps.

        The explicit workspace filter is not redundant with RLS, for the same
        reason it is not in `_TOOLS_BY_ID_SQL`: the id list is user-editable, so
        a crafted `policy_ids` could otherwise name another workspace's policy.
        """
        personas = _canonical_ids(persona_ids)
        policies = _canonical_ids(policy_ids)
        async with self._db.begin() as conn:
            await set_tenant(conn, workspace_id)
            persona_map: dict[str, str] = {}
            if personas:
                persona_map = {
                    str(row.id): row.content_md
                    for row in (
                        await conn.execute(
                            _PERSONAS_BY_ID_SQL, {"persona_ids": personas, "ws": workspace_id}
                        )
                    ).all()
                    if row.content_md
                }
            policy_map: dict[str, str] = {}
            if policies:
                policy_map = {
                    str(row.id): row.content_md
                    for row in (
                        await conn.execute(
                            _POLICIES_BY_ID_SQL, {"policy_ids": policies, "ws": workspace_id}
                        )
                    ).all()
                    if row.content_md
                }
            mandatory = [
                row.content_md
                for row in (await conn.execute(_MANDATORY_POLICIES_SQL, {"ws": workspace_id})).all()
                if row.content_md
            ]
        return {"personas": persona_map, "policies": policy_map, "mandatory": mandatory}

    async def resolve_agent(
        self, workspace_id: str, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None:
        """The agent's config at `version_id` (a published flow's pin),
        or at its active version. A pin that is not this agent's version —
        an expression-picked agent on a pinned step — falls back to active."""
        async with self._db.begin() as conn:
            await set_tenant(conn, workspace_id)
            head = None
            if version_id and _canonical_ids([version_id]):
                head = (
                    await conn.execute(
                        _PINNED_HEAD_SQL, {"agent_id": agent_id, "version_id": version_id}
                    )
                ).first()
            if head is None:
                head = (await conn.execute(_HEAD_SQL, {"agent_id": agent_id})).first()
            if head is None:  # agent gone, or no published active version
                return None
            version_id = str(head.version_id)
            skills = [
                str(row.skill_version_id)
                for row in (await conn.execute(_SKILLS_SQL, {"vid": version_id})).all()
            ]
            tools = [
                _tool_spec(row)
                for row in (await conn.execute(_TOOLS_SQL, {"vid": version_id})).all()
            ]
            # `agent_knowledge` has been stored and served since 0014 and
            # inert at runtime ever since. This is where it stops being inert.
            bases = [
                {"id": str(row.id), "name": row.name, "description": row.description or ""}
                for row in (await conn.execute(_KNOWLEDGE_SQL, {"vid": version_id})).all()
            ]
            policy_ids = [str(pid) for pid in (head.policy_ids or [])]
            policies = [
                row.content_md
                for row in (await conn.execute(_POLICIES_SQL, {"policy_ids": policy_ids})).all()
                if row.content_md
            ]
            # Mandatory auto-attach: union in every workspace mandatory
            # policy the version didn't list — explicit policies first (array
            # order), then the rest ordered by name, de-duped by policy id.
            listed = set(policy_ids)
            policies.extend(
                row.content_md
                for row in (await conn.execute(_MANDATORY_POLICIES_SQL, {"ws": workspace_id})).all()
                if str(row.id) not in listed and row.content_md
            )
        instructions = head.instructions
        if bases:
            # Appended rather than prepended: the author's own instructions stay
            # the first thing the model reads, and this is a capability note.
            tools.append(_knowledge_tool_spec(bases))
            instructions = f"{instructions.rstrip()}\n\n{_knowledge_addendum(bases)}".lstrip()
        return {
            "instructions": instructions,
            "model_profile": head.model_profile_name,  # None => workspace default
            "model_tier": head.model_tier,  # Tier routing; None => no routing
            "persona": head.persona_content or "",
            "policies": policies,
            "allow_general_subagents": bool(head.allow_general_subagents),
            "memory_mode": head.memory_mode,  # Recall/extraction gate
            "skills": skills,
            "tools": tools,
            # `{id, allow_autonomous}` entries; the harness binds them as
            # native specs (`tamtree_ai.tools.builtin`), for the lead and for a
            # member that references this agent alike. An id the registry no
            # longer knows is dropped rather than failing the graph build.
            "builtin_tools": [
                entry
                for entry in (head.builtin_tools or [])
                if isinstance(entry, dict) and entry.get("id") in BUILTIN_TOOL_IDS
            ],
        }
