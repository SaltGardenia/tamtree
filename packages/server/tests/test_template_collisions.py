"""Name collisions between a package and the workspace.

Before this, installing a template whose agent shared a name with one you
already had failed the whole install with `resource_exists` and told you to
rename something the UI gave you no way to reach. The headline assertion here
is the last one: **installing two templates that share a resource name now
succeeds.**

Covers the done-when list: the collision entry and its kind/match/
suggested name, normalized matching, the three agent-delta cases, the
`reuse` binding and its `disposition = 'reused'` provenance row, `rename`
installing a copy, the unspecified-collision rename, a rejected reuse target,
and that skills never offer reuse.
"""

import base64
import io
import uuid
import zipfile
from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.platform.app import create_app
from tamtree_server.templates.collisions import duplicate_name, normalize_name
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import api_memory_backing, install_memory_store
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}


class FakeSystemClient:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []

    async def start_workflow(
        self, workflow: Any, arg: Any, *, id: str, task_queue: str, **_: Any
    ) -> Any:
        self.started.append({"id": id, "arg": arg, "task_queue": task_queue})
        return object()


@pytest.fixture
def ws_app(app_engine: AsyncEngine) -> FastAPI:
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, FakeSystemClient()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="a12-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def api(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": "Collision installer",
            "email": f"a12-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    yield client
    await client.aclose()


# -- package building ----------------------------------------------------------


def _skill_md(name: str, description: str = "How to escalate.") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\nEscalate to a human.\n"


def _resource(kind: str, name: str, spec: dict[str, Any], display: str | None = None) -> str:
    metadata: dict[str, Any] = {"name": name}
    if display is not None:
        metadata["display_name"] = display
    return yaml.safe_dump(
        {"apiVersion": "tamtree.dev/v1", "kind": kind, "metadata": metadata, "spec": spec}
    )


def _flow_yaml(name: str) -> str:
    """Every package needs a flow (the manifest refuses one without), and it is
    also the negative control here: flows auto-suffix and never appear in
    `collisions`."""
    return _resource(
        "Flow",
        name,
        {
            "api_version": "tamtree.dev/v1",
            "flow_type": "pipeline",
            "nodes": [
                {
                    "id": "start",
                    "type": "tamtree.manual_trigger",
                    "position": [0.0, 0.0],
                    "params": {},
                }
            ],
            "connections": [],
            "nodes_in_order": ["start"],
        },
        name,
    )


def _package(resources: dict[str, str], *, name: str = "a12-template") -> str:
    """Zip a `{path: yaml}` map plus its manifest, base64 for the API body."""
    resources = {"flows/entry.yaml": _flow_yaml("entry"), **resources}
    manifest = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Template",
            "metadata": {"name": name, "version": "1.0.0", "description": "collision test"},
            "spec": {
                "requires": {"plugins": [], "credentials": []},
                "resources": sorted(resources),
            },
        }
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("template.yaml", manifest)
        for path, content in resources.items():
            archive.writestr(path, content)
    return base64.b64encode(buffer.getvalue()).decode()


def _agent_package(
    *,
    agent_name: str = "support-agent",
    agent_display: str | None = "Support agent",
    skills: list[str] | None = None,
    policies: list[str] | None = None,
    persona: str | None = None,
    name: str = "a12-template",
) -> str:
    spec: dict[str, Any] = {
        "instructions": "Resolve the issue.",
        "memory_mode": "long_term",
        "allow_general_subagents": False,
    }
    resources: dict[str, str] = {}
    for skill in skills or []:
        spec.setdefault("skills", []).append(skill)
        resources[f"skills/{skill}.yaml"] = _resource(
            "Skill", skill, {"content_md": _skill_md(skill)}, skill.replace("-", " ").title()
        )
    for policy in policies or []:
        spec.setdefault("policies", []).append(policy)
        resources[f"policies/{policy}.yaml"] = _resource(
            "Policy", policy, {"content_md": f"# {policy}"}, policy.replace("-", " ").title()
        )
    if persona is not None:
        spec["persona"] = persona
        resources[f"personas/{persona}.yaml"] = _resource(
            "Persona", persona, {"content_md": "Be warm."}, persona.replace("-", " ").title()
        )
    # Serialized last: `_resource` dumps the spec on the spot, so the agent has
    # to be built after its own references are in it.
    resources[f"agents/{agent_name}.yaml"] = _resource("Agent", agent_name, spec, agent_display)
    return _package(resources, name=name)


async def _inspect(api: httpx.AsyncClient, package: str) -> dict[str, Any]:
    resp = await api.post("/api/templates/inspect", json={"data_base64": package}, headers=CSRF)
    assert resp.status_code == 200, resp.text
    return cast(dict[str, Any], resp.json())


async def _import(
    api: httpx.AsyncClient, package: str, dispositions: dict[str, Any] | None = None
) -> httpx.Response:
    body: dict[str, Any] = {"data_base64": package}
    if dispositions is not None:
        body["dispositions"] = dispositions
    return await api.post("/api/templates/import", json=body, headers=CSRF)


# -- matching -----------------------------------------------------------


def test_normalize_collapses_case_and_separators() -> None:
    assert normalize_name("Support Agent") == "support-agent"
    assert normalize_name("support_agent") == "support-agent"
    assert normalize_name("  Support   agent ") == "support-agent"
    assert normalize_name("Support Agent") != normalize_name("Support Agents")


def test_duplicate_name_matches_the_studio_convention() -> None:
    """The suggestion uses `studio.py`'s house convention rather
    than inventing a second one. Pinned against the original so a change to
    either is caught here."""
    from tamtree_server.flows.studio import _duplicate_name

    for taken in (set(), {"x (copy)"}, {"x (copy)", "x (copy 2)"}):
        assert duplicate_name("x", set(taken)) == _duplicate_name("x", set(taken))


async def test_exact_collision_reports_kind_match_and_suggestion(api: httpx.AsyncClient) -> None:
    seeded = await api.post(
        "/api/agents",
        json={"name": "Support agent", "instructions": "Mine."},
        headers=CSRF,
    )
    assert seeded.status_code == 201, seeded.text

    report = await _inspect(api, _agent_package())
    assert len(report["collisions"]) == 1
    collision = report["collisions"][0]
    assert collision["kind"] == "agent"
    assert collision["package_name"] == "support-agent"
    assert collision["existing_id"] == seeded.json()["id"]
    assert collision["existing_name"] == "Support agent"
    assert collision["match"] == "exact"
    assert collision["suggested_name"] == "Support agent (copy)"


async def test_normalized_collision_is_detected(api: httpx.AsyncClient) -> None:
    """`Support Agent` vs `support-agent` — the case the exact-match-only
    version would have let through into an IntegrityError."""
    seeded = await api.post(
        "/api/agents", json={"name": "support_agent", "instructions": "Mine."}, headers=CSRF
    )
    assert seeded.status_code == 201, seeded.text

    report = await _inspect(api, _agent_package(agent_display="Support Agent"))
    assert [c["match"] for c in report["collisions"]] == ["normalized"]
    assert report["collisions"][0]["existing_name"] == "support_agent"


async def test_no_collision_reports_none(api: httpx.AsyncClient) -> None:
    """The common case, and the one the Names step skips itself on."""
    report = await _inspect(api, _agent_package())
    assert report["collisions"] == []


# -- the agent delta gate -----------------------------------------------


async def _seed_agent_with_skill(api: httpx.AsyncClient, skill_name: str) -> dict[str, Any]:
    skill = await api.post("/api/skills", json={"content_md": _skill_md(skill_name)}, headers=CSRF)
    assert skill.status_code == 201, skill.text
    agent = await api.post(
        "/api/agents",
        json={
            "name": "Support agent",
            "instructions": "Mine.",
            "skill_version_ids": [skill.json()["skill_version_id"]],
        },
        headers=CSRF,
    )
    assert agent.status_code == 201, agent.text
    return cast(dict[str, Any], agent.json())


async def test_empty_delta_offers_plain_reuse(api: httpx.AsyncClient) -> None:
    await _seed_agent_with_skill(api, "escalation")
    report = await _inspect(api, _agent_package(skills=["escalation"]))
    collision = next(c for c in report["collisions"] if c["kind"] == "agent")
    assert collision["delta"]["verdict"] == "empty"
    assert collision["delta"]["missing_skills"] == []
    assert collision["reuse"] == "offered"


async def test_additive_delta_stays_gated_and_itemises_what_is_missing(
    api: httpx.AsyncClient,
) -> None:
    await _seed_agent_with_skill(api, "escalation")
    report = await _inspect(api, _agent_package(skills=["escalation", "refunds"]))
    collision = next(c for c in report["collisions"] if c["kind"] == "agent")
    assert collision["reuse"] == "gated"
    assert collision["delta"]["verdict"] == "additive"
    assert collision["delta"]["missing_skills"] == ["refunds"]


async def test_conflicting_persona_blocks_reuse_with_a_reason(api: httpx.AsyncClient) -> None:
    persona = await api.post(
        "/api/personas", json={"name": "Terse", "content_md": "Be brief."}, headers=CSRF
    )
    assert persona.status_code == 201, persona.text
    agent = await api.post(
        "/api/agents",
        json={
            "name": "Support agent",
            "instructions": "Mine.",
            "persona_id": persona.json()["id"],
        },
        headers=CSRF,
    )
    assert agent.status_code == 201, agent.text

    report = await _inspect(api, _agent_package(persona="warm"))
    collision = next(c for c in report["collisions"] if c["kind"] == "agent")
    assert collision["delta"]["persona_conflict"] is True
    assert collision["delta"]["verdict"] == "conflicting"
    assert collision["reuse"] == "blocked"
    assert collision["reuse_blocked_reason"]


async def test_skills_never_offer_reuse(api: httpx.AsyncClient) -> None:
    """A same-named skill with different content silently changes what
    every agent already attached to it does."""
    seeded = await api.post(
        "/api/skills", json={"content_md": _skill_md("escalation")}, headers=CSRF
    )
    assert seeded.status_code == 201, seeded.text

    report = await _inspect(api, _agent_package(skills=["escalation"], agent_name="other-agent"))
    skill_collision = next(c for c in report["collisions"] if c["kind"] == "skill")
    assert skill_collision["reuse"] == "unavailable"
    assert skill_collision["reuse_blocked_reason"]

    refused = await _import(
        api,
        _agent_package(skills=["escalation"], agent_name="other-agent"),
        {"skill:escalation": {"action": "reuse", "target_id": seeded.json()["id"]}},
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "disposition_invalid"


# -- dispositions -------------------------------------------------------


async def test_unspecified_collision_renames_instead_of_failing(api: httpx.AsyncClient) -> None:
    """The behaviour change this task exists for. Before collision handling this second
    install returned `resource_exists` and stopped."""
    seeded = await api.post(
        "/api/agents", json={"name": "Support agent", "instructions": "Mine."}, headers=CSRF
    )
    assert seeded.status_code == 201

    imported = await _import(api, _agent_package())
    assert imported.status_code == 201, imported.text

    agents = await api.get("/api/agents")
    names = {a["name"] for a in agents.json()["items"]}
    assert {"Support agent", "Support agent (copy)"} <= names


async def test_rename_disposition_uses_the_requested_name(api: httpx.AsyncClient) -> None:
    await api.post(
        "/api/agents", json={"name": "Support agent", "instructions": "Mine."}, headers=CSRF
    )
    imported = await _import(
        api, _agent_package(), {"agent:support-agent": {"action": "rename", "name": "Triage bot"}}
    )
    assert imported.status_code == 201, imported.text

    agents = await api.get("/api/agents")
    names = {a["name"] for a in agents.json()["items"]}
    assert "Triage bot" in names


async def test_reuse_binds_to_the_existing_resource_and_records_it(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A reuse installs no copy, points the package's reference at what the
    workspace already had, and records `disposition = 'reused'` — the row that
    keeps a later uninstall from deleting a resource the user owned first."""
    seeded = await api.post(
        "/api/knowledge-bases",
        json={**await api_memory_backing(api), "name": "Product docs", "description": "mine"},
        headers=CSRF,
    )
    assert seeded.status_code == 201, seeded.text
    kb_id = seeded.json()["id"]
    package = _package(
        {
            "knowledge/product-docs.yaml": _resource(
                "KnowledgeBase", "product-docs", {"description": "theirs"}, "Product docs"
            )
        }
    )

    report = await _inspect(api, package)
    collision = report["collisions"][0]
    assert collision["kind"] == "knowledge_base"
    assert collision["reuse"] == "preferred"

    imported = await _import(
        api, package, {"knowledge_base:product-docs": {"action": "reuse", "target_id": kb_id}}
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["knowledge_bases"]["product-docs"] == kb_id

    listed = await api.get("/api/knowledge-bases")
    assert [kb["name"] for kb in listed.json()["items"]] == ["Product docs"]

    async with admin_engine.begin() as conn:
        rows = list(
            await conn.execute(
                text(
                    "SELECT kind, slug, disposition FROM template_install_resources"
                    " WHERE install_id = :id"
                ),
                {"id": imported.json()["install_id"]},
            )
        )
    by_kind = {r.kind: (r.slug, r.disposition) for r in rows}
    assert by_kind["KnowledgeBase"] == ("product-docs", "reused")
    # The package's own flow was still created — reuse is per resource, not
    # per install.
    assert by_kind["Flow"][1] == "created"


async def test_created_resources_record_disposition_created(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    imported = await _import(api, _agent_package())
    assert imported.status_code == 201, imported.text
    async with admin_engine.begin() as conn:
        rows = list(
            await conn.execute(
                text("SELECT disposition FROM template_install_resources WHERE install_id = :id"),
                {"id": imported.json()["install_id"]},
            )
        )
    assert rows and {r.disposition for r in rows} == {"created"}


async def test_reuse_target_must_be_the_colliding_resource(api: httpx.AsyncClient) -> None:
    """The re-validation: the only reusable target is the one the user was
    actually shown by name."""
    await api.post(
        "/api/knowledge-bases",
        json={**await api_memory_backing(api), "name": "Product docs", "description": "mine"},
        headers=CSRF,
    )
    other = await api.post(
        "/api/knowledge-bases",
        json={**await api_memory_backing(api), "name": "Handbook", "description": "other"},
        headers=CSRF,
    )
    package = _package(
        {
            "knowledge/product-docs.yaml": _resource(
                "KnowledgeBase", "product-docs", {"description": "theirs"}, "Product docs"
            )
        }
    )
    refused = await _import(
        api,
        package,
        {"knowledge_base:product-docs": {"action": "reuse", "target_id": other.json()["id"]}},
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "disposition_invalid"


async def test_disposition_for_a_non_collision_is_refused(api: httpx.AsyncClient) -> None:
    """A stale inspect must not install something other than what was shown."""
    refused = await _import(
        api, _agent_package(), {"agent:support-agent": {"action": "rename", "name": "X"}}
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "disposition_invalid"


async def test_apply_delta_attaches_the_missing_skill_to_the_reused_agent(
    api: httpx.AsyncClient,
) -> None:
    """The second consent — the only write an install makes to a resource
    the workspace already owned."""
    agent = await _seed_agent_with_skill(api, "escalation")
    package = _agent_package(skills=["escalation", "refunds"])

    imported = await _import(
        api,
        package,
        {
            "skill:escalation": {"action": "rename"},
            "agent:support-agent": {
                "action": "reuse",
                "target_id": agent["id"],
                "apply_delta": True,
            },
        },
    )
    assert imported.status_code == 201, imported.text
    assert imported.json()["agents"]["support-agent"] == agent["id"]

    after = await api.get(f"/api/agents/{agent['id']}")
    assert after.status_code == 200, after.text
    assert after.json()["version"] == 2
    assert len(after.json()["skill_version_ids"]) == 2


async def test_reuse_without_apply_delta_leaves_the_agent_untouched(
    api: httpx.AsyncClient,
) -> None:
    agent = await _seed_agent_with_skill(api, "escalation")
    imported = await _import(
        api,
        _agent_package(skills=["escalation", "refunds"]),
        {
            "skill:escalation": {"action": "rename"},
            "agent:support-agent": {"action": "reuse", "target_id": agent["id"]},
        },
    )
    assert imported.status_code == 201, imported.text

    after = await api.get(f"/api/agents/{agent['id']}")
    assert after.json()["version"] == 1
    assert len(after.json()["skill_version_ids"]) == 1


# -- The headline (done-when) --------------------------------------


async def test_two_templates_sharing_a_resource_name_both_install(
    api: httpx.AsyncClient,
) -> None:
    """The whole reason collision handling exists. Both installs are unspecified-collision
    installs, so this is also the rename default doing its job twice."""
    first = await _import(api, _agent_package(name="first-template"))
    assert first.status_code == 201, first.text
    second = await _import(api, _agent_package(name="second-template"))
    assert second.status_code == 201, second.text
    third = await _import(api, _agent_package(name="third-template"))
    assert third.status_code == 201, third.text

    agents = await api.get("/api/agents")
    names = {a["name"] for a in agents.json()["items"]}
    assert {"Support agent", "Support agent (copy)", "Support agent (copy 2)"} <= names
    assert len({first.json()["install_id"], second.json()["install_id"]}) == 2
