"""Lead agent authoring follow-up: Save as new agent
(`POST /api/agents/{id}/derive`), the `references` on
`GET /api/agents/{id}/usage`, and the `DELETE /api/agents/{id}` guard for an
agent a workflow still names.

The id-level merge rules and their parity with the harness are pinned in
`packages/ai/tests/test_agent_overrides.py`; these tests cover the endpoint."""

import json
import uuid
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_ai.crew.agent_overrides import OVERRIDE_ID_KEYS, OVERRIDE_SECTIONS
from tests import test_agent_versions_usage_api as usage
from tests.test_agent_versions_usage_api import (
    CSRF,
    _activate_flow_version,
    _create_agent,
    _patch_agent,
    _seed_flow,
    _seed_flow_version,
    _set_draft_definition,
)

# The usage tests' fixtures: a registered workspace and its client.
ws_app = usage.ws_app
api = usage.api

SECTIONS_JSON = (
    Path(__file__).resolve().parents[2]
    / "frontend"
    / "src"
    / "editor"
    / "params"
    / "override-sections.json"
)


def _crew(lead_agent: str, *, overrides: dict[str, Any] | None = None, members: Any = ()) -> str:
    params: dict[str, Any] = {"agent_id": lead_agent, "members": list(members)}
    if overrides is not None:
        params["overrides"] = overrides
    return json.dumps({"nodes": [{"id": "lead", "type": "tamtree.agent", "params": params}]})


async def _audit(admin_engine: AsyncEngine, workspace_id: str, action: str) -> list[Any]:
    async with admin_engine.begin() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT target_id, metadata FROM audit_log"
                        " WHERE workspace_id = :ws AND action = :action"
                    ),
                    {"ws": workspace_id, "action": action},
                )
            )
            .mappings()
            .all()
        )


# -- the shared section grouping ------------------------------------------------


def test_the_editor_and_the_server_group_override_keys_the_same_way() -> None:
    shared = json.loads(SECTIONS_JSON.read_text())
    assert [(s["id"], tuple(s["keys"])) for s in shared["sections"]] == list(OVERRIDE_SECTIONS)
    assert set(shared["id_keys"]) == OVERRIDE_ID_KEYS


# -- derive ---------------------------------------------------------------------


async def test_derive_applies_the_record_and_keeps_the_base_only_fields(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    base_id = await _create_agent(client, "Researcher")
    await _patch_agent(
        client, base_id, instructions="You research.", memory_mode="summary", builtin_tools=[]
    )
    await client.patch(f"/api/agents/{base_id}", json={"description": "Finds things"}, headers=CSRF)

    resp = await client.post(
        f"/api/agents/{base_id}/derive",
        json={
            "name": "Researcher (Launch crew)",
            "overrides": {
                "instructions": "Research launches only.",
                "builtin_tools": [{"id": "web_fetch", "allow_autonomous": False}],
                "override_base_versions": {"instructions": 2},
            },
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    derived = resp.json()
    assert derived["id"] != base_id
    assert derived["name"] == "Researcher (Launch crew)"
    assert derived["description"] == "Finds things"
    assert derived["version"] == 1
    assert derived["instructions"] == "Research launches only."
    assert [entry["id"] for entry in derived["builtin_tools"]] == ["web_fetch"]
    assert derived["memory_mode"] == "summary"  # a crew record can't change it

    # The base is untouched, and the audit row names it.
    base = (await client.get(f"/api/agents/{base_id}")).json()
    assert base["instructions"] == "You research."
    (row,) = await _audit(admin_engine, workspace_id, "agent.derive")
    assert str(row["target_id"]) == derived["id"]
    assert row["metadata"]["base_agent_id"] == base_id


async def test_derive_with_no_changes_copies_the_active_version(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    base_id = await _create_agent(client, "Writer")
    await _patch_agent(client, base_id, instructions="You write.")
    resp = await client.post(
        f"/api/agents/{base_id}/derive", json={"name": "Writer copy"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["instructions"] == "You write."


async def test_derive_name_taken_is_409(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    base_id = await _create_agent(client, "Analyst")
    resp = await client.post(
        f"/api/agents/{base_id}/derive", json={"name": "Analyst"}, headers=CSRF
    )
    assert resp.status_code == 409, resp.text


async def test_derive_unknown_base_is_404(api: tuple[httpx.AsyncClient, str]) -> None:
    client, _ = api
    resp = await client.post(
        f"/api/agents/{uuid.uuid4()}/derive", json={"name": "Orphan"}, headers=CSRF
    )
    assert resp.status_code == 404, resp.text


async def test_derive_refuses_what_an_agent_cannot_hold(
    api: tuple[httpx.AsyncClient, str],
) -> None:
    client, _ = api
    base_id = await _create_agent(client, "Support")
    inline = await client.post(
        f"/api/agents/{base_id}/derive",
        json={"name": "Support pirate", "overrides": {"persona": "Speak like a pirate."}},
        headers=CSRF,
    )
    assert inline.status_code == 422, inline.text
    assert "persona" in inline.json()["error"]["message"]

    no_profile = await client.post(
        f"/api/agents/{base_id}/derive",
        json={"name": "Support fast", "overrides": {"model_profile": "no such profile"}},
        headers=CSRF,
    )
    assert no_profile.status_code == 422, no_profile.text
    # Nothing was created by either refusal.
    names = [agent["name"] for agent in (await client.get("/api/agents")).json()["items"]]
    assert names == ["Support"]


# -- usage references -------------------------------------------------------------


async def test_usage_says_where_each_flow_names_the_agent_and_what_it_changes(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    agent_id = await _create_agent(client, "Shared agent")
    other_id = await _create_agent(client, "Other agent")

    as_is = await _seed_flow(admin_engine, workspace_id, "A lead as is")
    v1 = await _seed_flow_version(
        admin_engine, workspace_id, as_is, 1, _crew(agent_id, overrides={})
    )
    await _activate_flow_version(admin_engine, as_is, v1)

    twice = await _seed_flow(admin_engine, workspace_id, "B lead and member")
    members = [
        {"name": "Researcher", "agent_id": agent_id, "instructions": "", "tool_ids": ["t1"]},
        {"name": "Writer", "agent_id": other_id, "instructions": "Write."},
        # An empty id list changes nothing, so this member uses the agent as is.
        {"name": "Checker", "agent_id": agent_id, "tool_ids": []},
    ]
    v2 = await _seed_flow_version(
        admin_engine,
        workspace_id,
        twice,
        1,
        _crew(agent_id, overrides={"model_tier": "fast"}, members=members),
    )
    await _activate_flow_version(admin_engine, twice, v2)

    resp = await client.get(f"/api/agents/{agent_id}/usage")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert [item["name"] for item in items] == ["A lead as is", "B lead and member"]
    assert items[0]["references"] == [{"role": "lead", "member_name": None, "overridden": []}]
    assert items[1]["references"] == [
        {"role": "lead", "member_name": None, "overridden": ["model"]},
        {"role": "member", "member_name": "Researcher", "overridden": ["instructions", "tools"]},
        {"role": "member", "member_name": "Checker", "overridden": []},
    ]


# -- the delete guard ---------------------------------------------------------------


async def test_delete_refuses_an_agent_a_workflow_names(
    api: tuple[httpx.AsyncClient, str], admin_engine: AsyncEngine
) -> None:
    client, workspace_id = api
    lead = await _create_agent(client, "Lead agent")
    member = await _create_agent(client, "Member agent")
    drafted = await _create_agent(client, "Drafted agent")

    live = await _seed_flow(admin_engine, workspace_id, "Live crew")
    version = await _seed_flow_version(
        admin_engine,
        workspace_id,
        live,
        1,
        _crew(lead, members=[{"name": "M", "agent_id": member}]),
    )
    await _activate_flow_version(admin_engine, live, version)
    draft_only = await _seed_flow(admin_engine, workspace_id, "Draft crew")
    await _set_draft_definition(admin_engine, draft_only, _crew(drafted))

    for agent_id, flow_name in (
        (lead, "Live crew"),
        (member, "Live crew"),
        (drafted, "Draft crew"),
    ):
        resp = await client.delete(f"/api/agents/{agent_id}", headers=CSRF)
        assert resp.status_code == 409, resp.text
        assert flow_name in resp.json()["error"]["message"]

    unused = await _create_agent(client, "Unused agent")
    assert (await client.delete(f"/api/agents/{unused}", headers=CSRF)).status_code == 204
