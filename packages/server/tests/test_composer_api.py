"""Phase-2 acceptance: the composer surface end to end — session-auth
`POST …/composer/message` -> Postgres -> Temporal (time-skipping) -> a tq-crew
worker running a scripted `ComposerRunner` behind the seam -> the SSE stream
the panel tails.

What these pin down beyond the happy path: a composer turn writes **no** run
row (it is an editing session, not a run), the Redis workspace claim
is what isolates a turn id across tenants, `Last-Event-ID` reconstructs the
whole `flow_edit` sequence after a reconnect, and every failure path still
terminates the stream so the panel can never hang.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from argon2 import PasswordHasher
from fastapi import FastAPI
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import TQ_CREW, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.temporal import create_worker
from tamtree_kernel import PluginRegistry
from tamtree_kernel.events import (
    ComposerDoneEvent,
    FlowEditEvent,
    RunCompleteEvent,
    RunEvent,
)
from tamtree_server.agents.composer_api import COMPOSER_INPUT_KEY
from tamtree_server.auth.session import AuthDeps
from tamtree_server.flows.provider import PostgresFlowProvider
from tamtree_server.platform.app import create_app
from tamtree_server.runs.events import RedisRunEventStream
from tamtree_server.runs.store import PostgresRunStore
from tamtree_server.v1.api import V1Deps
from temporalio.client import WorkflowExecutionStatus
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

CSRF = {"X-Tamtree-Client": "studio"}

DRAFT_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [{"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]}],
    "connections": [],
    "nodes_in_order": ["start"],
}

COMPOSED_DEFINITION: dict[str, Any] = {
    "flow_type": "pipeline",
    "nodes": [
        {"id": "start", "type": "tamtree.manual_trigger", "position": [0.0, 0.0]},
        {
            "id": "set_1",
            "type": "tamtree.set",
            "position": [1.0, 0.0],
            "params": {"fields": {"greeting": "hello"}},
        },
    ],
    "connections": [{"from_node": "start", "to_node": "set_1"}],
    "nodes_in_order": ["start", "set_1"],
}


#: A crew whose lead and one member the Composer asked new agents for.
CREW_WITH_NEW_AGENTS: dict[str, Any] = {
    "flow_type": "crew",
    "nodes": [
        {
            "id": "agent_1",
            "type": "tamtree.agent",
            "position": [0.0, 0.0],
            "params": {
                "new_agent": {"description": "Runs the desk.", "instructions": "Lead the desk."},
                "members": [
                    {
                        "name": "Researcher",
                        "description": "Finds sources.",
                        "new_agent": {
                            "instructions": "Find three sources.",
                            "builtin_tools": [{"id": "current_datetime"}],
                        },
                    }
                ],
            },
        }
    ],
    "connections": [],
    "nodes_in_order": ["agent_1"],
}


class ScriptedComposerRunner:
    """`ComposerRunner` double: replays a fixed event script onto the turn's
    stream, exactly as the real runner does, then returns counters.

    `documents` records every turn input document it read, so the tests can
    assert what the API actually parked in the object store."""

    def __init__(self, events: RedisRunEventStream, store: InMemoryObjectStore) -> None:
        self._events = events
        self._store = store
        self.documents: list[dict[str, Any]] = []

    async def _publish(self, event: RunEvent, workspace_id: str) -> None:
        await self._events.publish(event, workspace_id=workspace_id)

    async def run_turn(
        self, turn: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        heartbeat()
        workspace_id, turn_id = str(turn["workspace_id"]), str(turn["turn_id"])
        document = await self._store.get_json(
            COMPOSER_INPUT_KEY.format(workspace_id=workspace_id, turn_id=turn_id)
        )
        assert document is not None, "the API must park the turn's input document"
        self.documents.append(document)

        now = datetime.now(UTC)
        for revision, (op, node_id, summary) in enumerate(
            [
                ("add_node", "set_1", 'Added "Set" as set_1'),
                ("add_connection", None, "Connected start.main → set_1.main"),
            ],
            start=1,
        ):
            await self._publish(
                FlowEditEvent(
                    run_id=turn_id,
                    seq=0,
                    ts=now,
                    op=op,  # type: ignore[arg-type]
                    node_id=node_id,
                    summary=summary,
                    detail={},
                    revision=revision,
                ),
                workspace_id,
            )
        await self._publish(
            ComposerDoneEvent(
                run_id=turn_id,
                seq=0,
                ts=now,
                status="applied",
                definition=COMPOSED_DEFINITION,
                open_items=["connect a credential to Set"],
                revision=2,
            ),
            workspace_id,
        )
        await self._publish(
            RunCompleteEvent(
                run_id=turn_id,
                seq=0,
                ts=now,
                status="succeeded",
                output_ref=None,
                duration_ms=1,
                total_cost_usd=0.0,
            ),
            workspace_id,
        )
        await self._events.close_run(turn_id)
        return {
            "status": "applied",
            "revision": 2,
            "open_items": ["connect a credential to Set"],
            "tokens_in": 10,
            "tokens_out": 4,
            "cost_usd": 0.0,
        }


class CrashingComposerRunner:
    """The failure the runner cannot narrate itself (no input doc, no profile,
    a lost worker) — `fail_composer_turn` is the only thing that can close the
    stream, which is exactly what the test checks."""

    async def run_turn(
        self, turn: dict[str, Any], *, heartbeat: Callable[[], None]
    ) -> dict[str, Any]:
        raise RuntimeError("provider exploded: sk-secret-should-not-surface")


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
    reg.discover()  # real tamtree-nodes plugin via entry points
    return reg


@pytest.fixture
def object_store() -> InMemoryObjectStore:
    return InMemoryObjectStore()


@pytest.fixture
def events(redis_client: Redis) -> RedisRunEventStream:
    return RedisRunEventStream(redis_client)


@pytest.fixture
def runner(
    events: RedisRunEventStream, object_store: InMemoryObjectStore
) -> ScriptedComposerRunner:
    return ScriptedComposerRunner(events, object_store)


def _app(
    *,
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    db: AsyncEngine,
    app_engine: AsyncEngine,
    events: RedisRunEventStream,
    object_store: InMemoryObjectStore,
) -> FastAPI:
    return create_app(
        V1Deps(
            db=db,
            registry=registry,
            workspace_id=str(uuid.uuid4()),  # /v1 bootstrap ws; studio ignores it
            temporal=temporal_env.client,
            # The composer runs on the system namespace (composing is not a
            # run); the time-skipping environment has one client for both.
            temporal_system=temporal_env.client,
            events=events,
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="composer-test-secret-0123456789abcdef"),
    )


@pytest.fixture
async def stack(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    events: RedisRunEventStream,
    object_store: InMemoryObjectStore,
    runner: ScriptedComposerRunner,
) -> AsyncIterator[FastAPI]:
    """API + a live tq-crew worker whose composer seam is the scripted double.
    The object store is shared: the API writes the turn document, the worker
    reads it back — as the file:// volume is in dev."""
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=object_store,
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
        events=events,
        composer=runner,
    )
    app = _app(
        temporal_env=temporal_env,
        registry=registry,
        db=engine_role_engine,
        app_engine=app_engine,
        events=events,
        object_store=object_store,
    )
    async with create_worker(temporal_env.client, ctx, TQ_CREW):
        yield app


@pytest.fixture
async def api(stack: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Composer Tester",
                "email": f"composer-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


@pytest.fixture
async def app_api(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    app_engine: AsyncEngine,
    events: RedisRunEventStream,
    object_store: InMemoryObjectStore,
) -> AsyncIterator[httpx.AsyncClient]:
    """`api` on the app role, as production wires the studio, and without a
    worker: creating agents writes rows the engine role may not."""
    app = _app(
        temporal_env=temporal_env,
        registry=registry,
        db=app_engine,
        app_engine=app_engine,
        events=events,
        object_store=object_store,
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Composer Agents Tester",
                "email": f"composer-agents-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        yield client


async def _workspace_id(api: httpx.AsyncClient) -> str:
    return str((await api.get("/api/auth/me")).json()["workspace_id"])


async def _create_flow(api: httpx.AsyncClient, name: str = "composer flow") -> str:
    response = await api.post(
        "/api/flows", json={"name": name, "definition": DRAFT_DEFINITION}, headers=CSRF
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


async def _seed_profile(
    admin_engine: AsyncEngine, workspace_id: str, *, name: str = "default", is_default: bool = True
) -> str:
    profile_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_profiles (id, workspace_id, name, provider, model, is_default)"
                " VALUES (:id, :ws, :name, 'fake', 'fake-model', :is_default)"
            ),
            {"id": profile_id, "ws": workspace_id, "name": name, "is_default": is_default},
        )
    return profile_id


async def _message(api: httpx.AsyncClient, flow_id: str, **overrides: Any) -> httpx.Response:
    body: dict[str, Any] = {"content": "add a Set step", "definition": DRAFT_DEFINITION}
    body.update(overrides)
    return await api.post(f"/api/flows/{flow_id}/composer/message", json=body, headers=CSRF)


async def _collect_stream(
    api: httpx.AsyncClient, flow_id: str, turn_id: str, *, after: str | None = None
) -> list[tuple[str, str, dict[str, Any]]]:
    """Tail the turn's SSE stream to its terminal event; return
    (id, event name, data) triples."""
    url = f"/api/flows/{flow_id}/composer/turns/{turn_id}/stream"
    if after is not None:
        url = f"{url}?after={after}"
    frames: list[tuple[str, str, dict[str, Any]]] = []
    async with api.stream("GET", url, timeout=30.0) as response:
        assert response.status_code == 200, await response.aread()
        entry_id = name = None
        async for line in response.aiter_lines():
            if line.startswith("id: "):
                entry_id = line[4:]
            elif line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                assert entry_id is not None and name is not None
                frames.append((entry_id, name, json.loads(line[6:])))
                if name in {"run_complete", "run_failed"}:
                    return frames
    return frames


async def _run_row_count(admin_engine: AsyncEngine, workspace_id: str) -> int:
    async with admin_engine.begin() as conn:
        return int(
            (
                await conn.execute(
                    text("SELECT count(*) FROM runs WHERE workspace_id = :ws"),
                    {"ws": workspace_id},
                )
            ).scalar_one()
        )


# -- 1. happy path -------------------------------------------------------------


async def test_message_streams_edits_and_composed_definition(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    runner: ScriptedComposerRunner,
) -> None:
    """POST -> 202; the stream carries the edit chips, then the composed
    definition, then closes. The turn document holds what the worker needs."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)

    accepted = await _message(api, flow_id, selected_node_id="start")
    assert accepted.status_code == 202, accepted.text
    turn_id = accepted.json()["turn_id"]

    frames = await _collect_stream(api, flow_id, turn_id)
    assert [name for _id, name, _data in frames] == [
        "flow_edit",
        "flow_edit",
        "composer_done",
        "run_complete",
    ]
    done = next(data for _id, name, data in frames if name == "composer_done")
    assert done["status"] == "applied"
    assert done["definition"]["nodes_in_order"] == ["start", "set_1"]
    assert done["open_items"] == ["connect a credential to Set"]

    # The input document the API parked: request fields + server-listed grounding.
    document = runner.documents[0]
    assert document["content"] == "add a Set step"
    # The earlier spelling still steers a turn, normalized to the one key the
    # worker reads.
    assert document["context_node_ids"] == ["start"]
    assert document["flow_type"] == "pipeline"
    assert document["model_profile_name"] == "default"
    assert document["definition"]["nodes_in_order"] == ["start"]
    assert document["model_profiles"] == [
        {"name": "default", "provider": "fake", "model": "fake-model"}
    ]
    # The flow being composed is not offered back to itself as a reference.
    assert all(flow["id"] != flow_id for flow in document["flows"])


async def test_context_chips_win_over_the_selection_and_are_deduplicated(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    runner: ScriptedComposerRunner,
) -> None:
    """The chips are what the user can see, so they are what the turn is
    about. A client that sends both must not have its selection appended to a
    context the user curated by hand — that is the silent steering removes."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)

    accepted = await _message(
        api,
        flow_id,
        selected_node_id="start",
        context_node_ids=["set_1", "code_1", "set_1"],
    )
    assert accepted.status_code == 202, accepted.text
    # The turn runs on the worker after the 202: wait for it to finish.
    await _collect_stream(api, flow_id, accepted.json()["turn_id"])
    assert runner.documents[0]["context_node_ids"] == ["set_1", "code_1"]


async def test_whole_flow_sends_no_context_at_all(
    api: httpx.AsyncClient,
    admin_engine: AsyncEngine,
    runner: ScriptedComposerRunner,
) -> None:
    """The `Whole flow` chip is the absence of context, not a step named
    "everything" — the prompt pays for a step's params and pins per chip."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)

    accepted = await _message(api, flow_id)
    assert accepted.status_code == 202, accepted.text
    # The turn runs on the worker after the 202: wait for it to finish.
    await _collect_stream(api, flow_id, accepted.json()["turn_id"])
    assert runner.documents[0]["context_node_ids"] == []


# -- 2/3. model-profile resolution ---------------------------------------------


async def test_no_model_profiles_is_409_and_starts_nothing(
    api: httpx.AsyncClient, runner: ScriptedComposerRunner
) -> None:
    """A workspace with no profile cannot compose — and gets a code the panel
    can turn into "add a model profile", not a generic failure."""
    flow_id = await _create_flow(api)
    response = await _message(api, flow_id)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "no_model_profiles"
    assert runner.documents == []  # nothing parked, nothing started


async def test_unknown_model_profile_id_is_404(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)
    response = await _message(api, flow_id, model_profile_id=str(uuid.uuid4()))
    assert response.status_code == 404, response.text


async def test_explicit_model_profile_id_selects_that_profile(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, runner: ScriptedComposerRunner
) -> None:
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id, name="default")
    other = await _seed_profile(admin_engine, workspace_id, name="cheap", is_default=False)
    flow_id = await _create_flow(api)

    accepted = await _message(api, flow_id, model_profile_id=other)
    assert accepted.status_code == 202, accepted.text
    await _collect_stream(api, flow_id, accepted.json()["turn_id"])
    assert runner.documents[0]["model_profile_name"] == "cheap"


# -- 4. budget -----------------------------------------------------------------


async def test_budget_exceeded_is_402(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, runner: ScriptedComposerRunner
) -> None:
    """The composer spends tokens, so it sits behind the same gate as a
    run — even though it creates no run row."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO budgets (workspace_id, monthly_limit_usd, enabled)"
                " VALUES (:ws, '0.01', true)"
            ),
            {"ws": workspace_id},
        )
        run_id, usage_flow = str(uuid.uuid4()), str(uuid.uuid4())
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'usage')"),
            {"id": usage_flow, "ws": workspace_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'queued', 'api')"
            ),
            {"id": run_id, "ws": workspace_id, "flow": usage_flow},
        )
        await conn.execute(
            text(
                "INSERT INTO usage_ledger"
                " (workspace_id, run_id, node_id, provider, model, tokens_in, tokens_out, cost_usd)"
                " VALUES (:ws, :run, 'n', 'fake', 'fake-model', 10, 5, '1.000000')"
            ),
            {"ws": workspace_id, "run": run_id},
        )

    response = await _message(api, flow_id)
    assert response.status_code == 402, response.text
    assert response.json()["error"]["code"] == "budget_exceeded"
    assert runner.documents == []


async def test_no_worker_is_503_and_leaves_nothing_behind(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    events: RedisRunEventStream,
    object_store: InMemoryObjectStore,
) -> None:
    """No system Temporal client — a deployment with no worker — is a friendly
    503, refused *before* the turn document is parked and the stream claimed.
    Otherwise every rejected turn would strand a whole flow definition plus a
    transcript in the object store, unreferenced, behind the 24 h claim TTL."""
    app = create_app(
        V1Deps(
            db=engine_role_engine,
            registry=registry,
            workspace_id=str(uuid.uuid4()),
            temporal=temporal_env.client,
            temporal_system=None,  # the worker that serves tq-crew is not up
            events=events,
            object_store=object_store,
        ),
        auth=AuthDeps(db=app_engine, jwt_secret="composer-test-secret-0123456789abcdef"),
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Composer Tester",
                "email": f"composer-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = await _workspace_id(client)
        await _seed_profile(admin_engine, workspace_id)
        flow_id = await _create_flow(client)

        response = await _message(client, flow_id)
        assert response.status_code == 503, response.text
        assert response.json()["error"]["code"] == "unavailable"

    parked = [key async for key, _ts in object_store.iter_keys(f"ws/{workspace_id}/composer/")]
    assert parked == []


async def test_a_turn_nobody_polls_for_expires_instead_of_running_forever(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    events: RedisRunEventStream,
    object_store: InMemoryObjectStore,
) -> None:
    """A *reachable* Temporal with no worker on the queue is the gap the 503
    above cannot see: `start_workflow` succeeds, and the turn then sits in
    `WorkflowTaskScheduled` waiting for a poller that may never come.

    Without an execution timeout it waits there indefinitely — observed in dev
    as composer turns still RUNNING three days later, because the local
    `make worker` started only the runs-namespace worker. The bound is what
    keeps a missing worker from accumulating immortal workflows; the panel's
    own first-event watchdog is what tells the user, since an expired workflow
    runs no code and so cannot publish a terminal event itself."""
    app = _app(
        temporal_env=temporal_env,
        registry=registry,
        db=engine_role_engine,
        app_engine=app_engine,
        events=events,
        object_store=object_store,
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        register = await client.post(
            "/api/auth/register",
            json={
                "name": "Composer Tester",
                "email": f"composer-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = await _workspace_id(client)
        await _seed_profile(admin_engine, workspace_id)
        flow_id = await _create_flow(client)

        # No `create_worker` here: the turn is accepted and then orphaned.
        response = await _message(client, flow_id)
        assert response.status_code == 202, response.text
        turn_id = response.json()["turn_id"]

    # Orphaned: started, and waiting on a poller that will never come. Two
    # history events and no third is the shape the dev box was stuck in.
    handle = temporal_env.client.get_workflow_handle(f"composer-{turn_id}")
    described = await handle.describe()
    assert described.status == WorkflowExecutionStatus.RUNNING
    assert described.history_length == 2

    # The bound that stops it waiting there forever. Enforcement is Temporal's
    # own contract, and the time-skipping server advances its clock only while
    # a client waits on a result an expired workflow can never produce; what
    # this pins is the half we own — that the turn is started with a ceiling.
    config = described.raw_description.execution_config
    assert config.workflow_execution_timeout.ToTimedelta() == timedelta(minutes=12)


# -- 5. cross-workspace isolation ----------------------------------------------


async def test_stream_for_another_workspaces_turn_is_404(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, events: RedisRunEventStream
) -> None:
    """The Redis claim is the whole isolation story here — there is no `runs`
    row to RLS against. A turn claimed by another workspace 404s, and so does
    one nobody ever claimed."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)

    stranger_turn = str(uuid.uuid4())
    await events.claim(stranger_turn, str(uuid.uuid4()))
    response = await api.get(f"/api/flows/{flow_id}/composer/turns/{stranger_turn}/stream")
    assert response.status_code == 404, response.text

    unclaimed = await api.get(f"/api/flows/{flow_id}/composer/turns/{uuid.uuid4()}/stream")
    assert unclaimed.status_code == 404, unclaimed.text


async def test_message_on_another_workspaces_flow_is_404(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """RLS covers the flow itself: an id from another tenant is simply absent."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    other_ws, other_flow = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": other_ws, "slug": f"composer-other-{other_ws[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'theirs')"),
            {"id": other_flow, "ws": other_ws},
        )
    response = await _message(api, other_flow)
    assert response.status_code == 404, response.text


# -- 6. the runner crashes -----------------------------------------------------


async def test_runner_crash_still_terminates_the_stream(
    temporal_env: WorkflowEnvironment,
    registry: PluginRegistry,
    engine_role_engine: AsyncEngine,
    app_engine: AsyncEngine,
    admin_engine: AsyncEngine,
    events: RedisRunEventStream,
    object_store: InMemoryObjectStore,
) -> None:
    """`fail_composer_turn` is the backstop: the panel sees `run_failed` and
    the connection closes, instead of tailing a stream nothing will ever
    write to again. The raw provider error must not ride along."""
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=object_store,
        flows=PostgresFlowProvider(engine_role_engine),
        runs=PostgresRunStore(engine_role_engine),
        events=events,
        composer=CrashingComposerRunner(),
    )
    app = _app(
        temporal_env=temporal_env,
        registry=registry,
        db=engine_role_engine,
        app_engine=app_engine,
        events=events,
        object_store=object_store,
    )
    transport = httpx.ASGITransport(app=app)
    async with (
        create_worker(temporal_env.client, ctx, TQ_CREW),
        httpx.AsyncClient(transport=transport, base_url="http://test") as api,
    ):
        register = await api.post(
            "/api/auth/register",
            json={
                "name": "Composer Tester",
                "email": f"composer-{uuid.uuid4().hex[:10]}@example.com",
                "password": "correct horse ok",
            },
            headers=CSRF,
        )
        assert register.status_code == 201, register.text
        workspace_id = await _workspace_id(api)
        await _seed_profile(admin_engine, workspace_id)
        flow_id = await _create_flow(api)

        accepted = await _message(api, flow_id)
        assert accepted.status_code == 202, accepted.text
        frames = await _collect_stream(api, flow_id, accepted.json()["turn_id"])

    assert [name for _id, name, _data in frames] == ["run_failed"]
    failure = frames[0][2]
    assert failure["error_code"] == "composer_failed"
    assert "sk-secret" not in failure["message"]


# -- 7. reconnect --------------------------------------------------------------


async def test_last_event_id_replays_the_rest_of_the_turn(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """A dropped connection must not cost the client an edit: reconnecting
    from the first chip's id replays everything after it, `composer_done`
    included. This is why `flow_edit` rides the Stream, not the token
    channel."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)

    accepted = await _message(api, flow_id)
    turn_id = accepted.json()["turn_id"]
    whole = await _collect_stream(api, flow_id, turn_id)
    assert len(whole) == 4

    resumed = await _collect_stream(api, flow_id, turn_id, after=whole[0][0])
    assert [name for _id, name, _data in resumed] == [
        "flow_edit",
        "composer_done",
        "run_complete",
    ]
    assert [entry_id for entry_id, _n, _d in resumed] == [
        entry_id for entry_id, _n, _d in whole[1:]
    ]


# -- 8. a turn is not a run ----------------------------------------------------


async def test_a_composer_turn_creates_no_run_rows(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Composing leaves the run ledger untouched — no `runs` row, so no
    run history entry, no concurrency slot, and nothing to clean up."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)
    before = await _run_row_count(admin_engine, workspace_id)

    accepted = await _message(api, flow_id)
    await _collect_stream(api, flow_id, accepted.json()["turn_id"])

    assert await _run_row_count(admin_engine, workspace_id) == before
    async with admin_engine.begin() as conn:
        steps = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM run_steps s JOIN runs r ON r.id = s.run_id"
                    " WHERE r.workspace_id = :ws"
                ),
                {"ws": workspace_id},
            )
        ).scalar_one()
        conversations = (
            await conn.execute(
                text("SELECT count(*) FROM conversations WHERE workspace_id = :ws"),
                {"ws": workspace_id},
            )
        ).scalar_one()
    assert int(steps) == 0
    assert int(conversations) == 0


# -- authz ---------------------------------------------------------------------


async def test_viewer_cannot_compose(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, stack: FastAPI
) -> None:
    """`_EDITOR` on every route, the stream included: tailing a composer turn
    delivers a definition the client applies to the draft, which is not the
    read-only act `viewer` covers."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)

    email = f"composer-viewer-{uuid.uuid4().hex[:10]}@example.com"
    password = "viewer pass long enough"
    hasher = PasswordHasher(time_cost=1, memory_cost=8 * 1024, parallelism=1)
    async with admin_engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "INSERT INTO users (email, password_hash, display_name)"
                    " VALUES (:email, :hash, 'Viewer') RETURNING id"
                ),
                {"email": email, "hash": hasher.hash(password)},
            )
        ).one()
        await conn.execute(
            text(
                "INSERT INTO workspace_memberships (workspace_id, user_id, role)"
                " VALUES (:ws, :user, 'viewer')"
            ),
            {"ws": workspace_id, "user": str(row.id)},
        )

    transport = httpx.ASGITransport(app=stack)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as viewer:
        login = await viewer.post(
            "/api/auth/login", json={"email": email, "password": password}, headers=CSRF
        )
        assert login.status_code == 200, login.text
        posted = await _message(viewer, flow_id)
        assert posted.status_code == 403, posted.text
        streamed = await viewer.get(f"/api/flows/{flow_id}/composer/turns/{uuid.uuid4()}/stream")
        assert streamed.status_code == 403, streamed.text
        agents = await viewer.post(
            f"/api/flows/{flow_id}/composer/agents",
            json={"definition": CREW_WITH_NEW_AGENTS},
            headers=CSRF,
        )
        assert agents.status_code == 403, agents.text


async def test_composer_routes_are_in_the_authz_matrix() -> None:
    """The CI bijection covers this globally; asserting it here too keeps the
    two entries from being deleted as "unused" alongside the routes."""
    from tamtree_server.auth.authz import ROUTE_TABLE, Rule

    assert ROUTE_TABLE[("POST", "/api/flows/{flow_id}/composer/message")] == Rule("draft:flows")
    assert ROUTE_TABLE[("POST", "/api/flows/{flow_id}/composer/agents")] == Rule("draft:flows")
    assert ROUTE_TABLE[("GET", "/api/flows/{flow_id}/composer/turns/{turn_id}/stream")] == Rule(
        "draft:flows"
    )


async def test_oversized_body_is_rejected(
    api: httpx.AsyncClient, admin_engine: AsyncEngine, runner: ScriptedComposerRunner
) -> None:
    """A whole flow has no natural size limit of its own; the request cap is
    what keeps a pathological draft from being buffered and parsed."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)
    bloated = {
        **DRAFT_DEFINITION,
        "pinned_data": {"start": [{"json": {"blob": "x" * (1024 * 1024 + 1)}}]},
    }
    response = await _message(api, flow_id, definition=bloated)
    assert response.status_code == 413, response.text
    assert runner.documents == []


async def test_concurrent_turns_on_one_flow_each_get_their_own_stream(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    """Turn ids are minted per message, not per flow, so two panels (or a
    double-send) never share a stream."""
    workspace_id = await _workspace_id(api)
    await _seed_profile(admin_engine, workspace_id)
    flow_id = await _create_flow(api)

    first, second = await asyncio.gather(
        _message(api, flow_id, content="one"), _message(api, flow_id, content="two")
    )
    assert first.status_code == 202 and second.status_code == 202
    assert first.json()["turn_id"] != second.json()["turn_id"]
    for response in (first, second):
        frames = await _collect_stream(api, flow_id, response.json()["turn_id"])
        assert frames[-1][1] == "run_complete"


# -- The agents a turn asked for, created on Apply -----------------------


async def test_apply_creates_the_agents_a_turn_asked_for(app_api: httpx.AsyncClient) -> None:
    """The lead's and each member's `new_agent` become agents named for the
    crew and the role; the definition comes back pointing at them, with no
    record left for a later save to create a second time."""
    flow_id = await _create_flow(app_api, "Support desk")

    response = await app_api.post(
        f"/api/flows/{flow_id}/composer/agents",
        json={"definition": CREW_WITH_NEW_AGENTS},
        headers=CSRF,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    params = body["definition"]["nodes"][0]["params"]
    member = params["members"][0]
    assert body["agent_ids"] == [params["agent_id"], member["agent_id"]]
    assert "new_agent" not in params and "new_agent" not in member
    # The member keeps its name and description and carries no overrides.
    assert member == {
        "name": "Researcher",
        "description": "Finds sources.",
        "agent_id": member["agent_id"],
    }

    lead = (await app_api.get(f"/api/agents/{params['agent_id']}")).json()
    assert lead["name"] == "Support desk lead"
    assert lead["description"] == "Runs the desk."
    assert lead["instructions"] == "Lead the desk."
    # Built-ins left out: what every new agent gets (the pair + code_run).
    assert [entry["id"] for entry in lead["builtin_tools"]] == [
        "web_fetch",
        "current_datetime",
        "code_run",
    ]
    researcher = (await app_api.get(f"/api/agents/{member['agent_id']}")).json()
    assert researcher["name"] == "Support desk · Researcher"
    assert researcher["description"] == "Finds sources."
    assert researcher["instructions"] == "Find three sources."
    assert [entry["id"] for entry in researcher["builtin_tools"]] == ["current_datetime"]

    # Nothing was written to the draft: the editor saves it the usual way.
    flow = (await app_api.get(f"/api/flows/{flow_id}")).json()
    assert [node["id"] for node in flow["definition"]["nodes"]] == ["start"]


async def test_a_record_beside_an_agent_id_creates_nothing(app_api: httpx.AsyncClient) -> None:
    """The Composer picked an existing agent after all: the record is dropped
    and the pick stands."""
    flow_id = await _create_flow(app_api)
    agent = await app_api.post("/api/agents", json={"name": "Existing lead"}, headers=CSRF)
    assert agent.status_code == 201, agent.text
    existing = agent.json()["id"]
    definition = json.loads(json.dumps(CREW_WITH_NEW_AGENTS))
    lead = definition["nodes"][0]["params"]
    lead["agent_id"] = existing
    lead["members"] = []

    response = await app_api.post(
        f"/api/flows/{flow_id}/composer/agents", json={"definition": definition}, headers=CSRF
    )

    assert response.status_code == 200, response.text
    assert response.json()["agent_ids"] == []
    params = response.json()["definition"]["nodes"][0]["params"]
    assert params["agent_id"] == existing
    assert "new_agent" not in params


async def test_agents_for_another_workspaces_flow_is_404(
    api: httpx.AsyncClient, admin_engine: AsyncEngine
) -> None:
    other_ws, other_flow = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": other_ws, "slug": f"composer-agents-{other_ws[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'theirs')"),
            {"id": other_flow, "ws": other_ws},
        )

    response = await api.post(
        f"/api/flows/{other_flow}/composer/agents",
        json={"definition": CREW_WITH_NEW_AGENTS},
        headers=CSRF,
    )

    assert response.status_code == 404, response.text
