"""Where a run is admitted and started.

Every way a run begins (the API, a webhook, a schedule or poll fire, a digest
release, an error run, an eval case, a chat turn, a replay, the MCP server, the
skill generator, a draft test run) used to write its own `INSERT INTO runs`,
its own `run.trigger` audit row (or none) and its own
`start_workflow` call. Fourteen copies in nine files, each with a different
subset of those steps. They now come here:

- `admit_run(conn, run, audit=...)` writes the row and its audit entry inside
  the caller's transaction. The audit entry is not optional: a run that
  executes without one is the gap closes.
- `start_run(...)` starts the workflow under the run's deterministic id. A
  retry that finds it already started is not an error. A start that fails is
  counted (`runs.start_failed`) and re-raised; the row stays `queued` and the
   stranded-run sweep fails it, because transitions belong to the worker
  (the API role holds no UPDATE on `runs.status`).

The gates (budget, quota, concurrency, idempotency) stay with the callers.
They differ on purpose: a poll or digest fire is gated upstream when it is
scheduled, and an eval case is gated per suite. `admission.py` holds the shared
gate functions.

`tests/test_run_admission_single_home.py` fails if `INSERT INTO runs` appears
anywhere else in `tamtree_server`.
"""

import contextlib
import json
import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tamtree_kernel.hooks import WorkspaceContext
from temporalio.client import Client as TemporalClient
from temporalio.exceptions import WorkflowAlreadyStartedError

from tamtree_server.audit.writer import record_audit
from tamtree_server.platform.telemetry import record_soft_failure

__all__ = ["NewRun", "RunAudit", "admit_run", "run_workflow_id", "start_run"]

logger = logging.getLogger("tamtree.run_admission")

#: Columns a caller may set beyond the five every run has. All are nullable
#: with no default, so leaving one out is the same as writing NULL.
_OPTIONAL = (
    "idempotency_key",
    "input_ref",
    "metadata",
    "end_user_id",
    "conversation_id",
    "replay_of_run_id",
    "replay_scope",
    "replay_step",
)


@dataclass(frozen=True)
class NewRun:
    """One `runs` row, admitted as `queued`."""

    id: str
    workspace_id: str
    flow_id: str
    flow_version: int
    trigger_type: str
    idempotency_key: str | None = None
    input_ref: str | None = None
    metadata: dict[str, Any] | None = None
    end_user_id: str | None = None
    conversation_id: str | None = None
    replay_of_run_id: str | None = None
    replay_scope: str | None = None
    replay_step: str | None = None


@dataclass(frozen=True)
class RunAudit:
    """The `run.trigger` row for an admission.

    With `ctx`, the row names its actor (a user, an API key, a webhook path).
    Without one it is a `system` row, for fires no person or key made (a
    schedule, a poll, a digest release, an error run, an eval case).
    `metadata` is added to `{"run_id", "trigger"}`.
    """

    ctx: WorkspaceContext | None = None
    target_type: str = "flow"
    target_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


_SYSTEM_AUDIT = text(
    "INSERT INTO audit_log (workspace_id, actor_role, action, target_type,"
    " target_id, outcome, metadata)"
    " VALUES (:ws, 'system', 'run.trigger', :target_type, :target_id, 'success',"
    " CAST(:metadata AS jsonb))"
)


async def admit_run(conn: AsyncConnection, run: NewRun, *, audit: RunAudit) -> None:
    """Insert `run` as `queued` and write its `run.trigger` audit row, both in
    the caller's (workspace-scoped) transaction. An idempotency-key conflict
    raises `IntegrityError` as before; callers that replay on it wrap this in a
    nested transaction."""
    columns = ["id", "workspace_id", "flow_id", "flow_version", "status", "trigger_type"]
    values = [":id", ":workspace_id", ":flow_id", ":flow_version", "'queued'", ":trigger_type"]
    params: dict[str, Any] = {
        "id": run.id,
        "workspace_id": run.workspace_id,
        "flow_id": run.flow_id,
        "flow_version": run.flow_version,
        "trigger_type": run.trigger_type,
    }
    for name in _OPTIONAL:
        value = getattr(run, name)
        if value is None:
            continue
        columns.append(name)
        if name == "metadata":
            values.append("CAST(:metadata AS jsonb)")
            params[name] = json.dumps(value)
        else:
            values.append(f":{name}")
            params[name] = value
    await conn.execute(
        text(f"INSERT INTO runs ({', '.join(columns)}) VALUES ({', '.join(values)})"),
        params,
    )

    metadata = {"run_id": run.id, "trigger": run.trigger_type, **audit.metadata}
    target_id = audit.target_id if audit.target_id is not None else run.flow_id
    if audit.ctx is None:
        await conn.execute(
            _SYSTEM_AUDIT,
            {
                "ws": run.workspace_id,
                "target_type": audit.target_type,
                "target_id": target_id,
                "metadata": json.dumps(metadata),
            },
        )
    else:
        await record_audit(
            conn,
            audit.ctx,
            action="run.trigger",
            target_type=audit.target_type,
            target_id=target_id,
            metadata=metadata,
        )


def run_workflow_id(run_id: str) -> str:
    """The deterministic workflow id of a run, which makes a start idempotent."""
    return f"run-{run_id}"


async def start_run(
    temporal: TemporalClient,
    workflow: Any,
    arg: Any,
    *,
    run_id: str,
    task_queue: str,
    workflow_id: str | None = None,
) -> None:
    """Start the workflow for an admitted run. Already started (a retried
    request) is success. Any other failure is counted and re-raised; the run
    stays `queued` until the stranded-run sweep fails it with `start_failed`."""
    try:
        with contextlib.suppress(WorkflowAlreadyStartedError):
            await temporal.start_workflow(
                workflow,
                arg,
                id=workflow_id or run_workflow_id(run_id),
                task_queue=task_queue,
            )
    except Exception:
        record_soft_failure("runs.start_failed")
        logger.exception(
            "run %s was admitted but its workflow did not start; the stranded-run"
            " sweep will fail it",
            run_id,
        )
        raise
