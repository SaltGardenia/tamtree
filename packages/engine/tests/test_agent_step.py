"""`run_agent_step` executes ai_root nodes with the model-profile seam
and live token fan-out — the plan routes kind `ai_root` to the agent
activity, the node reads its profile through `ctx.model_profile()`, and
`TokenEvent`s reach the publisher's best-effort channel (never the
lifecycle stream) while the step is still running."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, ClassVar

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    EngineSettings,
    InMemoryObjectStore,
    PipelineActivities,
    PipelineWorkflow,
    RunInput,
    RunOutput,
    RuntimeContext,
    step_output_key,
)
from tamtree_engine.temporal import create_worker
from tamtree_kernel import FlowDefinition, PluginRegistry
from tamtree_kernel.errors import ErrorCategory, TamtreeRunError
from tamtree_kernel.events import RunEvent, TokenEvent
from tamtree_kernel.run_context import as_run_context
from tamtree_plugin_sdk import ExecutionContext, Item, NodeConfigurationError, NodeManifest
from tamtree_plugin_sdk.groups import GROUP_NODES
from tamtree_plugin_sdk.tools import BinaryPutter, ToolLimits, ToolResult, ToolSpec
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment

PROFILE: dict[str, Any] = {
    "id": "22222222-2222-2222-2222-222222222222",
    "name": "fake default",
    "provider": "fake",
    "model": "fakemodel",
    "params": {},
    "api_key": None,
    "is_default": True,
}


def _manifest(**overrides: Any) -> NodeManifest:
    base: dict[str, Any] = {
        "display_name": "Test",
        "description": "test node",
        "category": "test",
        "kind": "action",
        "inputs": [{"name": "main"}],
        "outputs": [{"name": "main"}],
        "params": [],
    }
    return NodeManifest.model_validate(base | overrides)


class StartNode:
    manifest: ClassVar[NodeManifest] = _manifest(name="test.start", kind="trigger", inputs=[])

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        return {"main": [Item()]}


class AiEchoNode:
    """Minimal ai_root node: resolves the default profile and streams two
    token deltas through the context before returning."""

    manifest: ClassVar[NodeManifest] = _manifest(name="test.ai_echo", kind="ai_root")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        profile = await ctx.model_profile()
        run_ctx = as_run_context(ctx)
        for delta in ("hel", "lo"):
            await run_ctx.emit_event(
                TokenEvent(
                    run_id=ctx.run_id,
                    seq=0,
                    ts=datetime.now(UTC),
                    step_id=ctx.node_id,
                    delta=delta,
                )
            )
        return {
            "main": [Item.model_validate({"json": {"text": "hello", "profile": profile["name"]}})]
        }


class AiAgentReaderNode:
    """Minimal ai_root node exercising the Agent step's two reads: the
    published-agent config and the pinned skill versions behind it."""

    manifest: ClassVar[NodeManifest] = _manifest(name="test.ai_agent_reader", kind="ai_root")

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        agent = await ctx.resolve_agent("agent-1")
        assert agent is not None
        versions = await ctx.skill_versions(agent["skills"])
        return {
            "main": [
                Item.model_validate(
                    {
                        "json": {
                            "instructions": agent["instructions"],
                            "skills": [version["content_md"] for version in versions],
                            "missing": await ctx.resolve_agent("agent-gone"),
                            "no_ids": await ctx.skill_versions([]),
                        }
                    }
                )
            ]
        }


class MisconfiguredNode:
    """A node that declares itself unrunnable as configured. Counts attempts so
    the test can prove the envelope did not retry it."""

    manifest: ClassVar[NodeManifest] = _manifest(name="test.misconfigured")
    attempts: ClassVar[int] = 0

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        MisconfiguredNode.attempts += 1
        raise NodeConfigurationError(
            "pick a crew for this step — it has nothing to run without one"
        )


#: What `tamtree_ai.providers.models.provider_failure` raises for the Bedrock
#: Marketplace denial that prompted it. Built here rather than imported:
#: the engine's tests cannot import `tamtree_ai`. The translation
#: itself is pinned in `packages/ai/tests/test_models.py`.
_DENIAL = (
    "Amazon Bedrock refused model profile “Bedrock_Haiku”: Model access is denied due to"
    " IAM user or service role is not authorized to perform the required AWS Marketplace"
    " actions (aws-marketplace:ViewSubscriptions, aws-marketplace:Subscribe) to enable"
    " access to this model."
)
#: LiteLLM's wrapper for it, matched by module like every driver error.
APIConnectionError: type[Exception] = type(
    "APIConnectionError", (Exception,), {"__module__": "litellm.exceptions"}
)


class ProviderDeniedNode:
    """An LLM step whose model call the provider refused, as the AI nodes raise
    it after translation. Counts attempts: a refusal must not be retried."""

    manifest: ClassVar[NodeManifest] = _manifest(name="test.ai_denied", kind="ai_root")
    attempts: ClassVar[int] = 0

    async def execute(self, ctx: ExecutionContext) -> dict[str, list[Item]]:
        ProviderDeniedNode.attempts += 1
        try:
            raise APIConnectionError("litellm.APIConnectionError: BedrockException - …")
        except APIConnectionError as cause:
            raise TamtreeRunError.of("resource.model_access_denied", _DENIAL) from cause


class SpyAgentSource:
    """Records the workspace it was asked for: the engine binds the seam to the
    run's workspace, so a node can never name another tenant's agent."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.versions: list[str | None] = []

    async def resolve_agent(
        self, workspace_id: str, agent_id: str, *, version_id: str | None = None
    ) -> dict[str, Any] | None:
        self.calls.append((workspace_id, agent_id))
        self.versions.append(version_id)
        if agent_id != "agent-1":
            return None
        return {
            "instructions": "Summarize the input.",
            "model_profile": None,
            "model_tier": None,
            "persona": "",
            "policies": [],
            "allow_general_subagents": False,
            "memory_mode": "off",
            "skills": ["skill-v1"],
            "tools": [],
        }


class SpySkillSource:
    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []

    async def resolve_skills(
        self, workspace_id: str, skill_version_ids: list[str]
    ) -> list[dict[str, Any]]:
        self.calls.append((workspace_id, list(skill_version_ids)))
        return [
            {
                "id": sid,
                "name": "summarizing",
                "content_md": f"---\nname: summarizing\n---\nbody of {sid}",
                "scan_status": "clean",
            }
            for sid in skill_version_ids
        ]


class SpyToolRuntime:
    """Records exactly how the context called — the engine owns the
    workspace, the idempotency-key policy and the binary store, so those are
    the interesting assertions, not the result."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: BinaryPutter | None = None,
    ) -> ToolResult:
        self.calls.append(
            {
                "tool": tool,
                "input": input,
                "workspace_id": workspace_id,
                "idempotency_key": idempotency_key,
                "limits": limits,
                "binary_store": binary_store,
            }
        )
        return ToolResult(ok=True, output={"echo": input}, error=None, duration_ms=1)


def _read_tool(**overrides: Any) -> ToolSpec:
    return ToolSpec.model_validate({"id": "tool-1", "kind": "native"} | overrides)


class FixedResolver:
    async def resolve_profile(
        self, workspace_id: str, name: str | None = None
    ) -> dict[str, Any] | None:
        return dict(PROFILE) if name in (None, PROFILE["name"]) else None

    async def resolve_builtin(self, workspace_id: str, builtin: str) -> dict[str, Any] | None:
        return await self.resolve_profile(workspace_id, None)

    async def resolve_route(
        self,
        workspace_id: str,
        *,
        tier: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        profile = await self.resolve_profile(workspace_id, profile_name)
        return [profile] if profile is not None else []

    async def test_connection(self, workspace_id: str, profile_id: str) -> dict[str, Any]:
        return {"ok": True, "message": "connected", "latency_ms": 0}

    async def resolve_pricing(self, provider: str, model: str) -> dict[str, Any] | None:
        return None  # unpriced: steps ledger tokens with cost 0


class SpyEvents:
    def __init__(self) -> None:
        self.lifecycle: list[RunEvent] = []
        self.tokens: list[TokenEvent] = []

    async def publish(self, event: RunEvent, *, workspace_id: str = "ws") -> str:
        self.lifecycle.append(event)
        return str(len(self.lifecycle))

    async def publish_token(self, event: TokenEvent) -> None:
        self.tokens.append(event)

    async def close_run(self, run_id: str) -> None:
        return None


AI_FLOW = FlowDefinition.model_validate(
    {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "test.start", "position": (0.0, 0.0)},
            {"id": "chat", "type": "test.ai_echo", "position": (1.0, 0.0)},
        ],
        "connections": [{"from_node": "start", "to_node": "chat"}],
        "nodes_in_order": ["start", "chat"],
    }
)


AGENT_FLOW = FlowDefinition.model_validate(
    {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "test.start", "position": (0.0, 0.0)},
            {"id": "chat", "type": "test.ai_agent_reader", "position": (1.0, 0.0)},
        ],
        "connections": [{"from_node": "start", "to_node": "chat"}],
        "nodes_in_order": ["start", "chat"],
    }
)


MISCONFIGURED_FLOW = FlowDefinition.model_validate(
    {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "test.start", "position": (0.0, 0.0)},
            {"id": "chat", "type": "test.misconfigured", "position": (1.0, 0.0)},
        ],
        "connections": [{"from_node": "start", "to_node": "chat"}],
        "nodes_in_order": ["start", "chat"],
    }
)

DENIED_FLOW = FlowDefinition.model_validate(
    {
        "flow_type": "pipeline",
        "nodes": [
            {"id": "start", "type": "test.start", "position": (0.0, 0.0)},
            {"id": "chat", "type": "test.ai_denied", "position": (1.0, 0.0)},
        ],
        "connections": [{"from_node": "start", "to_node": "chat"}],
        "nodes_in_order": ["start", "chat"],
    }
)


class StaticFlowProvider:
    def __init__(self, flow: FlowDefinition = AI_FLOW) -> None:
        self._flow = flow

    async def load(self, workspace_id: str, flow_id: str, flow_version: int) -> FlowDefinition:
        return self._flow

    async def resolve_published(self, workspace_id: str, flow_id: str) -> Any | None:
        return None  # no nesting in these tests


def _runtime(
    flow: FlowDefinition = AI_FLOW,
    *,
    agents: Any = None,
    skills: Any = None,
    tool_runtime: Any = None,
) -> tuple[RuntimeContext, InMemoryObjectStore, SpyEvents]:
    registry = PluginRegistry()
    for impl in (
        StartNode(),
        AiEchoNode(),
        AiAgentReaderNode(),
        MisconfiguredNode(),
        ProviderDeniedNode(),
    ):
        registry.register(GROUP_NODES, impl.manifest.name, impl, plugin="test-plugin")
    store = InMemoryObjectStore()
    events = SpyEvents()
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(),
        object_store=store,
        flows=StaticFlowProvider(flow),
        events=events,
        models=FixedResolver(),
        agents=agents,
        skills=skills,
        tool_runtime=tool_runtime,
    )
    return ctx, store, events


RUN = RunInput(run_id="run-ai-1", flow_id="flow-ai", flow_version=1, workspace_id="ws-1")


@pytest.fixture(scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


@pytest.fixture
def client(env: WorkflowEnvironment) -> Client:
    return env.client


async def test_plan_routes_ai_root_to_the_agent_role() -> None:
    ctx, _, _ = _runtime()
    plan = await PipelineActivities(ctx).load_execution_plan(RUN)
    roles = {node.id: node.role for node in plan.nodes}
    assert roles == {"start": "standard", "chat": "agent"}


async def test_agent_step_runs_with_profile_and_streams_tokens(client: Client) -> None:
    ctx, store, events = _runtime()
    async with create_worker(client, ctx, TQ_DEFAULT):
        output: RunOutput = await client.execute_workflow(
            PipelineWorkflow.run,
            RUN,
            id="wf-run-ai-1",
            task_queue=TQ_DEFAULT,
        )
    assert output.status == "succeeded"

    doc = await store.get_json(step_output_key("ws-1", "run-ai-1", "chat"))
    assert doc is not None
    assert doc["main"][0]["json"] == {"text": "hello", "profile": "fake default"}

    # Tokens rode the best-effort channel, not the lifecycle stream.
    assert "".join(token.delta for token in events.tokens) == "hello"
    assert all(token.step_id == "chat" for token in events.tokens)
    assert not any(isinstance(event, TokenEvent) for event in events.lifecycle)


async def test_agent_and_skill_seams_are_bound_to_the_runs_workspace(client: Client) -> None:
    """The Agent step's two reads reach the wired sources through the node
    context, scoped to the run's workspace — the node names an agent id, never
    a tenant. A missing agent resolves to None rather than raising, so the node
    owns the "publish it or pick another" copy."""
    agents, skills = SpyAgentSource(), SpySkillSource()
    ctx, store, _ = _runtime(AGENT_FLOW, agents=agents, skills=skills)
    async with create_worker(client, ctx, TQ_DEFAULT):
        output: RunOutput = await client.execute_workflow(
            PipelineWorkflow.run,
            RUN,
            id="wf-run-ai-agent-1",
            task_queue=TQ_DEFAULT,
        )
    assert output.status == "succeeded"

    doc = await store.get_json(step_output_key("ws-1", "run-ai-1", "chat"))
    assert doc is not None
    assert doc["main"][0]["json"] == {
        "instructions": "Summarize the input.",
        "skills": ["---\nname: summarizing\n---\nbody of skill-v1"],
        "missing": None,
        "no_ids": [],
    }
    assert agents.calls == [("ws-1", "agent-1"), ("ws-1", "agent-gone")]
    # An empty id list short-circuits in the context — no store round trip.
    assert skills.calls == [("ws-1", ["skill-v1"])]


async def test_agent_seams_fail_loudly_when_the_worker_has_none() -> None:
    """In-memory/dev boots wire no DB-backed sources. Fail like `ctx.assets`
    does rather than report the agent as missing — "not configured" and "not
    published" are different problems with different fixes."""
    from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext

    ctx, _, _ = _runtime(AGENT_FLOW)
    exec_ctx = _NodeExecutionContext(
        run=RUN,
        node=AGENT_FLOW.nodes[1],
        inputs={},
        node_items={},
        store=ctx.object_store,  # type: ignore[arg-type]
    )
    with pytest.raises(RuntimeError, match="agent source is not configured"):
        await exec_ctx.resolve_agent("agent-1")
    with pytest.raises(RuntimeError, match="skill source is not configured"):
        await exec_ctx.skill_versions(["skill-v1"])
    with pytest.raises(RuntimeError, match="tool runtime is not configured"):
        await exec_ctx.run_tool(_read_tool(), {})


def _tool_context(tool_runtime: Any) -> Any:
    from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext

    ctx, _, _ = _runtime(AGENT_FLOW, tool_runtime=tool_runtime)
    return _NodeExecutionContext(
        run=RUN,
        node=AGENT_FLOW.nodes[1],
        inputs={},
        node_items={},
        store=ctx.object_store,  # type: ignore[arg-type]
        tool_runtime=tool_runtime,
    )


async def test_run_tool_executes_a_read_only_spec_through_the_runtime() -> None:
    """For a pipeline step. The engine keeps the choke point, so it — not
    the node — decides the workspace, the idempotency key and the binary store:
    the contract requires a key only for side-effecting tools, and those
    never get here, so None is the correct key rather than an omission. The
    binary store is the context itself, which is how a read tool returning
    bytes stores refs instead of inline payloads."""
    runtime = SpyToolRuntime()
    exec_ctx = _tool_context(runtime)

    result = await exec_ctx.run_tool(_read_tool(), {"query": "kb lookup"})

    assert result.ok is True
    assert result.output == {"echo": {"query": "kb lookup"}}
    (call,) = runtime.calls
    assert call["workspace_id"] == RUN.workspace_id
    assert call["idempotency_key"] is None
    assert call["limits"] == ToolLimits()
    assert call["binary_store"] is exec_ctx


async def test_run_tool_refuses_a_side_effecting_spec_without_the_opt_out() -> None:
    """second line of defence: the node partitions its agent's tools and
    refuses first, but the context refuses too, so a node that forgets cannot
    reach the approval gate a pipeline step has no seam to park on.
    Non-retryable — attaching approval to a pipeline step is a config decision,
    and no number of retries turns it into a different one."""
    runtime = SpyToolRuntime()
    exec_ctx = _tool_context(runtime)

    with pytest.raises(ApplicationError, match="needs approval") as caught:
        await exec_ctx.run_tool(_read_tool(side_effecting=True), {"amount": 120})

    assert caught.value.non_retryable is True
    assert "Runs without asking" in str(caught.value)
    assert runtime.calls == []  # refused before the runtime is reached


async def test_run_tool_runs_an_autonomous_spec_with_an_idempotency_key() -> None:
    """`allow_autonomous` is the author's per-tool opt-out from the
    approval gate, so the call goes through — and the contract requires a key for any
    side-effecting call, which the engine mints rather than the node."""
    runtime = SpyToolRuntime()
    exec_ctx = _tool_context(runtime)

    result = await exec_ctx.run_tool(
        _read_tool(side_effecting=True, allow_autonomous=True), {"amount": 120}
    )

    assert result.ok is True
    (call,) = runtime.calls
    key = call["idempotency_key"]
    assert key is not None
    assert key.startswith(f"{RUN.run_id}:{AGENT_FLOW.nodes[1].id}:1:")


async def test_two_identical_autonomous_calls_get_distinct_keys() -> None:
    """The ordinal is what keeps a deliberate repeat a repeat. Keyed on tool and
    input alone, a second identical send would come back `deduplicated` and the
    email would never go out — the crew's `{run_id}:{turn}:{tool_call_id}` has
    the same property."""
    runtime = SpyToolRuntime()
    exec_ctx = _tool_context(runtime)
    tool = _read_tool(side_effecting=True, allow_autonomous=True)

    await exec_ctx.run_tool(tool, {"amount": 120})
    await exec_ctx.run_tool(tool, {"amount": 120})

    first, second = (call["idempotency_key"] for call in runtime.calls)
    assert first != second
    assert first.rsplit(":", 1)[1] == second.rsplit(":", 1)[1]  # same input digest


async def test_a_diverging_retry_does_not_collide_with_the_first_attempt() -> None:
    """The digest covers what the ordinal cannot. A retry re-runs the *model*,
    which is nondeterministic, so call #1 on the retry may be a different call.
    Without the digest it would hit the first attempt's cached result and the
    agent would be told it emailed someone it never emailed."""
    tool = _read_tool(side_effecting=True, allow_autonomous=True)

    first_attempt = SpyToolRuntime()
    await _tool_context(first_attempt).run_tool(tool, {"to": "bob@example.com"})
    retry = SpyToolRuntime()
    await _tool_context(retry).run_tool(tool, {"to": "carol@example.com"})

    assert first_attempt.calls[0]["idempotency_key"] != retry.calls[0]["idempotency_key"]


async def test_an_identical_replay_reuses_the_key_so_the_send_dedups() -> None:
    """The other half: a retry that re-runs the same call must produce the same
    key, which is what makes the store return the stored result instead of
    sending twice. Fresh context per attempt, exactly as a retried activity gets."""
    tool = _read_tool(side_effecting=True, allow_autonomous=True)

    first_attempt = SpyToolRuntime()
    await _tool_context(first_attempt).run_tool(tool, {"to": "bob@example.com"})
    retry = SpyToolRuntime()
    await _tool_context(retry).run_tool(tool, {"to": "bob@example.com"})

    assert first_attempt.calls[0]["idempotency_key"] == retry.calls[0]["idempotency_key"]


async def test_a_misconfigured_node_fails_non_retryably(client: Client) -> None:
    """The gap Phase 1 and Phase 3 both worked around, now closed. A node
    raising is normally a transient domain event, so the step envelope surfaces
    it BENIGN and retryable. `NodeConfigurationError` is the node saying "no
    attempt count fixes this" — `packages/ai` cannot raise a non-retryable
    `ApplicationError` itself (the layering rules forbid importing temporalio), so the type
    is how that intent crosses the layer boundary.

    Asserted through a real workflow, because retryability is a property of the
    activity failure the workflow sees, not of the exception the node threw: a
    retryable one would burn the budget and surface as
    RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED, hiding the message the author needs.

    The workflow *completes*: the step envelope now classifies a
    misconfiguration as `workflow.invalid_definition`, and a tenant fault is a
    reported business outcome, not a Temporal workflow failure — otherwise a
    blank parameter and our own schema drift look identical in the metrics you
    would want to alert on.
    """
    MisconfiguredNode.attempts = 0
    ctx, _, _ = _runtime(MISCONFIGURED_FLOW)
    async with create_worker(client, ctx, TQ_DEFAULT):
        out = await client.execute_workflow(
            PipelineWorkflow.run,
            RUN,
            id="wf-run-ai-misconfigured-1",
            task_queue=TQ_DEFAULT,
        )

    # The whole point: one attempt, not the retry budget.
    assert MisconfiguredNode.attempts == 1
    assert out.status == "failed"
    assert out.failed_node_id == "chat"
    failure = out.run_error
    assert failure is not None
    # And the node's own copy reaches the author, rather than being buried under
    # RETRY_STATE_MAXIMUM_ATTEMPTS_REACHED — or replaced by the platform apology.
    assert failure.code == "workflow.invalid_definition"
    assert failure.category is ErrorCategory.WORKFLOW
    assert failure.retryable is False
    assert "pick a crew for this step" in failure.message


async def test_a_provider_refusal_fails_the_step_once_with_its_own_sentence(
    client: Client,
) -> None:
    """The provider-error incident on the pipeline path: an LLM step whose
    provider refused the profile. The step fails on its first attempt, the
    run error carries the step's `node_id`, and the banner gets the provider's
    sentence under `resource.model_access_denied`, not the platform apology."""
    ProviderDeniedNode.attempts = 0
    ctx, _, _ = _runtime(DENIED_FLOW)
    async with create_worker(client, ctx, TQ_DEFAULT):
        out = await client.execute_workflow(
            PipelineWorkflow.run, RUN, id="wf-run-ai-denied-1", task_queue=TQ_DEFAULT
        )

    assert ProviderDeniedNode.attempts == 1
    assert out.status == "failed"
    assert out.failed_node_id == "chat"
    failure = out.run_error
    assert failure is not None
    assert failure.code == "resource.model_access_denied"
    assert failure.category is ErrorCategory.RESOURCE
    assert failure.retryable is False
    assert failure.node_id == "chat"
    assert "Model access is denied" in failure.message
    assert "“Bedrock_Haiku”" in failure.message


def test_node_configuration_error_is_a_value_error() -> None:
    """Subclassing `ValueError` is what let the AI nodes adopt the type without
    breaking a single `except ValueError` or `pytest.raises(ValueError)`."""
    assert issubclass(NodeConfigurationError, ValueError)


async def test_run_tool_omits_binary_store_for_a_legacy_runtime() -> None:
    """`binary_store` is additive at load time but not at call time, so
    a third-party runtime still on the 1.0 signature must not be handed it."""

    class LegacyRuntime:
        def __init__(self) -> None:
            self.calls: list[dict[str, Any]] = []

        async def execute(
            self,
            tool: ToolSpec,
            input: dict[str, Any],
            *,
            workspace_id: str,
            idempotency_key: str | None,
            limits: ToolLimits,
        ) -> ToolResult:
            self.calls.append({"tool": tool, "input": input})
            return ToolResult(ok=True, output={}, error=None, duration_ms=0)

    runtime = LegacyRuntime()
    exec_ctx = _tool_context(runtime)

    result = await exec_ctx.run_tool(_read_tool(), {"query": "x"})

    assert result.ok is True
    assert len(runtime.calls) == 1
    assert await exec_ctx.skill_versions([]) == []  # nothing asked, nothing needed
