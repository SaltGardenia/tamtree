"""A crew's config: the lead and its members, read from the flow's
`ai_root` node and the agents it names.
"""

import logging
from typing import Any

from pydantic import BaseModel, Field
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.errors import unresolvable_agent
from tamtree_plugin_sdk.tools import ToolSpec

from tamtree_ai.crew.prompt import ContextBudgeter
from tamtree_ai.crew.seams import AgentSource
from tamtree_ai.tools.builtin import (
    BuiltinToolEntry,
)
from tamtree_ai.tools.code_run import (
    CODE_RUN,
)

_log = logging.getLogger(__name__)


_AI_ROOT_KIND = "ai_root"


class MemberConfig(BaseModel):
    """One named crew member -> one named subagent."""

    name: str
    description: str = ""
    instructions: str = ""
    model_profile: str | None = None
    model_tier: str | None = None  # Route this member's model (cascade)
    #  slice 1: a member is a full configured subagent, not a model-only
    # persona — same `tools`/`skills` types the lead's `CrewConfig` carries.
    # Materialized through the identical `ToolRuntime`/`SkillStore` seams; a
    # member's side-effecting tool parks on approval on an untrusted channel
    # exactly like the lead's. Members stay depth-1 (no subagent
    # middleware) so they cannot re-delegate.
    #
    # CW-MC 1.2: `tool_ids` is the catalog-authoritative path (what the UI
    # authors). When present it WINS — the ids are resolved to `ToolSpec`s from
    # the live catalog at build (`crew_config_from_flow`), and any legacy
    # `tools` dicts on the same member are ignored. Members with only `tools`
    # dicts (pre-CW-MC flows) keep working unchanged. `skills` already matches
    # the agent shape (skill_version_id list) — no id/spec split needed.
    tool_ids: list[str] = Field(default_factory=list)
    tools: list[ToolSpec] = Field(default_factory=list)
    # Switched-on first-party built-ins (`web_fetch`, …), bound as native
    # specs at graph build beside `tools` (`with_builtin_tools`).
    builtin_tools: list[BuiltinToolEntry] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    # CW-MC 2.2: a member may *reference* a published workspace agent instead of
    # spelling itself out — build "Billing Specialist" once, drop it into any
    # crew. The agent's active version supplies every field below that this
    # member does not set itself; `name`/`description` always come from the
    # member entry, because the lead addresses members by member name.
    # Members stay depth-1: a referenced agent's
    # `allow_general_subagents` and `memory_mode` are deliberately IGNORED — a
    # member cannot re-delegate or own a memory identity.
    agent_id: str | None = None
    # Set by Publish — the version of `agent_id` this published flow runs.
    # A draft has none and follows the agent's active version.
    agent_version_id: str | None = None
    # CW-MC 2.3: prompt-assembly slots ①② for members, authored as ids and
    # resolved to content at build (the `tool_ids` pattern). `persona`/`policies`
    # hold the resolved content and may also be set directly (inline/test path).
    persona_id: str | None = None
    policy_ids: list[str] = Field(default_factory=list)
    persona: str = ""
    policies: list[str] = Field(default_factory=list)


class CrewConfig(BaseModel):
    """Harness-shaped crew config from the Agent root node's params (the
    loop-control knobs stay engine-side in `CrewSpec`)."""

    instructions: str = "You are the lead agent of this crew."
    model_profile: str | None = None  # None = workspace default
    # `fast|balanced|deep` routes the lead through the workspace routing
    # rule (cascade); None = no routing. An explicit `model_profile` wins.
    model_tier: str | None = None
    members: list[MemberConfig] = Field(default_factory=list)
    # Ad-hoc general-purpose subagents are off by default.
    allow_general_subagents: bool = False
    tools: list[ToolSpec] = Field(default_factory=list)
    # The lead's switched-on built-ins; see `MemberConfig.builtin_tools`.
    builtin_tools: list[BuiltinToolEntry] = Field(default_factory=list)
    # Prompt assembly slots ①② (full DB attach lands with agents tables).
    persona: str = ""
    policies: list[str] = Field(default_factory=list)
    # Slot ④: pinned `skill_version_id`s in attachment order, resolved
    # through the `SkillStore` seam at graph build.
    skills: list[str] = Field(default_factory=list)
    # Gates slot-⑤ recall and post-conversation extraction (slot ⑤/⑦
    # gate) — long-term memory is on for "summary"/"long_term" only.
    memory_mode: str = "long_term"
    context_budgeter: ContextBudgeter | None = None
    # The Agent root's `output_schema` — the lead answers with an object
    # of this shape (`structured_answer`). A Crew step's own schema wins.
    output_schema: dict[str, Any] | str | None = None


async def crew_config_from_flow(
    definition: FlowDefinition,
    registry: PluginRegistry,
    *,
    agents: "AgentSource | None" = None,
    workspace_id: str | None = None,
) -> CrewConfig:
    """The crew's Agent root node (manifest kind `ai_root`) supplies the harness
    config — same discovery rule as the engine's `load_crew`. When the node sets
    `agent_id`, the config is loaded from that standalone agent through the
    `AgentSource` seam (P-AGENTS); `members` still comes from the node, because
    crew composition is per-flow (decision 1). Otherwise the node's own params
    carry the config (legacy inline path)."""
    manifests = {name: impl.manifest for name, impl in registry.nodes().items()}
    for node in definition.nodes:
        manifest = manifests.get(node.type)
        if manifest is None or manifest.kind != _AI_ROOT_KIND:
            continue
        agent_id = node.params.get("agent_id")
        if agent_id:
            if agents is None or workspace_id is None:
                raise ValueError("crew references an agent but no AgentSource is wired")
            resolved = await agents.resolve_agent(
                workspace_id, str(agent_id), version_id=_pin(node.params)
            )
            if resolved is None:
                raise unresolvable_agent(str(agent_id), node_id=node.id)
            data = dict(resolved)
            data["members"] = node.params.get("members", [])  # per-flow (decision 1)
            # The answer's shape is the flow's, like its members.
            data["output_schema"] = node.params.get("output_schema")
            config = _crew_config(data)
        else:
            config = _crew_config(node.params)
        # The lead's own changes go first, because every member's
        # policies are merged with the lead's below.
        await _apply_lead_overrides(
            config, node.params.get("overrides"), agents=agents, workspace_id=workspace_id
        )
        # Order matters: a referenced agent supplies a member's baseline first,
        # then the member's own `tool_ids` are resolved over it, then prompt
        # slots are composed from whatever survived.
        await _resolve_member_agents(config, agents=agents, workspace_id=workspace_id)
        await _resolve_member_tool_ids(config, agents=agents, workspace_id=workspace_id)
        await _resolve_member_prompt_parts(config, agents=agents, workspace_id=workspace_id)
        return config
    raise ValueError("crew flow has no Agent root node")


# Fields a referenced agent supplies to a member that did not set them itself.
# `name`/`description` are excluded on purpose (the lead addresses members by
# member name), as are `allow_general_subagents`/`memory_mode` — members are
# depth-1 and own no memory identity.
_AGENT_INHERITED_FIELDS = (
    "instructions",
    "model_profile",
    "model_tier",
    "persona",
    "policies",
    "skills",
    "tools",
    "builtin_tools",
)


def _pin(params: dict[str, Any]) -> str | None:
    """The `agent_version_id` Publish stamped beside an `agent_id`."""
    value = params.get("agent_version_id")
    return value if isinstance(value, str) and value else None


def _member_ref(member: MemberConfig) -> tuple[str, str | None]:
    return str(member.agent_id), member.agent_version_id or None


def _inherit_from(target: BaseModel, base: dict[str, Any], explicit: set[str]) -> None:
    """Copy each `_AGENT_INHERITED_FIELDS` value from `base` onto `target`
    unless `explicit` names it. Shared by members and the lead."""
    for field in _AGENT_INHERITED_FIELDS:
        if field in explicit or field not in base:
            continue
        value = base[field]
        if field == "tools":
            value = [ToolSpec.model_validate(spec) for spec in value]
        elif field == "builtin_tools":
            value = [BuiltinToolEntry.model_validate(entry) for entry in value]
        setattr(target, field, value)


async def _apply_lead_overrides(
    config: CrewConfig,
    raw: object,
    *,
    agents: "AgentSource | None",
    workspace_id: str | None,
) -> None:
    """The lead's `overrides` param — what this crew changes about its
    lead agent. Mutates in place.

    It is a member-shaped record read by the member's rules exactly, so one
    editor writes both:
    - each `_AGENT_INHERITED_FIELDS` key that is present wins, a blank included;
    - a non-empty `tool_ids` replaces the tools from the catalog
      (`tools: []` is "none");
    - a non-empty `persona_id` replaces the voice;
    - `policy_ids` only ever add to the agent's policies, never replace them
      (`POLICIES_ARE_ADDITIVE` in the editor).

    `policies` itself is never taken from here. `allow_general_subagents`,
    `memory_mode` and knowledge stay the agent's. One param rather than flat
    keys, because a flow from before the agent reference can still carry
    inline `instructions`/`tools` keys on this node that were never meant to
    apply beside an `agent_id`."""
    if not isinstance(raw, dict) or not raw:
        return
    own = MemberConfig.model_validate({**raw, "name": "lead"})
    explicit = own.model_fields_set - {"policies"}
    for field in _AGENT_INHERITED_FIELDS:
        if field in explicit:
            setattr(config, field, getattr(own, field))

    if not (own.tool_ids or own.persona_id or own.policy_ids):
        return
    if agents is None or workspace_id is None:
        raise ValueError("crew lead overrides reference ids but no AgentSource is wired")

    if own.tool_ids:
        resolved = await agents.resolve_tools(workspace_id, list(dict.fromkeys(own.tool_ids)))
        config.tools = _specs_in_order(own.tool_ids, resolved, who="crew lead")

    if own.persona_id or own.policy_ids:
        parts = await agents.resolve_prompt_parts(
            workspace_id,
            [str(own.persona_id)] if own.persona_id else [],
            list(dict.fromkeys(own.policy_ids)),
        )
        if own.persona_id:
            content = (parts.get("personas") or {}).get(str(own.persona_id))
            if content:
                config.persona = content
            else:
                _log.warning(
                    "crew lead references a persona that no longer exists (skipped): %s",
                    own.persona_id,
                )
        found = parts.get("policies") or {}
        added = [found[str(pid)] for pid in own.policy_ids if found.get(str(pid))]
        config.policies = _merge_policies(config.policies, added)


def _specs_in_order(
    tool_ids: list[str], resolved: list[dict[str, Any]], *, who: str
) -> list[ToolSpec]:
    """`tool_ids` as `ToolSpec`s in authoring order from a `resolve_tools`
    answer: case-insensitive match, one spec per tool, missing ids dropped
    with a warning naming `who`."""
    by_id = {spec["id"].casefold(): ToolSpec.model_validate(spec) for spec in resolved}
    specs: list[ToolSpec] = []
    missing: list[str] = []
    for tid in tool_ids:
        spec = by_id.get(str(tid).casefold())
        if spec is None:
            missing.append(tid)
        elif spec not in specs:  # a duplicated id binds the tool once
            specs.append(spec)
    if missing:
        _log.warning(
            "%s references tools not in the catalog (skipped): %s", who, ", ".join(missing)
        )
    return specs


async def _resolve_member_agents(
    config: CrewConfig, *, agents: "AgentSource | None", workspace_id: str | None
) -> None:
    """CW-MC 2.2: for each member carrying `agent_id`, load that agent's active
    version and use it as the member's baseline; fields the member set itself
    win, field by field. Mutates in place.

    Precedence is by *explicitly set* keys (`model_fields_set`), not truthiness:
    a member that deliberately blanks a field must not silently inherit the
    agent's value back. `name`/`description` always stay the member's.

    Versioning: this reads the **active** version, so a member's behavior
    changes when the referenced agent is published — never on a draft edit.

    Same failure style as the lead's `agent_id` path: an agent that is gone (or
    has no published version) is a hard error, because the author asked for
    specific behavior and silently running without it would be worse than
    stopping. Unlike a dangling tool id, there is no partial behavior to fall
    back to. It raises `resource.agent_unresolvable` rather than a bare
    `ValueError` — the boundary classified the latter `platform.unexpected` and
    handed the author "an internal error occurred, not caused by your workflow
    configuration" for a reference only they can fix."""
    needs = [member for member in config.members if member.agent_id]
    if not needs:
        return
    if agents is None or workspace_id is None:
        raise ValueError("crew member references an agent but no AgentSource is wired")

    # One resolve per distinct agent version, not per member: the same agent
    # dropped in twice is one lookup.
    wanted = list(dict.fromkeys(_member_ref(member) for member in needs))
    resolved: dict[tuple[str, str | None], dict[str, Any]] = {}
    for agent_id, version_id in wanted:
        found = await agents.resolve_agent(workspace_id, agent_id, version_id=version_id)
        if found is None:
            raise unresolvable_agent(agent_id)
        resolved[(agent_id, version_id)] = found

    for member in needs:
        _inherit_from(member, resolved[_member_ref(member)], member.model_fields_set)


async def _resolve_member_prompt_parts(
    config: CrewConfig, *, agents: "AgentSource | None", workspace_id: str | None
) -> None:
    """CW-MC 2.3: compose each member's prompt slots ①② — persona and policies.

    Two things happen here, and the second is a governance fix rather than a
    feature. Members author persona/policies by id, resolved to content through
    the seam. And **every member is bound by the crew's policies plus the
    workspace's mandatory policies**, which previously reached the lead
    only: a member's system prompt was its instructions and skills, nothing
    else. Since a member holds tools and can take side-effecting actions,
    delegating to one was a way around policy text that binds the lead — a
    bypass, not a gap in nicety. Confirmed empirically before the fix (a
    member's whole prompt was `"You look things up."` while the lead carried
    5.4kB of policy).

    Resulting policy order, de-duplicated by content: the crew's own policies,
    then the member's own additions, then any mandatory policy not already
    present. Persona is NOT inherited from the lead — a member having its own
    voice is the point of the facet; only its own `persona_id` applies.

    One batched seam call per crew, never per member (the 1.2 N+1 lesson)."""
    if not config.members:
        return
    persona_ids = [m.persona_id for m in config.members if m.persona_id]
    policy_ids = [pid for m in config.members for pid in m.policy_ids]
    if agents is None or workspace_id is None:
        # No seam wired (inline/test path): ids cannot be resolved, but the
        # crew's own policies must still bind every member — that part needs no
        # database. Mandatory policies are server-side and simply do not apply
        # in a context with no server.
        if config.policies:
            for member in config.members:
                member.policies = _merge_policies(config.policies, member.policies)
        return

    parts = await agents.resolve_prompt_parts(
        workspace_id, list(dict.fromkeys(persona_ids)), list(dict.fromkeys(policy_ids))
    )
    personas = parts.get("personas") or {}
    policies = parts.get("policies") or {}
    mandatory = [content for content in (parts.get("mandatory") or []) if content]

    for member in config.members:
        if member.persona_id:
            content = personas.get(str(member.persona_id))
            if content:
                member.persona = content
            else:
                _log.warning(
                    "crew member %r references a persona that no longer exists (skipped): %s",
                    member.name,
                    member.persona_id,
                )
        own: list[str] = []
        missing: list[str] = []
        for pid in member.policy_ids:
            content = policies.get(str(pid))
            if content:
                own.append(content)
            else:
                missing.append(str(pid))
        if missing:
            _log.warning(
                "crew member %r references policies not in the workspace (skipped): %s",
                member.name,
                ", ".join(missing),
            )
        member.policies = _merge_policies(config.policies, member.policies, own, mandatory)


def _merge_policies(*groups: list[str]) -> list[str]:
    """Concatenate policy bodies in the given group order, dropping blanks and
    repeats. De-duplication is by content: the same policy reached through the
    crew, the member and the mandatory set must appear once, or it is just
    prompt budget spent saying the same thing three times."""
    merged: list[str] = []
    for group in groups:
        for content in group:
            if content and content not in merged:
                merged.append(content)
    return merged


async def _resolve_member_tool_ids(
    config: CrewConfig, *, agents: "AgentSource | None", workspace_id: str | None
) -> None:
    """Drift fix: for each member carrying `tool_ids`, resolve
    them to `ToolSpec`s from the live catalog and REPLACE the member's `tools`.
    A member with only legacy `tools` dicts is left untouched. Ids with no
    catalog row are dropped with a recorded warning — a deleted tool must not
    crash a run (the editor lint is the authoring-time guard). Mutates in place.

    If any member needs id-resolution but no source is wired, fail with the
    same clear error the lead's `agent_id` path uses (a member with `tool_ids`
    can only reach here from the worker, where the resolver is wired).

    Every member's ids resolve in ONE seam call: this runs on every segment's
    graph build, so a per-member call would be an N+1 against the catalog."""
    needs = [member for member in config.members if member.tool_ids]
    if not needs:
        return
    if agents is None or workspace_id is None:
        raise ValueError("crew member references tools by id but no AgentSource is wired")

    wanted = list(dict.fromkeys(tid for member in needs for tid in member.tool_ids))
    resolved = await agents.resolve_tools(workspace_id, wanted)
    # Matched case-insensitively (`_specs_in_order`): the resolver canonicalizes
    # ids, so a member whose JSON stores the same id upper-cased must still
    # match its spec and must not be reported missing.
    for member in needs:
        member.tools = _specs_in_order(
            member.tool_ids, resolved, who=f"crew member {member.name!r}"
        )


def _without_always_gated(specs: list[ToolSpec], gate: object | None) -> list[ToolSpec]:
    """`specs` minus `code_run` when its own `always` gate is installed."""
    return specs if gate is None else [spec for spec in specs if spec.id != CODE_RUN]


def _crew_config(source: dict[str, Any]) -> CrewConfig:
    """Build a `CrewConfig` from a field source, dropping blanks so model
    defaults apply (shared by the agent-reference and inline paths)."""
    return CrewConfig.model_validate(
        {k: v for k, v in source.items() if k in CrewConfig.model_fields and v not in (None, "")}
    )
