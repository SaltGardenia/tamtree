"""Step suspension, engine half, first slice.

`ctx.prepare_resume` / `ctx.suspend` / `ctx.state` on the pipeline worker's
node context, over the `ResumeTokenStore` seam. The workflow's wait and the
activity's handling of `StepSuspended` are tested separately.
"""

from datetime import UTC, datetime, timedelta

import pytest
from tamtree_engine import (
    EngineSettings,
    InMemoryObjectStore,
    InMemoryResumeTokenStore,
    ResumeTokenRequest,
    ResumeTokenSweepInput,
    RunInput,
    RuntimeContext,
)
from tamtree_engine.activities.pipeline import PipelineActivities
from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext
from tamtree_kernel import NodeInstance, PluginRegistry
from tamtree_kernel.errors import TamtreeRunError
from tamtree_plugin_sdk import (
    CallbackWait,
    ExecutionContext,
    NodeConfigurationError,
    PollWait,
    StepSuspended,
)

RUN = RunInput(
    run_id="run-s-1", flow_id="flow-s", flow_version=2, workspace_id="ws-1", step_prefix="loop.2."
)
NODE = NodeInstance(id="fn", type="tamtree.cloud_function", params={}, position=(0.0, 0.0))


def _ctx(tokens: InMemoryResumeTokenStore | None, **kwargs: object) -> _NodeExecutionContext:
    return _NodeExecutionContext(
        run=RUN,
        node=NODE,
        inputs={},
        node_items={},
        store=InMemoryObjectStore(),
        resume_tokens=tokens,
        **kwargs,  # type: ignore[arg-type]
    )


def test_the_engine_context_is_still_an_execution_context() -> None:
    assert isinstance(_ctx(None), ExecutionContext)


async def test_prepare_resume_mints_one_row_per_call_and_remembers_it() -> None:
    tokens = InMemoryResumeTokenStore(base_url="https://tamtree.example/")
    ctx = _ctx(tokens)
    before = datetime.now(UTC)

    handle = await ctx.prepare_resume(max_wait_s=3600)

    record = tokens.records[handle.token_id]
    assert record.status == "prepared"
    assert (record.workspace_id, record.run_id, record.node_id) == ("ws-1", "run-s-1", "fn")
    assert record.step_prefix == "loop.2."
    assert record.purpose == "node_callback"
    assert (
        handle.url == f"https://tamtree.example/webhook/resume/{tokens.token_for(handle.token_id)}"
    )
    assert tokens.token_for(handle.token_id).startswith("rt_")
    assert before + timedelta(seconds=3590) < handle.expires_at == record.expires_at
    # The failure path revokes whatever the step minted (step 4).
    assert ctx.prepared_tokens == [handle.token_id]


async def test_a_longer_wait_than_the_deployment_allows_is_capped() -> None:
    tokens = InMemoryResumeTokenStore()
    handle = await _ctx(tokens, max_suspend_s=60).prepare_resume(max_wait_s=86_400)
    assert handle.expires_at < datetime.now(UTC) + timedelta(seconds=61)


async def test_a_worker_without_a_token_store_fails_as_misconfigured() -> None:
    with pytest.raises(TamtreeRunError) as caught:
        await _ctx(None).prepare_resume(max_wait_s=60)
    assert caught.value.error.code == "platform.worker_misconfigured"


async def test_a_non_positive_wait_is_the_nodes_mistake() -> None:
    with pytest.raises(NodeConfigurationError):
        await _ctx(InMemoryResumeTokenStore()).prepare_resume(max_wait_s=0)


async def test_suspend_raises_and_state_reads_back() -> None:
    tokens = InMemoryResumeTokenStore()
    ctx = _ctx(tokens)
    handle = await ctx.prepare_resume(max_wait_s=60)
    with pytest.raises(StepSuspended) as caught:
        ctx.suspend(CallbackWait(handle=handle), state={"job": "j-9"})
    assert caught.value.state == {"job": "j-9"}

    assert _ctx(tokens).state() == {}
    assert _ctx(tokens, state={"job": "j-9"}).state() == {"job": "j-9"}


async def test_mark_suspended_keeps_a_token_the_callback_already_spent() -> None:
    # The callback can beat the activity's return; the row is then `spent`
    # before the activity gets to it, and must stay spent with its state.
    tokens = InMemoryResumeTokenStore()
    handle = await _ctx(tokens).prepare_resume(max_wait_s=60)
    record = tokens.records[handle.token_id]
    tokens.records[handle.token_id] = record.model_copy(update={"status": "spent"})

    status = await tokens.mark_suspended("ws-1", handle.token_id, {"a": 1})

    assert status == "spent"
    assert tokens.records[handle.token_id].state == {"a": 1}


async def test_revoke_is_idempotent_and_scoped_to_the_workspace() -> None:
    tokens = InMemoryResumeTokenStore()
    handle = await _ctx(tokens).prepare_resume(max_wait_s=60)

    await tokens.revoke("ws-other", handle.token_id)
    assert tokens.records[handle.token_id].status == "prepared"
    assert await tokens.load("ws-other", handle.token_id) is None

    await tokens.revoke("ws-1", handle.token_id)
    await tokens.revoke("ws-1", handle.token_id)
    assert tokens.records[handle.token_id].status == "revoked"
    assert await tokens.mark_suspended("ws-1", handle.token_id, {}) is None


async def test_the_sweep_revokes_orphans_and_prunes_past_retention() -> None:
    tokens = InMemoryResumeTokenStore()
    objects = InMemoryObjectStore()
    now = datetime.now(UTC)

    async def mint(
        purpose: str = "node_callback", *, age_h: float = 0, expired_d: float = -1
    ) -> str:
        handle = await tokens.prepare(
            ResumeTokenRequest(
                workspace_id="ws-1",
                run_id="run-1",
                workflow_id="run-run-1",
                node_id=f"n-{len(tokens.records)}",
                purpose=purpose,  # type: ignore[arg-type]
                expires_at=now - timedelta(days=expired_d),
            )
        )
        tokens.created[handle.token_id] = now - timedelta(hours=age_h)
        return handle.token_id

    orphan = await mint(age_h=2)  # its activity died before returning
    fresh = await mint(age_h=0.5)  # still inside its activity
    early_wait = await mint("wait_webhook", age_h=5)  # the Wait is further downstream
    suspended = await mint(age_h=3)
    tokens.records[suspended] = tokens.records[suspended].model_copy(update={"status": "suspended"})
    old = await mint(expired_d=31)
    ref = f"ws/ws-1/resume/run-1/{old}"
    tokens.records[old] = tokens.records[old].model_copy(
        update={"status": "spent", "event_ref": ref}
    )
    await objects.put_json(ref, {"body": "done"})
    recent = await mint(expired_d=29)

    activities = PipelineActivities(
        RuntimeContext(
            registry=PluginRegistry(),
            settings=EngineSettings(),
            object_store=objects,
            resume_tokens=tokens,
        )
    )
    result = await activities.sweep_resume_tokens(ResumeTokenSweepInput())

    assert (result.revoked, result.deleted, result.bodies_deleted) == (1, 1, 1)
    status = {tid: record.status for tid, record in tokens.records.items()}
    assert status[orphan] == "revoked"
    assert status[fresh] == status[early_wait] == "prepared"
    assert status[suspended] == "suspended"
    assert old not in status and recent in status
    assert await objects.get_json(ref) is None

    # Idempotent: the cutoffs are absolute, so a second tick finds nothing.
    again = await activities.sweep_resume_tokens(ResumeTokenSweepInput())
    assert (again.revoked, again.deleted) == (0, 0)


async def test_a_worker_without_a_token_store_sweeps_nothing() -> None:
    activities = PipelineActivities(
        RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())
    )
    result = await activities.sweep_resume_tokens(ResumeTokenSweepInput())
    assert (result.revoked, result.deleted, result.bodies_deleted) == (0, 0, 0)


async def test_poll_wait_needs_no_token() -> None:
    ctx = _ctx(None)
    with pytest.raises(StepSuspended) as caught:
        ctx.suspend(PollWait(max_wait_s=600), state={"url": "https://x.test/s"})
    assert caught.value.how.kind == "poll"


def test_execution_resume_url_resolves_one_and_names_the_rest() -> None:
    from tamtree_engine.expressions import ExpressionError, ExpressionScope, evaluate

    one = ExpressionScope(resume_urls={"approval": "https://t/webhook/resume/rt_a"})
    assert evaluate("$execution.resume_url", one) == "https://t/webhook/resume/rt_a"
    assert evaluate('$execution.resume_url_for("approval")', one).endswith("rt_a")

    two = ExpressionScope(resume_urls={"a": "u1", "b": "u2"})
    with pytest.raises(ExpressionError, match="ambiguous"):
        evaluate("$execution.resume_url", two)
    assert evaluate('$execution.resume_url_for("b")', two) == "u2"
    with pytest.raises(ExpressionError, match="reachable"):
        evaluate('$execution.resume_url_for("c")', two)
    with pytest.raises(ExpressionError, match="Until a webhook is called"):
        evaluate("$execution.resume_url", ExpressionScope())
