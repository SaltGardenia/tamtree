"""P-AGENTS.4 PostgresAgentResolver: resolves a standalone agent's active
version into the CrewConfig-shaped dict the harness consumes — persona/policy
content joined through their active versions, skills/tools in attach order.
(SQL correctness; the agents-table worker grant is proven in test_agent_attach.)
"""

import json
import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_plugin_sdk.tools import ToolSpec
from tamtree_server.agentresolver import PostgresAgentResolver


async def _seed_workspace(engine: AsyncEngine) -> str:
    ws = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'agentres', :slug)"),
            {"id": ws, "slug": f"agentres-{ws[:8]}"},
        )
    return ws


async def _seed_versioned(
    engine: AsyncEngine,
    ws: str,
    table: str,
    content: str,
    *,
    name: str | None = None,
    enforcement: str | None = None,
) -> str:
    """Seed a persona/policy-style parent + active version; return parent id."""
    parent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    fk = "persona_id" if table == "personas" else "policy_id"
    versions = "persona_versions" if table == "personas" else "policy_versions"
    extra_col = ", enforcement" if enforcement else ""
    extra_val = ", :enforcement" if enforcement else ""
    params: dict[str, str] = {
        "id": parent_id,
        "ws": ws,
        "name": name or f"{table}-{parent_id[:8]}",
    }
    if enforcement:
        params["enforcement"] = enforcement
    async with engine.begin() as conn:
        await conn.execute(
            text(
                f"INSERT INTO {table} (id, workspace_id, name{extra_col})"
                f" VALUES (:id, :ws, :name{extra_val})"
            ),
            params,
        )
        await conn.execute(
            text(
                f"INSERT INTO {versions} (id, workspace_id, {fk}, version, content_md)"
                f" VALUES (:id, :ws, :pid, 1, :md)"
            ),
            {"id": version_id, "ws": ws, "pid": parent_id, "md": content},
        )
        await conn.execute(
            text(f"UPDATE {table} SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": parent_id},
        )
    return parent_id


async def _seed_skill(engine: AsyncEngine, ws: str) -> str:
    skill_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO skills (id, workspace_id, name) VALUES (:id, :ws, :n)"),
            {"id": skill_id, "ws": ws, "n": f"skill-{skill_id[:8]}"},
        )
        await conn.execute(
            text(
                "INSERT INTO skill_versions (id, workspace_id, skill_id, version, content_md,"
                " scan_status) VALUES (:id, :ws, :sid, 1, 'body', 'clean')"
            ),
            {"id": version_id, "ws": ws, "sid": skill_id},
        )
    return version_id


async def _seed_tool(
    engine: AsyncEngine,
    ws: str,
    *,
    side_effecting: bool = False,
    description: str = "",
    input_schema: dict[str, Any] | None = None,
) -> str:
    tool_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, kind, side_effecting, entrypoint,"
                " description, input_schema)"
                " VALUES (:id, :ws, :n, CAST('native' AS tool_kind), :se, 'do.thing',"
                " :desc, CAST(:schema AS jsonb))"
            ),
            {
                "id": tool_id,
                "ws": ws,
                "n": f"tool-{tool_id[:8]}",
                "se": side_effecting,
                "desc": description,
                "schema": json.dumps(input_schema or {}),
            },
        )
    return tool_id


async def _seed_agent(
    engine: AsyncEngine,
    ws: str,
    *,
    persona_id: str | None,
    policy_ids: list[str],
    skill_version_ids: list[str],
    tool_ids: list[str],
    allow_autonomous: dict[str, bool] | None = None,
) -> str:
    agent_id, version_id = str(uuid.uuid4()), str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Lead')"),
            {"id": agent_id, "ws": ws},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions,"
                " persona_id, policy_ids, allow_general_subagents)"
                " VALUES (:id, :ws, :aid, 1, 'Be helpful.', :pid, CAST(:pol AS uuid[]), true)"
            ),
            {"id": version_id, "ws": ws, "aid": agent_id, "pid": persona_id, "pol": policy_ids},
        )
        for order, sv in enumerate(skill_version_ids):
            await conn.execute(
                text(
                    "INSERT INTO agent_skills (id, workspace_id, agent_version_id,"
                    " skill_version_id, attach_order) VALUES (:id, :ws, :vid, :sv, :o)"
                ),
                {"id": str(uuid.uuid4()), "ws": ws, "vid": version_id, "sv": sv, "o": order},
            )
        for order, tid in enumerate(tool_ids):
            await conn.execute(
                text(
                    "INSERT INTO agent_tools (id, workspace_id, agent_version_id, tool_id,"
                    " attach_order, allow_autonomous) VALUES (:id, :ws, :vid, :tid, :o, :aa)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "ws": ws,
                    "vid": version_id,
                    "tid": tid,
                    "o": order,
                    "aa": (allow_autonomous or {}).get(tid, False),
                },
            )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


async def test_resolve_agent_full(admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    persona = await _seed_versioned(admin_engine, ws, "personas", "Warm and brief.")
    policy_a = await _seed_versioned(admin_engine, ws, "policies", "Policy A.")
    policy_b = await _seed_versioned(admin_engine, ws, "policies", "Policy B.")
    skill_1 = await _seed_skill(admin_engine, ws)
    skill_2 = await _seed_skill(admin_engine, ws)
    tool = await _seed_tool(admin_engine, ws)
    agent_id = await _seed_agent(
        admin_engine,
        ws,
        persona_id=persona,
        policy_ids=[policy_a, policy_b],
        skill_version_ids=[skill_1, skill_2],
        tool_ids=[tool],
    )

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)
    assert resolved is not None
    assert resolved["instructions"] == "Be helpful."
    assert resolved["model_profile"] is None  # none attached => workspace default
    assert resolved["persona"] == "Warm and brief."
    assert resolved["policies"] == ["Policy A.", "Policy B."]  # array order preserved
    assert resolved["allow_general_subagents"] is True
    assert resolved["memory_mode"] == "long_term"  # P6.5 column default
    assert resolved["skills"] == [skill_1, skill_2]  # attach order preserved
    assert resolved["tools"] == [
        {
            "id": tool,
            "kind": "native",
            "side_effecting": False,
            "allow_autonomous": False,
            "endpoint": None,
            "entrypoint": "do.thing",
            "mcp_server_id": None,
            # Contracts 1.33.0: projected even when empty, which is the case for
            # every `native` tool -- `advertised_input_schema` falls back.
            "description": "",
            "input_schema": {},
        }
    ]


async def test_resolve_agent_reads_allow_autonomous_from_attachment(
    admin_engine: AsyncEngine,
) -> None:
    """§3.1: the flag lives on the `agent_tools` attachment row, threaded
    through `_TOOLS_SQL` into `_tool_spec` -- only the opted-out tool carries
    it, not every tool on the agent."""
    ws = await _seed_workspace(admin_engine)
    granted, gated = await _seed_tool(admin_engine, ws), await _seed_tool(admin_engine, ws)
    agent_id = await _seed_agent(
        admin_engine,
        ws,
        persona_id=None,
        policy_ids=[],
        skill_version_ids=[],
        tool_ids=[granted, gated],
        allow_autonomous={granted: True},
    )

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)

    assert resolved is not None
    by_id = {spec["id"]: spec["allow_autonomous"] for spec in resolved["tools"]}
    assert by_id == {granted: True, gated: False}


async def test_mandatory_policies_auto_attach(admin_engine: AsyncEngine) -> None:
    """P7.2: every workspace mandatory policy lands in slot ① even when the
    agent version's policy_ids omits it — explicit first (array order), then
    unlisted mandatory by name, de-duped by policy id."""
    ws = await _seed_workspace(admin_engine)
    advisory = await _seed_versioned(admin_engine, ws, "policies", "Advisory, listed.")
    listed_mandatory = await _seed_versioned(
        admin_engine, ws, "policies", "Mandatory, listed.", enforcement="mandatory"
    )
    await _seed_versioned(
        admin_engine,
        ws,
        "policies",
        "Mandatory B, unlisted.",
        name="b-unlisted",
        enforcement="mandatory",
    )
    await _seed_versioned(
        admin_engine,
        ws,
        "policies",
        "Mandatory A, unlisted.",
        name="a-unlisted",
        enforcement="mandatory",
    )
    # Another workspace's mandatory policy must never attach here.
    other_ws = await _seed_workspace(admin_engine)
    await _seed_versioned(
        admin_engine, other_ws, "policies", "Other tenant.", enforcement="mandatory"
    )
    agent_id = await _seed_agent(
        admin_engine,
        ws,
        persona_id=None,
        policy_ids=[listed_mandatory, advisory],
        skill_version_ids=[],
        tool_ids=[],
    )

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)
    assert resolved is not None
    assert resolved["policies"] == [
        "Mandatory, listed.",  # explicit array order, not duplicated below
        "Advisory, listed.",
        "Mandatory A, unlisted.",  # unlisted mandatory, ordered by name
        "Mandatory B, unlisted.",
    ]


async def test_switched_off_policies_never_reach_the_prompt(admin_engine: AsyncEngine) -> None:
    """0084: a policy that is switched off stays attached and keeps its text,
    but resolves to nothing — whether it was listed explicitly or auto-attached
    because it is mandatory."""
    ws = await _seed_workspace(admin_engine)
    listed_off = await _seed_versioned(admin_engine, ws, "policies", "Listed but off.")
    listed_on = await _seed_versioned(admin_engine, ws, "policies", "Listed and on.")
    mandatory_off = await _seed_versioned(
        admin_engine, ws, "policies", "Mandatory but off.", enforcement="mandatory"
    )
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE policies SET enabled = false WHERE id = ANY(CAST(:ids AS uuid[]))"),
            {"ids": [listed_off, mandatory_off]},
        )
    agent_id = await _seed_agent(
        admin_engine,
        ws,
        persona_id=None,
        policy_ids=[listed_off, listed_on],
        skill_version_ids=[],
        tool_ids=[],
    )

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)
    assert resolved is not None
    assert resolved["policies"] == ["Listed and on."]

    # The member path (slot ①) agrees: neither the explicit id nor the
    # mandatory auto-attach brings a switched-off rule back.
    parts = await PostgresAgentResolver(admin_engine).resolve_prompt_parts(
        ws, [], [listed_off, listed_on]
    )
    assert parts["policies"] == {listed_on: "Listed and on."}
    assert parts["mandatory"] == []


async def test_resolve_agent_reads_a_pinned_version(admin_engine: AsyncEngine) -> None:
    """CE19: a published flow's pin reads that version, not the active one; a
    pin that is not this agent's falls back to the active version."""
    ws = await _seed_workspace(admin_engine)
    agent_id = await _seed_agent(
        admin_engine, ws, persona_id=None, policy_ids=[], skill_version_ids=[], tool_ids=[]
    )
    resolver = PostgresAgentResolver(admin_engine)
    async with admin_engine.begin() as conn:
        pinned = str(
            (
                await conn.execute(
                    text("SELECT active_version_id FROM agents WHERE id = :id"), {"id": agent_id}
                )
            ).scalar_one()
        )
        newer = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 2, 'Be brief.')"
            ),
            {"id": newer, "ws": ws, "aid": agent_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": newer, "id": agent_id},
        )

    active = await resolver.resolve_agent(ws, agent_id)
    assert active is not None and active["instructions"] == "Be brief."
    at_pin = await resolver.resolve_agent(ws, agent_id, version_id=pinned)
    assert at_pin is not None and at_pin["instructions"] == "Be helpful."
    other = await resolver.resolve_agent(ws, agent_id, version_id=str(uuid.uuid4()))
    assert other is not None and other["instructions"] == "Be brief."
    malformed = await resolver.resolve_agent(ws, agent_id, version_id="not-a-uuid")
    assert malformed is not None and malformed["instructions"] == "Be brief."


async def test_resolve_unknown_agent_is_none(admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    assert await PostgresAgentResolver(admin_engine).resolve_agent(ws, str(uuid.uuid4())) is None


async def test_resolve_agent_carries_builtin_tools_and_drops_unknown_ids(
    admin_engine: AsyncEngine,
) -> None:
    """CE4: the version's switched-on built-ins come back as entries (the
    harness binds them); an id the registry no longer knows is dropped rather
    than failing the graph build."""
    ws = await _seed_workspace(admin_engine)
    agent_id = await _seed_agent(
        admin_engine, ws, persona_id=None, policy_ids=[], skill_version_ids=[], tool_ids=[]
    )
    stored = [
        {"id": "web_fetch", "allow_autonomous": False},
        {"id": "retired_tool", "allow_autonomous": False},
        {"id": "http_request", "allow_autonomous": True},
    ]
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE agent_versions SET builtin_tools = CAST(:b AS jsonb) WHERE agent_id = :aid"
            ),
            {"b": json.dumps(stored), "aid": agent_id},
        )

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)
    assert resolved is not None
    assert resolved["builtin_tools"] == [stored[0], stored[2]]


@pytest.mark.usefixtures("admin_engine")
async def test_resolve_agent_without_active_version_is_none(admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    agent_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Draft')"),
            {"id": agent_id, "ws": ws},
        )
    # active_version_id is NULL => the head join finds nothing.
    assert await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id) is None


# -- CW-MC 1.2: resolve_tools (catalog-authoritative member tools) ------------


async def test_resolve_tools_returns_specs_in_the_given_id_order(
    admin_engine: AsyncEngine,
) -> None:
    ws = await _seed_workspace(admin_engine)
    first, second = await _seed_tool(admin_engine, ws), await _seed_tool(admin_engine, ws)

    resolved = await PostgresAgentResolver(admin_engine).resolve_tools(ws, [second, first])

    assert [spec["id"] for spec in resolved] == [second, first]  # given order, not insert order
    assert resolved[0] == {
        "id": second,
        "kind": "native",
        "side_effecting": False,
        "allow_autonomous": False,
        "endpoint": None,
        "entrypoint": "do.thing",
        "mcp_server_id": None,
        "description": "",
        "input_schema": {},
    }


async def test_both_projections_carry_the_advertisement_columns(
    admin_engine: AsyncEngine,
) -> None:
    """Contracts 1.33.0. The catalog has stored every MCP tool's description and
    JSON Schema since servers shipped; nothing carried them to the model, so an
    agent was offered `input: object` with no fields named and a required-field
    tool was uncallable. Both SQL paths must project them, or the same tool
    would be advertised differently depending on whether it reached the model
    through an agent's own attachment or through a crew member's `tool_ids`."""
    ws = await _seed_workspace(admin_engine)
    schema = {"type": "object", "properties": {"to": {"type": "string"}}, "required": ["to"]}
    tool = await _seed_tool(admin_engine, ws, description="Send an email.", input_schema=schema)
    agent_id = await _seed_agent(
        admin_engine,
        ws,
        persona_id=None,
        policy_ids=[],
        skill_version_ids=[],
        tool_ids=[tool],
    )
    resolver = PostgresAgentResolver(admin_engine)

    resolved = await resolver.resolve_agent(ws, agent_id)
    assert resolved is not None
    by_agent = resolved["tools"][0]
    by_id = (await resolver.resolve_tools(ws, [tool]))[0]

    for spec in (by_agent, by_id):
        assert spec["description"] == "Send an email."
        assert spec["input_schema"] == schema
    # ...and the model sees the same declaration either way.
    assert ToolSpec.model_validate(by_agent).advertised_input_schema() == schema
    assert ToolSpec.model_validate(by_id).advertised_description() == "Send an email."


async def test_resolve_tools_reads_side_effecting_live(admin_engine: AsyncEngine) -> None:
    """DoD-2 at the SQL layer: the risk flag comes from the catalog row on every
    call, so flipping it re-arms the §6.8 gate with no flow edit."""
    ws = await _seed_workspace(admin_engine)
    tool = await _seed_tool(admin_engine, ws, side_effecting=False)
    resolver = PostgresAgentResolver(admin_engine)

    assert (await resolver.resolve_tools(ws, [tool]))[0]["side_effecting"] is False

    async with admin_engine.begin() as conn:
        await conn.execute(
            text("UPDATE tools SET side_effecting = true WHERE id = :id"), {"id": tool}
        )

    assert (await resolver.resolve_tools(ws, [tool]))[0]["side_effecting"] is True


async def test_resolve_tools_by_id_path_always_false_and_does_not_raise(
    admin_engine: AsyncEngine,
) -> None:
    """§3.1 scoping decision: `_TOOLS_BY_ID_SQL` has no `agent_tools` row to
    read `allow_autonomous` from at all (no attachment record for a bare
    crew-member `tool_ids` list) -- `_tool_spec`'s `getattr(..., False)` must
    yield False rather than raising on the missing column."""
    ws = await _seed_workspace(admin_engine)
    tool = await _seed_tool(admin_engine, ws)

    resolved = await PostgresAgentResolver(admin_engine).resolve_tools(ws, [tool])

    assert resolved[0]["allow_autonomous"] is False


async def test_resolve_tools_skips_unknown_ids(admin_engine: AsyncEngine) -> None:
    """A deleted tool drops out rather than raising — the caller warns."""
    ws = await _seed_workspace(admin_engine)
    tool = await _seed_tool(admin_engine, ws)

    resolved = await PostgresAgentResolver(admin_engine).resolve_tools(
        ws, [tool, str(uuid.uuid4())]
    )

    assert [spec["id"] for spec in resolved] == [tool]


async def test_resolve_tools_will_not_cross_workspaces(admin_engine: AsyncEngine) -> None:
    """Member `tool_ids` arrive from user-editable flow JSON, so a crafted id
    naming another workspace's tool must resolve to nothing."""
    ours = await _seed_workspace(admin_engine)
    theirs = await _seed_workspace(admin_engine)
    foreign_tool = await _seed_tool(admin_engine, theirs)

    assert await PostgresAgentResolver(admin_engine).resolve_tools(ours, [foreign_tool]) == []


async def test_resolve_tools_empty_list_is_empty(admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    assert await PostgresAgentResolver(admin_engine).resolve_tools(ws, []) == []


async def test_resolve_tools_skips_malformed_ids(admin_engine: AsyncEngine) -> None:
    """Member tool_ids come from hand-editable flow JSON: an id that is not
    even a uuid must skip like any unknown id, not blow up the graph build on
    the uuid[] cast."""
    ws = await _seed_workspace(admin_engine)
    tool = await _seed_tool(admin_engine, ws)

    resolved = await PostgresAgentResolver(admin_engine).resolve_tools(ws, ["not-a-uuid", tool])

    assert [spec["id"] for spec in resolved] == [tool]


async def test_resolve_tools_all_malformed_is_empty(admin_engine: AsyncEngine) -> None:
    ws = await _seed_workspace(admin_engine)
    assert await PostgresAgentResolver(admin_engine).resolve_tools(ws, ["", "x", "123"]) == []


async def test_resolve_tools_dedupes_and_canonicalizes(admin_engine: AsyncEngine) -> None:
    """A repeated id binds the tool once; an upper-cased id still resolves."""
    ws = await _seed_workspace(admin_engine)
    tool = await _seed_tool(admin_engine, ws)

    resolved = await PostgresAgentResolver(admin_engine).resolve_tools(ws, [tool, tool.upper()])

    assert [spec["id"] for spec in resolved] == [tool]


# -- CW-MC 2.3: resolve_prompt_parts (member prompt slots ①②) -----------------


async def test_resolve_prompt_parts_returns_persona_and_policy_content(
    admin_engine: AsyncEngine,
) -> None:
    ws = await _seed_workspace(admin_engine)
    persona = await _seed_versioned(admin_engine, ws, "personas", "Be terse.")
    policy = await _seed_versioned(admin_engine, ws, "policies", "Never promise dates.")

    parts = await PostgresAgentResolver(admin_engine).resolve_prompt_parts(ws, [persona], [policy])

    assert parts["personas"] == {persona: "Be terse."}
    assert parts["policies"] == {policy: "Never promise dates."}


async def test_resolve_prompt_parts_always_returns_mandatory_policies(
    admin_engine: AsyncEngine,
) -> None:
    """P7.2 has no per-agent opt-out, so mandatory policies come back even when
    the caller asked for nothing — that is what binds a member that attached
    nothing at all."""
    ws = await _seed_workspace(admin_engine)
    await _seed_versioned(
        admin_engine, ws, "policies", "MANDATORY: never share PII.", enforcement="mandatory"
    )

    parts = await PostgresAgentResolver(admin_engine).resolve_prompt_parts(ws, [], [])

    assert parts["mandatory"] == ["MANDATORY: never share PII."]


async def test_resolve_prompt_parts_skips_unknown_and_malformed_ids(
    admin_engine: AsyncEngine,
) -> None:
    """The CP-MC1 contract: these ids come from hand-editable flow JSON, so a
    typo must skip rather than fail the whole graph build with a DataError."""
    ws = await _seed_workspace(admin_engine)
    policy = await _seed_versioned(admin_engine, ws, "policies", "Kept.")

    parts = await PostgresAgentResolver(admin_engine).resolve_prompt_parts(
        ws, ["not-a-uuid"], [policy, str(uuid.uuid4()), "also-not-a-uuid"]
    )

    assert parts["personas"] == {}
    assert parts["policies"] == {policy: "Kept."}


async def test_resolve_prompt_parts_will_not_cross_workspaces(admin_engine: AsyncEngine) -> None:
    """Same guarantee as `resolve_tools`: the id list is user-editable, so a
    crafted `policy_ids` must not reach another workspace's policy."""
    ours = await _seed_workspace(admin_engine)
    theirs = await _seed_workspace(admin_engine)
    foreign_persona = await _seed_versioned(admin_engine, theirs, "personas", "Their voice.")
    foreign_policy = await _seed_versioned(admin_engine, theirs, "policies", "Their rule.")

    parts = await PostgresAgentResolver(admin_engine).resolve_prompt_parts(
        ours, [foreign_persona], [foreign_policy]
    )

    assert parts["personas"] == {}
    assert parts["policies"] == {}


async def test_resolve_prompt_parts_ignores_an_unpublished_policy(
    admin_engine: AsyncEngine,
) -> None:
    """No active version → no content, rather than an empty string that would
    look like an intentionally blank policy."""
    ws = await _seed_workspace(admin_engine)
    orphan = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO policies (id, workspace_id, name) VALUES (:id, :ws, 'draft only')"),
            {"id": orphan, "ws": ws},
        )

    parts = await PostgresAgentResolver(admin_engine).resolve_prompt_parts(ws, [], [orphan])

    assert parts["policies"] == {}


# -- P2.3 (D-K10): attached knowledge bases become a real tool -----------------


async def _seed_kb(engine: AsyncEngine, ws: str, *, name: str, description: str = "") -> str:
    kb = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO knowledge_bases (id, workspace_id, name, description, embed_profile,"
                " chunk_target_tokens, chunk_overlap_pct, retriever_mode)"
                " VALUES (:id, :ws, :n, :d, 'fake', 20, 0, 'hybrid')"
            ),
            {"id": kb, "ws": ws, "n": name, "d": description},
        )
    return kb


async def _attach_knowledge(engine: AsyncEngine, ws: str, agent_id: str, kb_ids: list[str]) -> None:
    async with engine.begin() as conn:
        version_id = (
            await conn.execute(
                text("SELECT active_version_id FROM agents WHERE id = :id"), {"id": agent_id}
            )
        ).scalar_one()
        for order, kb in enumerate(kb_ids):
            await conn.execute(
                text(
                    "INSERT INTO agent_knowledge (id, workspace_id, agent_version_id,"
                    " knowledge_base_id, attach_order) VALUES (:id, :ws, :vid, :kb, :o)"
                ),
                {"id": str(uuid.uuid4()), "ws": ws, "vid": version_id, "kb": kb, "o": order},
            )


async def _bare_agent(engine: AsyncEngine, ws: str) -> str:
    return await _seed_agent(
        engine, ws, persona_id=None, policy_ids=[], skill_version_ids=[], tool_ids=[]
    )


async def test_attached_knowledge_becomes_a_search_tool(admin_engine: AsyncEngine) -> None:
    """The `agent_knowledge` rows that have been inert since 0014 now produce a
    synthetic `knowledge.search` attachment carrying the allowlist."""
    ws = await _seed_workspace(admin_engine)
    docs = await _seed_kb(admin_engine, ws, name="Support docs", description="Refund policy.")
    specs = await _seed_kb(admin_engine, ws, name="Product specs")
    agent_id = await _bare_agent(admin_engine, ws)
    await _attach_knowledge(admin_engine, ws, agent_id, [docs, specs])

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)
    assert resolved is not None
    assert len(resolved["tools"]) == 1
    spec = resolved["tools"][0]
    # The binding, which the model must not see.
    assert {k: v for k, v in spec.items() if k not in ("description", "input_schema")} == {
        "id": "knowledge_search",
        "kind": "native",
        "side_effecting": False,
        "endpoint": None,
        "entrypoint": "knowledge.search",
        "mcp_server_id": None,
        "config": {
            "kb_ids": [docs, specs],  # attach order preserved
            "kbs": [
                {"id": docs, "name": "Support docs", "description": "Refund policy."},
                {"id": specs, "name": "Product specs", "description": ""},
            ],
            "history_turns": 6,  # E1: recent turns, for condensing follow-ups
            "cites": True,  # E2: number passages, resolve the answer's [n]
            "pass_principal": True,  # G2: the run's end user, for restricted bases
            "pass_budget_profile": True,  # 5.8: the step's model profile, for packing
        },
    }
    # Contracts 1.33.0: and the advertisement, which it must. E1: `query` is
    # all a call needs — leaving `kb_ids` out searches every attached base —
    # and the enum restates the allowlist where the model can read it rather
    # than guess a base.
    assert spec["description"]
    assert spec["input_schema"]["required"] == ["query"]
    assert spec["input_schema"]["properties"]["kb_ids"]["items"]["enum"] == [docs, specs]
    # The addendum names what it may search; the author's own instructions stay
    # first, because this is a capability note rather than a directive.
    assert resolved["instructions"].startswith("Be helpful.")
    assert f"Support docs ({docs})" in resolved["instructions"]
    assert f"Product specs ({specs})" in resolved["instructions"]
    # Knowledge indexing 1.8: and the bases themselves, so the harness can put
    # the tool and the line back after a crew override replaces either.
    assert resolved["knowledge_bases"] == [
        {"id": docs, "name": "Support docs", "description": "Refund policy."},
        {"id": specs, "name": "Product specs", "description": ""},
    ]


async def test_an_agent_without_knowledge_is_untouched(admin_engine: AsyncEngine) -> None:
    """No attachment, no synthetic tool and no addendum — the pre-P2.3 shape
    exactly, which is what keeps every existing agent's prompt byte-identical."""
    ws = await _seed_workspace(admin_engine)
    agent_id = await _bare_agent(admin_engine, ws)

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)
    assert resolved is not None
    assert resolved["tools"] == []
    assert resolved["instructions"] == "Be helpful."
    assert resolved["knowledge_bases"] == []


async def test_a_deleted_knowledge_base_cannot_widen_the_allowlist(
    admin_engine: AsyncEngine,
) -> None:
    """The allowlist is built by joining through to the bases themselves, so a
    base that is gone contributes nothing to it."""
    ws = await _seed_workspace(admin_engine)
    kept = await _seed_kb(admin_engine, ws, name="Kept")
    doomed = await _seed_kb(admin_engine, ws, name="Doomed")
    agent_id = await _bare_agent(admin_engine, ws)
    await _attach_knowledge(admin_engine, ws, agent_id, [kept, doomed])
    async with admin_engine.begin() as conn:
        await conn.execute(text("DELETE FROM knowledge_bases WHERE id = :id"), {"id": doomed})

    resolved = await PostgresAgentResolver(admin_engine).resolve_agent(ws, agent_id)
    assert resolved is not None
    assert resolved["tools"][0]["config"]["kb_ids"] == [kept]
    # The advertised enum is the same list, or the model would be offered a base
    # the runtime is about to refuse.
    assert resolved["tools"][0]["input_schema"]["properties"]["kb_ids"]["items"]["enum"] == [kept]
    assert "Doomed" not in resolved["instructions"]
