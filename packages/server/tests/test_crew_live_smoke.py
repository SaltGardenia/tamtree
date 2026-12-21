"""Crew economy: a crew run end to end against a real model.

Both hosted failures on 2026-11-09 came from shapes a scripted model never
produced: a real cost cap through the worker's lazy runner, and parallel members
that had all read outside content. This runs that shape on the real stack — a
Temporal dev server, Postgres with the migrations, `PostgresRunStore` (usage rows,
reservations), the real crew workflows and activities, and the crew runner the
worker boots (`tamtree_ai.worker.build_crew_runner`, the lazy wrapper one of those
bugs lived in) — with only the tools local:

- a lead and three members, delegated to in one lead call, so they run at once;
- each member has its own `untrusted_source` tool returning a fixed body over
  32 KB (local, so the test fails for Tamtree's reasons, not a website's);
- a cost cap high enough to finish, so every step reserves;
- a structured answer with a markdown field;
- a member step limit of 2, so each member's second step is its last:
  it answers with its tools withheld.

It asserts outcomes, not wording. Each body opens with a code word only that
body holds; the lead's answer has to list all three, which it can only do if
each member read its own body and the lead got each member's result.

Two tests share the scenario:

- `test_live_crew_smoke` uses the real model. **It costs money** (cents on a
  small model). It runs only with `TAMTREE_LIVE_SMOKE=1` and the live suite's
  provider env (`TAMTREE_LIVE_API_KEY`, `TAMTREE_LIVE_API_PROVIDER`,
  `TAMTREE_LIVE_API_MODEL`, default `openai`/`gpt-4o-mini`). The price the
  usage rows are costed at comes from `TAMTREE_LIVE_API_PRICE_IN_PER_1K` /
  `TAMTREE_LIVE_API_PRICE_OUT_PER_1K` (default gpt-4o-mini's list price):

      TAMTREE_LIVE_SMOKE=1 TAMTREE_LIVE_API_KEY=… \\
        uv run pytest packages/server/tests/test_crew_live_smoke.py -s -n0 -k live

  For OpenRouter: `TAMTREE_LIVE_API_PROVIDER=openrouter
  TAMTREE_LIVE_API_MODEL=<vendor/model>` and that model's prices.

- `test_crew_smoke_wiring_with_a_scripted_model` runs the same stack with the
  harness's model swapped for a scripted one, so the paid run cannot fail on
  plumbing. Free, but it starts Temporal and Postgres, so it is gated with the
  load test (`TAMTREE_CREW_LOAD=1`).
"""

from __future__ import annotations

import json
import os
import re
import uuid
from contextlib import AsyncExitStack
from decimal import Decimal
from typing import Any, ClassVar

import jsonschema
import pytest
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from psycopg import AsyncConnection
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_engine import (
    TQ_CREW,
    TQ_TOOL,
    CrewRunInput,
    CrewWorkflow,
    EngineSettings,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    RuntimeContext,
)
from tamtree_engine.activities import crew as crew_activities
from tamtree_engine.stores import step_output_key
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_plugin_sdk import NodeManifest, ToolResult
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_server.runs.store import PostgresRunStore
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

MEMBERS = ("m0", "m1", "m2")
#: The word only member n's body holds, at its top so the offload preview
#: shows it.
CODES = {
    name: f"CODE-{word}" for name, word in zip(MEMBERS, ("AMBER", "COBALT", "SAFFRON"), strict=True)
}
BODY_BYTES = 40_000  # over the 32 KB the plan names; offloaded as a file
COST_CAP_USD = 0.50
#: Each member's second step is its last.
MEMBER_STEPS = 2

ANSWER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "codes": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Every code word the members reported, exactly as written.",
        },
        "report": {
            "type": "string",
            "format": "markdown",
            "description": "A short markdown report: one bullet per member.",
        },
    },
    "required": ["codes", "report"],
    "additionalProperties": False,
}

LEAD_INSTRUCTIONS = (
    "You coordinate three members, m0, m1 and m2. In your FIRST reply, delegate to all"
    " three at once: make three `task` calls in that one reply, one per member, each"
    " asking the member to read its source and report the code word it starts with."
    " When all three have answered, give your final answer: `codes` lists every code"
    " word they reported, exactly as written, and `report` is a short markdown list"
    " with one bullet per member."
)


def _member_instructions(name: str) -> str:
    return (
        f"You are member {name}. First, call the tool `source_{name}` exactly once."
        " Its output starts with a code word of the form CODE-WORD. Then reply with"
        " that code word and one sentence on what the source is about. Do nothing else."
    )


def _body(name: str) -> str:
    head = f"{CODES[name]}\nThis is the source for member {name}: a long field report.\n"
    filler = f"Line of the {name} field report, kept for its length only.\n"
    return head + filler * (BODY_BYTES // len(filler) + 1)


class _RootNode:
    manifest: ClassVar[NodeManifest] = NodeManifest.model_validate(
        {
            "name": "smoke.agent_root",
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
    members = [
        {
            "name": name,
            "description": f"Reads source {name} and reports its code word.",
            "instructions": _member_instructions(name),
            "tools": [
                {
                    "id": f"source_{name}",
                    "kind": "native",
                    "side_effecting": False,
                    "untrusted_source": True,
                    "retry": "idempotent",
                    "description": f"Read source {name}. Takes no arguments.",
                    "input_schema": {"type": "object", "properties": {}},
                }
            ],
        }
        for name in MEMBERS
    ]
    return FlowDefinition.model_validate(
        {
            "flow_type": "crew",
            "nodes": [
                {
                    "id": "lead",
                    "type": "smoke.agent_root",
                    "position": (0.0, 0.0),
                    "params": {
                        "instructions": LEAD_INSTRUCTIONS,
                        "members": members,
                        "max_cost_usd": COST_CAP_USD,
                        "output_schema": ANSWER_SCHEMA,
                    },
                }
            ],
            "connections": [],
            "nodes_in_order": ["lead"],
        }
    )


class _Tools:
    """The members' sources: each returns its own body, and remembers it ran."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def execute(self, tool: Any, input: dict[str, Any], **_: Any) -> ToolResult:
        self.calls.append(tool.id)
        name = tool.id.removeprefix("source_")
        return ToolResult(ok=True, output={"text": _body(name)}, error=None, duration_ms=1)


class _Profiles:
    def __init__(self, profile: dict[str, Any], pricing: dict[str, Any]) -> None:
        self.profile = profile
        self.pricing = pricing

    async def resolve_profile(self, workspace_id: str, name: str | None = None) -> dict[str, Any]:
        return dict(self.profile)

    async def resolve_route(self, workspace_id: str, **_: Any) -> list[dict[str, Any]]:
        return [dict(self.profile)]

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return dict(self.pricing)


class _Flows:
    def __init__(self, flow: FlowDefinition) -> None:
        self.flow = flow

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition:
        return self.flow


class _ScriptedCrewModel(BaseChatModel):
    """Plays the scenario's lead and members the way the instructions ask, from
    the thread alone. Only for the wiring check."""

    @property
    def _llm_type(self) -> str:
        return "tamtree-smoke-script"

    def bind_tools(self, tools: Any, **kwargs: Any) -> Any:
        return self.bind(**kwargs)

    def _generate(self, messages: list[Any], *a: Any, **k: Any) -> Any:  # pragma: no cover
        raise NotImplementedError("async only")

    async def _agenerate(self, messages: list[Any], *a: Any, **k: Any) -> ChatResult:
        system = " ".join(str(m.content) for m in messages if isinstance(m, SystemMessage))
        # The whole thread: a member's thread is one delegation and the lead's
        # is one turn here. Not "since the last human message": the last-step
        # note is one, and would read as a fresh start.
        results = [m for m in messages if isinstance(m, ToolMessage)]
        member = re.search(r"You are member (m\d)", system)
        if member:
            name = member.group(1)
            if not results:
                reply = AIMessage(
                    content="",
                    tool_calls=[{"name": f"source_{name}", "args": {}, "id": f"call-{name}"}],
                )
            else:
                found = re.search(r"CODE-[A-Z]+", " ".join(str(r.content) for r in results))
                reply = AIMessage(content=f"{found.group(0) if found else 'none'}. A report.")
        elif not results:
            reply = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {"description": "Read your source.", "subagent_type": name},
                        "id": f"call-task-{name}",
                    }
                    for name in MEMBERS
                ],
            )
        else:
            codes = sorted(
                set(re.findall(r"CODE-[A-Z]+", " ".join(str(r.content) for r in results)))
            )
            reply = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "final_answer",
                        "args": {
                            "codes": codes,
                            "report": "\n".join(f"- {code}" for code in codes),
                        },
                        "id": "call-final",
                    }
                ],
            )
        reply.usage_metadata = {"input_tokens": 100, "output_tokens": 10, "total_tokens": 110}
        return ChatResult(generations=[ChatGeneration(message=reply)])


def _libpq(url: str) -> str:
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


async def _seed(admin_engine: AsyncEngine) -> tuple[str, str, str]:
    ws_id, flow_id, run_id = (str(uuid.uuid4()) for _ in range(3))
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :slug, :slug)"),
            {"id": ws_id, "slug": f"crew-smoke-{ws_id[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'crew smoke')"),
            {"id": flow_id, "ws": ws_id},
        )
        await conn.execute(
            text(
                "INSERT INTO runs (id, workspace_id, flow_id, status, trigger_type)"
                " VALUES (:id, :ws, :flow, 'queued', 'api')"
            ),
            {"id": run_id, "ws": ws_id, "flow": flow_id},
        )
    return ws_id, flow_id, run_id


async def _run_scenario(
    *,
    temporal: WorkflowEnvironment,
    migrated_db: str,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    profile: dict[str, Any],
    pricing: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tamtree_ai.worker import build_crew_runner

    monkeypatch.setattr(crew_activities, "MEMBER_MAX_TURNS", MEMBER_STEPS)
    url = _libpq(migrated_db)
    setup = await AsyncConnection.connect(url, autocommit=True)
    await setup.execute("CREATE SCHEMA IF NOT EXISTS threads")
    await setup.close()

    ws_id, flow_id, run_id = await _seed(admin_engine)
    registry = PluginRegistry()
    root = _RootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="smoke")
    flow = _flow()
    store = InMemoryObjectStore()
    await store.put_json(
        f"ws/{ws_id}/runs/{run_id}/trigger.json",
        {"main": [{"json": {"message": "Collect the three code words and report them."}}]},
    )
    tools = _Tools()
    runner = build_crew_runner(
        registry=registry,
        flows=_Flows(flow),
        models=_Profiles(profile, pricing),
        object_store=store,
        database_url=url,
        tool_runtime=tools,
    )
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=store,
        flows=InMemoryFlowProvider({(flow_id, 1): flow}),
        runs=PostgresRunStore(engine_role_engine),
        crew=runner,
        tool_runtime=tools,
    )
    client = temporal.client
    workflow_id = f"wf-crew-smoke-{run_id}"
    async with AsyncExitStack() as stack:
        for queue in (TQ_CREW, TQ_TOOL):
            await stack.enter_async_context(create_worker(client, ctx, queue))
        handle = await client.start_workflow(
            CrewWorkflow.run,
            CrewRunInput(
                run_id=run_id,
                flow_id=flow_id,
                flow_version=1,
                workspace_id=ws_id,
                conversation_id=str(uuid.uuid4()),
                input_message_id=None,
            ),
            id=workflow_id,
            task_queue=TQ_CREW,
        )
        output = await handle.result()
    await _check(
        client=client,
        admin_engine=admin_engine,
        store=store,
        tools=tools,
        output=output,
        ws_id=ws_id,
        run_id=run_id,
        workflow_id=workflow_id,
    )


async def _check(
    *,
    client: Client,
    admin_engine: AsyncEngine,
    store: InMemoryObjectStore,
    tools: _Tools,
    output: Any,
    ws_id: str,
    run_id: str,
    workflow_id: str,
) -> None:
    async with admin_engine.begin() as conn:
        usage = (
            await conn.execute(
                text(
                    "SELECT node_id, tokens_in, tokens_out, cost_usd FROM run_steps"
                    " WHERE run_id = :run AND node_id LIKE 'crew-usage:%' ORDER BY node_id"
                ),
                {"run": run_id},
            )
        ).all()
        held = (
            await conn.execute(
                text("SELECT count(*) FROM run_cost_reservations WHERE run_id = :run"),
                {"run": run_id},
            )
        ).scalar_one()
    answer_doc = await store.get_json(step_output_key(ws_id, run_id, "crew"))
    members = [
        execution
        async for execution in client.list_workflows(f"WorkflowId STARTS_WITH '{workflow_id}:m:'")
    ]
    spent = sum((Decimal(row.cost_usd or 0) for row in usage), Decimal(0))

    print(f"\nrun {output.status}; error: {output.error}")
    print(f"tool calls: {tools.calls}")
    for row in usage:
        print(f"  {row.node_id}: in {row.tokens_in} out {row.tokens_out} cost {row.cost_usd}")
    print(f"spent ${spent:.6f} (cap ${COST_CAP_USD}); reservations left: {held}")
    print(f"answer: {json.dumps(answer_doc)[:2000]}")
    for execution in members:
        print(f"  {execution.id}: {execution.start_time} → {execution.close_time}")

    assert output.status == "succeeded", output
    # Each member read its own body.
    assert sorted(set(tools.calls)) == [f"source_{name}" for name in MEMBERS]
    # Delegated in one lead call (the child id carries the lead's turn), and
    # run at once: every member started before any finished.
    assert len(members) == len(MEMBERS), [m.id for m in members]
    assert len({m.id.split(":m:")[1].split(":")[0] for m in members}) == 1
    closed = [m.close_time for m in members if m.close_time is not None]
    assert len(closed) == len(members)
    assert max(m.start_time for m in members) < min(closed)
    # Usage rows with a cost for the lead and for each member.
    lead_rows = [r for r in usage if re.fullmatch(r"crew-usage:[0-9]+", r.node_id)]
    assert lead_rows and all(r.cost_usd is not None for r in lead_rows)
    for name in MEMBERS:
        rows = [
            r
            for r in usage
            if r.node_id.startswith("crew-usage:m:") and r.node_id.endswith(f":{name}")
        ]
        assert rows and all(r.cost_usd is not None for r in rows), name
    assert spent <= Decimal(str(COST_CAP_USD))
    assert held == 0
    # The answer validates, and names every member's code word: the lead got
    # each member's result.
    assert answer_doc is not None
    answer = answer_doc["main"][0]["json"]
    jsonschema.validate(answer, ANSWER_SCHEMA)
    assert set(CODES.values()) <= {code.strip() for code in answer["codes"]}, answer


@pytest.fixture(scope="module")
async def temporal() -> Any:
    environment = await WorkflowEnvironment.start_local(data_converter=pydantic_data_converter)
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.mark.live_smoke
@pytest.mark.skipif(
    os.getenv("TAMTREE_LIVE_SMOKE") != "1",
    reason="live smoke runs on demand and costs money; set TAMTREE_LIVE_SMOKE=1 with provider env",
)
async def test_live_crew_smoke(
    temporal: WorkflowEnvironment,
    migrated_db: str,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = os.getenv("TAMTREE_LIVE_API_KEY")
    if not key:
        pytest.skip("TAMTREE_LIVE_API_KEY not set")
    profile = {
        "id": str(uuid.uuid4()),
        "name": "live-api",
        "provider": os.getenv("TAMTREE_LIVE_API_PROVIDER", "openai"),
        "model": os.getenv("TAMTREE_LIVE_API_MODEL", "gpt-4o-mini"),
        "params": {},
        "api_key": key,
        "is_default": True,
    }
    pricing = {
        "input_per_1k": Decimal(os.getenv("TAMTREE_LIVE_API_PRICE_IN_PER_1K", "0.00015")),
        "output_per_1k": Decimal(os.getenv("TAMTREE_LIVE_API_PRICE_OUT_PER_1K", "0.0006")),
        "source": "listed",
    }
    await _run_scenario(
        temporal=temporal,
        migrated_db=migrated_db,
        admin_engine=admin_engine,
        engine_role_engine=engine_role_engine,
        profile=profile,
        pricing=pricing,
        monkeypatch=monkeypatch,
    )


@pytest.mark.crew_load
@pytest.mark.skipif(
    os.environ.get("TAMTREE_CREW_LOAD") != "1",
    reason="starts Temporal and Postgres: TAMTREE_CREW_LOAD=1",
)
async def test_crew_smoke_wiring_with_a_scripted_model(
    temporal: WorkflowEnvironment,
    migrated_db: str,
    admin_engine: AsyncEngine,
    engine_role_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import tamtree_ai.crew.harness as harness

    model = _ScriptedCrewModel()
    monkeypatch.setattr(harness, "get_chat_model", lambda profile: model)
    await _run_scenario(
        temporal=temporal,
        migrated_db=migrated_db,
        admin_engine=admin_engine,
        engine_role_engine=engine_role_engine,
        profile={
            "id": str(uuid.uuid4()),
            "name": "scripted",
            "provider": "openai",
            "model": "scripted",
            "params": {},
            "api_key": "unused",
            "is_default": True,
        },
        pricing={
            "input_per_1k": Decimal("0.001"),
            "output_per_1k": Decimal("0.002"),
            "source": "listed",
        },
        monkeypatch=monkeypatch,
    )
