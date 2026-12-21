"""Git sync acceptance:

- **round-trip identity** — import a git-sync layout snapshot, export it, import the
  export into a *second* workspace, re-export: the two exports are byte-identical
  (name-based serialization is a fixed point; refs survive re-resolution);
- imported resources are **drafts** (flows carry no active version — triggers
  stay inert) and skills go through the quarantine scan;
- the secret scan blocks secret material at import;
- the `/v1/sync` endpoints require the key's `admin` scope, round-trip over
  HTTP, and are name-based (no credential/model mapping step).
"""

import base64
import uuid
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
import yaml
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_engine.stores import InMemoryObjectStore
from tamtree_kernel import PluginRegistry
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.git_sync import export_workspace, import_workspace
from tamtree_server.platform.app import create_app
from tamtree_server.templates.package_io import TemplateError
from tamtree_server.v1.api import V1Deps
from tamtree_testkit.vectorstore import install_memory_store
from temporalio.client import Client as TemporalClient

CSRF = {"X-Tamtree-Client": "studio"}

_EXAMPLES = Path(__file__).resolve().parents[3] / "examples" / "flows"


class FakeSystemClient:
    async def start_workflow(self, *_: Any, **__: Any) -> Any:
        return object()


@pytest.fixture
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    install_memory_store(reg)
    return reg


@pytest.fixture
def ws_app(app_engine: AsyncEngine, registry: PluginRegistry) -> FastAPI:
    return create_app(
        V1Deps(
            db=app_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            object_store=InMemoryObjectStore(),
            temporal_system=cast(TemporalClient, FakeSystemClient()),
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="p96-test-secret-0123456789abcdef"),
    )


async def _register(ws_app: FastAPI, admin_engine: AsyncEngine, tag: str) -> tuple[str, str]:
    """Register a fresh user; return (its workspace id, its admin api key)."""
    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.post(
            "/api/auth/register",
            json={
                "name": f"Sync {tag}",
                "email": f"sync-{tag}-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert resp.status_code == 201, resp.text
        async with admin_engine.begin() as conn:
            row = (
                await conn.execute(text("SELECT id FROM workspaces ORDER BY created_at DESC"))
            ).first()
            assert row is not None
            ws = str(row.id)
        minted = await client.post(
            "/api/keys", json={"name": f"sync-{tag}", "scopes": ["admin"]}, headers=CSRF
        )
        assert minted.status_code == 201, minted.text
        return ws, minted.json()["key"]


def _tx(engine: AsyncEngine, ws: str) -> Any:
    return _WsTx(engine, ws)


class _WsTx:
    def __init__(self, engine: AsyncEngine, ws: str) -> None:
        self._engine, self._ws = engine, ws

    async def __aenter__(self) -> AsyncConnection:
        self._ctx = self._engine.begin()
        conn = await self._ctx.__aenter__()
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": self._ws}
        )
        return conn

    async def __aexit__(self, *exc: Any) -> None:
        await self._ctx.__aexit__(*exc)


def _env(
    kind: str,
    name: str,
    spec: dict[str, Any],
    display: str | None = None,
    managed_by: str | None = None,
) -> bytes:
    meta: dict[str, Any] = {"name": name}
    if display:
        meta["display_name"] = display
    if managed_by:
        meta["managed_by"] = managed_by
    return yaml.safe_dump(
        {"apiVersion": "tamtree.dev/v1", "kind": kind, "metadata": meta, "spec": spec},
        sort_keys=False,
    ).encode("utf-8")


def _sample_snapshot() -> dict[str, bytes]:
    """A representative snapshot exercising every kind + agent cross-refs."""
    flow_spec = yaml.safe_load(Path(_EXAMPLES / "filter-noop.flow.json").read_text())
    skill_md = (
        "---\nname: greet\ndescription: Greeting helper\n---\nSay hello warmly and briefly.\n"
    )
    return {
        "personas/friendly.yaml": _env("Persona", "friendly", {"content_md": "Be warm."}),
        "policies/no-slang.yaml": _env(
            "Policy", "no-slang", {"content_md": "Avoid slang.", "enforcement": "advisory"}
        ),
        "skills/greet.md": skill_md.encode("utf-8"),
        "knowledge/handbook.yaml": _env(
            "KnowledgeBase",
            "handbook",
            {"description": "Company handbook", "chunk_target_tokens": 800},
        ),
        "models/main-gpt.yaml": _env(
            "ModelProfile",
            "main-gpt",
            {
                "provider": "openai",
                "model": "gpt-4o",
                "params": {},
                "is_default": False,
                "credential": None,
            },
        ),
        "agents/helper.yaml": _env(
            "Agent",
            "helper",
            {
                "instructions": "Help the user.",
                "memory_mode": "long_term",
                "model_tier": None,
                "allow_general_subagents": False,
                "model_profile": "main-gpt",
                "persona": "friendly",
                "skills": ["greet"],
                "knowledge_bases": ["handbook"],
                "policies": ["no-slang"],
                "tools": [],
            },
        ),
        "flows/filter-noop.yaml": _env("Flow", "filter-noop", flow_spec),
    }


async def test_round_trip_is_resource_identical(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws_a, _ = await _register(ws_app, admin_engine, "a")
    ws_b, _ = await _register(ws_app, admin_engine, "b")

    async with _tx(app_engine, ws_a) as conn:
        report = await import_workspace(conn, ws_a, registry, _sample_snapshot())
    # every kind created, nothing updated on a fresh workspace
    assert set(report.created) == {
        "Persona",
        "Policy",
        "Skill",
        "KnowledgeBase",
        "ModelProfile",
        "Agent",
        "Flow",
    }
    assert not report.updated

    async with _tx(app_engine, ws_a) as conn:
        export_a = await export_workspace(conn, registry)
        # imported flow is a draft: no active version registered
        active = (
            await conn.execute(
                text("SELECT active_version_id FROM flows WHERE name = 'filter-noop'")
            )
        ).scalar_one()
    assert active is None
    # the agent's refs came back as names, not ids (name-based sync)
    agent_spec = yaml.safe_load(export_a["agents/helper.yaml"])["spec"]
    assert agent_spec["persona"] == "friendly"
    assert agent_spec["skills"] == ["greet"]
    assert agent_spec["policies"] == ["no-slang"]
    assert agent_spec["model_profile"] == "main-gpt"

    # import A's export into B, re-export → byte-identical (fixed point)
    async with _tx(app_engine, ws_b) as conn:
        await import_workspace(conn, ws_b, registry, export_a)
    async with _tx(app_engine, ws_b) as conn:
        export_b = await export_workspace(conn, registry)
    assert export_a == export_b


def _agent_step_snapshot() -> dict[str, bytes]:
    """The sample snapshot plus a pipeline whose Agent step runs `helper`."""
    snapshot = _sample_snapshot()
    snapshot["flows/nightly-summaries.yaml"] = _env(
        "Flow",
        "nightly-summaries",
        {
            "api_version": "tamtree.dev/v1",
            "flow_type": "pipeline",
            "nodes": [
                {
                    "id": "summarize",
                    "type": "tamtree.agent_step",
                    "position": [0.0, 0.0],
                    "params": {"agent_id": "helper", "prompt": ""},
                }
            ],
            "connections": [],
            "nodes_in_order": ["summarize"],
        },
    )
    return snapshot


async def test_agent_step_reference_round_trips_by_name(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """YAML sync rewrites the Agent step's `agent_id` id↔name like the
    crew lead's — both sides key on `manifest.kind == "ai_root"`, so the step is
    covered without a node-type list to keep in sync. A uuid leaking into the
    export would make the file workspace-specific and break the fixed point."""
    ws_a, _ = await _register(ws_app, admin_engine, "as-a")
    ws_b, _ = await _register(ws_app, admin_engine, "as-b")

    async with _tx(app_engine, ws_a) as conn:
        await import_workspace(conn, ws_a, registry, _agent_step_snapshot())
    async with _tx(app_engine, ws_a) as conn:
        export_a = await export_workspace(conn, registry)

    step = yaml.safe_load(export_a["flows/nightly-summaries.yaml"])["spec"]["nodes"][0]
    assert step["params"]["agent_id"] == "helper"

    async with _tx(app_engine, ws_b) as conn:
        await import_workspace(conn, ws_b, registry, export_a)
    async with _tx(app_engine, ws_b) as conn:
        assert await export_workspace(conn, registry) == export_a


async def test_reimport_updates_by_name_as_new_draft_version(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, _ = await _register(ws_app, admin_engine, "u")
    async with _tx(app_engine, ws) as conn:
        await import_workspace(conn, ws, registry, _sample_snapshot())
    async with _tx(app_engine, ws) as conn:
        report = await import_workspace(conn, ws, registry, _sample_snapshot())
    # second import upserts existing names — no duplicates created
    assert not report.created
    assert set(report.updated) == {
        "Persona",
        "Policy",
        "Skill",
        "KnowledgeBase",
        "ModelProfile",
        "Agent",
        "Flow",
    }
    async with _tx(app_engine, ws) as conn:
        agents = (await conn.execute(text("SELECT count(*) FROM agents"))).scalar_one()
        versions = (await conn.execute(text("SELECT count(*) FROM agent_versions"))).scalar_one()
    assert agents == 1
    assert versions == 2  # the re-import added a new version
    async with _tx(app_engine, ws) as conn:
        sources = (
            (await conn.execute(text("SELECT source FROM flow_draft_revisions"))).scalars().all()
        )
    assert sources == ["push"]  # draft history: a push over an existing flow is recorded


async def test_display_name_never_becomes_the_identity_name(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    # These tables carry no display column, so their `name` IS the sync
    # identity: refs resolve against it and a re-import upserts by it. Writing
    # `display_name` there instead broke both for any resource whose display
    # name differs from its slug — the agent's `handbook` ref stopped resolving
    # (`sync_ref_missing`) and a second import created duplicates.
    snapshot = _sample_snapshot()
    snapshot["knowledge/handbook.yaml"] = _env(
        "KnowledgeBase", "handbook", {"description": "Company handbook"}, display="Company Handbook"
    )
    snapshot["agents/helper.yaml"] = _env(
        "Agent",
        "helper",
        {
            "instructions": "Help the user.",
            "memory_mode": "long_term",
            "allow_general_subagents": False,
            "knowledge_bases": ["handbook"],
        },
        display="The Helper",
    )
    snapshot["flows/filter-noop.yaml"] = _env(
        "Flow",
        "filter-noop",
        yaml.safe_load(Path(_EXAMPLES / "filter-noop.flow.json").read_text()),
        display="Filter (no-op)",
    )

    ws, _ = await _register(ws_app, admin_engine, "d")
    async with _tx(app_engine, ws) as conn:
        await import_workspace(conn, ws, registry, snapshot)
    async with _tx(app_engine, ws) as conn:
        report = await import_workspace(conn, ws, registry, snapshot)

    # Idempotent by slug: the second pass updates, it does not create duplicates.
    assert not report.created
    async with _tx(app_engine, ws) as conn:
        for table, slug in (
            ("knowledge_bases", "handbook"),
            ("agents", "helper"),
            ("flows", "filter-noop"),
        ):
            rows = await conn.execute(
                text(f"SELECT name FROM {table} WHERE workspace_id = :ws"),
                {"ws": ws},
            )
            names = list(rows.scalars().all())
            assert names == [slug], f"{table} stored {names!r}, expected the slug {slug!r}"


async def test_managed_by_code_round_trips(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A push (import) of a `managed_by: code` flow stamps the field on
    the flow row, and a pull (export) re-emits it in valid YAML. A push
    that drops the field reasserts studio-managed (the repo is the source)."""
    ws, _ = await _register(ws_app, admin_engine, "m")
    flow_spec = yaml.safe_load(Path(_EXAMPLES / "filter-noop.flow.json").read_text())

    async with _tx(app_engine, ws) as conn:
        await import_workspace(
            conn,
            ws,
            registry,
            {"flows/coded.yaml": _env("Flow", "coded", flow_spec, managed_by="code")},
        )
        stored = (
            await conn.execute(text("SELECT managed_by FROM flows WHERE name = 'coded'"))
        ).scalar_one()
    assert stored == "code"

    # export re-emits the provenance in the envelope metadata
    async with _tx(app_engine, ws) as conn:
        export = await export_workspace(conn, registry)
    meta = yaml.safe_load(export["flows/coded.yaml"])["metadata"]
    assert meta["managed_by"] == "code"

    # a subsequent push without the field clears it back to studio-managed
    async with _tx(app_engine, ws) as conn:
        await import_workspace(
            conn, ws, registry, {"flows/coded.yaml": _env("Flow", "coded", flow_spec)}
        )
        stored = (
            await conn.execute(text("SELECT managed_by FROM flows WHERE name = 'coded'"))
        ).scalar_one()
    assert stored is None
    # …and the export no longer carries the key (exclude_none)
    async with _tx(app_engine, ws) as conn:
        export = await export_workspace(conn, registry)
    assert "managed_by" not in yaml.safe_load(export["flows/coded.yaml"])["metadata"]


async def test_import_rejects_secret_material(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, _ = await _register(ws_app, admin_engine, "s")
    snapshot = _sample_snapshot()
    snapshot["skills/leaky.md"] = (
        b"---\nname: leaky\ndescription: bad\n---\n"
        b"aws_secret_access_key = wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY\n"
    )
    with pytest.raises(TemplateError) as excinfo:
        async with _tx(app_engine, ws) as conn:
            await import_workspace(conn, ws, registry, snapshot)
    assert excinfo.value.code == "secret_material_found"


async def test_v1_sync_endpoints_require_admin_and_round_trip(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws_a, key_a = await _register(ws_app, admin_engine, "api-a")
    async with _tx(app_engine, ws_a) as conn:
        await import_workspace(conn, ws_a, registry, _sample_snapshot())

    transport = httpx.ASGITransport(app=ws_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # register on this client so it holds a session cookie to mint keys with
        reg = await client.post(
            "/api/auth/register",
            json={
                "name": "Sync reader",
                "email": f"sync-reader-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert reg.status_code == 201, reg.text

        # pin the /v1 workspace to A's, then export over A's admin key
        ws_app.state.v1.workspace_id = ws_a
        export = await client.get("/v1/sync/export", headers={"Authorization": f"Bearer {key_a}"})
        assert export.status_code == 200, export.text
        assert export.headers["content-type"] == "application/zip"

        # a non-admin key is refused (scope enforcement)
        minted = await client.post(
            "/api/keys", json={"name": "reader", "scopes": ["read:runs"]}, headers=CSRF
        )
        assert minted.status_code == 201, minted.text
        forbidden = await client.get(
            "/v1/sync/export", headers={"Authorization": f"Bearer {minted.json()['key']}"}
        )
        assert forbidden.status_code == 403

        # import the exported archive into a fresh workspace B over its key
        ws_b, key_b = await _register(ws_app, admin_engine, "api-b")
        ws_app.state.v1.workspace_id = ws_b
        body = {"data_base64": base64.b64encode(export.content).decode("ascii")}
        imported = await client.post(
            "/v1/sync/import", json=body, headers={"Authorization": f"Bearer {key_b}"}
        )
        assert imported.status_code == 200, imported.text
        report = imported.json()
        assert "filter-noop" in report["created"]["Flow"]
        assert not report["updated"]


# -- A repo is just another author, and version discipline applies to it ---

_SOURCE_SPEC: dict[str, Any] = {
    "kind": "acme-tickets",
    "display_name": "Acme Tickets",
    "params": [{"name": "project", "label": "Project", "type": "string", "required": True}],
    "credentials": [{"type": "api_key"}],
    "operation": {
        "url": "https://api.acme.example/v2/projects/{param.project}/tickets",
        "auth": {"kind": "bearer", "credential_field": "api_key"},
        "response": {"record_path": "data.items"},
    },
    "records": {"id_key": "id", "embed_keys": ["subject", "body"]},
}


def _source_snapshot(spec: dict[str, Any]) -> dict[str, bytes]:
    return {"knowledge-sources/acme-tickets.yaml": _env("KnowledgeSource", "acme-tickets", spec)}


async def test_sync_refuses_a_changed_source_spec_at_the_same_version(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Over git sync. "It came from the repo" is not a licence to change
    behaviour under flows that already resolve this kind by name."""
    ws, _ = await _register(ws_app, admin_engine, "syncver")
    async with _tx(app_engine, ws) as conn:
        await import_workspace(conn, ws, registry, _source_snapshot(_SOURCE_SPEC))

    changed = {**_SOURCE_SPEC, "records": {"id_key": "ticket_id", "embed_keys": ["subject"]}}
    with pytest.raises(TemplateError) as excinfo:
        async with _tx(app_engine, ws) as conn:
            await import_workspace(conn, ws, registry, _source_snapshot(changed))
    assert excinfo.value.code == "spec_version_not_bumped"
    assert "acme-tickets" in excinfo.value.message


async def test_sync_accepts_a_changed_source_spec_that_bumps(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    ws, _ = await _register(ws_app, admin_engine, "syncbump")
    async with _tx(app_engine, ws) as conn:
        await import_workspace(conn, ws, registry, _source_snapshot(_SOURCE_SPEC))

    bumped = {**_SOURCE_SPEC, "display_name": "Acme Tickets (EU)", "version": 2}
    async with _tx(app_engine, ws) as conn:
        report = await import_workspace(conn, ws, registry, _source_snapshot(bumped))
    assert "acme-tickets" in report.updated["KnowledgeSource"]


async def test_an_unchanged_source_re_syncs_cleanly(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """Routine reconciliation — the same file applied twice — must not trip the
    rule, or every unchanged sync run would fail."""
    ws, _ = await _register(ws_app, admin_engine, "syncnoop")
    for _ in range(2):
        async with _tx(app_engine, ws) as conn:
            await import_workspace(conn, ws, registry, _source_snapshot(_SOURCE_SPEC))


async def test_a_role_backed_model_binds_to_each_workspace_s_own_connection(
    ws_app: FastAPI, app_engine: AsyncEngine, admin_engine: AsyncEngine, registry: PluginRegistry
) -> None:
    """A Bedrock model that signs in through a shared AWS role connection
    exports the connection's *name*, and an import binds it to the target
    workspace's connection of that name: never a copied secret, never the
    source workspace's row, and the connection itself is left as it was."""
    ws_a, _ = await _register(ws_app, admin_engine, "role-a")
    ws_b, _ = await _register(ws_app, admin_engine, "role-b")
    connections: dict[str, str] = {}
    for ws in (ws_a, ws_b):
        connections[ws] = str(uuid.uuid4())
        async with _tx(app_engine, ws) as conn:
            await conn.execute(
                text(
                    "INSERT INTO credentials (id, workspace_id, name, type, data_enc)"
                    " VALUES (:id, :ws, 'aws-prod', 'aws_role', :data)"
                ),
                {"id": connections[ws], "ws": ws, "data": b"sealed"},
            )
    snapshot = {
        "models/bedrock-haiku.yaml": _env(
            "ModelProfile",
            "bedrock-haiku",
            {
                "provider": "bedrock",
                "model": "us.anthropic.claude-haiku-4-5",
                "params": {"aws_region_name": "eu-west-1"},
                "is_default": False,
                "credential": "aws-prod",
            },
        )
    }

    async with _tx(app_engine, ws_a) as conn:
        await import_workspace(conn, ws_a, registry, snapshot)
    async with _tx(app_engine, ws_a) as conn:
        export_a = await export_workspace(conn, registry)
    assert yaml.safe_load(export_a["models/bedrock-haiku.yaml"])["spec"]["credential"] == (
        "aws-prod"
    )

    async with _tx(app_engine, ws_b) as conn:
        await import_workspace(conn, ws_b, registry, export_a)
    async with _tx(app_engine, ws_b) as conn:
        bound = (
            await conn.execute(
                text(
                    "SELECT p.credential_id, c.type, c.data_enc FROM model_profiles p"
                    " JOIN credentials c ON c.id = p.credential_id"
                    " WHERE p.name = 'bedrock-haiku'"
                )
            )
        ).one()
        assert await export_workspace(conn, registry) == export_a
    assert str(bound.credential_id) == connections[ws_b]
    assert (bound.type, bytes(bound.data_enc)) == ("aws_role", b"sealed")
