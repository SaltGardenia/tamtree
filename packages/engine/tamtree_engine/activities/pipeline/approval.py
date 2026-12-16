"""Approval nodes: parking for a decision and resuming from it."""

from datetime import UTC, datetime
from typing import Any, cast

import httpx
from tamtree_kernel import NodeInstance
from tamtree_kernel.events import (
    AwaitingHumanEvent,
)
from tamtree_plugin_sdk import (
    Item,
)
from tamtree_plugin_sdk.http_client import (
    SafeHttpClient,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.activities.boundary import (
    run_error_boundary,
)
from tamtree_engine.activities.pipeline.base import (
    _approval_on_timeout,
    _approval_timeout_s,
    _PipelineBase,
)
from tamtree_engine.expressions import ExpressionError, ExpressionScope, resolve_string
from tamtree_engine.external_binaries import materialize_binary
from tamtree_engine.models import (
    ApprovalPark,
    ParkForApprovalInput,
    ResumeFromApprovalInput,
    RunInput,
    StepRecord,
    StepResult,
)
from tamtree_engine.stores import (
    WorkspaceObjectStore,
)

# An approval gate lists at most this many attachments for its reviewer
# to inspect, and a `subject` line at most this long — both ride the
# `awaiting_human` event and the decision's audit row, so both are bounded.
_APPROVAL_PREVIEW_LIMIT = 6


_APPROVAL_SUBJECT_MAX = 300


class ApprovalActivities(_PipelineBase):
    """Approval nodes: parking for a decision and resuming from it."""

    def _approval_text(
        self, node: NodeInstance, param: str, fallback: str, scope: ExpressionScope
    ) -> str:
        """One of the gate's two author-written strings, with its `{{ }}`
        resolved. Unlike Wait's delay these run in an activity, so they *can*
        read the step's input — which is the whole point: "Approve the £{{
        $json['amount'] }} refund?" is the difference between a gate someone
        can decide and one they have to go and look up."""
        raw = node.params.get(param)
        if raw is None or str(raw).strip() == "":
            return fallback
        try:
            resolved = resolve_string(str(raw), scope)
        except ExpressionError as error:
            raise ApplicationError(
                f"approval node {node.id!r} has a {param!r} that could not be read: {error}",
                non_retryable=True,
            ) from error
        return "" if resolved is None else str(resolved)

    @staticmethod
    def _approval_attachments(items: list[Item], only: str) -> list[dict[str, Any]]:
        """The attachments a reviewer can look at before deciding.

        Media only — video, audio and raster images — because those are what a
        browser plays inline and what a person can actually judge; SVG is left
        out since it is a document that can carry script, not a picture.
        Bounded, so a gate over four hundred items does not publish
        four hundred refs: the first `_APPROVAL_PREVIEW_LIMIT`, in item order.
        `only` narrows it to one attachment name — the gate's `preview` param —
        for a step whose items also carry their sources (a render's clips).

        The server serves exactly these refs to the run's reviewers and records
        their ids on the decision, so what is listed here is also what the
        audit says was shown."""
        found: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            for name, ref in (item.binary or {}).items():
                if only and name != only:
                    continue
                mime = (ref.mime_type or "").lower()
                if not mime.startswith(("video/", "audio/", "image/")) or "svg" in mime:
                    continue
                found.append(
                    {
                        "binary_id": ref.id,
                        "attachment": name,
                        "item_index": index,
                        "mime_type": ref.mime_type,
                        "size_bytes": ref.size_bytes,
                        "file_name": ref.file_name,
                        "storage_key": ref.storage_key,
                    }
                )
                if len(found) >= _APPROVAL_PREVIEW_LIMIT:
                    return found
        return found

    async def _materialize_previews(
        self, run: RunInput, items: list[Item], attachments: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """A listed attachment still outside Tamtree is fetched now,
        so the reviewer's player reads stored bytes as it does for any other
        (the server serves `storage_key` and nothing else). A reviewer about to
        watch it is a read; the rest of the run reuses the copy.

        One that cannot be fetched (an expired link, an unsigned source) is
        left out of the list rather than failing the gate: the decision's audit
        records what was shown, and a preview nobody could play was not."""
        refs = {ref.id: ref for item in items for ref in (item.binary or {}).values()}
        if not any(refs[entry["binary_id"]].source for entry in attachments):
            return attachments
        ws_store = WorkspaceObjectStore(self._store(), run.workspace_id)
        provider = self._credential_provider()
        client = SafeHttpClient(block_private=self._ctx.settings.egress_block_private)

        async def credential(credential_id: str) -> dict[str, str]:
            if provider is None:
                raise RuntimeError("credential provider is not configured on this worker")
            return await provider.get(run.workspace_id, credential_id, run_id=run.run_id)

        shown: list[dict[str, Any]] = []
        try:
            for entry in attachments:
                ref = refs[entry["binary_id"]]
                if ref.source is None:
                    shown.append(entry)
                    continue
                try:
                    stored = await materialize_binary(
                        ref,
                        workspace_id=run.workspace_id,
                        run_id=run.run_id,
                        store=ws_store,
                        http=lambda: cast(httpx.AsyncClient, client),
                        credential=credential,
                    )
                except Exception as error:  # a preview is best-effort
                    activity.logger.warning(
                        "approval preview %s not shown: %s", entry["binary_id"], error
                    )
                    continue
                shown.append({**entry, "storage_key": stored})
        finally:
            await client.aclose()
        return shown

    @activity.defn
    @run_error_boundary
    async def park_for_approval(self, inp: ParkForApprovalInput) -> ApprovalPark:
        """In a pipeline: hold the run open for a person.

        Writes the run's `awaiting_human` status through the validator,
        records the node's `running` step row so the gate is visible in the
        timeline while it waits, and publishes the `awaiting_human` event
        the run detail renders its banner from. The workflow does the waiting;
        this only makes the wait legible."""
        if inp.run.nested:
            # A decision is signalled to one workflow, addressed by the run id
            # (`run-{run_id}`). A sub-workflow or loop-body child is a different
            # execution under the same run, which that address cannot reach — so
            # a gate down there would park until its timeout with no way for
            # anyone to answer it. Refusing is the honest failure.
            raise ApplicationError(
                f"approval node {inp.node_id!r} runs inside a sub-workflow or loop body;"
                " an approval can only be answered in the flow the run started from",
                non_retryable=True,
            )
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        scope = ExpressionScope(
            item=items[0] if items else Item(),
            workflow_id=inp.run.flow_id,
            execution_id=inp.run.run_id,
            params=node.params,
            variables=inp.variables,
        )
        title = self._approval_text(node, "title", "Approval needed", scope)
        message = self._approval_text(node, "message", "", scope)
        subject = self._approval_text(node, "subject", "", scope)[:_APPROVAL_SUBJECT_MAX]
        attachments = self._approval_attachments(
            items, self._approval_text(node, "preview", "", scope).strip()
        )
        attachments = await self._materialize_previews(inp.run, items, attachments)
        if self._ctx.runs is not None:
            await self._ctx.runs.transition_run(
                inp.run.workspace_id, inp.run.run_id, "awaiting_human"
            )
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="running",
            )
        )
        await self._publish(
            AwaitingHumanEvent(
                run_id=inp.run.run_id,
                seq=0,
                ts=datetime.now(UTC),
                kind="approval",
                prompt=title,
                # `node_id` is what a decision must name; `workflow_id` is the
                # execution it must be signalled to. Both ride the payload
                # rather than new event fields — the type is shared with the
                # crew surface, which needs neither.
                payload={
                    "node_id": inp.node_id,
                    "step_id": self._step_id(inp.run, inp.node_id),
                    "message": message,
                    "workflow_id": inp.workflow_id,
                    "items_count": len(items),
                    # What is being approved, in the reviewer's words
                    # (a digest, an amount), and the media they can inspect.
                    # Both are recorded on the decision's audit row.
                    "subject": subject,
                    "attachments": attachments,
                    # When silence decides, and which way. The
                    # approvals inbox reads these from the park instead of
                    # re-deriving the node's params (0 = waits forever).
                    "timeout_s": _approval_timeout_s(node),
                    "on_timeout": _approval_on_timeout(node),
                },
            ),
            workspace_id=inp.run.workspace_id,
        )
        return ApprovalPark(title=title, message=message)

    @activity.defn
    @run_error_boundary
    async def resume_from_approval(self, inp: ResumeFromApprovalInput) -> StepResult:
        """In a pipeline: the decision landed — put the run back to
        `running` and persist the gate's output.

        The items go out unchanged on `approved` or `rejected`, each carrying
        `_approval` (the same underscore convention the check node uses): a
        downstream step reads exactly the data it would have read without the
        gate, and can still say who cleared it. Only one port is written, so the
        other branch prunes by the same rule If and Switch rely on."""
        port = "approved" if inp.decision == "approve" else "rejected"
        definition = await self._definition(inp.run)
        node = next(n for n in definition.nodes if n.id == inp.node_id)
        manifests = await self._manifests(inp.run.workspace_id)
        items = (await self._load_inputs(inp.run, definition, manifests, inp.node_id)).get(
            "main", []
        )
        stamp = {
            "decision": inp.decision,
            "message": inp.message,
            "decided_by": inp.decided_by,
            "decided_at": datetime.now(UTC).isoformat(),
            "timed_out": inp.timed_out,
            "title": inp.title,
        }
        serialized: list[dict[str, Any]] = []
        for item in items:
            raw = item.model_dump(mode="json", by_alias=True)
            raw["json"] = dict(raw.get("json") or {}) | {"_approval": stamp}
            serialized.append(raw)
        ref = self._output_key(inp.run, inp.node_id)
        await self._store().put_json(ref, {port: serialized})
        if self._ctx.runs is not None:
            await self._ctx.runs.transition_run(inp.run.workspace_id, inp.run.run_id, "running")
        await self._record_step(
            StepRecord(
                run_id=inp.run.run_id,
                workspace_id=inp.run.workspace_id,
                node_id=self._step_id(inp.run, inp.node_id),
                node_type=node.type,
                step_index=definition.nodes_in_order.index(inp.node_id),
                status="succeeded",
                output_ref=ref,
                # A gate passes its input through untouched onto exactly one
                # of its two ports, so the counts match and the port names which
                # way the decision went.
                items_in=len(items),
                items_out=len(serialized),
                ports={port: len(serialized)},
            )
        )
        return StepResult(
            step_id=inp.node_id,
            status="succeeded",
            output_ref=ref,
            items_count=len(serialized),
            emitted_ports=[port] if serialized else [],
            budget_exceeded=await self._budget_exceeded(inp.run.workspace_id),
        )
