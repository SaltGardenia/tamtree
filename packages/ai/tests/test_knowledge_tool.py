"""Knowledge indexing 1.8: a crew's overrides never take an agent's knowledge away.

The resolver bakes the `knowledge_search` tool into an agent's `tools` and its
citation line into `instructions`. An override of either (`tools: []`, a
`tool_ids` list, new `instructions`) used to drop them silently, and so did a
member's own tools or brief over an agent it was based on. The harness now puts
both back after every override, once."""

from __future__ import annotations

from typing import Any

from tamtree_ai.harness import CrewConfig, MemberConfig, crew_config_from_flow
from tamtree_ai.knowledge_tool import (
    KNOWLEDGE_TOOL_ID,
    knowledge_addendum,
    with_knowledge,
)
from tests.test_harness import _registry, crew_flow

BASES = [
    {"id": "kb-1", "name": "Support docs", "description": "Refunds."},
    {"id": "kb-2", "name": "Product specs", "description": ""},
]
LINE = knowledge_addendum(BASES)


class KnowledgeAgents:
    """An `AgentSource` whose `knowledgeable` agent has two bases attached,
    resolved the way `PostgresAgentResolver` resolves one: tool and line baked
    in, and the bases alongside."""

    @staticmethod
    def _spec(tool_id: str) -> dict[str, Any]:
        return {"id": tool_id, "kind": "native", "side_effecting": False}

    async def resolve_agent(
        self, workspace_id: str, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None:
        bases = BASES if agent_id == "knowledgeable" else []
        tools, instructions = with_knowledge([self._spec("lookup")], "Answer briefly.", bases)
        return {
            "instructions": instructions,
            "tools": tools,
            "knowledge_bases": [dict(base) for base in bases],
        }

    async def resolve_tools(self, workspace_id: str, tool_ids: list[str]) -> list[dict[str, Any]]:
        return [self._spec(tid) for tid in dict.fromkeys(tool_ids)]

    async def resolve_prompt_parts(
        self, workspace_id: str, persona_ids: list[str], policy_ids: list[str]
    ) -> dict[str, Any]:
        return {"personas": {}, "policies": {}, "mandatory": []}


async def _build(**params: Any) -> CrewConfig:
    return await crew_config_from_flow(
        crew_flow(**params), _registry(), agents=KnowledgeAgents(), workspace_id="ws"
    )


def _searches_its_knowledge(target: Any) -> None:
    """Exactly one knowledge tool, allowed exactly the agent's bases, and the
    citation line exactly once."""
    found = [spec for spec in target.tools if spec.id == KNOWLEDGE_TOOL_ID]
    assert len(found) == 1
    assert found[0].config["kb_ids"] == ["kb-1", "kb-2"]
    assert target.instructions.count(LINE) == 1


async def test_an_agent_with_knowledge_keeps_one_tool_and_one_line() -> None:
    config = await _build(agent_id="knowledgeable")
    _searches_its_knowledge(config)
    assert [spec.id for spec in config.tools] == ["lookup", KNOWLEDGE_TOOL_ID]


async def test_an_empty_tools_override_keeps_the_knowledge() -> None:
    config = await _build(agent_id="knowledgeable", overrides={"tools": []})
    _searches_its_knowledge(config)
    assert [spec.id for spec in config.tools] == [KNOWLEDGE_TOOL_ID]


async def test_a_tool_ids_override_keeps_the_knowledge() -> None:
    config = await _build(agent_id="knowledgeable", overrides={"tool_ids": ["other"]})
    _searches_its_knowledge(config)
    assert [spec.id for spec in config.tools] == ["other", KNOWLEDGE_TOOL_ID]


async def test_an_instructions_override_keeps_the_citation_line() -> None:
    config = await _build(agent_id="knowledgeable", overrides={"instructions": "Crew brief."})
    _searches_its_knowledge(config)
    assert config.instructions.startswith("Crew brief.")


async def test_a_member_based_on_a_knowledgeable_agent_searches_it() -> None:
    config = await _build(
        agent_id="plain",
        members=[
            {
                "name": "Researcher",
                "agent_id": "knowledgeable",
                "instructions": "Dig deep.",
                "tool_ids": ["other"],
            }
        ],
    )
    (member,) = config.members
    _searches_its_knowledge(member)
    assert member.instructions.startswith("Dig deep.")
    # The lead's agent has none, and gains none from its member.
    assert all(spec.id != KNOWLEDGE_TOOL_ID for spec in config.tools)
    assert LINE not in config.instructions


async def test_knowledge_never_comes_from_the_flow_json() -> None:
    """Only an agent attaches knowledge. A member spelled out inline, or an
    inline lead, gets none, whatever its params say."""
    config = await crew_config_from_flow(
        crew_flow(
            instructions="Inline lead.",
            knowledge_bases=BASES,
            members=[{"name": "Inline", "knowledge_bases": BASES}],
        ),
        _registry(),
    )
    assert config.knowledge_bases == []
    targets: list[CrewConfig | MemberConfig] = [config, *config.members]
    for target in targets:
        assert all(spec.id != KNOWLEDGE_TOOL_ID for spec in target.tools)
        assert LINE not in target.instructions


async def test_a_member_cannot_override_its_agents_bases() -> None:
    config = await _build(
        agent_id="plain",
        members=[
            {
                "name": "Researcher",
                "agent_id": "knowledgeable",
                "knowledge_bases": [{"id": "kb-9", "name": "Elsewhere", "description": ""}],
            }
        ],
    )
    (member,) = config.members
    _searches_its_knowledge(member)


def test_with_knowledge_is_idempotent_and_inert_without_bases() -> None:
    tools, instructions = with_knowledge([{"id": "lookup"}], "Brief.", BASES)
    again = with_knowledge(tools, instructions, BASES)
    assert again == (tools, instructions)
    assert with_knowledge([{"id": "lookup"}], "Brief.", []) == ([{"id": "lookup"}], "Brief.")


def test_the_line_says_what_each_base_holds() -> None:
    """5.8: choosing between two bases needs what is in them, not only names."""
    assert "Support docs (kb-1) — Refunds." in LINE
    assert "Product specs (kb-2)," not in LINE or "Product specs (kb-2)." in LINE
    assert "Product specs (kb-2) —" not in LINE


def test_the_tool_asks_for_the_agents_model_to_pack_for() -> None:
    from tamtree_ai.knowledge_tool import knowledge_tool_spec

    assert knowledge_tool_spec(BASES)["config"]["pass_budget_profile"] is True
