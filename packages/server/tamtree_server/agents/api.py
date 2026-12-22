"""Agents CRUD (`/api/agents`) — reusable, versioned agent
definitions.

Versioning mirrors personas/skills (parent + immutable `agent_versions`), with
one addition personas never needed: an Agent has many content-bearing fields
(instructions + attachments), so a PATCH **copies forward** the prior version's
attachments and overlays only the fields the request actually sent — changing
just `instructions` still yields a version whose skills/tools/knowledge match
the previous one. Attachment readiness (skills clean, tools approved, refs
exist in-workspace) is validated through `attach_checks` before any write.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Literal, Protocol

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.builtin_tools import (
    BUILTIN_TOOL_IDS,
    DEFAULT_BUILTIN_TOOLS,
    BuiltinToolEntry,
)
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_kernel.ids import uuid7
from tamtree_kernel.registry import PluginRegistry

from tamtree_server.audit.writer import record_audit
from tamtree_server.auth.session import WorkspaceDep, require_workspace
from tamtree_server.flows.versioning import lock_parent, next_version, require_version
from tamtree_server.models.cost_bands import cost_band_columns
from tamtree_server.platform.attach_checks import (
    check_knowledge_base_ids,
    check_model_collection_slug,
    check_model_profile_id,
    check_persona_id,
    check_policy_ids,
    check_skill_versions,
    check_tool_ids,
)
from tamtree_server.platform.deps import workspace_tx as _tx
from tamtree_server.platform.keyset import PageLimit, keyset
from tamtree_server.platform.settings import Settings
from tamtree_server.tools.builtin import code_run_hint, resolve_search_setup, search_setup_hint
from tamtree_server.v1.api import ApiError, DepsDep

if TYPE_CHECKING:
    from tamtree_ai.crew.agent_overrides import AgentVersionIds

__all__ = ["agents_router"]

agents_router = APIRouter(prefix="/api/agents", dependencies=[Depends(require_workspace)])

_DEFAULT_INSTRUCTIONS = "You are the lead agent of this crew."

# Long-term-memory gate (agent_versions.memory_mode); default matches the
# column default and the harness `_LONG_TERM_MEMORY_MODES` gate.
_MemoryMode = Literal["none", "conversation", "summary", "long_term"]
_DEFAULT_MEMORY_MODE: _MemoryMode = "long_term"

# The model collection this agent routes through (`agent_versions.model_tier`);
# NULL = no routing (use the pinned model / workspace default).
#
# The value is a **model-collection slug**, not the old three-tier enum — any
# collection the workspace has, including ones the user created. The field name
# stays `model_tier` deliberately: `architecture.md:1879` makes it a
# normative key of the persisted crew definition, and the flow-param names are
# frozen by the `model-data-ux` invariant, so only the values widened.
#
# The pattern is the `model_collections.slug` CHECK, so a malformed value is a
# 422 before it reaches the existence check; whether the named collection is
# real and non-empty is `check_model_collection_slug`'s job.
_MODEL_TIER_PATTERN = r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$"

# Fields that live on `agent_versions`; touching any of them bumps a version.
_VERSION_FIELDS = frozenset(
    {
        "instructions",
        "model_profile_id",
        "persona_id",
        "policy_ids",
        "allow_general_subagents",
        "memory_mode",
        "model_tier",
        "skill_version_ids",
        "tool_ids",
        "tool_options",
        "builtin_tools",
        "knowledge_base_ids",
    }
)


class ToolAttachOptions(BaseModel):
    # Per-attachment opt-out of the untrusted-channel approval gate
    # (`harness.py:_approval_gate`). Never global, never inferred — an explicit
    # per-(agent, tool) grant that rides the agent version like any other
    # attachment field.
    allow_autonomous: bool = False


class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    # Identity, not behaviour -- lives on `agents` beside `name`, so it
    # does not publish a version (see 0057_agent_description).
    description: str | None = Field(default=None, max_length=500)
    instructions: str = _DEFAULT_INSTRUCTIONS
    model_profile_id: str | None = None
    persona_id: str | None = None
    policy_ids: list[str] = Field(default_factory=list)
    allow_general_subagents: bool = False
    memory_mode: _MemoryMode = _DEFAULT_MEMORY_MODE
    model_tier: str | None = Field(default=None, pattern=_MODEL_TIER_PATTERN)
    skill_version_ids: list[str] = Field(default_factory=list)
    tool_ids: list[str] = Field(default_factory=list)
    # Keyed by tool id, a parallel field to `tool_ids` -- kept separate (rather
    # than folding the flag onto `tool_ids` itself) so existing callers can go
    # on posting a plain id list. A `tool_ids` entry absent from this map
    # defaults to `allow_autonomous=False`, same as the column's own default.
    tool_options: dict[str, ToolAttachOptions] | None = None
    knowledge_base_ids: list[str] = Field(default_factory=list)
    # Switched-on first-party built-ins, `{id, allow_autonomous}` each. An
    # id outside the registry is a 422 (`BuiltinToolEntry`); a repeat binds once.
    # Omitted, a new agent starts with the read-only pair; send `[]`
    # for none.
    builtin_tools: list[BuiltinToolEntry] = Field(
        default_factory=lambda: [BuiltinToolEntry(id=tool_id) for tool_id in DEFAULT_BUILTIN_TOOLS]
    )


class AgentUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = None
    model_profile_id: str | None = None
    persona_id: str | None = None
    policy_ids: list[str] | None = None
    allow_general_subagents: bool | None = None
    memory_mode: _MemoryMode | None = None
    model_tier: str | None = Field(default=None, pattern=_MODEL_TIER_PATTERN)
    skill_version_ids: list[str] | None = None
    tool_ids: list[str] | None = None
    # Omitted (not in `model_fields_set`): each continuing tool's flag copies
    # forward from the active version, same as an omitted `tool_ids`. Sent
    # (even `{}`/`null`): replaces the flags outright for the tool set in this
    # request, matching how `tool_ids` itself is a full replace, not a merge —
    # this is what the agent form's Save always sends once it renders switches.
    tool_options: dict[str, ToolAttachOptions] | None = None
    knowledge_base_ids: list[str] | None = None
    # Omitted copies forward from the active version; sent is a full replace,
    # like `tool_ids`.
    builtin_tools: list[BuiltinToolEntry] | None = None
    # The version the caller's form was loaded from. When sent and no longer
    # current, the save is refused with 409 instead of building a new version
    # from a stale form, which would silently revert the other change
    # (including tool autonomy flags). Omitted: no precondition.
    expected_version: int | None = Field(default=None, ge=0)


class AgentToolSummary(BaseModel):
    id: str
    name: str
    description: str
    side_effecting: bool
    review_status: str
    mcp_server_id: str | None
    mcp_server_name: str | None
    kind: str
    # Per-attachment opt-out state, resolved for *this* agent's version —
    # never rendered on a tool whose side_effecting is False (nothing to opt
    # out of).
    allow_autonomous: bool = False


class AgentSkillSummary(BaseModel):
    skill_version_id: str
    skill_id: str
    name: str
    version: int
    scan_status: str


class AgentKnowledgeSummary(BaseModel):
    id: str
    name: str


class AgentOut(BaseModel):
    id: str
    name: str
    description: str | None
    version: int
    instructions: str
    model_profile_id: str | None
    model_profile_name: str | None
    persona_id: str | None
    persona_name: str | None
    policy_ids: list[str]
    allow_general_subagents: bool
    memory_mode: str
    model_tier: str | None
    skill_version_ids: list[str]
    tool_ids: list[str]
    knowledge_base_ids: list[str]
    builtin_tools: list[BuiltinToolEntry] = Field(default_factory=list)
    # Resolved attachment summaries, in `attach_order`: one fetch renders
    # the agent's whole capability surface, including status that decayed after
    # attach (a suspended tool, a quarantined skill). Additive — the id arrays
    # above stay the authoritative reference set.
    tools: list[AgentToolSummary] = Field(default_factory=list)
    skills: list[AgentSkillSummary] = Field(default_factory=list)
    knowledge: list[AgentKnowledgeSummary] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class AgentPage(BaseModel):
    items: list[AgentOut]
    #: Set when `limit` cut the page short; pass it back as `cursor`.
    next_cursor: str | None = None


class AgentUsedByFlow(BaseModel):
    flow_id: str
    name: str
    runs: int
    last_run_at: datetime | None


class AgentModelUsage(BaseModel):
    provider: str
    model: str
    calls: int


class AgentInsights(BaseModel):
    window_days: int
    used_by: list[AgentUsedByFlow]
    runs: int
    avg_run_ms: float | None  # None when no completed run in the window
    avg_cost_per_run_usd: Decimal | None  # None when `runs` is 0 (never a fabricated 0)
    avg_tokens_in_per_turn: int | None
    avg_tokens_out_per_turn: int | None
    total_tokens_in: int
    total_tokens_out: int
    #: `cost_exact + cost_estimated`.
    total_cost_usd: Decimal
    #: The band behind `total_cost_usd` (see `cost_bands`). It describes
    #: the whole-run figure, not `own_cost_usd`.
    cost_exact: Decimal
    cost_estimated: Decimal
    unpriced_calls: int
    #: The spend tied to *this* agent by ledger key — its own crew-member
    #: rows, its lead rows when it is the crew root, and its `agent_step` rows.
    #: Unlike `total_cost_usd` this one **is** summable across agents.
    own_cost_usd: Decimal
    #: Runs in the window that spent money none of which could be tied to
    #: this agent. Almost always runs recorded before per-member metering
    #: landed; without this count a low `own_cost_usd` reads as a confident
    #: zero. Decays on its own as those runs age out of the window.
    unattributed_runs: int
    spend_today_usd: Decimal
    models: list[AgentModelUsage]


class AgentRollupEntry(BaseModel):
    agent_id: str
    referenced_by_flows: int  # ACTIVE-graph scan, runs-independent
    runs: int  # attributed runs in the window
    runs_by_day: list[int]  # `days` buckets, UTC, oldest -> newest, zero-filled
    last_run_at: datetime | None

    #: Whole-run spend for every run referencing this agent — the same money is
    #: reported for every agent in a multi-agent flow, so this column must not
    #: be summed across rows. Kept because it is what "what did this agent cost
    #: me" meant before per-member metering existed.
    spend_usd: Decimal

    #: The part of `spend_usd` the ledger ties to *this* agent (the rule).
    #: Summable across agents. Zero for a run recorded before per-member
    #: metering landed, which is what `unattributed_runs` is for.
    own_spend_usd: Decimal

    #: Runs in the window that spent money none of which could be tied to any
    #: agent. A low `own_spend_usd` beside a non-zero count here means "not
    #: measured", not "cheap"; it decays to zero as earlier runs age out.
    unattributed_runs: int


class AgentRollupTotals(BaseModel):
    agents_total: int
    added_this_month: int
    runs: int
    runs_prev: int  # the preceding equal-length window, for the delta
    avg_run_ms: float | None
    spend_usd: Decimal
    spend_prev: Decimal
    distinct_flows: int


class AgentRollup(BaseModel):
    window_days: int
    totals: AgentRollupTotals
    agents: list[AgentRollupEntry]


class AgentVersionSummary(BaseModel):
    version: int
    created_at: datetime
    instructions_preview: str
    model_profile_name: str | None
    persona_name: str | None
    memory_mode: str
    model_tier: str | None
    tool_count: int
    skill_count: int
    knowledge_count: int


class AgentVersionPage(BaseModel):
    items: list[AgentVersionSummary]
    total: int = 0


class AgentVersionDetail(BaseModel):
    """The task-3.1 history-panel row detail — same `_VERSION_FIELDS` shape as
    `AgentOut`, resolved for one historical version rather than the active one
    (reuses `_hydrate` via `_Hydratable`, task-1.1's summary builders)."""

    agent_id: str
    version: int
    created_at: datetime
    instructions: str
    model_profile_id: str | None
    model_profile_name: str | None
    persona_id: str | None
    persona_name: str | None
    policy_ids: list[str]
    allow_general_subagents: bool
    memory_mode: str
    model_tier: str | None
    skill_version_ids: list[str]
    tool_ids: list[str]
    knowledge_base_ids: list[str]
    builtin_tools: list[BuiltinToolEntry] = Field(default_factory=list)
    tools: list[AgentToolSummary] = Field(default_factory=list)
    skills: list[AgentSkillSummary] = Field(default_factory=list)
    knowledge: list[AgentKnowledgeSummary] = Field(default_factory=list)


class AgentDerive(BaseModel):
    """Save as new agent: a crew's changes to this agent, kept as an agent
    of its own. `overrides` is the member-shaped record: the lead's
    `overrides` param, or a member entry's override keys."""

    name: str = Field(min_length=1, max_length=200)
    overrides: dict[str, Any] = Field(default_factory=dict)


#: How a workflow uses an agent: a crew's lead, one of its members, or any
#: other node that names it (a pipeline's Agent step).
_ReferenceRole = Literal["lead", "member", "step"]


class AgentUsageReference(BaseModel):
    """One place a workflow names the agent, and the sections it changes
    there (`tamtree_ai.crew.agent_overrides.OVERRIDE_SECTIONS` ids)."""

    role: _ReferenceRole
    member_name: str | None = None
    overridden: list[str] = Field(default_factory=list)


class AgentUsageFlow(BaseModel):
    flow_id: str
    name: str
    flow_type: str
    updated_at: datetime
    # additive: older clients ignore it.
    references: list[AgentUsageReference] = Field(default_factory=list)


class AgentUsagePage(BaseModel):
    items: list[AgentUsageFlow]


@dataclass(frozen=True)
class _VersionFields:
    """The `agent_versions` field set for one write — typed so create and the
    copy-forward PATCH share the same insert path."""

    instructions: str
    model_profile_id: str | None
    persona_id: str | None
    policy_ids: list[str]
    allow_general_subagents: bool
    memory_mode: str
    model_tier: str | None
    skill_version_ids: list[str]
    tool_ids: list[str]
    # Only the tools whose flag is True -- absent means False, matching the
    # column's own default and `_insert_join`'s `.get(ref_id, False)` read.
    tool_allow_autonomous: dict[str, bool]
    knowledge_base_ids: list[str]
    # Defaulted so the other version writers (template import, git sync) that
    # predate built-ins keep building this unchanged and write `[]`.
    builtin_tools: list[BuiltinToolEntry] = field(default_factory=list)


def _ids(value: object) -> list[str]:
    return [str(item) for item in value] if isinstance(value, (list, tuple)) else []


def _builtin_entries(value: object) -> list[BuiltinToolEntry]:
    """Stored or posted built-in entries, validated and de-duplicated by id
    (first wins). A stored id the registry no longer knows is dropped, so an
    old version still reads rather than failing the whole agent."""
    entries: list[BuiltinToolEntry] = []
    seen: set[str] = set()
    for item in value if isinstance(value, (list, tuple)) else []:
        raw = item.model_dump() if isinstance(item, BuiltinToolEntry) else item
        try:
            entry = BuiltinToolEntry.model_validate(raw)
        except ValueError:
            continue
        if entry.id not in seen:
            seen.add(entry.id)
            entries.append(entry)
    return entries


def _tool_flag_map(ids: object, flags: object) -> dict[str, bool]:
    """Zip a `tool_ids` array with its parallel `tool_allow_autonomous` array
    (same `attach_order`, from `_AGENT_SELECT`/`_VERSION_DETAIL_SELECT`) into a
    tool_id -> allow_autonomous map, keeping only the True entries -- the same
    "absent means False" shape `_VersionFields.tool_allow_autonomous` uses."""
    id_list = _ids(ids)
    flag_list = list(flags) if isinstance(flags, (list, tuple)) else []
    return {tid: True for tid, flag in zip(id_list, flag_list, strict=False) if flag}


def _agent_out(row: object) -> AgentOut:
    return AgentOut(
        id=str(row.id),  # type: ignore[attr-defined]
        name=str(row.name),  # type: ignore[attr-defined]
        description=row.description,  # type: ignore[attr-defined]
        version=int(row.version or 0),  # type: ignore[attr-defined]
        instructions=str(row.instructions or ""),  # type: ignore[attr-defined]
        model_profile_id=str(row.model_profile_id) if row.model_profile_id else None,  # type: ignore[attr-defined]
        model_profile_name=row.model_profile_name,  # type: ignore[attr-defined]
        persona_id=str(row.persona_id) if row.persona_id else None,  # type: ignore[attr-defined]
        persona_name=row.persona_name,  # type: ignore[attr-defined]
        policy_ids=_ids(row.policy_ids),  # type: ignore[attr-defined]
        allow_general_subagents=bool(row.allow_general_subagents),  # type: ignore[attr-defined]
        memory_mode=str(row.memory_mode or _DEFAULT_MEMORY_MODE),  # type: ignore[attr-defined]
        model_tier=str(row.model_tier) if row.model_tier else None,  # type: ignore[attr-defined]
        skill_version_ids=_ids(row.skill_version_ids),  # type: ignore[attr-defined]
        tool_ids=_ids(row.tool_ids),  # type: ignore[attr-defined]
        knowledge_base_ids=_ids(row.knowledge_base_ids),  # type: ignore[attr-defined]
        builtin_tools=_builtin_entries(row.builtin_tools),  # type: ignore[attr-defined]
        created_at=row.created_at,  # type: ignore[attr-defined]
        updated_at=row.updated_at,  # type: ignore[attr-defined]
    )


_AGENT_SELECT = (
    "SELECT a.id, a.name, a.description, a.created_at, a.updated_at,"
    " COALESCE(v.version, 0) AS version,"
    " COALESCE(v.instructions, '') AS instructions,"
    " v.model_profile_id, mp.name AS model_profile_name,"
    " v.persona_id, p.name AS persona_name,"
    " COALESCE(v.policy_ids, '{}') AS policy_ids,"
    " COALESCE(v.allow_general_subagents, false) AS allow_general_subagents,"
    " COALESCE(v.memory_mode, 'long_term') AS memory_mode,"
    " v.model_tier, COALESCE(v.builtin_tools, '[]'::jsonb) AS builtin_tools,"
    " COALESCE((SELECT array_agg(s.skill_version_id ORDER BY s.attach_order)"
    "  FROM agent_skills s WHERE s.agent_version_id = v.id), '{}') AS skill_version_ids,"
    " COALESCE((SELECT array_agg(t.tool_id ORDER BY t.attach_order)"
    "  FROM agent_tools t WHERE t.agent_version_id = v.id), '{}') AS tool_ids,"
    " COALESCE((SELECT array_agg(t.allow_autonomous ORDER BY t.attach_order)"
    "  FROM agent_tools t WHERE t.agent_version_id = v.id), '{}') AS tool_allow_autonomous,"
    " COALESCE((SELECT array_agg(k.knowledge_base_id ORDER BY k.attach_order)"
    "  FROM agent_knowledge k WHERE k.agent_version_id = v.id), '{}') AS knowledge_base_ids"
    " FROM agents a"
    " LEFT JOIN agent_versions v ON v.id = a.active_version_id"
    " LEFT JOIN model_profiles mp ON mp.id = v.model_profile_id"
    " LEFT JOIN personas p ON p.id = v.persona_id"
)


_TOOL_SUMMARY_SQL = (
    "SELECT t.id, t.name, t.description, t.kind::text AS kind, t.side_effecting,"
    " t.review_status::text AS review_status, t.mcp_server_id,"
    " s.name AS mcp_server_name"
    " FROM tools t LEFT JOIN mcp_servers s ON s.id = t.mcp_server_id"
    " WHERE t.id = ANY(CAST(:ids AS uuid[]))"
)
_SKILL_SUMMARY_SQL = (
    "SELECT v.id, v.skill_id, s.name, v.version, v.scan_status::text AS scan_status"
    " FROM skill_versions v JOIN skills s ON s.id = v.skill_id"
    " WHERE v.id = ANY(CAST(:ids AS uuid[]))"
)
_KNOWLEDGE_SUMMARY_SQL = "SELECT id, name FROM knowledge_bases WHERE id = ANY(CAST(:ids AS uuid[]))"


async def _summaries(conn: AsyncConnection, sql: str, ids: set[str]) -> dict[str, object]:
    """Map id → row for one attachment kind. RLS keeps this workspace-scoped, so
    a foreign-workspace id simply resolves to nothing."""
    if not ids:
        return {}
    rows = (await conn.execute(text(sql), {"ids": sorted(ids)})).all()
    return {str(row.id): row for row in rows}


class _Hydratable(Protocol):
    """Structural type for `_hydrate`: anything with the three id arrays plus
    mutable summary slots to fill — satisfied by both `AgentOut` and
    `AgentVersionDetail`, which is the point (shared hydration for
    the active agent and any historical version)."""

    tool_ids: list[str]
    skill_version_ids: list[str]
    knowledge_base_ids: list[str]
    tools: list[AgentToolSummary]
    skills: list[AgentSkillSummary]
    knowledge: list[AgentKnowledgeSummary]


async def _hydrate(
    conn: AsyncConnection,
    agents: Sequence[_Hydratable],
    *,
    tool_flags: Sequence[dict[str, bool]] | None = None,
) -> None:
    """Fill the summaries on already-projected agents. Three queries for
    the whole batch (so the list endpoint stays O(1) in agents, not N+1); the
    per-agent mapping then replays each agent's own `attach_order`. A reference
    whose row is gone is skipped here but kept in the id array — the UI shows it
    as "unavailable" rather than silently dropping it.

    `tool_flags[i]` is agent `i`'s `_tool_flag_map` (`allow_autonomous`
    per attachment) — positional, not part of `_Hydratable`, because that flag
    is per-(agent version, tool) and would otherwise have to ride the shared,
    id-only `tools` summary map that every agent in the batch reads from.
    """
    if not agents:
        return
    tools = await _summaries(
        conn, _TOOL_SUMMARY_SQL, {tid for agent in agents for tid in agent.tool_ids}
    )
    skills = await _summaries(
        conn, _SKILL_SUMMARY_SQL, {sid for agent in agents for sid in agent.skill_version_ids}
    )
    knowledge = await _summaries(
        conn,
        _KNOWLEDGE_SUMMARY_SQL,
        {kid for agent in agents for kid in agent.knowledge_base_ids},
    )
    flags_by_agent = tool_flags if tool_flags is not None else [{} for _ in agents]
    for agent, flags in zip(agents, flags_by_agent, strict=True):
        agent.tools = []
        for tool_id in agent.tool_ids:
            row = tools.get(tool_id)
            if row is None:
                continue
            agent.tools.append(
                AgentToolSummary(
                    id=str(row.id),  # type: ignore[attr-defined]
                    name=str(row.name),  # type: ignore[attr-defined]
                    description=str(row.description or ""),  # type: ignore[attr-defined]
                    side_effecting=bool(row.side_effecting),  # type: ignore[attr-defined]
                    review_status=str(row.review_status),  # type: ignore[attr-defined]
                    mcp_server_id=str(row.mcp_server_id) if row.mcp_server_id else None,  # type: ignore[attr-defined]
                    mcp_server_name=row.mcp_server_name,  # type: ignore[attr-defined]
                    kind=str(row.kind),  # type: ignore[attr-defined]
                    allow_autonomous=flags.get(tool_id, False),
                )
            )
        agent.skills = [
            AgentSkillSummary(
                skill_version_id=str(row.id),  # type: ignore[attr-defined]
                skill_id=str(row.skill_id),  # type: ignore[attr-defined]
                name=str(row.name),  # type: ignore[attr-defined]
                version=int(row.version),  # type: ignore[attr-defined]
                scan_status=str(row.scan_status),  # type: ignore[attr-defined]
            )
            for row in (skills.get(version_id) for version_id in agent.skill_version_ids)
            if row is not None
        ]
        agent.knowledge = [
            AgentKnowledgeSummary(id=str(row.id), name=str(row.name))  # type: ignore[attr-defined]
            for row in (knowledge.get(kb_id) for kb_id in agent.knowledge_base_ids)
            if row is not None
        ]


async def _load(conn: AsyncConnection, agent_id: str) -> AgentOut:
    row = (await conn.execute(text(f"{_AGENT_SELECT} WHERE a.id = :id"), {"id": agent_id})).first()
    if row is None:
        raise ApiError(404, "not_found", f"agent {agent_id} not found")
    agent = _agent_out(row)
    await _hydrate(
        conn, [agent], tool_flags=[_tool_flag_map(row.tool_ids, row.tool_allow_autonomous)]
    )
    return agent


# -- Insights -------------------------------------------------
#
# Attribution is per RUN, not per node. `usage_ledger.node_id` is not the
# flow-graph node id for a crew: the harness (`tamtree_ai/crew/harness.py`) writes
# one aggregated row per *segment* (up to `segment_max_turns`, default 10,
# turns) keyed `crew-usage:{segment_seq}`. What *is* knowable is which RUNS
# executed a graph that referenced this agent at all. So: join each run to
# the exact `flow_versions` row it
# ran (`runs.flow_version`, not `flows.active_version_id` — this also makes
# the count exact for the executed graph, not just "as it reads now"), scan
# that version's node params for `agent_id` (crew root) or any
# `members[].agent_id` (crew member) match, and attribute the run's *whole*
# usage_ledger total to this agent. For a single-member (root-only) crew —
# the common case — that total is this agent's own spend. For a crew with
# other members, it also includes their turns, so the figures for two agents
# in one flow must not be summed.
#
#  (2026-09-06) carries a second, narrower number beside it rather than
# replacing it, because neither one alone is honest.
#
# `own_cost_usd` is the spend that can be tied to *this* agent by ledger key:
# a member's own `crew-usage:{seq}:{member}` row, the lead's bare
# `crew-usage:{seq}` row when this agent is the crew root, and any row keyed by
# a graph node whose `params.agent_id` is this agent (`tamtree.agent_step`).
# That figure is summable across agents. It is also **silent about history**:
# older runs have no member rows at all, and nothing in the data
# distinguishes "this member never ran" from "this run predates per-member
# metering". Reporting it alone would read as a confident zero for every
# historical run — the same shape of lie this endpoint exists to kill.
#
# So `unattributed_runs` counts the candidate runs that spent money none of
# which could be tied to this agent. It is what makes a low `own_cost_usd`
# legible instead of misleading, and it decays to zero on its own as earlier
# runs age out of the window.
#
# "Per turn" in `avg_tokens_in_per_turn`/`avg_tokens_out_per_turn` means per
# usage_ledger row, i.e. per execution segment (up to `segment_max_turns`
# turns), not per single model call — the harness has no finer-grained
# record. See for the full note.
# The nodes of the executed version, guarded: `jsonb_array_elements` raises on
# a non-array, and the guard has to sit in the FROM clause because a WHERE is
# applied to rows the function has already produced.
_NODES = (
    "jsonb_array_elements(CASE WHEN jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    " THEN fv.definition -> 'nodes' ELSE '[]'::jsonb END)"
)

# The graph nodes that *are* this agent — `tamtree.agent_step`, and a
# crew's root node. A row keyed by one of these is this agent's own spend.
_OWN_NODE_IDS = (
    "ARRAY(SELECT node ->> 'id'"
    f"      FROM {_NODES} AS node"
    "      WHERE node -> 'params' ->> 'agent_id' = :agent_id"
    "        AND node ->> 'id' IS NOT NULL)"
)

# The member *names* this agent runs under in the executed version. The
# ledger keys a member row by name (`harness.py`, `MemberUsageMiddleware`), not
# by agent id, so this is the join that turns one into the other.
_OWN_MEMBER_NAMES = (
    "ARRAY(SELECT member ->> 'name'"
    f"      FROM {_NODES} AS node"
    "      CROSS JOIN LATERAL jsonb_array_elements("
    "        CASE WHEN jsonb_typeof(node -> 'params' -> 'members') = 'array'"
    "             THEN node -> 'params' -> 'members' ELSE '[]'::jsonb END) AS member"
    "      WHERE member ->> 'agent_id' = :agent_id"
    "        AND member ->> 'name' IS NOT NULL)"
)

_CANDIDATE_RUNS = (
    "candidate_runs AS ("
    "  SELECT r.id AS run_id, r.flow_id, r.created_at, r.started_at, r.completed_at,"
    f"    {_OWN_NODE_IDS} AS own_node_ids,"
    f"    {_OWN_MEMBER_NAMES} AS own_member_names,"
    "    (f.flow_type = 'crew') AS crew_flow"
    "  FROM runs r"
    "  JOIN flows f ON f.id = r.flow_id"
    "  JOIN flow_versions fv ON fv.flow_id = r.flow_id AND fv.version = r.flow_version"
    "  WHERE r.workspace_id = :ws"
    "    AND r.created_at >= now() - make_interval(days => :days)"
    "    AND jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    "    AND EXISTS ("
    "      SELECT 1 FROM jsonb_array_elements(fv.definition -> 'nodes') AS node"
    "      WHERE node -> 'params' ->> 'agent_id' = :agent_id"
    "         OR ("
    "           jsonb_typeof(node -> 'params' -> 'members') = 'array'"
    "           AND EXISTS ("
    "             SELECT 1 FROM jsonb_array_elements(node -> 'params' -> 'members') AS member"
    "             WHERE member ->> 'agent_id' = :agent_id"
    "           )"
    "         )"
    "    )"
    ")"
)

_INSIGHTS_DURATION_MS = (
    "avg(extract(epoch from (r.completed_at - r.started_at)) * 1000)"
    " filter (where r.completed_at is not null and r.started_at is not null)"
)

_INSIGHTS_RUN_TOTALS = (
    f"WITH {_CANDIDATE_RUNS}"
    f" SELECT count(*) AS runs, {_INSIGHTS_DURATION_MS} AS avg_ms FROM candidate_runs r"
)

_INSIGHTS_USED_BY = (
    f"WITH {_CANDIDATE_RUNS}"
    " SELECT cr.flow_id::text AS flow_id, f.name,"
    " count(*) AS runs, max(cr.created_at) AS last_run_at"
    " FROM candidate_runs cr JOIN flows f ON f.id = cr.flow_id"
    " GROUP BY cr.flow_id, f.name"
    " ORDER BY runs DESC, f.name ASC"
    " LIMIT 50"
)

# Bounding `u.created_at` directly (not just via the `candidate_runs` join) is
# what lets the planner prune `usage_ledger`'s monthly RANGE partitions.
_INSIGHTS_USAGE_TOTALS = (
    f"WITH {_CANDIDATE_RUNS}"
    " SELECT COALESCE(SUM(u.tokens_in), 0) AS total_tokens_in,"
    " COALESCE(SUM(u.tokens_out), 0) AS total_tokens_out,"
    f" {cost_band_columns('u')},"
    " AVG(u.tokens_in) AS avg_tokens_in, AVG(u.tokens_out) AS avg_tokens_out"
    " FROM usage_ledger u JOIN candidate_runs cr ON cr.run_id = u.run_id"
    " WHERE u.workspace_id = :ws AND u.created_at >= now() - make_interval(days => :days)"
)

# A ledger row's crew key, taken apart.
#
# `node_id` may carry a nesting path prefix (a subflow's rows read
# `c.crew-usage:0`), so this *finds* the marker rather than anchoring at the
# start. The member name is everything after the first colon that follows it —
# not `split_part`, so a member name containing a colon survives intact.
_CREW_KEY = (
    " CROSS JOIN LATERAL (SELECT CASE"
    "   WHEN position('crew-usage:' in u.node_id) > 0"
    "   THEN substr(u.node_id, position('crew-usage:' in u.node_id) + 11)"
    "   END) AS crew(tail)"
    " CROSS JOIN LATERAL (SELECT CASE"
    "   WHEN position(':' in COALESCE(crew.tail, '')) > 0"
    "   THEN substr(crew.tail, position(':' in crew.tail) + 1)"
    "   END) AS crew_member(name)"
)

# Is this ledger row *this agent's* spend, rather than the spend of some
# other participant in a run this agent happened to be part of?
#
# Three ways it can be, and they are mutually exclusive by construction:
#
# 1. a bare `crew-usage:{seq}` row — the lead's own turns — in a crew flow
#    whose root node is this agent;
# 2. a `crew-usage:{seq}:{member}` row whose member name is one this agent runs
#    under in the executed version;
# 3. a row keyed by a graph node whose `params.agent_id` is this agent, i.e. a
#    `tamtree.agent_step`. Matched by equality or by a nesting suffix, never by
#    LIKE: a node id is user-authored and may contain `%` or `_`.
_ROW_IS_THIS_AGENTS = (
    "("
    "  (crew.tail IS NOT NULL AND crew_member.name IS NULL"
    "   AND cr.crew_flow AND cardinality(cr.own_node_ids) > 0)"
    "  OR crew_member.name = ANY(cr.own_member_names)"
    "  OR (crew.tail IS NULL AND EXISTS ("
    "        SELECT 1 FROM unnest(cr.own_node_ids) AS own(node_id)"
    "        WHERE u.node_id = own.node_id"
    "           OR right(u.node_id, length(own.node_id) + 1) = '.' || own.node_id))"
    ")"
)

# `own_cost_usd` is what this agent itself spent; `spending_runs` and
# `attributed_runs` are subtracted in Python into `unattributed_runs`, the runs
# that spent money none of which is this agent's (earlier crews, mostly).
_INSIGHTS_OWN_SPEND = (
    f"WITH {_CANDIDATE_RUNS}"
    f" SELECT COALESCE(SUM(u.cost_usd) FILTER (WHERE {_ROW_IS_THIS_AGENTS}), 0) AS own_cost_usd,"
    f" COUNT(DISTINCT u.run_id) FILTER (WHERE {_ROW_IS_THIS_AGENTS}) AS attributed_runs,"
    " COUNT(DISTINCT u.run_id) AS spending_runs"
    " FROM usage_ledger u JOIN candidate_runs cr ON cr.run_id = u.run_id"
    f"{_CREW_KEY}"
    " WHERE u.workspace_id = :ws AND u.created_at >= now() - make_interval(days => :days)"
)

# Independent of `days` (any days>=1 window already covers all of today), so
# this reuses `candidate_runs` rather than a second unbounded scan.
_INSIGHTS_SPEND_TODAY = (
    f"WITH {_CANDIDATE_RUNS}"
    " SELECT COALESCE(SUM(u.cost_usd), 0) AS spend_today_usd"
    " FROM usage_ledger u JOIN candidate_runs cr ON cr.run_id = u.run_id"
    " WHERE u.workspace_id = :ws AND u.created_at >= date_trunc('day', now())"
)

_INSIGHTS_MODELS = (
    f"WITH {_CANDIDATE_RUNS}"
    " SELECT u.provider, u.model, count(*) AS calls"
    " FROM usage_ledger u JOIN candidate_runs cr ON cr.run_id = u.run_id"
    " WHERE u.workspace_id = :ws AND u.created_at >= now() - make_interval(days => :days)"
    " GROUP BY u.provider, u.model"
    " ORDER BY calls DESC, u.provider ASC, u.model ASC"
    " LIMIT 10"
)

# -- Rollup ----------------------------------------------------
#
# Two attributions that look similar but answer different questions, on
# purpose. Do not unify them:
#
# - `_REFERENCED_BY_FLOWS` is an ACTIVE-graph scan — "which workflows
#   reference this agent right now" — joined through `flows.active_version_id`
#   and runs-independent.
# - `_ROLLUP_AGENT_RUN_CTX` is `_CANDIDATE_RUNS` (above) INVERTED: instead of
#   filtering runs down to the ones referencing one known `agent_id`, it
#   projects every candidate run's referenced `agent_id`(s), so the whole
#   listing's run attribution is one query set, not N calls to
#   `/agents/{id}/insights`. A run that references the same agent from two
#   nodes (e.g. root + a reused sub-crew) counts once, not twice.
_AGENT_ID_REFS = (
    "("
    "  SELECT node -> 'params' ->> 'agent_id' AS agent_id"
    "  WHERE node -> 'params' ->> 'agent_id' IS NOT NULL"
    "  UNION ALL"
    "  SELECT member ->> 'agent_id'"
    "  FROM jsonb_array_elements(node -> 'params' -> 'members') AS member"
    "  WHERE jsonb_typeof(node -> 'params' -> 'members') = 'array'"
    ") AS ref"
)

_REFERENCED_BY_FLOWS = (
    "WITH refs AS ("
    "  SELECT f.id AS flow_id, ref.agent_id"
    "  FROM flows f"
    "  JOIN flow_versions fv ON fv.id = f.active_version_id"
    "  CROSS JOIN LATERAL jsonb_array_elements(fv.definition -> 'nodes') AS node"
    f"  CROSS JOIN LATERAL {_AGENT_ID_REFS}"
    "  WHERE f.workspace_id = :ws AND jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    ")"
    " SELECT a.id AS agent_id, COALESCE(count(DISTINCT r.flow_id), 0) AS referenced_by_flows"
    " FROM agents a LEFT JOIN refs r ON r.agent_id = a.id::text"
    " WHERE a.workspace_id = :ws"
    " GROUP BY a.id"
)

# The listing's counterpart to the detail page's `_OWN_NODE_IDS` /
# `_OWN_MEMBER_NAMES`, computed for every agent at once instead of for a
# bound `:agent_id`: the listing is one query set for N agents, so the same
# attribution has to be expressed as a join rather than a correlated ARRAY().
#
# Everything an agent's attribution needs is a property of the flow *version*
# a run executed, not of the run, so it is computed once per distinct version
# that ran in the window and only then joined to the window's runs. Expanding
# the definition per run instead de-TOASTs and walks the same few definitions
# once for every run, which made this the slowest query on the agents page.
#
# `version_nodes` flattens each version's graph once; `version_refs` projects
# the agents it references (`_AGENT_ID_REFS`, `DISTINCT` so an agent used from
# two nodes counts once); `own_nodes` and `own_members` group it the two ways
# the ledger keys spend — by graph node (`tamtree.agent_step`, a crew root)
# and by member *name* (`harness.py` keys a member row by `member.name`, not by
# agent id). `agent_run_ctx` hands `_ROW_IS_THIS_AGENTS` exactly the columns it
# reads off `cr`, so the listing and the detail page cannot drift into two
# different answers.
_ROLLUP_AGENT_RUN_CTX = (
    " window_runs AS ("
    "   SELECT r.id AS run_id, r.flow_id, r.flow_version FROM runs r"
    "   WHERE r.workspace_id = :ws"
    "     AND r.created_at >= now() - make_interval(days => :days)"
    " ), version_nodes AS ("
    "   SELECT fv.flow_id, fv.version, (f.flow_type = 'crew') AS crew_flow, node"
    "   FROM (SELECT DISTINCT flow_id, flow_version FROM window_runs) k"
    "   JOIN flow_versions fv ON fv.flow_id = k.flow_id AND fv.version = k.flow_version"
    "   JOIN flows f ON f.id = fv.flow_id"
    "   CROSS JOIN LATERAL jsonb_array_elements(fv.definition -> 'nodes') AS node"
    "   WHERE fv.workspace_id = :ws AND jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    " ), version_refs AS ("
    "   SELECT DISTINCT vn.flow_id, vn.version, vn.crew_flow, ref.agent_id"
    "   FROM version_nodes vn"
    f"   CROSS JOIN LATERAL {_AGENT_ID_REFS}"
    " ), own_nodes AS ("
    "   SELECT flow_id, version, node -> 'params' ->> 'agent_id' AS agent_id,"
    "     array_agg(node ->> 'id') AS own_node_ids"
    "   FROM version_nodes"
    "   WHERE node -> 'params' ->> 'agent_id' IS NOT NULL AND node ->> 'id' IS NOT NULL"
    "   GROUP BY flow_id, version, node -> 'params' ->> 'agent_id'"
    " ), own_members AS ("
    "   SELECT vn.flow_id, vn.version, member ->> 'agent_id' AS agent_id,"
    "     array_agg(member ->> 'name') AS own_member_names"
    "   FROM version_nodes vn"
    "   CROSS JOIN LATERAL jsonb_array_elements("
    "     CASE WHEN jsonb_typeof(vn.node -> 'params' -> 'members') = 'array'"
    "          THEN vn.node -> 'params' -> 'members' ELSE '[]'::jsonb END) AS member"
    "   WHERE member ->> 'agent_id' IS NOT NULL AND member ->> 'name' IS NOT NULL"
    "   GROUP BY vn.flow_id, vn.version, member ->> 'agent_id'"
    " ), version_ctx AS ("
    "   SELECT vr.flow_id, vr.version, vr.agent_id, vr.crew_flow,"
    "     COALESCE(own_n.own_node_ids, ARRAY[]::text[]) AS own_node_ids,"
    "     COALESCE(own_m.own_member_names, ARRAY[]::text[]) AS own_member_names"
    "   FROM version_refs vr"
    "   LEFT JOIN own_nodes own_n ON own_n.flow_id = vr.flow_id"
    "     AND own_n.version = vr.version AND own_n.agent_id = vr.agent_id"
    "   LEFT JOIN own_members own_m ON own_m.flow_id = vr.flow_id"
    "     AND own_m.version = vr.version AND own_m.agent_id = vr.agent_id"
    " ), agent_run_ctx AS ("
    "   SELECT wr.run_id, vc.agent_id, vc.crew_flow, vc.own_node_ids, vc.own_member_names"
    "   FROM window_runs wr JOIN version_ctx vc"
    "     ON vc.flow_id = wr.flow_id AND vc.version = wr.flow_version"
    " )"
)

# Runs, last run, whole-run spend and the sparkline read `flow_run_days`
# (migration 1795500000), the trigger-kept rollup per flow version and UTC
# day. A run is attributed to an agent through the definition of the version
# that ran, so `_VERSION_REFS` projects agent references out of only the
# versions that ran in the window — a handful of definitions, not one per run.
# `DISTINCT` per (version, agent) keeps a run that references an agent twice
# counted once, as `_ROLLUP_AGENT_RUN_CTX` does. Windows are whole UTC days, today
# included, as the sparkline's always were.
_WINDOW_START = "((now() AT TIME ZONE 'UTC')::date - (:days - 1))"
_PREV_START = "((now() AT TIME ZONE 'UTC')::date - (:days2 - 1))"

_VERSION_REFS = (
    " ran AS ("
    "   SELECT flow_id, flow_version, day, runs, last_run_at, spend_usd"
    "   FROM flow_run_days"
    f"  WHERE workspace_id = :ws AND day >= {_WINDOW_START}"
    " ), version_refs AS ("
    "   SELECT DISTINCT fv.flow_id, fv.version, ref.agent_id"
    "   FROM flow_versions fv"
    "   JOIN (SELECT DISTINCT flow_id, flow_version FROM ran) k"
    "     ON k.flow_id = fv.flow_id AND k.flow_version = fv.version"
    "   CROSS JOIN LATERAL jsonb_array_elements(fv.definition -> 'nodes') AS node"
    f"  CROSS JOIN LATERAL {_AGENT_ID_REFS}"
    "   WHERE fv.workspace_id = :ws AND jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    " ), agent_days AS ("
    "   SELECT vr.agent_id, ran.day, ran.runs, ran.last_run_at, ran.spend_usd"
    "   FROM ran JOIN version_refs vr"
    "     ON vr.flow_id = ran.flow_id AND vr.version = ran.flow_version"
    " )"
)

# One row per agent (LEFT JOIN from the full `agents` set), zero/`null`
# by default — an agent with no attributed run still gets a row.
#
# `spend_usd` is the whole-run figure — every run referencing this agent, all
# of it, so two agents in one flow both report the same money and the column
# must not be summed.
_ROLLUP_RUN_TOTALS = (
    f"WITH {_VERSION_REFS},"
    " run_totals AS ("
    "   SELECT agent_id, sum(runs) AS runs, max(last_run_at) AS last_run_at,"
    "     sum(spend_usd) AS spend_usd"
    "   FROM agent_days GROUP BY agent_id"
    " )"
    " SELECT a.id AS agent_id, COALESCE(rt.runs, 0) AS runs, rt.last_run_at,"
    " COALESCE(rt.spend_usd, 0) AS spend_usd"
    " FROM agents a"
    " LEFT JOIN run_totals rt ON rt.agent_id = a.id::text"
    " WHERE a.workspace_id = :ws"
    " ORDER BY a.id"
)

# `own_spend_usd` is the part of the whole-run spend the ledger ties to *this*
# agent, which is summable, and `unattributed_runs` is how many runs spent
# money none of which could be tied to anyone — earlier crews, mostly. Same
# predicate as the detail page's `_INSIGHTS_OWN_SPEND`. It keys each ledger
# row by node and member name, which no rollup carries, so it stays on the raw
# runs of the window.
_ROLLUP_OWN_SPEND = (
    f"WITH {_ROLLUP_AGENT_RUN_CTX}"
    " SELECT cr.agent_id,"
    f"   COALESCE(SUM(u.cost_usd) FILTER (WHERE {_ROW_IS_THIS_AGENTS}), 0) AS own_spend_usd,"
    f"   COUNT(DISTINCT u.run_id) FILTER (WHERE {_ROW_IS_THIS_AGENTS}) AS attributed_runs,"
    "   COUNT(DISTINCT u.run_id) AS spending_runs"
    " FROM usage_ledger u JOIN agent_run_ctx cr ON cr.run_id = u.run_id"
    f"{_CREW_KEY}"
    " WHERE u.workspace_id = :ws AND u.created_at >= now() - make_interval(days => :days)"
    " GROUP BY cr.agent_id"
)

# Every agent x every day in the window, zero-filled — a shorter array would
# silently shift the client's sparkline.
_ROLLUP_RUNS_BY_DAY = (
    f"WITH {_VERSION_REFS},"
    " day_series AS ("
    f"   SELECT generate_series({_WINDOW_START}, (now() AT TIME ZONE 'UTC')::date,"
    "     interval '1 day')::date AS day"
    " ), run_days AS ("
    "   SELECT agent_id, day, sum(runs) AS runs FROM agent_days GROUP BY agent_id, day"
    " )"
    " SELECT a.id AS agent_id, d.day, COALESCE(rd.runs, 0) AS runs"
    " FROM agents a"
    " CROSS JOIN day_series d"
    " LEFT JOIN run_days rd ON rd.agent_id = a.id::text AND rd.day = d.day"
    " WHERE a.workspace_id = :ws"
    " ORDER BY a.id, d.day"
)

_ROLLUP_AGENTS_TOTALS = (
    "SELECT count(*) AS agents_total,"
    " count(*) filter (where created_at >= date_trunc('month', now())) AS added_this_month"
    " FROM agents WHERE workspace_id = :ws"
)

# The window's run counts and distinct flows read the rollup.
_ROLLUP_RUN_WINDOW_COUNTS = (
    "SELECT"
    f" COALESCE(sum(runs) filter (where day >= {_WINDOW_START}), 0) AS runs,"
    f" COALESCE(sum(runs) filter (where day < {_WINDOW_START}), 0) AS runs_prev,"
    f" count(DISTINCT flow_id) filter (where day >= {_WINDOW_START} and runs > 0)"
    "   AS distinct_flows"
    " FROM flow_run_days"
    f" WHERE workspace_id = :ws AND day >= {_PREV_START}"
)

# Median of succeeded runs, not a mean over every terminal
# run — see the matching comment on `studio._ROLLUP_FLOW_MEDIAN_RUN`, which
# this mirrors. A failed run's wall-clock time and a run parked on
# human-in-the-loop approval both used to drag this figure around; neither
# says anything about how long the workflow's own steps took. A median does
# not roll up, so this one reads the window's raw runs.
_ROLLUP_RUN_MEDIAN = (
    "SELECT"
    " percentile_cont(0.5) within group ("
    "   order by extract(epoch from (completed_at - started_at)) * 1000"
    " ) filter (where status = 'succeeded' and completed_at is not null"
    "     and started_at is not null) AS avg_ms"
    " FROM runs"
    " WHERE workspace_id = :ws"
    f" AND created_at >= ({_WINDOW_START}::timestamp AT TIME ZONE 'UTC')"
)

# `:days2` (`2 * days`, bound by the caller) both drives `spend_prev` and
# bounds the outer `WHERE`, so the planner can prune.
_ROLLUP_SPEND_WINDOW_TOTALS = (
    "SELECT"
    " COALESCE(SUM(cost_usd) filter (where created_at >= now() - make_interval(days => :days)), 0)"
    "   AS spend_usd,"
    " COALESCE(SUM(cost_usd) filter (where created_at >= now() - make_interval(days => :days2)"
    "   and created_at < now() - make_interval(days => :days)), 0) AS spend_prev"
    " FROM usage_ledger"
    " WHERE workspace_id = :ws AND created_at >= now() - make_interval(days => :days2)"
)


# -- Versions --------------------------------------------------
#
# `agent_versions` is already the whole history (see the module docstring) --
# these two endpoints just expose it. The list is a plain-language change
# feed (client-side diffs adjacent rows for "model changed" style summaries,
# per the phase-3 spec); the detail endpoint returns the same `_VERSION_FIELDS`
# shape `AgentOut` does, hydrated through the same `_hydrate`/`_Hydratable`
# pair, so "Restore" reads a shape it can round-trip straight into an
# `AgentUpdate` PATCH body (-- one write path, no second restore endpoint).
_VERSION_SUMMARY_SELECT = (
    "SELECT v.version, v.created_at, v.instructions,"
    " mp.name AS model_profile_name, p.name AS persona_name,"
    " COALESCE(v.memory_mode, 'long_term') AS memory_mode, v.model_tier,"
    " (SELECT count(*) FROM agent_tools t WHERE t.agent_version_id = v.id) AS tool_count,"
    " (SELECT count(*) FROM agent_skills s WHERE s.agent_version_id = v.id) AS skill_count,"
    " (SELECT count(*) FROM agent_knowledge k WHERE k.agent_version_id = v.id) AS knowledge_count"
    " FROM agent_versions v"
    " LEFT JOIN model_profiles mp ON mp.id = v.model_profile_id"
    " LEFT JOIN personas p ON p.id = v.persona_id"
    " WHERE v.agent_id = :agent_id"
)

_VERSION_DETAIL_SELECT = (
    "SELECT v.id, v.agent_id, v.version, v.created_at, v.instructions,"
    " v.model_profile_id, mp.name AS model_profile_name,"
    " v.persona_id, p.name AS persona_name,"
    " COALESCE(v.policy_ids, '{}') AS policy_ids,"
    " COALESCE(v.allow_general_subagents, false) AS allow_general_subagents,"
    " COALESCE(v.memory_mode, 'long_term') AS memory_mode, v.model_tier,"
    " COALESCE(v.builtin_tools, '[]'::jsonb) AS builtin_tools,"
    " COALESCE((SELECT array_agg(s.skill_version_id ORDER BY s.attach_order)"
    "  FROM agent_skills s WHERE s.agent_version_id = v.id), '{}') AS skill_version_ids,"
    " COALESCE((SELECT array_agg(t.tool_id ORDER BY t.attach_order)"
    "  FROM agent_tools t WHERE t.agent_version_id = v.id), '{}') AS tool_ids,"
    " COALESCE((SELECT array_agg(t.allow_autonomous ORDER BY t.attach_order)"
    "  FROM agent_tools t WHERE t.agent_version_id = v.id), '{}') AS tool_allow_autonomous,"
    " COALESCE((SELECT array_agg(k.knowledge_base_id ORDER BY k.attach_order)"
    "  FROM agent_knowledge k WHERE k.agent_version_id = v.id), '{}') AS knowledge_base_ids"
    " FROM agent_versions v"
    " LEFT JOIN model_profiles mp ON mp.id = v.model_profile_id"
    " LEFT JOIN personas p ON p.id = v.persona_id"
    " WHERE v.agent_id = :agent_id AND v.version = :version"
)

_INSTRUCTIONS_PREVIEW_LEN = 140
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+", re.MULTILINE)
_MD_LIST_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+", re.MULTILINE)
_MD_EMPHASIS_RE = re.compile(r"(\*\*|__|\*|_|`)")


def _instructions_preview(instructions: str) -> str:
    """Plain-text preview for the history-panel row list -- strips the markdown
    markers a WYSIWYG-authored instructions body accumulates (headings, list
    bullets, emphasis/code delimiters, link brackets) rather than showing raw
    `# Heading` / `**bold**` syntax in a one-line summary."""
    plain = _MD_LINK_RE.sub(r"\1", instructions)
    plain = _MD_HEADING_RE.sub("", plain)
    plain = _MD_LIST_RE.sub("", plain)
    plain = _MD_EMPHASIS_RE.sub("", plain)
    plain = " ".join(plain.split())
    if len(plain) <= _INSTRUCTIONS_PREVIEW_LEN:
        return plain
    return plain[:_INSTRUCTIONS_PREVIEW_LEN].rstrip() + "…"


def _version_summary(row: object) -> AgentVersionSummary:
    return AgentVersionSummary(
        version=int(row.version),  # type: ignore[attr-defined]
        created_at=row.created_at,  # type: ignore[attr-defined]
        instructions_preview=_instructions_preview(str(row.instructions or "")),  # type: ignore[attr-defined]
        model_profile_name=row.model_profile_name,  # type: ignore[attr-defined]
        persona_name=row.persona_name,  # type: ignore[attr-defined]
        memory_mode=str(row.memory_mode or _DEFAULT_MEMORY_MODE),  # type: ignore[attr-defined]
        model_tier=str(row.model_tier) if row.model_tier else None,  # type: ignore[attr-defined]
        tool_count=int(row.tool_count),  # type: ignore[attr-defined]
        skill_count=int(row.skill_count),  # type: ignore[attr-defined]
        knowledge_count=int(row.knowledge_count),  # type: ignore[attr-defined]
    )


def _version_detail(row: object) -> AgentVersionDetail:
    return AgentVersionDetail(
        agent_id=str(row.agent_id),  # type: ignore[attr-defined]
        version=int(row.version),  # type: ignore[attr-defined]
        created_at=row.created_at,  # type: ignore[attr-defined]
        instructions=str(row.instructions or ""),  # type: ignore[attr-defined]
        model_profile_id=str(row.model_profile_id) if row.model_profile_id else None,  # type: ignore[attr-defined]
        model_profile_name=row.model_profile_name,  # type: ignore[attr-defined]
        persona_id=str(row.persona_id) if row.persona_id else None,  # type: ignore[attr-defined]
        persona_name=row.persona_name,  # type: ignore[attr-defined]
        policy_ids=_ids(row.policy_ids),  # type: ignore[attr-defined]
        allow_general_subagents=bool(row.allow_general_subagents),  # type: ignore[attr-defined]
        memory_mode=str(row.memory_mode or _DEFAULT_MEMORY_MODE),  # type: ignore[attr-defined]
        model_tier=str(row.model_tier) if row.model_tier else None,  # type: ignore[attr-defined]
        skill_version_ids=_ids(row.skill_version_ids),  # type: ignore[attr-defined]
        tool_ids=_ids(row.tool_ids),  # type: ignore[attr-defined]
        knowledge_base_ids=_ids(row.knowledge_base_ids),  # type: ignore[attr-defined]
        builtin_tools=_builtin_entries(row.builtin_tools),  # type: ignore[attr-defined]
    )


# -- Usage -------------------------------------------------------
#
# Active-graph scan, same shape as `_REFERENCED_BY_FLOWS` above but scoped to
# one agent and returning the fields the header subtitle/popover need
# (`flow_type` to label the link, `updated_at` for "edits apply everywhere
# after you save" recency). Active version only, drafts excluded -- stated in
# the endpoint docstring and the frontend copy per the spec.
#
# The active graph's nodes come back too, so the endpoint can say where
# each flow names the agent and what it changes there (`_usage_references`).
_USAGE_FLOWS_SELECT = (
    "SELECT f.id AS flow_id, f.name, f.flow_type::text AS flow_type, f.updated_at,"
    "  fv.definition -> 'nodes' AS nodes"
    " FROM flows f"
    " JOIN flow_versions fv ON fv.id = f.active_version_id"
    " WHERE f.workspace_id = :ws AND jsonb_typeof(fv.definition -> 'nodes') = 'array'"
    "   AND EXISTS ("
    "     SELECT 1 FROM jsonb_array_elements(fv.definition -> 'nodes') AS node"
    f"    CROSS JOIN LATERAL {_AGENT_ID_REFS}"
    "     WHERE ref.agent_id = :agent_id"
    "   )"
    " ORDER BY f.name"
)

# The delete guard's scan: the active graph *and* the draft, because deleting
# an agent a draft names breaks the next publish as surely as a live run.
_REFERENCING_FLOW_NAMES = (
    "SELECT DISTINCT f.name"
    " FROM flows f"
    " LEFT JOIN flow_versions fv ON fv.id = f.active_version_id"
    " CROSS JOIN LATERAL (SELECT fv.definition AS d UNION ALL SELECT f.draft_definition) AS defs"
    " CROSS JOIN LATERAL jsonb_array_elements("
    "   CASE WHEN jsonb_typeof(defs.d -> 'nodes') = 'array' THEN defs.d -> 'nodes'"
    "   ELSE '[]'::jsonb END"
    " ) AS node"
    f" CROSS JOIN LATERAL {_AGENT_ID_REFS}"
    " WHERE f.workspace_id = :ws AND ref.agent_id = :agent_id"
    " ORDER BY f.name"
)

#: The crew lead's node type (`crew_member_agents.CREW_LEAD_TYPE`).
_CREW_LEAD_TYPE = "tamtree.agent"


def _usage_references(nodes: object, agent_id: str) -> list[AgentUsageReference]:
    """Where one active graph names `agent_id`, and the sections each place
    changes: the lead's `overrides` record, a member's own override keys.
    Read defensively, because flow JSON is editable."""
    # Imported here, not at module level; the API boots without the
    # AI package's import cost being taken at boot (test_kernel_boundary).
    from tamtree_ai.crew.agent_overrides import overridden_sections

    refs: list[AgentUsageReference] = []
    for node in nodes if isinstance(nodes, list) else []:
        params = node.get("params") if isinstance(node, dict) else None
        if not isinstance(params, dict):
            continue
        if params.get("agent_id") == agent_id:
            if node.get("type") == _CREW_LEAD_TYPE:
                overrides = params.get("overrides")
                record = overrides if isinstance(overrides, dict) else {}
                refs.append(
                    AgentUsageReference(role="lead", overridden=overridden_sections(record))
                )
            else:
                refs.append(AgentUsageReference(role="step"))
        members = params.get("members")
        for member in members if isinstance(members, list) else []:
            if isinstance(member, dict) and member.get("agent_id") == agent_id:
                name = member.get("name")
                refs.append(
                    AgentUsageReference(
                        role="member",
                        member_name=str(name) if name else None,
                        overridden=overridden_sections(member),
                    )
                )
    return refs


async def _require_agent(conn: AsyncConnection, agent_id: str) -> None:
    """404 for both "no such agent" and "not this workspace's" -- RLS turns the
    latter into a no-row, so they are indistinguishable by design."""
    exists = (
        await conn.execute(text("SELECT 1 FROM agents WHERE id = :id"), {"id": agent_id})
    ).first()
    if exists is None:
        raise ApiError(404, "not_found", f"agent {agent_id} not found")


def _insights_avg_ms(value: float | None) -> float | None:
    return None if value is None else float(value)


def _insights_avg_tokens(value: float | None) -> int | None:
    return None if value is None else round(value)


async def _validate_attachments(conn: AsyncConnection, fields: _VersionFields) -> None:
    await check_model_profile_id(conn, fields.model_profile_id)
    await check_model_collection_slug(conn, fields.model_tier)
    await check_persona_id(conn, fields.persona_id)
    await check_policy_ids(conn, fields.policy_ids)
    await check_skill_versions(conn, fields.skill_version_ids)
    await check_tool_ids(conn, fields.tool_ids)
    await check_knowledge_base_ids(conn, fields.knowledge_base_ids)


async def _insert_version(
    conn: AsyncConnection, *, workspace_id: str, agent_id: str, version: int, fields: _VersionFields
) -> str:
    """Insert an `agent_versions` row + its attachment join rows; return its id.
    The caller repoints `agents.active_version_id` to it."""
    version_id = str(uuid7())
    await conn.execute(
        text(
            "INSERT INTO agent_versions"
            " (id, workspace_id, agent_id, version, instructions, model_profile_id,"
            " persona_id, policy_ids, allow_general_subagents, memory_mode, model_tier,"
            " builtin_tools)"
            " VALUES (:id, :ws, :agent_id, :version, :instructions, :model_profile_id,"
            " :persona_id, CAST(:policy_ids AS uuid[]), :allow_general_subagents, :memory_mode,"
            " :model_tier, CAST(:builtin_tools AS jsonb))"
        ),
        {
            "id": version_id,
            "ws": workspace_id,
            "agent_id": agent_id,
            "version": version,
            "instructions": fields.instructions,
            "model_profile_id": fields.model_profile_id,
            "persona_id": fields.persona_id,
            "policy_ids": list(fields.policy_ids),
            "allow_general_subagents": fields.allow_general_subagents,
            "memory_mode": fields.memory_mode,
            "model_tier": fields.model_tier,
            "builtin_tools": json.dumps(
                [entry.model_dump() for entry in _builtin_entries(fields.builtin_tools)]
            ),
        },
    )
    await _insert_join(
        conn, workspace_id, version_id, "agent_skills", "skill_version_id", fields.skill_version_ids
    )
    await _insert_join(
        conn,
        workspace_id,
        version_id,
        "agent_tools",
        "tool_id",
        fields.tool_ids,
        allow_autonomous=fields.tool_allow_autonomous,
    )
    await _insert_join(
        conn,
        workspace_id,
        version_id,
        "agent_knowledge",
        "knowledge_base_id",
        fields.knowledge_base_ids,
    )
    return version_id


# Put into SQL as identifiers, so only these names type-check.
AgentJoinTable = Literal["agent_skills", "agent_tools", "agent_knowledge"]
AgentJoinColumn = Literal["skill_version_id", "tool_id", "knowledge_base_id"]


async def _insert_join(
    conn: AsyncConnection,
    workspace_id: str,
    version_id: str,
    table: AgentJoinTable,
    column: AgentJoinColumn,
    ids: Sequence[str],
    *,
    allow_autonomous: dict[str, bool] | None = None,
) -> None:
    """`allow_autonomous` only applies to the `agent_tools` call — a
    `ref_id` absent from the map defaults to False, same as the column."""
    for order, ref_id in enumerate(ids):
        columns = f"id, workspace_id, agent_version_id, {column}, attach_order"
        values = ":id, :ws, :version_id, :ref_id, :attach_order"
        params: dict[str, Any] = {
            "id": str(uuid7()),
            "ws": workspace_id,
            "version_id": version_id,
            "ref_id": ref_id,
            "attach_order": order,
        }
        if allow_autonomous is not None:
            columns += ", allow_autonomous"
            values += ", :allow_autonomous"
            params["allow_autonomous"] = allow_autonomous.get(ref_id, False)
        await conn.execute(text(f"INSERT INTO {table} ({columns}) VALUES ({values})"), params)


@agents_router.get("")
async def list_agents(
    ctx: WorkspaceDep, deps: DepsDep, limit: PageLimit = None, cursor: str | None = None
) -> AgentPage:
    """By name.: `limit` pages it (keyset on name, id); without it, all."""
    ks = keyset(cursor, limit, key="a.name", row_id="a.id", descending=False, text_key=True)
    async with _tx(deps, ctx.workspace_id) as conn:
        rows = (
            await conn.execute(text(f"{_AGENT_SELECT} WHERE TRUE{ks.where}{ks.order}"), ks.params)
        ).all()
        rows, next_cursor = ks.page(rows, "name")
        items = [_agent_out(row) for row in rows]
        flags = [_tool_flag_map(row.tool_ids, row.tool_allow_autonomous) for row in rows]
        await _hydrate(conn, items, tool_flags=flags)
    return AgentPage(items=items, next_cursor=next_cursor)


def _own_spend_usd(row: Any) -> Decimal:
    return Decimal(0) if row is None else row.own_spend_usd


def _unattributed_runs(row: Any) -> int:
    return 0 if row is None else int(row.spending_runs - row.attributed_runs)


# Registered ahead of `/{agent_id}` below — Starlette matches routes in
# registration order, and `/{agent_id}` would otherwise swallow `/rollup` as
# agent_id="rollup".
@agents_router.get("/rollup")
async def get_agents_rollup(
    ctx: WorkspaceDep, deps: DepsDep, days: int = Query(7, ge=1, le=90)
) -> AgentRollup:
    params = {"ws": ctx.workspace_id, "days": days, "days2": days * 2}
    async with _tx(deps, ctx.workspace_id) as conn:
        agents_totals = (await conn.execute(text(_ROLLUP_AGENTS_TOTALS), params)).one()
        run_window = (await conn.execute(text(_ROLLUP_RUN_WINDOW_COUNTS), params)).one()
        median = (await conn.execute(text(_ROLLUP_RUN_MEDIAN), params)).one()
        spend_window = (await conn.execute(text(_ROLLUP_SPEND_WINDOW_TOTALS), params)).one()
        referenced = (await conn.execute(text(_REFERENCED_BY_FLOWS), params)).all()
        run_totals = (await conn.execute(text(_ROLLUP_RUN_TOTALS), params)).all()
        own_spend = (await conn.execute(text(_ROLLUP_OWN_SPEND), params)).all()
        day_rows = (await conn.execute(text(_ROLLUP_RUNS_BY_DAY), params)).all()

    referenced_by_id = {str(row.agent_id): int(row.referenced_by_flows) for row in referenced}
    own_by_id = {str(row.agent_id): row for row in own_spend}
    runs_by_day: dict[str, list[int]] = {}
    for row in day_rows:
        runs_by_day.setdefault(str(row.agent_id), []).append(int(row.runs))

    return AgentRollup(
        window_days=days,
        totals=AgentRollupTotals(
            agents_total=int(agents_totals.agents_total),
            added_this_month=int(agents_totals.added_this_month),
            runs=int(run_window.runs),
            runs_prev=int(run_window.runs_prev),
            avg_run_ms=_insights_avg_ms(median.avg_ms),
            spend_usd=spend_window.spend_usd,
            spend_prev=spend_window.spend_prev,
            distinct_flows=int(run_window.distinct_flows),
        ),
        agents=[
            AgentRollupEntry(
                agent_id=str(row.agent_id),
                referenced_by_flows=referenced_by_id.get(str(row.agent_id), 0),
                runs=int(row.runs),
                runs_by_day=runs_by_day.get(str(row.agent_id), [0] * days),
                last_run_at=row.last_run_at,
                spend_usd=row.spend_usd,
                own_spend_usd=_own_spend_usd(own_by_id.get(str(row.agent_id))),
                unattributed_runs=_unattributed_runs(own_by_id.get(str(row.agent_id))),
            )
            for row in run_totals
        ],
    )


class BuiltinToolStatus(BaseModel):
    """Whether a built-in can be switched on in this workspace. What
    each tool is (its label and description) is the editor's copy."""

    id: str
    available: bool
    # Why not, in a sentence the picker shows ("Set up web search: …").
    hint: str | None = None


async def _search_hint(
    conn: AsyncConnection, registry: PluginRegistry, workspace_id: str
) -> str | None:
    """None when web search is set up in this workspace, else what to do."""
    providers = registry.search_providers()
    if await resolve_search_setup(conn, workspace_id, providers) is not None:
        return None
    return search_setup_hint(providers)


async def _check_builtin_setup(
    conn: AsyncConnection,
    registry: PluginRegistry,
    workspace_id: str,
    fields: _VersionFields,
    *,
    before: list[BuiltinToolEntry] | None = None,
) -> None:
    """Refuse switching `web_search` on where no search provider is set up.
    Only a newly switched-on tool is refused: an agent that already has it
    stays saveable after the key is removed (the tool is then left out of the
    crew, and the agent told why).

    `code_run` is not refused (crew economy, 2026-11-11): it is a built-in
    every new agent starts with, and where it cannot run (no runtime on this
    deployment, or the workspace's "Agents may run code" switch off) the crew
    leaves it out and says why, and the engine re-checks both on every call.
    Refusing it here made a default agent unsaveable in such a workspace."""
    had = {entry.id for entry in before or []}
    wanted = {entry.id for entry in fields.builtin_tools}
    if "web_search" in wanted - had:
        hint = await _search_hint(conn, registry, workspace_id)
        if hint is not None:
            raise ApiError(422, "web_search_not_set_up", hint)


# Registered before `/{agent_id}`, like `/rollup`, so it is not read as an id.
@agents_router.get("/builtin-tools")
async def list_builtin_tools(ctx: WorkspaceDep, deps: DepsDep) -> list[BuiltinToolStatus]:
    async with _tx(deps, ctx.workspace_id) as conn:
        hints = {
            "web_search": await _search_hint(conn, deps.registry, ctx.workspace_id),
            "code_run": await code_run_hint(
                conn, ctx.workspace_id, runtime=Settings().code_run_available()
            ),
        }
    return [
        BuiltinToolStatus(id=tool_id, available=hints.get(tool_id) is None, hint=hints.get(tool_id))
        for tool_id in sorted(BUILTIN_TOOL_IDS)
    ]


@agents_router.get("/{agent_id}")
async def get_agent(agent_id: str, ctx: WorkspaceDep, deps: DepsDep) -> AgentOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        return await _load(conn, agent_id)


@agents_router.get("/{agent_id}/insights")
async def get_agent_insights(
    agent_id: str, ctx: WorkspaceDep, deps: DepsDep, days: int = Query(7, ge=1, le=90)
) -> AgentInsights:
    params = {"ws": ctx.workspace_id, "days": days, "agent_id": agent_id}
    async with _tx(deps, ctx.workspace_id) as conn:
        exists = (
            await conn.execute(text("SELECT 1 FROM agents WHERE id = :id"), {"id": agent_id})
        ).first()
        if exists is None:
            raise ApiError(404, "not_found", f"agent {agent_id} not found")
        run_totals = (await conn.execute(text(_INSIGHTS_RUN_TOTALS), params)).one()
        used_by = (await conn.execute(text(_INSIGHTS_USED_BY), params)).all()
        usage_totals = (await conn.execute(text(_INSIGHTS_USAGE_TOTALS), params)).one()
        spend_today = (await conn.execute(text(_INSIGHTS_SPEND_TODAY), params)).scalar_one()
        models = (await conn.execute(text(_INSIGHTS_MODELS), params)).all()
        own = (await conn.execute(text(_INSIGHTS_OWN_SPEND), params)).one()

    runs = int(run_totals.runs)
    total_cost_usd: Decimal = usage_totals.cost_exact + usage_totals.cost_estimated
    return AgentInsights(
        window_days=days,
        used_by=[
            AgentUsedByFlow(
                flow_id=row.flow_id,
                name=row.name,
                runs=int(row.runs),
                last_run_at=row.last_run_at,
            )
            for row in used_by
        ],
        runs=runs,
        avg_run_ms=_insights_avg_ms(run_totals.avg_ms),
        avg_cost_per_run_usd=(total_cost_usd / runs) if runs else None,
        avg_tokens_in_per_turn=_insights_avg_tokens(usage_totals.avg_tokens_in),
        avg_tokens_out_per_turn=_insights_avg_tokens(usage_totals.avg_tokens_out),
        total_tokens_in=int(usage_totals.total_tokens_in),
        total_tokens_out=int(usage_totals.total_tokens_out),
        total_cost_usd=total_cost_usd,
        cost_exact=usage_totals.cost_exact,
        cost_estimated=usage_totals.cost_estimated,
        unpriced_calls=int(usage_totals.unpriced_calls),
        own_cost_usd=own.own_cost_usd,
        unattributed_runs=int(own.spending_runs) - int(own.attributed_runs),
        spend_today_usd=spend_today,
        models=[
            AgentModelUsage(provider=row.provider, model=row.model, calls=int(row.calls))
            for row in models
        ],
    )


_VERSIONS_LIMIT_MAX = 200


@agents_router.get("/{agent_id}/versions")
async def list_agent_versions(
    agent_id: str,
    ctx: WorkspaceDep,
    deps: DepsDep,
    limit: int = Query(20, ge=1, le=_VERSIONS_LIMIT_MAX),
    offset: int = Query(0, ge=0),
) -> AgentVersionPage:
    """The agent's version history, newest first -- append-only, an edit never
    rewrites an old row."""
    params = {"agent_id": agent_id, "limit": limit, "offset": offset}
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_agent(conn, agent_id)
        total = (
            await conn.execute(
                text("SELECT count(*) FROM agent_versions WHERE agent_id = :agent_id"),
                {"agent_id": agent_id},
            )
        ).scalar_one()
        rows = (
            await conn.execute(
                text(
                    f"{_VERSION_SUMMARY_SELECT} ORDER BY v.version DESC LIMIT :limit OFFSET :offset"
                ),
                params,
            )
        ).all()
    return AgentVersionPage(items=[_version_summary(row) for row in rows], total=int(total))


@agents_router.get("/{agent_id}/versions/{version}")
async def get_agent_version(
    agent_id: str, version: int, ctx: WorkspaceDep, deps: DepsDep
) -> AgentVersionDetail:
    """One historical version, fully resolved -- what "Restore this version"
    reads before building its PATCH body."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_agent(conn, agent_id)
        row = (
            await conn.execute(
                text(_VERSION_DETAIL_SELECT), {"agent_id": agent_id, "version": version}
            )
        ).first()
        if row is None:
            raise ApiError(404, "not_found", f"agent {agent_id} has no version {version}")
        detail = _version_detail(row)
        await _hydrate(
            conn, [detail], tool_flags=[_tool_flag_map(row.tool_ids, row.tool_allow_autonomous)]
        )
    return detail


@agents_router.get("/{agent_id}/usage")
async def get_agent_usage(agent_id: str, ctx: WorkspaceDep, deps: DepsDep) -> AgentUsagePage:
    """Flows whose **active** version references this agent -- drafts are
    excluded (an unpublished draft is not a live usage, and the header copy
    says so). "Uses" means the flow's current graph names this agent as a
    crew root or a crew member's `agent_id`, the same reference shape
    `_REFERENCED_BY_FLOWS`/rollup scan.

    Each flow lists its `references`, where it names the agent and which
    sections it changes there."""
    async with _tx(deps, ctx.workspace_id) as conn:
        await _require_agent(conn, agent_id)
        rows = (
            await conn.execute(
                text(_USAGE_FLOWS_SELECT), {"ws": ctx.workspace_id, "agent_id": agent_id}
            )
        ).all()
    return AgentUsagePage(
        items=[
            AgentUsageFlow(
                flow_id=str(row.flow_id),
                name=str(row.name),
                flow_type=str(row.flow_type),
                updated_at=row.updated_at,
                references=_usage_references(row.nodes, agent_id),
            )
            for row in rows
        ]
    )


def _tool_options_map(
    tool_ids: list[str], tool_options: dict[str, ToolAttachOptions] | None
) -> dict[str, bool]:
    """`AgentCreate`/`AgentUpdate.tool_options` -> the `_VersionFields.tool_
    allow_autonomous` shape (only the True entries), ignoring any option key
    that doesn't name a tool actually being attached."""
    options = tool_options or {}
    return {
        tid: True
        for tid in tool_ids
        if (opt := options.get(tid)) is not None and opt.allow_autonomous
    }


async def _audit_tool_autonomy_changes(
    conn: AsyncConnection,
    ctx: WorkspaceContext,
    *,
    agent_id: str,
    previous: dict[str, bool],
    current: dict[str, bool],
) -> None:
    """`allow_autonomous` is an explicit, audit-logged opt-out per tool.
    One row per tool whose flag actually flipped between the version being
    replaced and the one just saved — not one row per save, so a version that
    changes unrelated fields and copies tool flags forward stays silent.
    `previous`/`current` are `_tool_flag_map`-shaped (only the True entries)."""
    for tool_id in sorted(set(previous) | set(current)):
        was, now = previous.get(tool_id, False), current.get(tool_id, False)
        if was == now:
            continue
        await record_audit(
            conn,
            ctx,
            action="agent.tool_allow_autonomous",
            target_type="agent",
            target_id=agent_id,
            metadata={"tool_id": tool_id, "from": was, "to": now},
        )


@agents_router.post("", status_code=201)
async def create_agent(body: AgentCreate, ctx: WorkspaceDep, deps: DepsDep) -> AgentOut:
    agent_id = str(uuid7())
    fields = _VersionFields(
        instructions=body.instructions,
        model_profile_id=body.model_profile_id or None,
        persona_id=body.persona_id or None,
        policy_ids=body.policy_ids,
        allow_general_subagents=body.allow_general_subagents,
        memory_mode=body.memory_mode,
        model_tier=body.model_tier,
        skill_version_ids=body.skill_version_ids,
        tool_ids=body.tool_ids,
        tool_allow_autonomous=_tool_options_map(body.tool_ids, body.tool_options),
        knowledge_base_ids=body.knowledge_base_ids,
        builtin_tools=_builtin_entries(body.builtin_tools),
    )
    async with _tx(deps, ctx.workspace_id) as conn:
        await _validate_attachments(conn, fields)
        await _check_builtin_setup(conn, deps.registry, ctx.workspace_id, fields)
        try:
            await conn.execute(
                text(
                    "INSERT INTO agents (id, workspace_id, name, description)"
                    " VALUES (:id, :ws, :name, :description)"
                ),
                {
                    "id": agent_id,
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "description": body.description,
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409, "conflict", f"an agent named {body.name!r} already exists"
            ) from error
        version_id = await _insert_version(
            conn, workspace_id=ctx.workspace_id, agent_id=agent_id, version=1, fields=fields
        )
        await _audit_tool_autonomy_changes(
            conn, ctx, agent_id=agent_id, previous={}, current=fields.tool_allow_autonomous
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
        return await _load(conn, agent_id)


@agents_router.patch("/{agent_id}")
async def update_agent(
    agent_id: str, body: AgentUpdate, ctx: WorkspaceDep, deps: DepsDep
) -> AgentOut:
    async with _tx(deps, ctx.workspace_id) as conn:
        # Locked before the base is read: an overlapping save waits here and
        # then merges onto this one's version instead of a stale one.
        if not await lock_parent(conn, "agents", agent_id):
            raise ApiError(404, "not_found", f"agent {agent_id} not found")
        base = (
            await conn.execute(text(f"{_AGENT_SELECT} WHERE a.id = :id"), {"id": agent_id})
        ).first()
        if base is None:
            raise ApiError(404, "not_found", f"agent {agent_id} not found")
        require_version(body.expected_version, int(base.version), resource="agent")

        if body.name is not None:
            try:
                await conn.execute(
                    text("UPDATE agents SET name = :name, updated_at = now() WHERE id = :id"),
                    {"name": body.name, "id": agent_id},
                )
            except IntegrityError as error:
                raise ApiError(
                    409, "conflict", f"an agent named {body.name!r} already exists"
                ) from error

        # Keyed on `model_fields_set`, not `is not None`: an explicit `null`
        # clears the description, while omitting the key leaves it alone. The
        # `name` branch above cannot make that distinction and does not need to
        # (min_length=1 forbids clearing a name). Deliberately outside the
        # `_VERSION_FIELDS` check -- editing a description must not publish an
        # immutable version, because nothing at run time reads it.
        if "description" in body.model_fields_set:
            await conn.execute(
                text("UPDATE agents SET description = :d, updated_at = now() WHERE id = :id"),
                {"d": body.description, "id": agent_id},
            )

        if _VERSION_FIELDS & body.model_fields_set:
            fields = _merge_version(body, base)
            await _validate_attachments(conn, fields)
            await _check_builtin_setup(
                conn,
                deps.registry,
                ctx.workspace_id,
                fields,
                before=_builtin_entries(base.builtin_tools),
            )
            version_id = await _insert_version(
                conn,
                workspace_id=ctx.workspace_id,
                agent_id=agent_id,
                version=await next_version(conn, "agents", agent_id),
                fields=fields,
            )
            await _audit_tool_autonomy_changes(
                conn,
                ctx,
                agent_id=agent_id,
                previous=_tool_flag_map(base.tool_ids, base.tool_allow_autonomous),
                current=fields.tool_allow_autonomous,
            )
            await conn.execute(
                text(
                    "UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"
                ),
                {"vid": version_id, "id": agent_id},
            )
        return await _load(conn, agent_id)


def _merge_version(body: AgentUpdate, base: object) -> _VersionFields:
    """Overlay the request's version-bearing fields onto the current active
    version; omitted fields copy forward from `base`."""
    fields_set = body.model_fields_set

    def scalar(field: str, current: str | None) -> str | None:
        if field not in fields_set:
            return current
        return getattr(body, field) or None  # "" / None => detach

    def lst(field: str, current: object) -> list[str]:
        if field not in fields_set:
            return _ids(current)
        return [str(item) for item in (getattr(body, field) or [])]

    instructions = (
        body.instructions
        if "instructions" in fields_set and body.instructions is not None
        else str(base.instructions or _DEFAULT_INSTRUCTIONS)  # type: ignore[attr-defined]
    )
    allow_general = (
        body.allow_general_subagents
        if "allow_general_subagents" in fields_set and body.allow_general_subagents is not None
        else bool(base.allow_general_subagents)  # type: ignore[attr-defined]
    )
    memory_mode = (
        body.memory_mode
        if "memory_mode" in fields_set and body.memory_mode is not None
        else str(base.memory_mode or _DEFAULT_MEMORY_MODE)  # type: ignore[attr-defined]
    )
    tool_ids = lst("tool_ids", base.tool_ids)  # type: ignore[attr-defined]
    # `tool_options` sent (even `{}`/`null`) is the form's full current state
    # and replaces the flags outright, same as `tool_ids` itself; omitted
    # copies each continuing tool's flag forward from the base version — a
    # legacy client that only knows `tool_ids` never grants autonomy by
    # accident, and a newly attached tool defaults to False either way.
    tool_allow_autonomous = (
        _tool_options_map(tool_ids, body.tool_options)
        if "tool_options" in fields_set
        else {
            tid: True
            for tid in tool_ids
            if _tool_flag_map(base.tool_ids, base.tool_allow_autonomous).get(tid)  # type: ignore[attr-defined]
        }
    )
    return _VersionFields(
        instructions=instructions,
        model_profile_id=scalar(
            "model_profile_id",
            str(base.model_profile_id) if base.model_profile_id else None,  # type: ignore[attr-defined]
        ),
        persona_id=scalar(
            "persona_id",
            str(base.persona_id) if base.persona_id else None,  # type: ignore[attr-defined]
        ),
        policy_ids=lst("policy_ids", base.policy_ids),  # type: ignore[attr-defined]
        allow_general_subagents=allow_general,
        memory_mode=memory_mode,
        model_tier=scalar(
            "model_tier",
            str(base.model_tier) if base.model_tier else None,  # type: ignore[attr-defined]
        ),
        skill_version_ids=lst("skill_version_ids", base.skill_version_ids),  # type: ignore[attr-defined]
        tool_ids=tool_ids,
        tool_allow_autonomous=tool_allow_autonomous,
        knowledge_base_ids=lst("knowledge_base_ids", base.knowledge_base_ids),  # type: ignore[attr-defined]
        builtin_tools=_builtin_entries(
            body.builtin_tools if "builtin_tools" in fields_set else base.builtin_tools  # type: ignore[attr-defined]
        ),
    )


def _version_ids(base: object) -> "AgentVersionIds":
    """An `_AGENT_SELECT` row's version, as the fields a crew record can change."""
    from tamtree_ai.crew.agent_overrides import AgentVersionIds

    return AgentVersionIds(
        instructions=str(base.instructions or ""),  # type: ignore[attr-defined]
        model_profile=str(base.model_profile_id) if base.model_profile_id else None,  # type: ignore[attr-defined]
        model_tier=str(base.model_tier) if base.model_tier else None,  # type: ignore[attr-defined]
        persona_id=str(base.persona_id) if base.persona_id else None,  # type: ignore[attr-defined]
        policy_ids=tuple(_ids(base.policy_ids)),  # type: ignore[attr-defined]
        skill_version_ids=tuple(_ids(base.skill_version_ids)),  # type: ignore[attr-defined]
        tool_ids=tuple(_ids(base.tool_ids)),  # type: ignore[attr-defined]
        tool_allow_autonomous=frozenset(
            _tool_flag_map(base.tool_ids, base.tool_allow_autonomous)  # type: ignore[attr-defined]
        ),
        builtin_tools=tuple(
            entry.model_dump()
            for entry in _builtin_entries(base.builtin_tools)  # type: ignore[attr-defined]
        ),
    )


@agents_router.post("/{agent_id}/derive", status_code=201)
async def derive_agent(
    agent_id: str, body: AgentDerive, ctx: WorkspaceDep, deps: DepsDep
) -> AgentOut:
    """Save as new agent: a new agent whose first version is this agent's
    **active** version with a crew's override record applied, by the rules the
    harness runs the crew with (`merge_override_ids`). Memory, sub-agents and
    knowledge come from the base as they are; a crew record can't change them.

    The new agent keeps no link to its base: later changes to the base don't
    reach it. A 422 means the record holds inline content an agent version
    has no field for (`OverrideNotSavable`), or names a model profile this
    workspace doesn't have."""
    from tamtree_ai.crew.agent_overrides import OverrideNotSavable, merge_override_ids

    async with _tx(deps, ctx.workspace_id) as conn:
        base = (
            await conn.execute(text(f"{_AGENT_SELECT} WHERE a.id = :id"), {"id": agent_id})
        ).first()
        if base is None:
            raise ApiError(404, "not_found", f"agent {agent_id} not found")

        # The record names a profile by *name* (what the harness reads); the
        # version stores its id.
        record = dict(body.overrides)
        if record.get("model_profile"):
            profile_id = (
                await conn.execute(
                    text("SELECT id FROM model_profiles WHERE workspace_id = :ws AND name = :name"),
                    {"ws": ctx.workspace_id, "name": str(record["model_profile"])},
                )
            ).scalar()
            if profile_id is None:
                raise ApiError(
                    422,
                    "validation_error",
                    f"no model profile named {record['model_profile']!r} in this workspace",
                )
            record["model_profile"] = str(profile_id)
        try:
            merged = merge_override_ids(_version_ids(base), record)
        except OverrideNotSavable as error:
            raise ApiError(
                422, "validation_error", f"these changes can't be saved as an agent: {error}"
            ) from error

        fields = _VersionFields(
            instructions=merged.instructions,
            model_profile_id=merged.model_profile,
            persona_id=merged.persona_id,
            policy_ids=list(merged.policy_ids),
            allow_general_subagents=bool(base.allow_general_subagents),
            memory_mode=str(base.memory_mode or _DEFAULT_MEMORY_MODE),
            model_tier=merged.model_tier,
            skill_version_ids=list(merged.skill_version_ids),
            tool_ids=list(merged.tool_ids),
            tool_allow_autonomous={tid: True for tid in merged.tool_allow_autonomous},
            knowledge_base_ids=_ids(base.knowledge_base_ids),
            builtin_tools=_builtin_entries(list(merged.builtin_tools)),
        )
        await _validate_attachments(conn, fields)
        await _check_builtin_setup(conn, deps.registry, ctx.workspace_id, fields)

        new_id = str(uuid7())
        try:
            await conn.execute(
                text(
                    "INSERT INTO agents (id, workspace_id, name, description)"
                    " VALUES (:id, :ws, :name, :description)"
                ),
                {
                    "id": new_id,
                    "ws": ctx.workspace_id,
                    "name": body.name,
                    "description": base.description,
                },
            )
        except IntegrityError as error:
            raise ApiError(
                409, "conflict", f"an agent named {body.name!r} already exists"
            ) from error
        version_id = await _insert_version(
            conn, workspace_id=ctx.workspace_id, agent_id=new_id, version=1, fields=fields
        )
        await _audit_tool_autonomy_changes(
            conn, ctx, agent_id=new_id, previous={}, current=fields.tool_allow_autonomous
        )
        await record_audit(
            conn,
            ctx,
            action="agent.derive",
            target_type="agent",
            target_id=new_id,
            metadata={"base_agent_id": agent_id, "base_version": int(base.version or 0)},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid, updated_at = now() WHERE id = :id"),
            {"vid": version_id, "id": new_id},
        )
        return await _load(conn, new_id)


#: How many referencing workflows the delete refusal names before "and N more".
_DELETE_NAMES_SHOWN = 3


@agents_router.delete("/{agent_id}", status_code=204, response_class=Response)
async def delete_agent(agent_id: str, ctx: WorkspaceDep, deps: DepsDep) -> Response:
    """409 while any workflow's active version or draft names the agent, as a
    crew lead, a member or an Agent step: deleting it would fail those runs
    (`resource.agent_unresolvable`) or block the next publish. The message
    names the workflows so the person can repoint them first."""
    async with _tx(deps, ctx.workspace_id) as conn:
        names = [
            str(row.name)
            for row in (
                await conn.execute(
                    text(_REFERENCING_FLOW_NAMES), {"ws": ctx.workspace_id, "agent_id": agent_id}
                )
            ).all()
        ]
        if names:
            shown = ", ".join(repr(name) for name in names[:_DELETE_NAMES_SHOWN])
            more = len(names) - _DELETE_NAMES_SHOWN
            listed = f"{shown} and {more} more" if more > 0 else shown
            raise ApiError(
                409,
                "conflict",
                f"this agent is used by {listed}. Pick another agent there, then delete it.",
            )
        result = await conn.execute(
            text("DELETE FROM agents WHERE id = :id RETURNING id"), {"id": agent_id}
        )
        if result.first() is None:
            raise ApiError(404, "not_found", f"agent {agent_id} not found")
    return Response(status_code=204)
