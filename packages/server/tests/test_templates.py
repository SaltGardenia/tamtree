"""Template packages acceptance:

- round-trip — export a flow + closure, import into a *different* workspace,
  resources arrive identical (modulo rewritten ids);
- the secret scan blocks secret material at export AND at import;
- imported skills go through the quarantine machinery (inline verdict +
  async re-scan dispatch; a quarantining skill aborts the whole install);
- imported flows are drafts — triggers land disabled (nothing active, nothing
  registered) until the normal publish path;
- an unmet plugin requirement fails install with a clear error naming it;
- every `examples/templates/*` package imports cleanly, and every
  `examples/packages/*/template` parses (the gallery corpus is
  CI-exercised).
"""

import base64
import io
import uuid
import zipfile
from collections.abc import AsyncIterator
from pathlib import Path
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
from tamtree_server.templates.api import gallery_dir
from tamtree_server.templates.package_io import load_package_dir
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
def system_client() -> FakeSystemClient:
    return FakeSystemClient()


@pytest.fixture
def ws_app(
    app_engine: AsyncEngine,
    system_client: FakeSystemClient,
) -> FastAPI:
    # The memory store, so a KB created here can name a connection.
    # An imported KB arrives unbound and needs none.
    registry = PluginRegistry()
    registry.discover()
    install_memory_store(registry)
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, system_client),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p94-test-secret-0123456789abcdef"),
    )


async def _register_client(ws_app: FastAPI, tag: str) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=ws_app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test")
    resp = await client.post(
        "/api/auth/register",
        json={
            "name": f"Template {tag}",
            "email": f"tpl-{tag}-{uuid.uuid4().hex[:10]}@example.com",
            "password": "correct horse ok",
        },
        headers=CSRF,
    )
    assert resp.status_code == 201, resp.text
    return client


@pytest.fixture
async def exporter(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register_client(ws_app, "exporter")
    yield client
    await client.aclose()


@pytest.fixture
async def importer(ws_app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    client = await _register_client(ws_app, "importer")
    yield client
    await client.aclose()


SKILL_MD = """---
name: Escalation basics
description: When to escalate.
---

Escalate when the customer asks for a human.
"""


async def _seed_closure(api: httpx.AsyncClient) -> dict[str, Any]:
    """Persona + skill + KB + model profile + agent + crew flow in one ws."""
    persona = await api.post(
        "/api/personas", json={"name": "Friendly", "content_md": "Be warm."}, headers=CSRF
    )
    assert persona.status_code == 201, persona.text
    skill = await api.post("/api/skills", json={"content_md": SKILL_MD}, headers=CSRF)
    assert skill.status_code == 201, skill.text
    assert skill.json()["scan_status"] == "clean"
    kb = await api.post(
        "/api/knowledge-bases",
        json={
            **await api_memory_backing(api),
            "name": "Product docs",
            "description": "docs",
            "retriever_top_k": 7,
        },
        headers=CSRF,
    )
    assert kb.status_code == 201, kb.text
    profile = await api.post(
        "/api/models",
        json={"name": "primary chat", "provider": "openai", "model": "gpt-test"},
        headers=CSRF,
    )
    assert profile.status_code == 201, profile.text
    agent = await api.post(
        "/api/agents",
        json={
            "name": "Support agent",
            "instructions": "Resolve the issue; escalate per the skill.",
            "persona_id": persona.json()["id"],
            "model_profile_id": profile.json()["id"],
            "skill_version_ids": [skill.json()["skill_version_id"]],
            "knowledge_base_ids": [kb.json()["id"]],
            "memory_mode": "long_term",
        },
        headers=CSRF,
    )
    assert agent.status_code == 201, agent.text
    flow = await api.post(
        "/api/flows",
        json={
            "name": "Support crew",
            "definition": {
                "flow_type": "crew",
                "nodes": [
                    {
                        "id": "lead",
                        "type": "tamtree.agent",
                        "position": [0.0, 0.0],
                        "params": {"agent_id": agent.json()["id"]},
                    }
                ],
                "connections": [],
                "nodes_in_order": ["lead"],
            },
        },
        headers=CSRF,
    )
    assert flow.status_code == 201, flow.text
    return {
        "flow_id": flow.json()["id"],
        "agent": agent.json(),
        "persona": persona.json(),
        "skill": skill.json(),
        "kb": kb.json(),
        "profile": profile.json(),
    }


def _zip_files(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return buffer.getvalue()


def _manifest_yaml(
    resources: list[str],
    *,
    name: str = "test-template",
    plugins: list[dict[str, Any]] | None = None,
    credentials: list[dict[str, str]] | None = None,
    models: list[dict[str, str]] | None = None,
) -> str:
    return yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Template",
            "metadata": {"name": name, "version": "1.0.0", "description": "test"},
            "spec": {
                "requires": {
                    "plugins": plugins or [],
                    "credentials": credentials or [],
                    "models": models or [],
                },
                "resources": resources,
            },
        }
    )


def _flow_yaml(name: str = "tiny", credentials: dict[str, str] | None = None) -> str:
    node: dict[str, Any] = {
        "id": "start",
        "type": "tamtree.manual_trigger",
        "position": [0.0, 0.0],
        "params": {},
    }
    if credentials:
        node["credentials"] = credentials
    return yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Flow",
            "metadata": {"name": name, "display_name": name},
            "spec": {
                "api_version": "tamtree.dev/v1",
                "flow_type": "pipeline",
                "nodes": [node],
                "connections": [],
                "nodes_in_order": ["start"],
            },
        }
    )


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


# -- Round-trip (accept) ----------------------------------------------------


async def test_export_import_round_trip_is_resource_identical(
    exporter: httpx.AsyncClient, importer: httpx.AsyncClient
) -> None:
    seeded = await _seed_closure(exporter)

    export = await exporter.get(f"/api/flows/{seeded['flow_id']}/export")
    assert export.status_code == 200, export.text
    assert export.headers["content-type"] == "application/zip"

    # the importer's own model profile binds the template's model slot
    their_profile = await importer.post(
        "/api/models",
        json={"name": "their chat", "provider": "openai", "model": "gpt-their"},
        headers=CSRF,
    )
    assert their_profile.status_code == 201

    inspect = await importer.post(
        "/api/templates/inspect", json={"data_base64": _b64(export.content)}, headers=CSRF
    )
    assert inspect.status_code == 200, inspect.text
    report = inspect.json()
    assert [m["capability"] for m in report["models"]] == ["chat"]
    slot = report["models"][0]["slot"]
    assert report["security"]["skills_scanned_async"] == ["escalation-basics"]

    imported = await importer.post(
        "/api/templates/import",
        json={
            "data_base64": _b64(export.content),
            "models": {slot: their_profile.json()["id"]},
        },
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    created = imported.json()

    # agent arrived field-identical, rebound to the importer's own profile
    agent = await importer.get(f"/api/agents/{created['agents']['support-agent']}")
    assert agent.status_code == 200, agent.text
    assert agent.json()["instructions"] == seeded["agent"]["instructions"]
    assert agent.json()["memory_mode"] == seeded["agent"]["memory_mode"]
    assert agent.json()["model_profile_id"] == their_profile.json()["id"]
    assert agent.json()["persona_id"] == created["personas"]["friendly"]
    assert agent.json()["knowledge_base_ids"] == [created["knowledge_bases"]["product-docs"]]

    # persona / skill / kb content arrived identical
    personas = (await importer.get("/api/personas")).json()["items"]
    persona = next(p for p in personas if p["id"] == created["personas"]["friendly"])
    assert persona["content_md"] == seeded["persona"]["content_md"]
    skills = (await importer.get("/api/skills")).json()["items"]
    skill = next(s for s in skills if s["id"] == created["skills"]["escalation-basics"])
    assert skill["content_md"] == seeded["skill"]["content_md"]
    kb = (
        await importer.get(f"/api/knowledge-bases/{created['knowledge_bases']['product-docs']}")
    ).json()
    assert kb["retriever_top_k"] == seeded["kb"]["retriever_top_k"]
    assert kb["document_count"] == 0  # config-only: documents never travel

    # the flow arrived as a draft wired to the importer's new agent
    flow = await importer.get(f"/api/flows/{created['flows']['support-crew']}")
    assert flow.status_code == 200, flow.text
    assert flow.json()["published_version"] == 0  # draft only
    assert flow.json()["is_active"] is False
    lead = flow.json()["definition"]["nodes"][0]
    assert lead["params"]["agent_id"] == created["agents"]["support-agent"]

    # nothing leaked into the exporter's workspace listing
    exporter_flows = (await exporter.get("/api/flows")).json()["items"]
    assert created["flows"]["support-crew"] not in [f["id"] for f in exporter_flows]


async def test_crew_step_is_in_the_export_closure_and_re_points_on_import(
    exporter: httpx.AsyncClient, importer: httpx.AsyncClient
) -> None:
    """A pipeline that runs a crew as a `tamtree.crew` step pulls the crew flow
    (and its agent) into the export closure, and the installed pipeline's
    `crew_flow_id` re-points to the newly installed crew flow id (4.1(1))."""
    seeded = await _seed_closure(exporter)
    pipeline = await exporter.post(
        "/api/flows",
        json={
            "name": "Daily triage",
            "definition": {
                "flow_type": "pipeline",
                "nodes": [
                    {
                        "id": "start",
                        "type": "tamtree.manual_trigger",
                        "position": [0.0, 0.0],
                        "params": {},
                    },
                    {
                        "id": "run_crew",
                        "type": "tamtree.crew",
                        "position": [260.0, 0.0],
                        "params": {"crew_flow_id": seeded["flow_id"]},
                    },
                ],
                "connections": [{"from_node": "start", "from_port": "main", "to_node": "run_crew"}],
                "nodes_in_order": ["start", "run_crew"],
            },
        },
        headers=CSRF,
    )
    assert pipeline.status_code == 201, pipeline.text

    export = await exporter.get(f"/api/flows/{pipeline.json()['id']}/export")
    assert export.status_code == 200, export.text

    their_profile = await importer.post(
        "/api/models",
        json={"name": "their chat", "provider": "openai", "model": "gpt-their"},
        headers=CSRF,
    )
    assert their_profile.status_code == 201
    inspect = await importer.post(
        "/api/templates/inspect", json={"data_base64": _b64(export.content)}, headers=CSRF
    )
    assert inspect.status_code == 200, inspect.text
    slot = inspect.json()["models"][0]["slot"]

    imported = await importer.post(
        "/api/templates/import",
        json={
            "data_base64": _b64(export.content),
            "models": {slot: their_profile.json()["id"]},
        },
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    created = imported.json()

    # both flows + the agent travelled (crew flow was reachable only via the step)
    assert set(created["flows"]) == {"daily-triage", "support-crew"}
    assert "support-agent" in created["agents"]

    # the installed pipeline's crew step points at the installed crew flow id
    triage = await importer.get(f"/api/flows/{created['flows']['daily-triage']}")
    assert triage.status_code == 200, triage.text
    crew_step = next(n for n in triage.json()["definition"]["nodes"] if n["type"] == "tamtree.crew")
    assert crew_step["params"]["crew_flow_id"] == created["flows"]["support-crew"]
    assert crew_step["params"]["crew_flow_id"] != seeded["flow_id"]


async def test_loop_body_is_in_the_export_closure_and_re_points_on_import(
    exporter: httpx.AsyncClient, importer: httpx.AsyncClient
) -> None:
    """A `tamtree.loop` names its body in `flow_id`, exactly as a sub-workflow
    does, so the body must travel in the closure and the installed parent must
    re-point at it. Missing from both halves of the rewrite until the
    topic-to-video showcase tried to package a loop: the parent installed with
    the exporter's flow id still in it, and every pass failed at run time.
    """
    body = await exporter.post(
        "/api/flows",
        json={
            "name": "Generate one scene",
            "definition": {
                "flow_type": "pipeline",
                "nodes": [
                    {
                        "id": "start",
                        "type": "tamtree.subworkflow_trigger",
                        "position": [0.0, 0.0],
                        "params": {},
                    },
                    {
                        "id": "shape",
                        "type": "tamtree.set",
                        "position": [260.0, 0.0],
                        "params": {"fields": {"seen": "yes"}},
                    },
                ],
                "connections": [{"from_node": "start", "from_port": "main", "to_node": "shape"}],
                "nodes_in_order": ["start", "shape"],
            },
        },
        headers=CSRF,
    )
    assert body.status_code == 201, body.text
    body_id = body.json()["id"]

    parent = await exporter.post(
        "/api/flows",
        json={
            "name": "Every scene",
            "definition": {
                "flow_type": "pipeline",
                "nodes": [
                    {
                        "id": "start",
                        "type": "tamtree.manual_trigger",
                        "position": [0.0, 0.0],
                        "params": {},
                    },
                    {
                        "id": "per_scene",
                        "type": "tamtree.loop",
                        "position": [260.0, 0.0],
                        "params": {
                            "flow_id": body_id,
                            "mode": "for_each",
                            "batch_size": 1,
                            "on_item_error": "skip",
                        },
                    },
                ],
                "connections": [
                    {"from_node": "start", "from_port": "main", "to_node": "per_scene"}
                ],
                "nodes_in_order": ["start", "per_scene"],
            },
        },
        headers=CSRF,
    )
    assert parent.status_code == 201, parent.text

    export = await exporter.get(f"/api/flows/{parent.json()['id']}/export")
    assert export.status_code == 200, export.text

    imported = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(export.content)}, headers=CSRF
    )
    assert imported.status_code == 201, imported.text
    created = imported.json()

    # the body travelled, reachable only through the loop step
    assert set(created["flows"]) == {"every-scene", "generate-one-scene"}

    installed = await importer.get(f"/api/flows/{created['flows']['every-scene']}")
    assert installed.status_code == 200, installed.text
    loop_step = next(
        node for node in installed.json()["definition"]["nodes"] if node["type"] == "tamtree.loop"
    )
    assert loop_step["params"]["flow_id"] == created["flows"]["generate-one-scene"]
    assert loop_step["params"]["flow_id"] != body_id


async def test_agent_step_pulls_its_agent_into_the_closure_and_re_points(
    exporter: httpx.AsyncClient, importer: httpx.AsyncClient
) -> None:
    """A pipeline whose only agent reference is a `tamtree.agent_step`
    travels with that agent and rebinds on install.

    Nothing in `templates/` knows about the node — export and import both key
    on `manifest.kind == "ai_root"` with an `agent_id` param, which the Agent
    step is. That is the wanted behaviour (a template holding the pipeline is
    useless without the agent it runs), so it is pinned here rather than
    re-implemented. Note the crew flow from `_seed_closure` is NOT reachable
    from this pipeline and must not travel — the closure follows references,
    not the workspace.
    """
    seeded = await _seed_closure(exporter)
    pipeline = await exporter.post(
        "/api/flows",
        json={
            "name": "Nightly summaries",
            "definition": {
                "flow_type": "pipeline",
                "nodes": [
                    {
                        "id": "start",
                        "type": "tamtree.manual_trigger",
                        "position": [0.0, 0.0],
                        "params": {},
                    },
                    {
                        "id": "summarize",
                        "type": "tamtree.agent_step",
                        "position": [260.0, 0.0],
                        "params": {"agent_id": seeded["agent"]["id"], "prompt": ""},
                    },
                ],
                "connections": [
                    {"from_node": "start", "from_port": "main", "to_node": "summarize"}
                ],
                "nodes_in_order": ["start", "summarize"],
            },
        },
        headers=CSRF,
    )
    assert pipeline.status_code == 201, pipeline.text

    export = await exporter.get(f"/api/flows/{pipeline.json()['id']}/export")
    assert export.status_code == 200, export.text

    their_profile = await importer.post(
        "/api/models",
        json={"name": "their chat", "provider": "openai", "model": "gpt-their"},
        headers=CSRF,
    )
    assert their_profile.status_code == 201
    inspect = await importer.post(
        "/api/templates/inspect", json={"data_base64": _b64(export.content)}, headers=CSRF
    )
    assert inspect.status_code == 200, inspect.text
    slot = inspect.json()["models"][0]["slot"]

    imported = await importer.post(
        "/api/templates/import",
        json={"data_base64": _b64(export.content), "models": {slot: their_profile.json()["id"]}},
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    created = imported.json()

    assert set(created["flows"]) == {"nightly-summaries"}
    assert "support-agent" in created["agents"]

    installed = await importer.get(f"/api/flows/{created['flows']['nightly-summaries']}")
    assert installed.status_code == 200, installed.text
    step = next(
        n for n in installed.json()["definition"]["nodes"] if n["type"] == "tamtree.agent_step"
    )
    assert step["params"]["agent_id"] == created["agents"]["support-agent"]
    assert step["params"]["agent_id"] != seeded["agent"]["id"]


# -- secret scan (accept: blocks at export AND import) ---------------------------


async def test_export_refuses_secret_material(exporter: httpx.AsyncClient) -> None:
    agent = await exporter.post(
        "/api/agents",
        json={
            "name": "Leaky agent",
            "instructions": "Use AKIAABCDEFGHIJKLMNOP to sign requests.",
        },
        headers=CSRF,
    )
    assert agent.status_code == 201
    flow = await exporter.post(
        "/api/flows",
        json={
            "name": "Leaky crew",
            "definition": {
                "flow_type": "crew",
                "nodes": [
                    {
                        "id": "lead",
                        "type": "tamtree.agent",
                        "position": [0.0, 0.0],
                        "params": {"agent_id": agent.json()["id"]},
                    }
                ],
                "connections": [],
                "nodes_in_order": ["lead"],
            },
        },
        headers=CSRF,
    )
    assert flow.status_code == 201
    export = await exporter.get(f"/api/flows/{flow.json()['id']}/export")
    assert export.status_code == 422, export.text
    assert export.json()["error"]["code"] == "secret_material_found"


async def test_import_refuses_secret_material(importer: httpx.AsyncClient) -> None:
    persona = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Persona",
            "metadata": {"name": "leaky"},
            "spec": {"content_md": "Sign with AKIAABCDEFGHIJKLMNOP always."},
        }
    )
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["personas/leaky.yaml", "flows/tiny.yaml"]),
            "personas/leaky.yaml": persona,
            "flows/tiny.yaml": _flow_yaml(),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "secret_material_found"


# -- Skills: quarantine machinery ---------------------------------------------


async def test_imported_skill_dispatches_async_scan(
    importer: httpx.AsyncClient, system_client: FakeSystemClient
) -> None:
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["skills/ok.yaml", "flows/tiny.yaml"]),
            "skills/ok.yaml": yaml.safe_dump(
                {
                    "apiVersion": "tamtree.dev/v1",
                    "kind": "Skill",
                    "metadata": {"name": "ok"},
                    "spec": {"content_md": SKILL_MD},
                }
            ),
            "flows/tiny.yaml": _flow_yaml(),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    version_id_scans = [
        entry for entry in system_client.started if entry["id"].startswith("skill-scan-")
    ]
    assert len(version_id_scans) == 1  # the injection re-scan is dispatched


async def test_import_fails_closed_when_a_skill_quarantines(
    importer: httpx.AsyncClient,
) -> None:
    # trips the scanner's credential-assignment rule, but only inside the
    # skill body — the package-level secret scan must not fire first, so the
    # per-skill inline verdict is what aborts the install
    sneaky = SKILL_MD + "\n\napi_key = 'kjh4H9dKq2LmX8vRtY6wZ3pQ7sN1cF5g'\n"
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["skills/sneaky.yaml", "flows/tiny.yaml"]),
            "skills/sneaky.yaml": yaml.safe_dump(
                {
                    "apiVersion": "tamtree.dev/v1",
                    "kind": "Skill",
                    "metadata": {"name": "sneaky"},
                    "spec": {"content_md": sneaky},
                }
            ),
            "flows/tiny.yaml": _flow_yaml(name="sneaky-flow"),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] in ("secret_material_found", "template_skill_quarantined")
    # fail-closed: nothing from the package landed (the tx rolled back)
    flows = (await importer.get("/api/flows")).json()["items"]
    assert "sneaky-flow" not in [f["name"] for f in flows]


async def test_imported_skill_records_template_provenance(
    importer: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """`template` is a server-set origin — the install writes it, and no
    client can claim it on `POST /api/skills`."""
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["skills/ok.yaml", "flows/tiny.yaml"]),
            "skills/ok.yaml": yaml.safe_dump(
                {
                    "apiVersion": "tamtree.dev/v1",
                    "kind": "Skill",
                    "metadata": {"name": "ok"},
                    "spec": {"content_md": SKILL_MD},
                }
            ),
            "flows/tiny.yaml": _flow_yaml(name="provenance-flow"),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    skill_id = resp.json()["skills"]["ok"]
    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text("SELECT kind, repo_url FROM skill_source_refs WHERE skill_id = :id"),
                {"id": skill_id},
            )
        ).all()
    assert [(row.kind, row.repo_url) for row in rows] == [("template", None)]


# -- triggers land disabled --------------------------------------------------------


async def test_imported_flow_with_schedule_trigger_lands_inert(
    importer: httpx.AsyncClient, system_client: FakeSystemClient
) -> None:
    flow = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Flow",
            "metadata": {"name": "nightly", "display_name": "Nightly job"},
            "spec": {
                "api_version": "tamtree.dev/v1",
                "flow_type": "pipeline",
                "nodes": [
                    {
                        "id": "cron",
                        "type": "tamtree.schedule_trigger",
                        "position": [0.0, 0.0],
                        "params": {"cron": "0 3 * * *"},
                    }
                ],
                "connections": [],
                "nodes_in_order": ["cron"],
            },
        }
    )
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["flows/nightly.yaml"]),
            "flows/nightly.yaml": flow,
        }
    )
    before = len(system_client.started)
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    flow_id = resp.json()["flows"]["nightly"]
    detail = (await importer.get(f"/api/flows/{flow_id}")).json()
    assert detail["published_version"] == 0  # never auto-published
    assert detail["is_active"] is False  # trigger disabled until publish
    # no schedule/trigger registration was dispatched by the install
    started = system_client.started[before:]
    assert [e for e in started if not e["id"].startswith("skill-scan-")] == []


# -- plugin requirements -------------------------------------------------------------


async def test_unmet_plugin_requirement_fails_with_a_clear_error(
    importer: httpx.AsyncClient,
) -> None:
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(
                ["flows/tiny.yaml"],
                plugins=[{"name": "tamtree-nodes-vanished", "contracts": {"plugin": "^1.0"}}],
            ),
            "flows/tiny.yaml": _flow_yaml(),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    body = resp.json()["error"]
    assert body["code"] == "plugin_missing"
    assert "tamtree-nodes-vanished" in body["message"]


# -- mapping ---------------------------------------------------------------------------


async def test_unbound_credential_slot_fails_import(importer: httpx.AsyncClient) -> None:
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(
                ["flows/needs-cred.yaml"],
                credentials=[{"type": "api_key", "slot": "api-key"}],
            ),
            "flows/needs-cred.yaml": _flow_yaml(
                name="needs-cred", credentials={"api_key": "api-key"}
            ),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "mapping_incomplete"


async def test_declared_but_unused_model_slot_installs(importer: httpx.AsyncClient) -> None:
    """A `requires.models` slot no resource binds to is catalog metadata —
    "this template wants a tool-capable chat model" — not a binding the install
    needs. Demanding one made a gallery import (which posts no bindings at all)
    fail on the declaration alone, and took the corpus gate down with it."""
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(
                ["flows/tiny.yaml"],
                models=[{"capability": "chat+tools", "slot": "primary"}],
            ),
            "flows/tiny.yaml": _flow_yaml(),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text


async def test_unbound_but_referenced_model_slot_fails_import(
    importer: httpx.AsyncClient,
) -> None:
    """The other half: a slot an agent actually binds to still has to be
    bound, or the agent installs pointing at nothing."""
    agent = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Agent",
            "metadata": {"name": "needs-model"},
            "spec": {"instructions": "hi", "model_slot": "primary"},
        }
    )
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(
                ["agents/needs-model.yaml", "flows/tiny.yaml"],
                models=[{"capability": "chat", "slot": "primary"}],
            ),
            "agents/needs-model.yaml": agent,
            "flows/tiny.yaml": _flow_yaml(),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    assert resp.json()["error"]["code"] == "mapping_incomplete"


async def test_unknown_agent_spec_key_is_rejected(importer: httpx.AsyncClient) -> None:
    """`spec` used to be an open dict, so `instuctions:` installed an
    agent with empty instructions and `tools:` installed one with no tools —
    both 201, both silent. The `tools` message names where tools actually go."""
    agent = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Agent",
            "metadata": {"name": "typo"},
            "spec": {"instuctions": "hi", "tools": ["send-email"]},
        }
    )
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["agents/typo.yaml", "flows/tiny.yaml"]),
            "agents/typo.yaml": agent,
            "flows/tiny.yaml": _flow_yaml(),
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 422, resp.text
    body = resp.json()["error"]
    assert body["code"] == "template_invalid"
    assert "instuctions" in body["message"]
    assert "spec.requires.mcp" in body["message"]


# -- gallery: the examples corpus is CI-exercised -------------------------------------


async def test_gallery_lists_the_examples(importer: httpx.AsyncClient) -> None:
    resp = await importer.get("/api/templates/gallery")
    assert resp.status_code == 200, resp.text
    names = [item["name"] for item in resp.json()["items"]]
    assert "support-crew" in names
    assert "data-stamper" in names


async def test_catalog_lists_examples_with_readiness(importer: httpx.AsyncClient) -> None:
    resp = await importer.get("/api/templates/catalog")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    by_name = {item["name"]: item for item in items}
    assert "support-crew" in by_name
    entry = by_name["support-crew"]
    assert entry["readiness"] in ("ready", "needs-setup", "blocked")
    assert entry["trust"] == "official"
    assert entry["stats"] is None
    assert entry["id"] == "official/support-crew"
    assert entry["title"]  # derived, non-empty even with no catalog block
    assert entry["shape"] is not None
    assert entry["shape"]["kind"] == "crew"


async def test_catalog_detail_route_returns_readme_and_resources(
    importer: httpx.AsyncClient,
) -> None:
    resp = await importer.get("/api/templates/official/support-crew")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["name"] == "support-crew"
    assert isinstance(body["readme"], str)
    assert body["resources"]
    assert any(r["kind"] == "Flow" for r in body["resources"])


async def test_catalog_detail_route_404s_for_unknown_source(
    importer: httpx.AsyncClient,
) -> None:
    resp = await importer.get("/api/templates/community/nope")
    assert resp.status_code == 404


async def test_catalog_detail_route_404s_for_unknown_name(importer: httpx.AsyncClient) -> None:
    resp = await importer.get("/api/templates/official/does-not-exist")
    assert resp.status_code == 404


async def test_every_packaged_example_imports_cleanly(importer: httpx.AsyncClient) -> None:
    directories = sorted(p.name for p in gallery_dir().iterdir() if p.is_dir())
    assert directories, "examples/templates must not be empty"
    for name in directories:
        resp = await importer.post("/api/templates/import", json={"gallery": name}, headers=CSRF)
        assert resp.status_code == 201, f"{name}: {resp.text}"
        assert resp.json()["flows"], name


#: The worked examples under `examples/packages/` are not in the gallery, so the
#: import above never sees them. Each one's `template/` must still parse with the
#: same fail-fast rules the installer applies.
_PACKAGE_TEMPLATES = sorted(
    p.parent for p in (gallery_dir().parent / "packages").glob("*/template/template.yaml")
)


def test_example_packages_are_found() -> None:
    assert _PACKAGE_TEMPLATES, "examples/packages/*/template must not be empty"


@pytest.mark.parametrize("root", _PACKAGE_TEMPLATES, ids=lambda p: p.parent.name)
def test_every_example_package_template_parses(root: Path) -> None:
    package = load_package_dir(root)
    assert any(resource.kind == "Flow" for _, resource in package.resources)


async def test_support_escalation_crew_installs_with_members_and_crew_step(
    importer: httpx.AsyncClient,
) -> None:
    """The flagship gallery template installs cleanly (zero warnings — a 201 is
    fail-closed): all eight resources as drafts, the crew's members carry their
    inline native tools, and the daily-triage crew step re-points at the
    installed crew flow (4.1(1) + 4.2)."""
    resp = await importer.post(
        "/api/templates/import", json={"gallery": "support-escalation-crew"}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text
    created = resp.json()

    assert set(created["flows"]) == {"order-lookup", "escalation-crew", "daily-triage"}
    assert "escalation-lead" in created["agents"]
    assert "escalation-playbook" in created["skills"]
    assert "calm-support" in created["personas"]
    assert "support-policy" in created["policies"]
    assert "product-help-center" in created["knowledge_bases"]

    # The package predates "every member is an agent", so its inline
    # members became agents on install. Their native tools have no catalog row
    # an agent could hold, so they stay on the member as an override.
    crew = await importer.get(f"/api/flows/{created['flows']['escalation-crew']}")
    assert crew.status_code == 200, crew.text
    assert crew.json()["published_version"] == 0  # draft only
    lead = crew.json()["definition"]["nodes"][0]
    members = lead["params"]["members"]
    assert [m["name"] for m in members] == ["Billing analyst", "Tech investigator"]
    assert all(m["agent_id"] for m in members)
    assert "instructions" not in members[0]  # on the agent now
    agents = (await importer.get("/api/agents")).json()["items"]
    billing_agent = next(a for a in agents if a["id"] == members[0]["agent_id"])
    assert billing_agent["name"] == "Escalation crew · Billing analyst"
    billing_tools = {t["entrypoint"] for t in members[0]["tools"]}
    assert billing_tools == {"memory.write", "memory.read"}
    write_tool = next(t for t in members[0]["tools"] if t["entrypoint"] == "memory.write")
    assert write_tool["side_effecting"] is True  # the HiL-approval demo

    # the daily-triage crew step re-points at the installed crew flow id
    triage = await importer.get(f"/api/flows/{created['flows']['daily-triage']}")
    crew_step = next(n for n in triage.json()["definition"]["nodes"] if n["type"] == "tamtree.crew")
    assert crew_step["params"]["crew_flow_id"] == created["flows"]["escalation-crew"]


async def test_reinstall_renames_instead_of_conflicting(importer: httpx.AsyncClient) -> None:
    """Collision handling replaced this test's original subject. Installing the
    same template twice used to hit the per-workspace name uniques and return
    a clean 409 (`resource_exists`) — clean, but a dead end: it told the user
    to rename a resource the UI gave them no way to reach.

    Now the second install renames every colliding resource and succeeds. The
    half of the original assertion that still applies — the install is atomic,
    nothing lands half-written — is kept, restated as "the second install adds
    a full second set rather than some of one".
    """
    body = {"gallery": "support-crew"}
    first = await importer.post("/api/templates/import", json=body, headers=CSRF)
    assert first.status_code == 201, first.text
    flows_before = (await importer.get("/api/flows")).json()["items"]

    second = await importer.post("/api/templates/import", json=body, headers=CSRF)
    assert second.status_code == 201, second.text
    assert second.json()["install_id"] != first.json()["install_id"]

    flows_after = (await importer.get("/api/flows")).json()["items"]
    assert len(flows_after) == len(flows_before) * 2
    # The renamed copies are visible under names of their own, not silently
    # merged into the first install's.
    assert len({flow["name"] for flow in flows_after}) == len(flows_after)

    inspect = await importer.post("/api/templates/inspect", json=body, headers=CSRF)
    assert inspect.status_code == 200, inspect.text
    # And a third inspect now reports the overlap, which is what the wizard's
    # Names step renders instead of the old dead end.
    assert inspect.json()["collisions"]


# -- The install-time consent gate ------------------------------------------


def _node_yaml() -> str:
    return yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Node",
            "metadata": {"name": "acme-send"},
            "spec": {
                "kind": "custom.acme-send",
                "display_name": "Send to Acme",
                "version": 1,
                "credentials": [{"type": "api_key"}],
                "operation": {
                    "url": "https://api.acme.example/v1/send",
                    "method": "POST",
                    "auth": {"kind": "bearer", "credential_field": "api_key"},
                },
            },
        }
    )


def _reaching_package() -> bytes:
    return _zip_files(
        {
            "template.yaml": _manifest_yaml(["flows/tiny.yaml", "nodes/acme-send.yaml"]),
            "flows/tiny.yaml": _flow_yaml(),
            "nodes/acme-send.yaml": _node_yaml(),
        }
    )


async def test_inspect_reports_what_the_package_will_be_able_to_do(
    importer: httpx.AsyncClient,
) -> None:
    response = await importer.post(
        "/api/templates/inspect", json={"data_base64": _b64(_reaching_package())}, headers=CSRF
    )

    assert response.status_code == 200, response.text
    grants = response.json()["grants"]
    assert [e["host"] for e in grants["endpoints"]] == ["api.acme.example"]
    assert [c["type"] for c in grants["credentials"]] == ["api_key"]
    assert grants["adds"] == [{"kind": "Node", "name": "custom.acme-send", "version": 1}]


async def test_import_without_acknowledgment_is_refused(importer: httpx.AsyncClient) -> None:
    """A package that will call a vendor with your credential does not install
    because someone clicked once — and the refusal carries the summary, so a
    client that has not shown it still can."""
    response = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(_reaching_package())}, headers=CSRF
    )

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "grants_not_acknowledged"
    assert error["detail"]["endpoints"][0]["host"] == "api.acme.example"


async def test_import_proceeds_once_acknowledged(importer: httpx.AsyncClient) -> None:
    response = await importer.post(
        "/api/templates/import",
        json={"data_base64": _b64(_reaching_package()), "acknowledged_grants": True},
        headers=CSRF,
    )

    assert response.status_code == 201, response.text


async def test_a_pure_content_package_needs_no_acknowledgment(
    importer: httpx.AsyncClient,
) -> None:
    """Empty summary, no interstitial: adding a click to installing a flow
    would train people to click through the installs that matter."""
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["flows/tiny.yaml"]),
            "flows/tiny.yaml": _flow_yaml(),
        }
    )

    response = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )

    assert response.status_code == 201, response.text


async def test_the_audit_row_carries_what_was_consented_to(
    importer: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """The pattern: record *what* was agreed to, not merely that agreement
    happened. "They accepted" is unanswerable six months later."""
    response = await importer.post(
        "/api/templates/import",
        json={"data_base64": _b64(_reaching_package()), "acknowledged_grants": True},
        headers=CSRF,
    )
    assert response.status_code == 201, response.text

    from sqlalchemy import text as sql_text

    async with admin_engine.begin() as conn:
        metadata = (
            await conn.execute(
                sql_text(
                    "SELECT metadata FROM audit_log WHERE action = 'template.import'"
                    " ORDER BY created_at DESC LIMIT 1"
                )
            )
        ).scalar_one()

    assert metadata["acknowledged_grants"] is True
    assert metadata["grants"]["endpoints"][0]["host"] == "api.acme.example"
    assert metadata["grants"]["credentials"][0]["type"] == "api_key"


async def test_knowledge_templates_repoint_their_index_step_at_the_installed_kb(
    importer: httpx.AsyncClient,
) -> None:
    """A `kb_id` in a package is the base's *name*, resolved on install.

    Without the slug round trip the param would travel as the exporting
    workspace's uuid and resolve to nothing here — an "Index into knowledge"
    step pointing at a base that does not exist, which fails at run time rather
    than at install, on a schedule, in a week.
    """
    for gallery, kb_slug, flow_slug in (
        ("crawl-to-knowledge", "crawled-pages", "crawl-to-knowledge"),
        ("api-to-knowledge", "api-records", "api-to-knowledge"),
    ):
        resp = await importer.post("/api/templates/import", json={"gallery": gallery}, headers=CSRF)
        assert resp.status_code == 201, f"{gallery}: {resp.text}"
        created = resp.json()
        # The knowledge base travelled with the flow rather than having to exist
        # first, which is what makes the template installable into an empty
        # workspace.
        assert kb_slug in created["knowledge_bases"], gallery

        flow = await importer.get(f"/api/flows/{created['flows'][flow_slug]}")
        index = next(
            node
            for node in flow.json()["definition"]["nodes"]
            if node["type"] == "tamtree.knowledge_upsert"
        )
        assert index["params"]["kb_id"] == created["knowledge_bases"][kb_slug]


async def test_the_knowledge_templates_never_reach_a_vector_store_directly(
    importer: httpx.AsyncClient,
) -> None:
    """asserted on the shipped artefacts rather than only in prose.

    Every vector these workflows write goes through a knowledge base, so the
    embedding model and the store are the base's choice and cannot be
    overridden from the canvas — which is what makes indexing and retrieval
    provably share one vector space.
    """
    for gallery in ("crawl-to-knowledge", "api-to-knowledge"):
        resp = await importer.post("/api/templates/import", json={"gallery": gallery}, headers=CSRF)
        assert resp.status_code == 201, resp.text
        for flow_id in resp.json()["flows"].values():
            flow = await importer.get(f"/api/flows/{flow_id}")
            for node in flow.json()["definition"]["nodes"]:
                assert not node["type"].startswith("tamtree.vectorstore")
                assert node["type"] != "tamtree.embed"
                # Nor may a KB-bound step name a model or a store of its own.
                assert not (set(node["params"]) & {"embed_profile", "vector_store", "collection"})


async def test_the_knowledge_templates_trip_the_existing_code_step_warning(
    importer: httpx.AsyncClient,
) -> None:
    """Both templates carry a Code step, and Code steps are a
    dedicated-instance capability on hosted.

    Nothing new was written for this — `inspect` already flags any node with a
    `code` param and import already refuses without an acknowledgment, which is
    the phase file's "check before inventing copy" answering itself. What this
    pins is that the two templates actually reach that path, so the warning the
    guide points at is one the user genuinely sees.
    """
    for gallery in ("crawl-to-knowledge", "api-to-knowledge"):
        inspected = await importer.post(
            "/api/templates/inspect", json={"gallery": gallery}, headers=CSRF
        )
        assert inspected.status_code == 200, inspected.text
        assert inspected.json()["security"]["code_nodes"], gallery


# -- Every member is based on an agent ------------------------------------


async def test_member_agents_travel_with_the_crew_and_re_point(
    exporter: httpx.AsyncClient, importer: httpx.AsyncClient
) -> None:
    """A crew member's agent is in the export closure like the lead's, and the
    installed member points at the installed agent. The installer pins name versions in
    the exporting workspace, so neither side carries one."""
    seeded = await _seed_closure(exporter)
    researcher = await exporter.post(
        "/api/agents",
        json={"name": "Researcher", "instructions": "Find sources."},
        headers=CSRF,
    )
    assert researcher.status_code == 201, researcher.text
    crew = await exporter.post(
        "/api/flows",
        json={
            "name": "Research crew",
            "definition": {
                "flow_type": "crew",
                "nodes": [
                    {
                        "id": "lead",
                        "type": "tamtree.agent",
                        "position": [0.0, 0.0],
                        "params": {
                            "agent_id": seeded["agent"]["id"],
                            "agent_version_id": str(uuid.uuid4()),
                            "members": [
                                {
                                    "name": "Digger",
                                    "description": "Digs",
                                    "agent_id": researcher.json()["id"],
                                    "agent_version_id": str(uuid.uuid4()),
                                }
                            ],
                        },
                    }
                ],
                "connections": [],
                "nodes_in_order": ["lead"],
            },
        },
        headers=CSRF,
    )
    assert crew.status_code == 201, crew.text

    export = await exporter.get(f"/api/flows/{crew.json()['id']}/export")
    assert export.status_code == 200, export.text
    with zipfile.ZipFile(io.BytesIO(export.content)) as archive:
        flow_doc = yaml.safe_load(archive.read("flows/research-crew.yaml"))
    exported_lead = flow_doc["spec"]["nodes"][0]["params"]
    assert "agent_version_id" not in exported_lead
    assert exported_lead["members"][0]["agent_id"] == "researcher"
    assert "agent_version_id" not in exported_lead["members"][0]

    their_profile = await importer.post(
        "/api/models",
        json={"name": "their chat", "provider": "openai", "model": "gpt-their"},
        headers=CSRF,
    )
    inspect = await importer.post(
        "/api/templates/inspect", json={"data_base64": _b64(export.content)}, headers=CSRF
    )
    slot = inspect.json()["models"][0]["slot"]
    imported = await importer.post(
        "/api/templates/import",
        json={"data_base64": _b64(export.content), "models": {slot: their_profile.json()["id"]}},
        headers=CSRF,
    )
    assert imported.status_code == 201, imported.text
    created = imported.json()
    assert {"support-agent", "researcher"} <= set(created["agents"])

    installed = await importer.get(f"/api/flows/{created['flows']['research-crew']}")
    params = installed.json()["definition"]["nodes"][0]["params"]
    assert "agent_version_id" not in params
    assert params["members"] == [
        {"name": "Digger", "description": "Digs", "agent_id": created["agents"]["researcher"]}
    ]


async def test_a_legacy_package_s_blank_members_become_agents(
    importer: httpx.AsyncClient,
) -> None:
    """A package exported before the rule still carries members written inline.
    They become workspace agents on install, as the migration made them."""
    agent = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Agent",
            "metadata": {"name": "lead"},
            "spec": {"instructions": "Lead the crew."},
        }
    )
    flow = yaml.safe_dump(
        {
            "apiVersion": "tamtree.dev/v1",
            "kind": "Flow",
            "metadata": {"name": "crew", "display_name": "Old crew"},
            "spec": {
                "api_version": "tamtree.dev/v1",
                "flow_type": "crew",
                "nodes": [
                    {
                        "id": "lead",
                        "type": "tamtree.agent",
                        "position": [0.0, 0.0],
                        "params": {
                            "agent_id": "lead",
                            "members": [
                                {
                                    "name": "Researcher",
                                    "description": "Finds things",
                                    "instructions": "Dig deep.",
                                    "builtin_tools": [{"id": "web_fetch"}],
                                }
                            ],
                        },
                    }
                ],
                "connections": [],
                "nodes_in_order": ["lead"],
            },
        }
    )
    package = _zip_files(
        {
            "template.yaml": _manifest_yaml(["agents/lead.yaml", "flows/crew.yaml"]),
            "agents/lead.yaml": agent,
            "flows/crew.yaml": flow,
        }
    )
    resp = await importer.post(
        "/api/templates/import", json={"data_base64": _b64(package)}, headers=CSRF
    )
    assert resp.status_code == 201, resp.text

    installed = await importer.get(f"/api/flows/{resp.json()['flows']['crew']}")
    member = installed.json()["definition"]["nodes"][0]["params"]["members"][0]
    assert set(member) == {"name", "description", "agent_id"}
    created = await importer.get(f"/api/agents/{member['agent_id']}")
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["name"] == "Old crew · Researcher"
    assert body["description"] == "Finds things"
    assert body["instructions"] == "Dig deep."
    assert [entry["id"] for entry in body["builtin_tools"]] == ["web_fetch"]
