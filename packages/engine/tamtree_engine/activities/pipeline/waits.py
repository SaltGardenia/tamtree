"""Waits: suspending a step, preparing and settling its resume."""

import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from tamtree_kernel import FlowDefinition, NodeInstance
from tamtree_kernel.errors import RunError, TamtreeRunError
from tamtree_kernel.events import (
    StepStartEvent,
    StepWaitingEvent,
)
from tamtree_plugin_sdk import (
    Item,
    NodeConfigurationError,
    StepExecutionError,
)
from tamtree_plugin_sdk.suspension import (
    CallbackWait,
    ResumeEvent,
    ResumeHandle,
    StepSuspended,
    can_poll,
    can_resume,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.activities.boundary import (
    run_error_boundary,
    worker_misconfigured,
)
from tamtree_engine.activities.pipeline.base import (
    _STEP_ATTEMPT,
    _PipelineBase,
    _state_snapshot,
    _step_complete_event,
    _wait_webhook,
)
from tamtree_engine.activities.pipeline.node_context import _NodeExecutionContext
from tamtree_engine.models import (
    PrepareWaitInput,
    ResumeStepInput,
    ResumeTokenRequest,
    RunInput,
    StepRecord,
    StepResult,
    SuspensionInfo,
    WaitingStepInput,
)
from tamtree_engine.suspension import poll_state_key, resume_event_from_doc


def _duration(seconds: float) -> str:
    """`90 s`, `45 min`, `1 h`, `2 d` — the wait in a timeout sentence, in the
    largest unit it is a whole number of."""
    whole = round(seconds)
    for unit, size in (("d", 86_400), ("h", 3600), ("min", 60)):
        if whole >= size and whole % size == 0:
            return f"{whole // size} {unit}"
    return f"{round(whole / 60)} min" if whole >= 600 else f"{whole} s"


def _reachable_webhook_waits(definition: FlowDefinition, node_id: str) -> list[NodeInstance]:
    """`$execution.resume_url`: every webhook-mode Wait downstream of
    `node_id`, following connections forward."""
    nodes = {node.id: node for node in definition.nodes}
    onward: dict[str, list[str]] = {}
    for edge in definition.connections:
        onward.setdefault(edge.from_node, []).append(edge.to_node)
    seen: set[str] = set()
    frontier = list(onward.get(node_id, []))
    waits: list[NodeInstance] = []
    while frontier:
        current = frontier.pop()
        if current in seen or current not in nodes:
            continue
        seen.add(current)
        if _wait_webhook(nodes[current])[0]:
            waits.append(nodes[current])
        frontier.extend(onward.get(current, []))
    return sorted(waits, key=lambda wait: wait.id)


class WaitActivities(_PipelineBase):
    """Waits: suspending a step, preparing and settling its resume."""

    @activity.defn
    @run_error_boundary
    async def settle_waiting_step(self, inp: WaitingStepInput) -> None:
        """A suspended step that will not be resumed. Its token is
        revoked either way, so a late callback finds nothing. On a timeout the
        step fails with `workflow.wait_timeout` — recorded, published, and
        raised typed, so the workflow's on_error handling is the ordinary one.
        On a cancel there is nothing more to say: the run's own cancel does."""
        if inp.token_id is not None:
            await self._revoke_tokens(inp.run.workspace_id, [inp.token_id])
        if inp.reason == "cancelled":
            return
        _STEP_ATTEMPT.set(inp.attempt)
        if inp.reason == "released":
            # A webhook Wait set to carry on: its items pass through, exactly as
            # a timer Wait's do — no output doc, so downstream reads upstream.
            await self._close_wait_step(inp.run, inp.node_id, inp.variables, output_ref=None)
            return
        what = "call back" if inp.kind == "callback" else "finish"
        message = f"`{inp.node_id}` did not {what} within {_duration(inp.wait_s)}."
        error = RunError.of("workflow.wait_timeout", message, node_id=inp.node_id)
        step_path = self._step_id(inp.run, inp.node_id)
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=step_path,
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="failed",
                items_out=0,
                ports={},
                variables=_state_snapshot(inp.variables),
                error={"code": error.code, "message": message},
            )
        )
        await self._publish(
            _step_complete_event(
                inp.run.run_id,
                inp.node_id,
                "failed",
                int(inp.wait_s * 1000),
                output_ref=None,
                tokens_in=0,
                tokens_out=0,
                cost_usd=0.0,
                step_path=step_path,
                items_in=None,
                items_out=0,
                ports={},
                variables=_state_snapshot(inp.variables),
            ),
            workspace_id=inp.run.workspace_id,
        )
        raise ApplicationError(message, error, type=error.code, non_retryable=True)

    @activity.defn
    @run_error_boundary
    async def prepare_wait_resume(self, inp: PrepareWaitInput) -> SuspensionInfo:
        """A Wait "until a webhook is called" is reached: find or mint
        its token (an earlier `$execution.resume_url` may have minted it, and an
        early callback may even have spent it), mark it suspended, open the step
        and announce the wait. The workflow then waits exactly as it does for
        any suspended step."""
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        handle = await self._wait_handle(inp.run, node)
        if self._ctx.resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        await self._ctx.resume_tokens.mark_suspended(inp.run.workspace_id, handle.token_id, {})
        step_path = self._step_id(inp.run, node.id)
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=step_path,
                node_type=node.type,
                step_index=definition.nodes_in_order.index(node.id),
                status="running",
            )
        )
        await self._publish(
            StepStartEvent(
                run_id=inp.run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                step_id=node.id,
                node_id=node.id,
                node_type=node.type,
                iteration=None,
                step_path=step_path,
            ),
            workspace_id=inp.run.workspace_id,
        )
        await self._publish(
            StepWaitingEvent(
                run_id=inp.run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                step_id=node.id,
                kind="callback",
                deadline=handle.expires_at,
                step_path=step_path,
            ),
            workspace_id=inp.run.workspace_id,
        )
        return SuspensionInfo(
            kind="callback",
            deadline=handle.expires_at,
            token_id=handle.token_id,
            max_wait_s=float(
                max(0, round((handle.expires_at - datetime.now(UTC)).total_seconds()))
            ),
        )

    @activity.defn
    @run_error_boundary
    async def finish_wait(self, inp: ResumeStepInput) -> StepResult:
        """A webhook Wait was called: its output is **one item**, the
        callback's JSON body (an object as is, anything else under `body`, and
        text that is not JSON as `{"body": text}`), with the kept headers under
        `_headers`. No node method runs — the Wait has no activity of its own
        and this keeps it that way, apart from reading the stored body."""
        _, event = await self._resume_material(inp)
        assert event is not None
        text = event.body.decode("utf-8", errors="replace")
        try:
            parsed: Any = json.loads(text) if text.strip() else None
        except ValueError:
            parsed = text
        payload = dict(parsed) if isinstance(parsed, dict) else {"body": parsed}
        payload["_headers"] = dict(event.headers)
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(
            ref, {"main": [Item(json=payload).model_dump(mode="json", by_alias=True)]}
        )
        await self._close_wait_step(inp.run, inp.node_id, inp.variables, output_ref=ref)
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=1,
            emitted_ports=["main"],
        )

    async def _close_wait_step(
        self, run: RunInput, node_id: str, variables: dict[str, Any], *, output_ref: str | None
    ) -> None:
        definition = await self._definition(run)
        node = next(n for n in definition.nodes if n.id == node_id)
        step_path = self._step_id(run, node_id)
        items_out = 1 if output_ref is not None else None
        ports = {"main": 1} if output_ref is not None else None
        await self._record_step(
            StepRecord(
                run_id=run.run_id,
                workspace_id=run.workspace_id,
                node_id=step_path,
                node_type=node.type,
                step_index=definition.nodes_in_order.index(node_id),
                status="succeeded",
                output_ref=output_ref,
                items_out=items_out,
                ports=ports,
                variables=_state_snapshot(variables),
            )
        )
        await self._publish(
            _step_complete_event(
                run.run_id,
                node_id,
                "succeeded",
                0,
                output_ref=output_ref,
                step_path=step_path,
                items_out=items_out,
                ports=ports,
                variables=_state_snapshot(variables),
            ),
            workspace_id=run.workspace_id,
        )

    async def _wait_handle(self, run: RunInput, node: NodeInstance) -> ResumeHandle:
        """Find or mint the webhook Wait `node`'s token in this run. The
        signal target is this activity's workflow, which is the Wait's: an
        expression step and the Wait it names share a definition, so they run
        in the same (possibly child) workflow."""
        if self._ctx.resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        _, max_wait_s, _ = _wait_webhook(node)
        wait_s = min(max_wait_s, self._ctx.settings.max_suspend_s)
        info = activity.info() if activity.in_activity() else None
        return await self._ctx.resume_tokens.prepare_wait(
            ResumeTokenRequest(
                workspace_id=run.workspace_id,
                run_id=run.run_id,
                workflow_id=(info.workflow_id or "") if info is not None else "",
                node_id=node.id,
                step_prefix=run.step_prefix,
                purpose="wait_webhook",
                expires_at=datetime.now(UTC) + timedelta(seconds=wait_s),
            )
        )

    async def _wait_urls(
        self, run: RunInput, definition: FlowDefinition, node_id: str
    ) -> dict[str, str]:
        """`$execution.resume_url`'s map: node id → URL for each
        webhook Wait after `node_id`. Empty when there is none — the
        expression then says so, which is the author's to fix."""
        return {
            wait.id: (await self._wait_handle(run, wait)).url
            for wait in _reachable_webhook_waits(definition, node_id)
        }

    async def _resume_material(
        self, inp: ResumeStepInput
    ) -> tuple[dict[str, Any], ResumeEvent | None]:
        """What the resumed half runs on: the `state` the node suspended with
        and, for a callback, the stored body. Missing either is our fault —
        the workflow only gets here after the route stored the body and the
        activity stored the state — so it fails as platform, never retried."""
        ws = inp.run.workspace_id
        if inp.kind == "poll":
            key = poll_state_key(
                ws, inp.run.run_id, self._step_id(inp.run, inp.node_id), inp.attempt
            )
            doc = await self._store().get_json(key)
            return (dict(doc) if isinstance(doc, dict) else {}), None
        if self._ctx.resume_tokens is None:
            raise worker_misconfigured("a resume-token store")
        record = (
            None if inp.token_id is None else await self._ctx.resume_tokens.load(ws, inp.token_id)
        )
        body = None if inp.event_ref is None else await self._store().get_json(inp.event_ref)
        if record is None or not isinstance(body, dict):
            raise TamtreeRunError.of(
                "platform.unexpected",
                f"resume material missing for token {inp.token_id} (event {inp.event_ref})",
            )
        return dict(record.state or {}), resume_event_from_doc(body)

    async def _suspend(
        self,
        run: RunInput,
        node_id: str,
        impl: Any,
        exec_ctx: "_NodeExecutionContext",
        signal: StepSuspended,
        *,
        attempt: int,
    ) -> SuspensionInfo:
        """(step 3): turn a node's `ctx.suspend` into a suspended
        step — the token marked `suspended` with the node's state (callback) or
        the state parked in the object store (poll), the wait announced, and
        every other token this step prepared revoked. Raises into the step's
        failure envelope when the node cannot finish what it started."""
        how = signal.how
        ws = run.workspace_id
        step_path = self._step_id(run, node_id)
        if isinstance(how, CallbackWait):
            if not can_resume(impl):
                raise NodeConfigurationError(
                    "This node waits for a callback but cannot finish one (it has no"
                    " resume method). This is a fault in the node's plugin."
                )
            token_id = how.handle.token_id
            if token_id not in exec_ctx.prepared_tokens or self._ctx.resume_tokens is None:
                raise NodeConfigurationError(
                    "This node waited on a resume URL this step did not prepare."
                )
            status = await self._ctx.resume_tokens.mark_suspended(ws, token_id, signal.state)
            if status is None:
                raise StepExecutionError("The resume URL for this step is no longer valid.")
            await self._revoke_tokens(
                ws, [other for other in exec_ctx.prepared_tokens if other != token_id]
            )
            info = SuspensionInfo(
                kind="callback",
                deadline=how.handle.expires_at,
                attempt=attempt,
                token_id=token_id,
                max_wait_s=float(
                    max(0, round((how.handle.expires_at - datetime.now(UTC)).total_seconds()))
                ),
            )
        else:
            if not can_poll(impl):
                raise NodeConfigurationError(
                    "This node waits on a poll schedule but cannot poll (it has no poll"
                    " method). This is a fault in the node's plugin."
                )
            await self._revoke_tokens(ws, exec_ctx.prepared_tokens)
            wait_s = min(how.max_wait_s, self._ctx.settings.max_suspend_s)
            await self._store().put_json(
                poll_state_key(ws, run.run_id, step_path, attempt), signal.state
            )
            info = SuspensionInfo(
                kind="poll",
                deadline=datetime.now(UTC) + timedelta(seconds=wait_s),
                attempt=attempt,
                first_after_s=how.first_after_s,
                max_wait_s=wait_s,
            )
        await self._publish(
            StepWaitingEvent(
                run_id=run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                step_id=node_id,
                kind=info.kind,
                deadline=info.deadline,
                step_path=step_path,
            ),
            workspace_id=ws,
        )
        return info

    async def _revoke_tokens(self, workspace_id: str, token_ids: Sequence[str]) -> None:
        """Best effort: a revoke that fails leaves a token the sweeper
        and its own expiry still retire, and must not mask the step's outcome."""
        if self._ctx.resume_tokens is None:
            return
        for token_id in token_ids:
            try:
                await self._ctx.resume_tokens.revoke(workspace_id, token_id)
            except Exception:
                activity.logger.warning("could not revoke resume token %s", token_id, exc_info=True)
