"""A `code_run` segment parks, `CrewActivities.run_code_tool` runs the
call on `tq-default`, and the next segment resumes with the outcome.

The harness and the sandbox are faked (behind `SegmentRunner` and the tool
runtime); what is exercised is the engine's half: the checks it makes again
(deployment, workspace switch, pre-check), the scratch-file round trip
through the object store, the per-turn cap, and the audit step."""

from collections.abc import AsyncIterator
from typing import Any

import pytest
from tamtree_engine import (
    TQ_DEFAULT,
    CrewRunInput,
    CrewWorkflow,
    EngineSettings,
    InMemoryFlowProvider,
    InMemoryObjectStore,
    RunOutput,
    RuntimeContext,
)
from tamtree_engine.stores import crew_fs_key, step_output_key
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.crew import CODE_RUN_MAX_CALLS
from tamtree_kernel import PluginRegistry
from tamtree_plugin_sdk import ToolLimits, ToolResult, ToolSpec
from tamtree_plugin_sdk.groups import GROUP_NODES
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment

from .test_crew_workflow import AgentRootNode, ScriptedRunner, SpyRunStore, crew_flow

pytestmark = pytest.mark.code_security


class CodeRunStore(SpyRunStore):
    def __init__(self, *, allowed: bool) -> None:
        super().__init__()
        self.allowed = allowed

    async def agents_may_run_code(self, workspace_id: str) -> bool:
        return self.allowed


class FakeCodeRuntime:
    """Stands in for the code driver: records each call and answers with
    `answer` (a ToolResult)."""

    name = "fake"

    def __init__(self, answer: ToolResult) -> None:
        self.answer = answer
        self.calls: list[tuple[dict[str, Any], ToolLimits]] = []

    async def execute(
        self,
        tool: ToolSpec,
        input: dict[str, Any],
        *,
        workspace_id: str,
        idempotency_key: str | None,
        limits: ToolLimits,
        binary_store: Any = None,
    ) -> ToolResult:
        self.calls.append((input, limits))
        return self.answer


_OK = ToolResult(
    ok=True,
    output={"logs": ["2 rows"], "result": 7, "files_written": {"total.json": '{"total": 7}'}},
    error=None,
    duration_ms=12,
)


def _code_seg(code: str = "result = 1", files: list[str] | None = None) -> dict[str, Any]:
    return {
        "kind": "code_run",
        "turns_used": 1,
        "code_run": {"code": code, "data": [1, 2], "files": files or []},
    }


def _runtime(
    runner: ScriptedRunner,
    *,
    allowed: bool = True,
    available: bool = True,
    answer: ToolResult = _OK,
) -> tuple[RuntimeContext, CodeRunStore, FakeCodeRuntime]:
    registry = PluginRegistry()
    root = AgentRootNode()
    registry.register(GROUP_NODES, root.manifest.name, root, plugin="test-plugin")
    runs = CodeRunStore(allowed=allowed)
    code = FakeCodeRuntime(answer)
    ctx = RuntimeContext(
        registry=registry,
        settings=EngineSettings(code_run_available=available),
        object_store=InMemoryObjectStore(),
        flows=InMemoryFlowProvider({("flow-crew", 1): crew_flow()}),
        runs=runs,
        crew=runner,
        tool_runtime=code,
    )
    return ctx, runs, code


@pytest.fixture(scope="module")
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


async def _execute(client: Client, ctx: RuntimeContext, run_id: str) -> RunOutput:
    run = CrewRunInput(
        run_id=run_id,
        flow_id="flow-crew",
        flow_version=1,
        workspace_id="ws-1",
        conversation_id=f"conv-{run_id}",
    )
    async with create_worker(client, ctx, TQ_DEFAULT):
        return await client.execute_workflow(
            CrewWorkflow.run, run, id=f"wf-{run_id}", task_queue=TQ_DEFAULT
        )


_FINAL = {"kind": "final_answer", "turns_used": 1, "answer": "done"}


async def test_a_call_runs_on_the_engine_and_the_segment_resumes_with_it(
    env: WorkflowEnvironment,
) -> None:
    runner = ScriptedRunner([_code_seg(files=["/notes/orders.csv"]), _FINAL])
    ctx, runs, code = _runtime(runner)
    assert ctx.object_store is not None
    await ctx.object_store.put_json(
        crew_fs_key("ws-1", "run-code-1"),
        {"/notes/orders.csv": {"content": "id,qty\n1,3\n", "encoding": "utf-8"}},
    )
    output = await _execute(env.client, ctx, "run-code-1")
    assert output.status == "succeeded"

    ((call, limits),) = code.calls
    assert call["code_run"] == {"files": {"notes/orders.csv": "id,qty\n1,3\n"}}
    assert call["data"] == [1, 2]
    assert call["require_netns"] is True  # not a dev machine
    assert (limits.network, limits.timeout_s, limits.memory_mb) == ("off", 30, 256)

    resumed = runner.calls[1]["resume_value"]
    assert resumed == {
        "ok": True,
        "result": 7,
        "output": ["2 rows"],
        "files_written": ["/out/total.json"],
        "duration_ms": 12,
    }
    fs = await ctx.object_store.get_json(crew_fs_key("ws-1", "run-code-1"))
    assert fs is not None
    assert fs["/out/total.json"]["content"] == '{"total": 7}'

    (step,) = [s for s in runs.steps if s.node_type == "crew.code_run"]
    assert step.status == "succeeded"
    assert step.node_id == "code_run:1.1"
    audit = await ctx.object_store.get_json(step_output_key("ws-1", "run-code-1", step.node_id))
    assert audit is not None
    record = audit["main"][0]["json"]
    assert record["code"] == "result = 1"
    assert len(record["code_digest"]) == 64
    assert record["files"] == ["/notes/orders.csv"]


async def test_two_calls_in_one_turn_resume_together_keyed_by_interrupt(
    env: WorkflowEnvironment,
) -> None:
    """Phase H: a `tool_calls` segment parks on two `code_run` calls. The
    workflow runs both and resumes once, with each result under its call's
    interrupt id."""
    both = {
        "kind": "tool_calls",
        "turns_used": 1,
        "tool_calls": [
            {"id": "int-a", "kind": "code_run", "code_run": {"code": "result = 1"}},
            {"id": "int-b", "kind": "code_run", "code_run": {"code": "result = 2"}},
        ],
    }
    runner = ScriptedRunner([both, _FINAL])
    ctx, runs, code = _runtime(runner)
    assert (await _execute(env.client, ctx, "run-code-both")).status == "succeeded"

    assert len(code.calls) == 2
    resumed = runner.calls[1]["resume_value"]
    assert set(resumed) == {"int-a", "int-b"}
    assert all(answer["ok"] is True for answer in resumed.values())
    steps = sorted(s.node_id for s in runs.steps if s.node_type == "crew.code_run")
    assert steps == ["code_run:1.1", "code_run:1.2"]


@pytest.mark.parametrize(
    ("allowed", "available", "said"),
    [
        pytest.param(False, True, "switched off for this workspace", id="switch-off"),
        pytest.param(True, False, "isn't available on this deployment", id="no-runtime"),
    ],
)
async def test_a_refused_call_never_reaches_the_driver(
    env: WorkflowEnvironment, allowed: bool, available: bool, said: str
) -> None:
    runner = ScriptedRunner([_code_seg(), _FINAL])
    ctx, runs, code = _runtime(runner, allowed=allowed, available=available)
    run_id = f"run-code-refused-{allowed}-{available}"
    assert (await _execute(env.client, ctx, run_id)).status == "succeeded"
    assert code.calls == []
    resumed = runner.calls[1]["resume_value"]
    assert resumed["ok"] is False
    assert said in resumed["error"]
    (step,) = [s for s in runs.steps if s.node_type == "crew.code_run"]
    assert step.status == "failed"


async def test_the_engine_applies_the_pre_check_again(env: WorkflowEnvironment) -> None:
    runner = ScriptedRunner([_code_seg(code="import os"), _FINAL])
    ctx, _, code = _runtime(runner)
    await _execute(env.client, ctx, "run-code-precheck")
    assert code.calls == []
    assert "`import os` isn't allowed" in runner.calls[1]["resume_value"]["error"]


async def test_a_missing_scratch_file_is_named(env: WorkflowEnvironment) -> None:
    runner = ScriptedRunner([_code_seg(files=["/nope.csv"]), _FINAL])
    ctx, _, code = _runtime(runner)
    await _execute(env.client, ctx, "run-code-missing")
    assert code.calls == []
    assert runner.calls[1]["resume_value"]["error"] == "There's no scratch file /nope.csv."


async def test_calls_past_the_cap_are_answered_without_running(env: WorkflowEnvironment) -> None:
    runner = ScriptedRunner([_code_seg() for _ in range(CODE_RUN_MAX_CALLS + 1)] + [_FINAL])
    ctx, _, code = _runtime(runner)
    await _execute(env.client, ctx, "run-code-cap")
    assert len(code.calls) == CODE_RUN_MAX_CALLS
    last = runner.calls[-1]["resume_value"]
    assert last == {
        "ok": False,
        "error": f"code_run is limited to {CODE_RUN_MAX_CALLS} calls per turn.",
    }


async def test_a_failure_of_the_code_is_an_ordinary_result(env: WorkflowEnvironment) -> None:
    failed = ToolResult(
        ok=False,
        output={"logs": ["before"], "error_line": 2},
        error="ValueError: nope",
        duration_ms=5,
    )
    runner = ScriptedRunner([_code_seg(), _FINAL])
    ctx, _, _ = _runtime(runner, answer=failed)
    assert (await _execute(env.client, ctx, "run-code-fail")).status == "succeeded"
    assert runner.calls[1]["resume_value"] == {
        "ok": False,
        "error": "ValueError: nope",
        "output": ["before"],
        "line": 2,
        "duration_ms": 5,
    }


async def test_a_member_s_call_uses_the_member_s_own_scratch_doc(
    env: WorkflowEnvironment,
) -> None:
    """Crew economy: a member stages from and writes to its own doc, the
    one its steps read, never the lead's (which another member, or the lead,
    may be rewriting at the same time)."""
    from tamtree_engine.stores import crew_member_fs_key

    from .test_crew_members import CrewRunner, _answer, _delegate, _parked

    runner = CrewRunner(
        [_parked(_delegate("call-a")), _FINAL],
        {"call-a": [_code_seg(files=["/notes/orders.csv"]), _answer("A ran it.")]},
    )
    ctx, _, code = _runtime(runner)  # type: ignore[arg-type]
    assert ctx.object_store is not None
    member_key = crew_member_fs_key("ws-1", "run-code-m", 1, "call-a")
    await ctx.object_store.put_json(
        member_key, {"/notes/orders.csv": {"content": "id,qty\n2,5\n", "encoding": "utf-8"}}
    )
    await ctx.object_store.put_json(
        crew_fs_key("ws-1", "run-code-m"),
        {"/notes/orders.csv": {"content": "the lead's copy", "encoding": "utf-8"}},
    )
    output = await _execute(env.client, ctx, "run-code-m")
    assert output.status == "succeeded"

    ((call, _),) = code.calls
    assert call["code_run"] == {"files": {"notes/orders.csv": "id,qty\n2,5\n"}}
    member_fs: dict[str, Any] = await ctx.object_store.get_json(member_key) or {}
    assert member_fs["/out/total.json"]["content"] == '{"total": 7}'
    lead_fs: dict[str, Any] = (
        await ctx.object_store.get_json(crew_fs_key("ws-1", "run-code-m")) or {}
    )
    assert set(lead_fs) == {"/notes/orders.csv"}
