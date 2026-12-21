"""Crew step mode H-6: the load test that gates step mode as the default.

50 crews at once across 5 workspaces. Each lead delegates to 4 members in
one step, and each member calls 3 tools in one step before it answers. It
runs on a real Temporal dev server and Postgres, with the real crew
workflows, activities and harness: only the model and the tools are
scripted. Every model call goes through the shared provider limiter
(`PgProviderLimiter`), on one key for all five workspaces (the
platform key, the worst case), with a configured requests-per-minute.

It passes (03-member-activities, "Growth", item 11) when:

- every crew answers;
- queue wait is bounded on both queues (`tq-crew`, `tq-tool`);
- no workspace is starved: each one's crews finish about as fast as all;
- no 429 storm: the limiter's refusals are retried later, and none runs a
  step out of attempts;
- checkpoint growth stays inside its bound: every thread keeps at most
  `CHECKPOINTS_KEPT` checkpoints per namespace.

What it measured is printed (`-s`). Gated, like the live smoke: it starts
Temporal and Postgres and takes about a minute, so it runs only with
`TAMTREE_CREW_LOAD=1`:

    TAMTREE_CREW_LOAD=1 uv run pytest packages/server/tests/test_crew_load.py -s -n0
"""

from __future__ import annotations

import asyncio
import os
import statistics
import time
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from typing import Any, ClassVar

import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from sqlalchemy import text
from sqlalchemy.engine import make_url
from tamtree_ai.crew.checkpointer import TenantCheckpointer
from tamtree_ai.crew.harness import CrewSegmentRunner
from tamtree_ai.crew.seams import CHECKPOINTS_KEPT
from tamtree_ai.providers.rate_limits import admit_call
from tamtree_engine import (
    TQ_CREW,
    TQ_TOOL,
    CrewRunInput,
    CrewWorkflow,
    EngineSettings,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    RuntimeContext,
    StepRecord,
    UsageTotals,
)
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_plugin_sdk import NodeManifest, ToolResult
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.db import create_engine
from tamtree_server.models.provider_limits import PgProviderLimiter
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

pytestmark = [
    pytest.mark.crew_load,
    pytest.mark.skipif(
        os.environ.get("TAMTREE_CREW_LOAD") != "1", reason="load test: TAMTREE_CREW_LOAD=1"
    ),
]

CREWS = 50
WORKSPACES = 5
MEMBERS = 4
TOOLS = ("lookup", "search", "fetch")
#: One minute's burst, then 5 calls a second: about 500 calls in all, so the
#: limiter both admits at once and makes later calls wait (and refuses some).
RPM = int(os.environ.get("TAMTREE_CREW_LOAD_RPM", "300"))
WORKERS_PER_QUEUE = 2
#: The per-workspace cap on concurrent crew steps, per worker. The
#: engine's default is 4.
HEAVY_CAP = int(os.environ.get("TAMTREE_CREW_LOAD_HEAVY_CAP", "4"))
MODEL_LATENCY_S = 0.05
TOOL_LATENCY_S = 0.02
#: One bucket for every workspace: the platform's own key.
RATE_KEY = "fake:platform"

#: Pass bounds. Queue wait is how long a task sat before a worker took it.
QUEUE_WAIT_P95_S = 10.0
#: A workspace whose crews took this many times the median of all is starved.
STARVED_RATIO = 2.0


class _RootNode:
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "load.agent_root",
            "display_name": "Agent",
            "description": "crew root",
            "category": "AI",
            "kind": "ai_root",
            "inputs": [],
            "outputs": [{"name": "main"}],
            "params": [],
        }
    )

    async def execute(self, ctx: Any) -> dict[str, list[Any]]:
        raise NotImplementedError


def _flow() -> FlowDefinition:
    tools = [{"id": tool, "kind": "native", "side_effecting": False} for tool in TOOLS]
    members = [
        {
            "name": f"m{n}",
            "description": f"Member {n}.",
            "instructions": f"LOAD-MEMBER-{n}",
            "tools": tools,
        }
        for n in range(MEMBERS)
    ]
    return FlowDefinition.model_validate(
        {
            "flow_type": "crew",
            "nodes": [
                {
                    "id": "lead",
                    "type": "load.agent_root",
                    "position": (0.0, 0.0),
                    "params": {"instructions": "LOAD-LEAD", "members": members},
                }
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )


class _LoadModel(BaseChatModel):
    """Stateless, so one instance serves every crew at once: what it says
    depends only on the thread it is shown. The lead hands one task to each
    member, then answers; a member calls its three tools, then answers. Each
    call is admitted by the shared limiter first, as `TamtreeChatModel`'s."""

    @property
    def _llm_type(self) -> str:
        return "tamtree-load"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self.bind(**kwargs)

    def _generate(self, messages: list[Any], *a: Any, **k: Any) -> Any:  # pragma: no cover
        raise NotImplementedError("async only")

    async def _agenerate(self, messages: list[Any], *a: Any, **k: Any) -> ChatResult:
        await admit_call(RATE_KEY, "load")
        await asyncio.sleep(MODEL_LATENCY_S)
        system = str(getattr(messages[0], "content", ""))
        # Calls already made since the last person's (or brief's) message:
        # their results are in, so this call answers. The last message is
        # not always the results (a middleware may add a note after them).
        since = next(
            (i for i in range(len(messages) - 1, -1, -1) if isinstance(messages[i], HumanMessage)),
            0,
        )
        answered = any(isinstance(m, AIMessage) and m.tool_calls for m in messages[since:]) or any(
            isinstance(m, ToolMessage) for m in messages[since:]
        )
        if "LOAD-MEMBER-" in system:
            reply = (
                AIMessage(content="Member done.")
                if answered
                else AIMessage(
                    content="",
                    tool_calls=[
                        {"name": tool, "args": {"input": {"q": tool}}, "id": f"call-{tool}"}
                        for tool in TOOLS
                    ],
                )
            )
        else:
            reply = (
                AIMessage(content="All members reported.")
                if answered
                else AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "task",
                            "args": {"description": f"Part {n}.", "subagent_type": f"m{n}"},
                            "id": f"call-m{n}",
                        }
                        for n in range(MEMBERS)
                    ],
                )
            )
        tokens_in = sum(len(str(getattr(m, "content", ""))) for m in messages) // 4
        reply.usage_metadata = {
            "input_tokens": tokens_in,
            "output_tokens": 5,
            "total_tokens": tokens_in + 5,
        }
        return ChatResult(generations=[ChatGeneration(message=reply)])


class _Tools:
    def __init__(self) -> None:
        self.calls = 0

    async def execute(self, tool: Any, input: dict[str, Any], **_: Any) -> ToolResult:
        self.calls += 1
        await asyncio.sleep(TOOL_LATENCY_S)
        return ToolResult(ok=True, output={"tool": tool.id}, error=None, duration_ms=20)


class _Profiles:
    PROFILE: ClassVar[dict[str, Any]] = {
        "id": "33333333-3333-3333-3333-333333333333",
        "name": "load",
        "provider": "fake",
        "model": "fakemodel",
        "params": {},
        "api_key": None,
        "is_default": True,
    }

    async def resolve_profile(self, workspace_id: str, name: str | None = None) -> dict[str, Any]:
        return dict(self.PROFILE)

    async def resolve_route(self, workspace_id: str, **_: Any) -> list[dict[str, Any]]:
        return [dict(self.PROFILE)]

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return None


class _Flows:
    def __init__(self, flow: FlowDefinition) -> None:
        self.flow = flow

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition:
        return self.flow


class _Runs:
    """What the crew workflow asks of the run store, in memory."""

    def __init__(self) -> None:
        self.steps: list[StepRecord] = []
        self.finished: dict[str, str] = {}

    async def transition_run(self, workspace_id: str, run_id: str, status: Any, **_: Any) -> None:
        self.finished[run_id] = str(status)

    async def record_step(self, record: StepRecord) -> None:
        self.steps.append(record)

    async def budget_exceeded(self, workspace_id: str) -> bool:
        return False

    async def usage_totals(self, workspace_id: str, run_id: str) -> UsageTotals:
        return UsageTotals()

    async def spent_usd(self, workspace_id: str, run_id: str, *, step_prefix: str = "") -> float:
        return 0.0

    async def reserve_cost(self, *a: Any, **k: Any) -> Any:
        raise AssertionError("no cost cap is set in the load test")

    async def release_cost(self, *a: Any, **k: Any) -> None:
        return None

    async def clear_conversation(self, *a: Any, **k: Any) -> None:
        return None

    async def advance_conversation(self, *a: Any, **k: Any) -> None:
        return None

    async def claim_queued_reply(self, *a: Any, **k: Any) -> None:
        return None

    async def take_message(self, *a: Any, **k: Any) -> None:
        return None

    async def deliver_message(self, *a: Any, **k: Any) -> bool:
        return True

    async def agents_may_run_code(self, workspace_id: str) -> bool:
        return False


@pytest.fixture(scope="module")
async def temporal() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter)
    try:
        yield environment
    finally:
        await environment.shutdown()


def _libpq(url: str) -> str:
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


async def _threads(url: str) -> tuple[TenantCheckpointer, AsyncConnectionPool[Any]]:
    setup = await AsyncConnection.connect(url, autocommit=True)
    await setup.execute("CREATE SCHEMA IF NOT EXISTS threads")
    await setup.close()
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        url,
        open=False,
        max_size=20,
        connection_class=AsyncConnection[DictRow],
        kwargs={"autocommit": True, "options": "-c search_path=threads", "row_factory": dict_row},
    )
    await pool.open()
    threads = TenantCheckpointer(AsyncPostgresSaver(pool))
    await threads.setup()
    return threads, pool


def _run(n: int) -> CrewRunInput:
    workspace = f"ws-load-{n % WORKSPACES}"
    return CrewRunInput(
        run_id=f"load-{n}",
        flow_id="flow-load",
        flow_version=1,
        workspace_id=workspace,
        conversation_id=f"conv-load-{n}",
        input_message_id=None,
    )


def _p(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, round(q * (len(ordered) - 1)))]


async def _activity_waits(client: Client) -> tuple[list[dict[str, Any]], int]:
    """Every activity task's queue wait (scheduled → started), from the
    histories of every workflow the test started, with its queue and
    workspace (the run id leads every workflow id); and the number of
    activity attempts past the first."""
    waits: list[dict[str, Any]] = []
    retries = 0
    async for execution in client.list_workflows():
        workspace = f"ws-load-{int(execution.id.split('load-')[1].split(':')[0]) % WORKSPACES}"
        history = await client.get_workflow_handle(
            execution.id, run_id=execution.run_id
        ).fetch_history()
        scheduled: dict[int, tuple[str, float]] = {}
        for event in history.events:
            if event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED:
                attrs = event.activity_task_scheduled_event_attributes
                scheduled[event.event_id] = (
                    attrs.task_queue.name,
                    event.event_time.ToDatetime().timestamp(),
                )
            elif event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_STARTED:
                started = event.activity_task_started_event_attributes
                queue, at = scheduled[started.scheduled_event_id]
                if started.attempt > 1:
                    retries += started.attempt - 1
                    continue  # a retry waits out its backoff, not the queue
                waits.append(
                    {
                        "queue": queue,
                        "workspace": workspace,
                        "wait_s": event.event_time.ToDatetime().timestamp() - at,
                    }
                )
    return waits, retries


async def _checkpoint_counts(url: str) -> tuple[int, list[int], int]:
    """Threads, the checkpoints each (thread, namespace) keeps, and the bytes
    the checkpoint tables hold in all."""
    conn = await AsyncConnection.connect(url, options="-c search_path=threads")
    async with conn:
        cursor = await conn.execute(
            "SELECT count(*) FROM checkpoints GROUP BY thread_id, checkpoint_ns"
        )
        kept = [int(row[0]) for row in await cursor.fetchall()]
        cursor = await conn.execute("SELECT count(DISTINCT thread_id) FROM checkpoints")
        row = await cursor.fetchone()
        threads = int(row[0]) if row else 0
        size = 0
        for table in ("checkpoints", "checkpoint_blobs", "checkpoint_writes"):
            cursor = await conn.execute(f"SELECT pg_total_relation_size('{table}')")
            row = await cursor.fetchone()
            size += int(row[0]) if row else 0
    return threads, kept, size


async def test_fifty_crews_across_five_workspaces(
    temporal: WorkflowEnvironment, migrated_db: str
) -> None:
    url = _libpq(migrated_db)
    db = create_engine(migrated_db)
    threads, pool = await _threads(url)
    tools = _Tools()
    model = _LoadModel()
    registry = PluginRegistry()
    root = _RootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="load")
    flow = _flow()
    runner = CrewSegmentRunner(
        registry=registry,
        flows=_Flows(flow),
        models=_Profiles(),
        object_store=InMemoryObjectStore(),
        threads=threads,
        tool_runtime=tools,
        model_factory=lambda profile: model,
        provider_limiter=PgProviderLimiter(db),
        provider_rpm=RPM,
    )
    runs = _Runs()
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(ws_max_concurrent_heavy=HEAVY_CAP),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-load", 1): flow}),
        runs=runs,  # type: ignore[arg-type]  # only what the crew workflow asks
        crew=runner,
        tool_runtime=tools,
    )
    client = temporal.client
    finished: dict[str, float] = {}

    async def crew(n: int, started: float) -> None:
        inp = _run(n)
        handle = await client.start_workflow(
            CrewWorkflow.run, inp, id=f"wf-load-{n}", task_queue=TQ_CREW
        )
        output = await handle.result()
        assert output.status == "succeeded", (inp.run_id, output)
        finished[inp.run_id] = time.monotonic() - started

    try:
        async with AsyncExitStack() as stack:
            for box in range(WORKERS_PER_QUEUE):
                # One client per worker box: the SDK allows one worker per
                # queue on a client, as each box has its own connection.
                box_client = (
                    client
                    if box == 0
                    else await Client.connect(
                        client.service_client.config.target_host,
                        namespace=client.namespace,
                        data_converter=pydantic_data_converter,
                    )
                )
                for queue in (TQ_CREW, TQ_TOOL):
                    await stack.enter_async_context(create_worker(box_client, ctx, queue))
            started = time.monotonic()
            await asyncio.gather(*(crew(n, started) for n in range(CREWS)))
            wall = time.monotonic() - started

        waits, retries = await _activity_waits(client)
        thread_count, kept, size = await _checkpoint_counts(url)
        async with db.connect() as conn:
            bucket = (
                await conn.execute(
                    text("SELECT tokens FROM provider_rate_buckets WHERE bucket_key = :key"),
                    {"key": RATE_KEY},
                )
            ).scalar_one_or_none()
    finally:
        await pool.close()
        await db.dispose()

    by_queue = {
        queue: [w["wait_s"] for w in waits if w["queue"] == queue] for queue in (TQ_CREW, TQ_TOOL)
    }
    by_workspace: dict[str, list[float]] = {}
    for run_id, seconds in finished.items():
        workspace = f"ws-load-{int(run_id.split('-')[1]) % WORKSPACES}"
        by_workspace.setdefault(workspace, []).append(seconds)
    median_all = statistics.median(finished.values())
    model_calls = CREWS * (2 + 2 * MEMBERS)

    print(f"\n{CREWS} crews, {WORKSPACES} workspaces, {RPM} rpm on one key: {wall:.1f} s wall")
    for queue, values in by_queue.items():
        print(
            f"  {queue}: {len(values)} tasks, queue wait p50 {_p(values, 0.5):.3f} s,"
            f" p95 {_p(values, 0.95):.3f} s, max {max(values, default=0):.3f} s"
        )
    for workspace, values in sorted(by_workspace.items()):
        print(
            f"  {workspace}: crews median {statistics.median(values):.1f} s,"
            f" max {max(values):.1f} s"
        )
    print(f"  retried activity attempts: {retries} (model calls about {model_calls})")
    print(f"  limiter bucket left: {bucket}")
    print(
        f"  threads {thread_count}, checkpoints kept per thread max {max(kept, default=0)}"
        f" (bound {CHECKPOINTS_KEPT}), checkpoint tables {size / 1024:.0f} KB"
    )

    assert len(finished) == CREWS
    assert tools.calls == CREWS * MEMBERS * len(TOOLS)
    for queue, values in by_queue.items():
        assert _p(values, 0.95) <= QUEUE_WAIT_P95_S, f"{queue}: queue wait unbounded"
    for workspace, values in by_workspace.items():
        assert statistics.median(values) <= STARVED_RATIO * median_all, f"{workspace} starved"
    # A refusal is retried after its wait; a storm would run steps out of
    # their three attempts and fail crews, which `crew` above would catch.
    assert retries <= model_calls
    assert max(kept, default=0) <= CHECKPOINTS_KEPT


# --- Crew economy: does workspace fairness do anything? -----------------
#
# One workspace starts 40 crews, then four others start 2 each, against one
# worker with too few activity slots, so a backlog forms on `tq-crew` before
# the quiet workspaces arrive. Every crew step carries
# `Priority(fairness_key=<workspace>)`. It runs twice: on a dev server with
# fairness off (Temporal's default) and with `matching.enableFairness=true`.
# It reports each workspace's queue wait for crew steps, and passes as long as
# every crew answers: its value is the numbers, recorded where
# the run happened. (Bundled Compose runs 1.32.2 with fairness on for `tamtree-runs`;
# the dev server the SDK starts sets the flag per test.)

NOISY_CREWS = 40
QUIET_WORKSPACES = 4
QUIET_CREWS = 2
#: Crew-step slots on the one worker: small enough that a queue forms.
NOISY_SLOTS = int(os.environ.get("TAMTREE_CREW_LOAD_SLOTS", "4"))


def _noisy_workspace(workflow_id: str) -> str:
    """`wf-noisy-<mode>-<workspace>-<k>[:m:…]` → `<workspace>`."""
    return workflow_id.split(":")[0].split("-")[3]


async def _crew_step_waits(client: Client, prefix: str) -> dict[str, list[float]]:
    """Each workspace's first-attempt queue waits for crew steps."""
    waits: dict[str, list[float]] = {}
    async for execution in client.list_workflows(f"WorkflowId STARTS_WITH '{prefix}'"):
        workspace = _noisy_workspace(execution.id)
        history = await client.get_workflow_handle(
            execution.id, run_id=execution.run_id
        ).fetch_history()
        scheduled: dict[int, tuple[str, float]] = {}
        for event in history.events:
            if event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED:
                attrs = event.activity_task_scheduled_event_attributes
                scheduled[event.event_id] = (
                    attrs.activity_type.name,
                    event.event_time.ToDatetime().timestamp(),
                )
            elif event.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_STARTED:
                started = event.activity_task_started_event_attributes
                kind, at = scheduled[started.scheduled_event_id]
                if started.attempt > 1 or kind != "run_crew_segment":
                    continue
                waits.setdefault(workspace, []).append(
                    event.event_time.ToDatetime().timestamp() - at
                )
    return waits


@pytest.mark.parametrize("fairness", [False, True], ids=["fairness-off", "fairness-on"])
async def test_one_busy_workspace_and_four_quiet_ones(migrated_db: str, fairness: bool) -> None:
    from tamtree_engine.temporal import (
        _HEARTBEAT_THROTTLE,
        _WORKFLOW_RUNNER,
        worker_activities,
        workflows_for,
    )
    from temporalio.worker import Worker

    mode = "on" if fairness else "off"
    environment = await WorkflowEnvironment.start_local(
        data_converter=pydantic_data_converter,
        dev_server_extra_args=(
            ["--dynamic-config-value", "matching.enableFairness=true"] if fairness else []
        ),
    )
    url = _libpq(migrated_db)
    db = create_engine(migrated_db)
    threads, pool = await _threads(url)
    tools = _Tools()
    registry = PluginRegistry()
    root = _RootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="load")
    flow = _flow()
    model = _LoadModel()
    runner = CrewSegmentRunner(
        registry=registry,
        flows=_Flows(flow),
        models=_Profiles(),
        object_store=InMemoryObjectStore(),
        threads=threads,
        tool_runtime=tools,
        model_factory=lambda profile: model,
        provider_limiter=PgProviderLimiter(db),
        # Not what is measured here: high enough never to make a call wait.
        provider_rpm=1_000_000,
    )
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-load", 1): flow}),
        runs=_Runs(),  # type: ignore[arg-type]  # only what the crew workflow asks
        crew=runner,
        tool_runtime=tools,
    )
    client = environment.client
    prefix = f"wf-noisy-{mode}-"
    finished: dict[str, list[float]] = {}

    async def crew(workspace: str, k: int, started: float) -> None:
        run_id = f"noisy-{mode}-{workspace}-{k}"
        handle = await client.start_workflow(
            CrewWorkflow.run,
            CrewRunInput(
                run_id=run_id,
                flow_id="flow-load",
                flow_version=1,
                workspace_id=workspace,
                conversation_id=f"conv-{run_id}",
                input_message_id=None,
            ),
            id=f"{prefix}{workspace}-{k}",
            task_queue=TQ_CREW,
        )
        output = await handle.result()
        assert output.status == "succeeded", (run_id, output)
        finished.setdefault(workspace, []).append(time.monotonic() - started)

    try:
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                Worker(
                    client,
                    task_queue=TQ_CREW,
                    workflows=workflows_for(None),
                    activities=worker_activities(ctx),
                    workflow_runner=_WORKFLOW_RUNNER,
                    max_heartbeat_throttle_interval=_HEARTBEAT_THROTTLE,
                    max_concurrent_activities=NOISY_SLOTS,
                )
            )
            await stack.enter_async_context(create_worker(client, ctx, TQ_TOOL))
            started = time.monotonic()
            noisy = [asyncio.create_task(crew("busy", k, started)) for k in range(NOISY_CREWS)]
            # Let the busy workspace's backlog form before the others arrive.
            await asyncio.sleep(1.0)
            quiet = [
                asyncio.create_task(crew(f"quiet{w}", k, started))
                for w in range(QUIET_WORKSPACES)
                for k in range(QUIET_CREWS)
            ]
            await asyncio.gather(*noisy, *quiet)
            wall = time.monotonic() - started
        waits = await _crew_step_waits(client, prefix)
    finally:
        await pool.close()
        await db.dispose()
        await environment.shutdown()

    print(
        f"\nfairness {mode}: {NOISY_CREWS} busy crews + {QUIET_WORKSPACES} x {QUIET_CREWS} quiet,"
        f" {NOISY_SLOTS} crew-step slots: {wall:.1f} s wall"
    )
    for workspace in sorted(waits):
        values = waits[workspace]
        print(
            f"  {workspace}: {len(values)} crew steps, queue wait median"
            f" {statistics.median(values):.2f} s, worst {max(values):.2f} s;"
            f" crews median {statistics.median(finished[workspace]):.1f} s,"
            f" worst {max(finished[workspace]):.1f} s"
        )
    assert len(finished["busy"]) == NOISY_CREWS
    assert all(len(finished[f"quiet{w}"]) == QUIET_CREWS for w in range(QUIET_WORKSPACES))
