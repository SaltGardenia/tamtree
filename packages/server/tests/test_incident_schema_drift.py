"""The incident this work came from, end to end on the real stack.

Every earlier phase was verified against something stood in for: the Temporal
tests raise a hand-built `sqlalchemy -> asyncpg` chain, `test_errorstore.py`
classifies a real driver error but outside a run, `test_worklog.py` reads the
log of neither. This file is the closing check that they compose. The database
really is missing what migration 0072 adds, the query that trips over it is the
resolver's own, and everything downstream is the production object: the
boundary, the run store, the report table, the Redis stream, the run poll, the
`tamtree errors` CLI, the boot preflight.

The one double left is the segment runner, because the harness behind it needs
a model provider. It does what `crew_config_from_flow` does — re-read the
published definition, find the `ai_root` node, resolve its `agent_id` through
`PostgresAgentResolver` — which is the call the incident died in.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar

import httpx
import pytest
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_CREW, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.temporal import create_worker
from tamtree_engine.worklog import install_worker_log_hygiene
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.agents.resolver import PostgresAgentResolver
from tamtree_server.cli import main as cli_main
from tamtree_server.db.preflight import (
    SKIP_ENV_VAR,
    SchemaDriftError,
    check_schema_revision,
    head_revision,
)
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.error_store import PostgresErrorReporter
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.client import WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

#: What the tenant must never be shown, and what the operator must be able to
#: read. One list, asserted in both directions.
INTERNALS = ("allow_autonomous", "agent_tools", "SELECT", "Traceback", "asyncpg")


class AgentRootNode:
    """Registry stand-in for the crew's Agent root, under the real
    `tamtree.agent` type so crew validation accepts the flow."""

    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "tamtree.agent",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            # Declared because validates params against the manifest at
            # publish, and this flow's whole point is that it references an
            # agent by id.
            "params": [{"name": "agent_id", "label": "Agent", "type": "string"}],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


def _crew_definition(agent_id: str | None) -> dict[str, Any]:
    """A crew flow whose lead either references a standalone agent (the
    incident's shape) or carries its config inline (the healthy neighbour —
    nothing for it to resolve, so nothing for it to trip over). Publish
    refuses an inline lead now, so the neighbour is a version published
    before it, which still runs: see `_legacy_published_flow`."""
    params: dict[str, Any] = {"agent_id": agent_id} if agent_id else {}
    lead = {"id": "lead", "type": "tamtree.agent", "position": [0.0, 0.0], "params": params}
    return {
        "flow_type": "crew",
        "nodes": [lead],
        "connections": [],
        "nodes_in_order": ["lead"],
    }


class ResolvingRunner:
    """SegmentRunner that resolves the crew's agent the way the harness does.

    Deliberately no other behavior: the segment answers immediately, so the
    only thing that can fail is the resolver's query — which is the whole
    point of the scenario.
    """

    def __init__(self, flows: PostgresFlowProvider, agents: PostgresAgentResolver) -> None:
        self._flows = flows
        self._agents = agents
        self.attempts: list[str] = []

    async def run_segment(
        self,
        segment: dict[str, Any],
        *,
        heartbeat: Callable[..., None],
        reserve: Callable[[float], Awaitable[bool]] | None = None,
    ) -> dict[str, Any]:
        heartbeat()
        run = segment["run"]
        self.attempts.append(str(run["run_id"]))
        definition = await self._flows.load(
            str(run["workspace_id"]), str(run["flow_id"]), int(run["flow_version"])
        )
        agent_id = definition.nodes[0].params.get("agent_id")
        if agent_id:
            await self._agents.resolve_agent(str(run["workspace_id"]), str(agent_id))
        return {"kind": "final_answer", "turns_used": 1, "answer": "done"}

    # The rest of the `SegmentRunner` seam: never reached here (no memory
    # extraction without a model, no privacy erase in this scenario), but the
    # protocol is what `RuntimeContext.crew` accepts.
    async def extract_memory(self, payload: dict[str, Any]) -> None:
        return None

    async def erase_threads(self, workspace_id: str, conversation_ids: list[str]) -> None:
        return None


# -- the database the incident happened on ------------------------------------


@pytest.fixture
async def drifted_agent_tools(admin_engine: AsyncEngine) -> AsyncIterator[None]:
    """`agent_tools` as it was before migration 0072 was applied.

    Dropping the column rather than downgrading alembic: a downgrade to 0071
    would also take 0083's `error_reports` with it, and this scenario is
    precisely about what that table catches. Restored in a `finally` because
    the container is session-scoped — a test that leaves the schema broken
    breaks every test after it.
    """
    async with admin_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE agent_tools DROP COLUMN allow_autonomous"))
    try:
        yield
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(
                text(
                    "ALTER TABLE agent_tools"
                    " ADD COLUMN allow_autonomous boolean NOT NULL DEFAULT false"
                )
            )


@pytest.fixture(scope="module")
async def temporal_env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture(scope="module")
def registry() -> PluginRegistry:
    reg = PluginRegistry()
    reg.discover()
    root = AgentRootNode()
    reg.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    return reg


async def _seed_agent_with_a_tool(engine: AsyncEngine, workspace_id: str) -> str:
    """A workspace with one agent and one tool attached to it — the minimum
    that makes the resolver read `agent_tools`.

    The attachment is inserted without naming `allow_autonomous` so the seed
    works whether or not the column is there; the drift is introduced after.
    """
    agent_id, version_id, tool_id = (str(uuid.uuid4()) for _ in range(3))
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO tools (id, workspace_id, name, kind, side_effecting, entrypoint)"
                " VALUES (:id, :ws, :name, CAST('native' AS tool_kind), false, 'do.thing')"
            ),
            {"id": tool_id, "ws": workspace_id, "name": f"tool-{tool_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO agents (id, workspace_id, name) VALUES (:id, :ws, 'Lead')"),
            {"id": agent_id, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_versions (id, workspace_id, agent_id, version, instructions)"
                " VALUES (:id, :ws, :aid, 1, 'Be helpful.')"
            ),
            {"id": version_id, "ws": workspace_id, "aid": agent_id},
        )
        await conn.execute(
            text(
                "INSERT INTO agent_tools (id, workspace_id, agent_version_id, tool_id,"
                " attach_order) VALUES (:id, :ws, :vid, :tid, 0)"
            ),
            {"id": str(uuid.uuid4()), "ws": workspace_id, "vid": version_id, "tid": tool_id},
        )
        await conn.execute(
            text("UPDATE agents SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": agent_id},
        )
    return agent_id


# -- the scenario -------------------------------------------------------------


@dataclass
class Incident:
    """What one run of the scenario left behind, on every surface at once."""

    workspace_id: str
    run_id: str
    polled: dict[str, Any] = field(default_factory=dict)
    row: dict[str, Any] = field(default_factory=dict)
    events: list[Any] = field(default_factory=list)
    warnings: list[logging.LogRecord] = field(default_factory=list)
    healthy_status: str = ""
    attempts: list[str] = field(default_factory=list)

    @property
    def error(self) -> dict[str, Any]:
        error = self.polled.get("error")
        assert isinstance(error, dict), self.polled
        return error

    @property
    def polled_text(self) -> str:
        """The poll response as the tenant's browser receives it — asserted
        against as one string, because a leak anywhere in it is a leak."""
        return json.dumps(self.polled)


async def _api(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


async def _published_flow(api: httpx.AsyncClient, name: str, agent_id: str | None) -> str:
    created = await api.post(
        "/v1/flows", json={"name": name, "definition": _crew_definition(agent_id)}
    )
    assert created.status_code == 201, created.text
    flow_id = str(created.json()["id"])
    published = await api.post(f"/v1/flows/{flow_id}/publish")
    assert published.status_code == 200, published.text
    return flow_id


async def _legacy_published_flow(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, workspace_id: str, name: str
) -> str:
    """A crew whose live version has an inline lead — published before
    refused one, so written here as Publish wrote it then."""
    definition = _crew_definition(None)
    created = await api.post(
        "/v1/flows", json={"name": name, "definition": definition, "publish": False}
    )
    assert created.status_code == 201, created.text
    flow_id, version_id = str(created.json()["id"]), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO flow_versions (id, workspace_id, flow_id, version, definition, status)"
                " VALUES (:id, :ws, :fid, 1, CAST(:definition AS jsonb), 'published')"
            ),
            {
                "id": version_id,
                "ws": workspace_id,
                "fid": flow_id,
                "definition": json.dumps(definition),
            },
        )
        await conn.execute(
            text("UPDATE flows SET active_version_id = :vid WHERE id = :id"),
            {"vid": version_id, "id": flow_id},
        )
    return flow_id


async def _start_run(api: httpx.AsyncClient, flow_id: str) -> tuple[str, str]:
    conversation = await api.post("/v1/conversations", json={"flow_id": flow_id})
    assert conversation.status_code == 201, conversation.text
    conversation_id = str(conversation.json()["id"])
    message = await api.post(
        f"/v1/conversations/{conversation_id}/message", json={"content": "hello"}
    )
    assert message.status_code == 202, message.text
    run_id = str(message.json()["run_id"])
    return run_id, f"conv-{conversation_id}-{run_id}"


async def _run_row(engine: AsyncEngine, workspace_id: str, run_id: str) -> dict[str, Any]:
    async with engine.begin() as conn:
        await conn.execute(
            text("SELECT set_config('app.workspace_id', :ws, true)"), {"ws": workspace_id}
        )
        row = (
            await conn.execute(
                text("SELECT status, error FROM runs WHERE id = :id"), {"id": run_id}
            )
        ).first()
    assert row is not None
    return {"status": row.status, "error": row.error}


async def _stream(redis_client: Redis, run_id: str) -> list[Any]:
    """Everything an SSE client would have received, replayed from the start."""
    stream = RedisRunEventStream(redis_client)
    collected: list[Any] = []

    async def read() -> None:
        async for _entry_id, event in stream.subscribe(run_id, block_ms=100):
            collected.append(event)

    await asyncio.wait_for(read(), timeout=30)
    return collected


@pytest.fixture
async def incident(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    redis_client: Redis,
    drifted_agent_tools: None,
    caplog: pytest.LogCaptureFixture,
) -> AsyncIterator[Incident]:
    """Run the incident once, against everything real, and record what it left.

    Sequenced exactly as asks: the drifting run first, then a healthy run
    on the same still-running worker — "the worker keeps serving" is not
    observable any other way.
    """
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'incident', :slug)"),
            {"id": workspace_id, "slug": f"incident-{workspace_id[:8]}"},
        )
    agent_id = await _seed_agent_with_a_tool(admin_engine, workspace_id)

    flows = PostgresFlowProvider(engine_role_engine)
    runner = ResolvingRunner(flows, PostgresAgentResolver(engine_role_engine))
    worker_ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=flows,
        runs=PostgresRunStore(engine_role_engine),
        errors=PostgresErrorReporter(engine_role_engine),
        events=RedisRunEventStream(redis_client),
        crew=runner,
    )
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=workspace_id,
            temporal=temporal_env.client,
            events=RedisRunEventStream(redis_client),
        )
    )

    install_worker_log_hygiene()  # what `run_worker` does at boot
    caplog.set_level(logging.WARNING)
    record = Incident(workspace_id=workspace_id, run_id="")
    async with (
        await _api(app) as api,
        create_worker(temporal_env.client, worker_ctx, TQ_CREW),
    ):
        drifting = await _published_flow(api, "incident-crew", agent_id)
        record.run_id, workflow_id = await _start_run(api, drifting)
        with pytest.raises(WorkflowFailureError):
            await temporal_env.client.get_workflow_handle(workflow_id).result()

        healthy = await _legacy_published_flow(api, admin_engine, workspace_id, "healthy-crew")
        healthy_run, healthy_workflow = await _start_run(api, healthy)
        await temporal_env.client.get_workflow_handle(healthy_workflow).result()

        polled = await api.get(f"/v1/runs/{record.run_id}")
        assert polled.status_code == 200, polled.text
        record.polled = polled.json()
        # Read the neighbour's outcome off the same surface a tenant would,
        # rather than off an untyped workflow handle's decoded payload.
        neighbour = await api.get(f"/v1/runs/{healthy_run}")
        assert neighbour.status_code == 200, neighbour.text
        record.healthy_status = str(neighbour.json()["status"])

    record.row = await _run_row(admin_engine, workspace_id, record.run_id)
    record.events = await _stream(redis_client, record.run_id)
    record.attempts = list(runner.attempts)
    record.warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    yield record


async def test_the_incident_costs_one_attempt_one_log_line_and_no_other_run(
    incident: Incident,
) -> None:
    """Together. Before this work the same missing column
    produced three attempts and three ~100-line tracebacks per run, which is
    what made it read as "the worker is down" rather than "one query is
    wrong"."""
    # The segment ran once for this run. `run_crew_segment` retries three times
    # by policy; a non-retryable classification short-circuits that.
    assert incident.attempts.count(incident.run_id) == 1, incident.attempts

    ours = [r for r in incident.warnings if "run activity failed" in r.getMessage()]
    assert len(ours) == 1, [r.getMessage() for r in incident.warnings]
    line = ours[0].getMessage()
    assert "code=platform.schema_drift" in line
    assert "category=platform" in line
    assert f"run={incident.run_id}" in line
    assert "attempt=1" in line

    for warning in incident.warnings:  # the traceback rides at DEBUG, nowhere else
        assert "allow_autonomous" not in warning.getMessage()
        assert warning.exc_info is None

    # …and the worker went on serving the next run as if nothing had happened.
    assert incident.healthy_status == "succeeded"


async def test_the_run_is_terminal_and_says_the_fault_was_not_the_tenants(
    incident: Incident,
) -> None:
    """On the tenant's own surfaces: the run row and its poll."""
    assert incident.row["status"] == "failed"
    assert incident.polled["status"] == "failed"

    error = incident.error
    assert error["code"] == "platform.schema_drift"
    assert error["category"] == "platform"
    assert error["ref"].startswith("ERR-")
    assert error["ref"] in error["message"]  # quotable in a support ticket
    assert "not caused by your workflow configuration" in error["message"].lower()

    # Nothing of the query, the driver or the frames reaches either surface.
    for surface in (str(incident.row["error"]), incident.polled_text):
        for leak in INTERNALS:
            assert leak not in surface, surface


async def test_the_stream_carried_the_same_verdict_as_the_poll(incident: Incident) -> None:
    """The convergence property, on the real Redis stream: a client that
    watched the run live and a client that polled after it ended are told the
    same thing, by construction — `finalize_run` publishes what it wrote."""
    failures = [event for event in incident.events if event.event == "run_failed"]
    assert len(failures) == 1
    failed = failures[0]
    assert failed.error_code == incident.error["code"]
    assert failed.category == incident.error["category"]
    assert failed.ref == incident.error["ref"]
    for leak in INTERNALS:
        assert leak not in failed.model_dump_json()


async def test_the_reference_resolves_to_the_query_that_actually_failed(
    incident: Incident,
    migrated_db: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """and the payoff for the ref: the operator reads, through the owner
    connection, exactly what the tenant was spared — the real driver class, the
    real column name, the real frames."""
    monkeypatch.setenv("TAMTREE_DATABASE_URL", migrated_db)
    ref = incident.error["ref"]

    assert await asyncio.to_thread(cli_main, ["errors", "show", ref]) == 0
    printed = capsys.readouterr().out
    assert ref in printed
    assert incident.run_id in printed
    assert incident.workspace_id in printed
    assert "run_crew_segment" in printed
    assert "UndefinedColumnError" in printed
    assert "allow_autonomous" in printed
    assert "Traceback (most recent call last)" in printed


async def test_the_worker_would_have_refused_to_boot_against_this_database(
    admin_engine: AsyncEngine, drifted_agent_tools: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Step 4: the whole scenario above is what the preflight
    exists to prevent. A worker only reaches it by being told to."""
    head = head_revision()
    async with admin_engine.begin() as conn:
        previous = (
            await conn.execute(text("SELECT version_num FROM alembic_version"))
        ).scalar_one()
        await conn.execute(text("UPDATE alembic_version SET version_num = '0071'"))
    try:
        monkeypatch.setenv(SKIP_ENV_VAR, "1")
        await check_schema_revision(admin_engine, component="worker", fatal=True)  # told to

        monkeypatch.delenv(SKIP_ENV_VAR)
        with pytest.raises(SchemaDriftError) as raised:
            await check_schema_revision(admin_engine, component="worker", fatal=True)
    finally:
        async with admin_engine.begin() as conn:
            await conn.execute(text("UPDATE alembic_version SET version_num = :v"), {"v": previous})

    message = str(raised.value)
    assert "0071" in message and str(head) in message
    assert "uv run tamtree db upgrade" in message  # the remedy, not just the diagnosis
