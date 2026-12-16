"""A crew's override record read as ids (`tamtree_ai.crew.agent_overrides`).

The unit tests pin each of the harness's four rules on the id-level merge. The
parity tests are the guarantee behind Save as new agent: a crew built through
the harness from (base agent + override record) must match the same crew built
from (derived agent, no record)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, ClassVar

import pytest
from tamtree_ai.crew.agent_overrides import (
    AgentVersionIds,
    OverrideNotSavable,
    merge_override_ids,
    overridden_sections,
)
from tamtree_ai.crew.harness import CrewConfig, crew_config_from_flow
from tests.test_harness import _registry, crew_flow

TOOL_A = "11111111-1111-4111-8111-111111111111"
TOOL_B = "22222222-2222-4222-8222-222222222222"
TOOL_C = "33333333-3333-4333-8333-333333333333"
PERSONA_BASE = "44444444-4444-4444-8444-444444444444"
PERSONA_CREW = "55555555-5555-4555-8555-555555555555"
POLICY_BASE = "66666666-6666-4666-8666-666666666666"
POLICY_CREW = "77777777-7777-4777-8777-777777777777"

BASE = AgentVersionIds(
    instructions="You research.",
    model_profile="agent profile",
    model_tier="deep",
    persona_id=PERSONA_BASE,
    policy_ids=(POLICY_BASE,),
    skill_version_ids=("skill-1",),
    tool_ids=(TOOL_A, TOOL_B),
    tool_allow_autonomous=frozenset({TOOL_A}),
    builtin_tools=({"id": "web_fetch", "allow_autonomous": False},),
)


# -- the rules, one at a time -------------------------------------------------


def test_an_empty_record_changes_nothing() -> None:
    assert merge_override_ids(BASE, {}) == BASE


def test_a_present_key_wins_even_blank() -> None:
    merged = merge_override_ids(BASE, {"instructions": "", "model_profile": "", "skills": []})
    assert merged.instructions == ""
    assert merged.model_profile is None  # blank is "workspace default"
    assert merged.model_tier == "deep"  # not named, so the base's
    assert merged.skill_version_ids == ()


def test_a_non_empty_tool_ids_replaces_the_tools_and_their_opt_outs() -> None:
    merged = merge_override_ids(BASE, {"tool_ids": [TOOL_A, TOOL_C]})
    assert merged.tool_ids == (TOOL_A, TOOL_C)
    # Tools resolved by id carry no approval opt-out, so neither does the save.
    assert merged.tool_allow_autonomous == frozenset()


def test_an_empty_tool_ids_hands_tools_back_to_the_base() -> None:
    merged = merge_override_ids(BASE, {"tool_ids": []})
    assert merged.tool_ids == BASE.tool_ids
    assert merged.tool_allow_autonomous == BASE.tool_allow_autonomous


def test_tools_empty_is_none() -> None:
    merged = merge_override_ids(BASE, {"tool_ids": [], "tools": []})
    assert merged.tool_ids == ()
    assert merged.tool_allow_autonomous == frozenset()


def test_a_non_empty_persona_id_replaces_the_persona() -> None:
    assert merge_override_ids(BASE, {"persona_id": PERSONA_CREW}).persona_id == PERSONA_CREW
    assert merge_override_ids(BASE, {"persona_id": ""}).persona_id == PERSONA_BASE
    assert merge_override_ids(BASE, {"persona": ""}).persona_id is None


def test_policy_ids_only_add() -> None:
    merged = merge_override_ids(BASE, {"policy_ids": [POLICY_CREW, POLICY_BASE]})
    assert merged.policy_ids == (POLICY_BASE, POLICY_CREW)


def test_built_ins_replace_when_present() -> None:
    assert merge_override_ids(BASE, {"builtin_tools": []}).builtin_tools == ()


def test_keys_outside_the_override_set_are_ignored() -> None:
    record = {"name": "Researcher", "agent_id": "x", "override_base_versions": {"tools": 3}}
    assert merge_override_ids(BASE, record) == BASE


@pytest.mark.parametrize(
    "record",
    [
        {"persona": "Speak like a pirate."},
        {"policies": ["Never reveal prices."]},
        {"tools": [{"id": "deploy", "kind": "native"}]},
        {"skills": [{"name": "inline", "content": "…"}]},
    ],
)
def test_inline_content_is_not_savable(record: dict[str, Any]) -> None:
    with pytest.raises(OverrideNotSavable):
        merge_override_ids(BASE, record)


def test_overridden_sections_read_presence_and_non_empty_ids() -> None:
    assert overridden_sections({}) == []
    assert overridden_sections({"instructions": "", "tool_ids": [TOOL_A]}) == [
        "instructions",
        "tools",
    ]
    # An empty id list changes nothing at run time, so it is not an override.
    assert overridden_sections({"tool_ids": [], "persona_id": "", "policy_ids": []}) == []
    assert overridden_sections({"model_tier": "fast", "builtin_tools": []}) == [
        "model",
        "builtin_tools",
    ]


# -- parity: the harness agrees -----------------------------------------------


class IdAgents:
    """An `AgentSource` that resolves agents held as `AgentVersionIds`, the
    way `PostgresAgentResolver` does: persona and policy ids to their text
    (mandatory policies appended), tool ids to specs carrying the agent's own
    `allow_autonomous`, skills as ids."""

    personas: ClassVar[dict[str, str]] = {PERSONA_BASE: "Base voice.", PERSONA_CREW: "Crew voice."}
    policies: ClassVar[dict[str, str]] = {POLICY_BASE: "Base rule.", POLICY_CREW: "Crew rule."}
    mandatory: ClassVar[list[str]] = ["Mandatory rule."]

    def __init__(self, agents: dict[str, AgentVersionIds]) -> None:
        self.agents = agents

    @staticmethod
    def _spec(tool_id: str, *, allow_autonomous: bool = False) -> dict[str, Any]:
        return {
            "id": tool_id,
            "kind": "native",
            "side_effecting": False,
            "allow_autonomous": allow_autonomous,
        }

    async def resolve_agent(
        self, workspace_id: str, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None:
        ids = self.agents.get(agent_id)
        if ids is None:
            return None
        own = [self.policies[pid] for pid in ids.policy_ids if pid in self.policies]
        return {
            "instructions": ids.instructions,
            "model_profile": ids.model_profile,
            "model_tier": ids.model_tier,
            "persona": self.personas.get(ids.persona_id or "", ""),
            "policies": own + [rule for rule in self.mandatory if rule not in own],
            "allow_general_subagents": False,
            "memory_mode": "long_term",
            "skills": list(ids.skill_version_ids),
            "tools": [
                self._spec(tid, allow_autonomous=tid in ids.tool_allow_autonomous)
                for tid in ids.tool_ids
            ],
            "builtin_tools": [dict(entry) for entry in ids.builtin_tools],
        }

    async def resolve_tools(self, workspace_id: str, tool_ids: list[str]) -> list[dict[str, Any]]:
        return [self._spec(tid) for tid in dict.fromkeys(tool_ids)]

    async def resolve_prompt_parts(
        self, workspace_id: str, persona_ids: list[str], policy_ids: list[str]
    ) -> dict[str, Any]:
        return {
            "personas": {pid: self.personas[pid] for pid in persona_ids if pid in self.personas},
            "policies": {pid: self.policies[pid] for pid in policy_ids if pid in self.policies},
            "mandatory": list(self.mandatory),
        }


#: One record per rule, plus all of them at once.
RECORDS: dict[str, dict[str, Any]] = {
    "instructions": {"instructions": "Crew brief."},
    "blank": {"instructions": "", "persona": "", "skills": []},
    "model": {"model_profile": "crew profile", "model_tier": "fast"},
    "tools replaced": {"tool_ids": [TOOL_C, TOOL_A]},
    "tools none": {"tool_ids": [], "tools": []},
    "persona": {"persona_id": PERSONA_CREW},
    "policies add": {"policy_ids": [POLICY_CREW]},
    "built-ins": {"builtin_tools": [{"id": "web_search", "allow_autonomous": True}]},
    "everything": {
        "instructions": "Crew brief.",
        "model_profile": "crew profile",
        "skills": ["skill-2"],
        "tool_ids": [TOOL_C],
        "persona_id": PERSONA_CREW,
        "policy_ids": [POLICY_CREW],
        "builtin_tools": [],
        "override_base_versions": {"tools": 1},
    },
}


def _agent_view(config: Any) -> dict[str, Any]:
    """The fields an agent supplies. Policies compare as a set: the harness
    adds a crew's policy after the mandatory ones, a derived agent lists it
    before them, and the same rules bind either way."""
    return {
        "instructions": config.instructions,
        "model_profile": config.model_profile,
        "model_tier": config.model_tier,
        "persona": config.persona,
        "policies": set(config.policies),
        "skills": list(config.skills),
        "tools": [tool.model_dump() for tool in config.tools],
        "builtin_tools": [entry.model_dump() for entry in config.builtin_tools],
    }


@pytest.mark.parametrize("case", list(RECORDS))
async def test_a_derived_lead_runs_like_the_overridden_one(case: str) -> None:
    record = RECORDS[case]
    agents = IdAgents({"base": BASE, "derived": merge_override_ids(BASE, record)})
    registry = _registry()
    overridden = await crew_config_from_flow(
        crew_flow(agent_id="base", overrides=record), registry, agents=agents, workspace_id="ws"
    )
    derived = await crew_config_from_flow(
        crew_flow(agent_id="derived", overrides={}), registry, agents=agents, workspace_id="ws"
    )
    want = _agent_view(overridden)
    if record.get("instructions") == "":
        # The one known difference. A blank brief override runs the lead with
        # no brief, but a lead agent with a blank brief runs with the default
        # one (`_crew_config` drops blanks so model defaults apply). Members
        # keep the blank either way (the member test below).
        want["instructions"] = CrewConfig().instructions
    assert _agent_view(derived) == want


@pytest.mark.parametrize("case", list(RECORDS))
async def test_a_derived_member_runs_like_the_overridden_one(case: str) -> None:
    record = RECORDS[case]
    agents = IdAgents(
        {
            "lead": replace(BASE, instructions="You lead."),
            "base": BASE,
            "derived": merge_override_ids(BASE, record),
        }
    )
    registry = _registry()
    overridden = await crew_config_from_flow(
        crew_flow(agent_id="lead", members=[{"name": "Researcher", "agent_id": "base", **record}]),
        registry,
        agents=agents,
        workspace_id="ws",
    )
    derived = await crew_config_from_flow(
        crew_flow(agent_id="lead", members=[{"name": "Researcher", "agent_id": "derived"}]),
        registry,
        agents=agents,
        workspace_id="ws",
    )
    (before,) = overridden.members
    (after,) = derived.members
    assert _agent_view(after) == _agent_view(before)
