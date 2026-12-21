"""A run is admitted and started in one place.

`run_admission.admit_run` owns the `INSERT INTO runs` and its
`run.trigger` audit row; `start_run` owns the idempotent workflow start and
counts a start that fails. These tests fail if either is written out again
somewhere else, and pin what `admit_run` writes.
"""

import json
import re
import uuid
from pathlib import Path
from typing import Any

import pytest
import tamtree_server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.hooks import WorkspaceContext
from tamtree_server.db.tenant import tenant_tx
from tamtree_server.runs.run_admission import NewRun, RunAudit, admit_run, start_run
from temporalio.exceptions import WorkflowAlreadyStartedError

SERVER = Path(tamtree_server.__file__).parent
_HOME = "runs/run_admission.py"


def _scan(pattern: re.Pattern[str]) -> list[str]:
    hits: list[str] = []
    for path in sorted(SERVER.rglob("*.py")):
        rel = path.relative_to(SERVER)
        if rel.parts[0] == "migrations" or rel.as_posix() == _HOME:
            continue
        hits.extend(f"{rel}:{m.start()}" for m in pattern.finditer(path.read_text()))
    return hits


def test_insert_into_runs_lives_only_in_run_admission() -> None:
    offenders = _scan(re.compile(r"INSERT INTO runs\b"))
    assert not offenders, "admit a run with `run_admission.admit_run`:\n  " + "\n  ".join(offenders)


def test_run_workflows_are_started_only_by_start_run() -> None:
    """A run's own workflow (`PipelineWorkflow.run`, `CrewWorkflow.run`) is
    started through `start_run`. Other workflows (system jobs, digests,
    conversation queue update-with-start) are not runs and are not covered."""
    pattern = re.compile(r"\.start_workflow\(\s*(?:PipelineWorkflow|CrewWorkflow)\.run\b")
    offenders = _scan(pattern)
    assert not offenders, "start a run with `run_admission.start_run`:\n  " + "\n  ".join(offenders)


async def _seed(admin_engine: AsyncEngine) -> tuple[str, str]:
    ws, flow = str(uuid.uuid4()), str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :s, :s)"),
            {"id": ws, "s": f"admit-{ws[:8]}"},
        )
        await conn.execute(
            text("INSERT INTO flows (id, workspace_id, name) VALUES (:id, :ws, 'f')"),
            {"id": flow, "ws": ws},
        )
    return ws, flow


async def _audit_rows(admin_engine: AsyncEngine, ws: str) -> list[Any]:
    async with admin_engine.connect() as conn:
        return list(
            (
                await conn.execute(
                    text(
                        "SELECT actor_role, action, target_type, target_id, metadata"
                        " FROM audit_log WHERE workspace_id = :ws AND action = 'run.trigger'"
                    ),
                    {"ws": ws},
                )
            ).all()
        )


async def test_admit_run_writes_the_row_and_a_system_audit_row(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws, flow = await _seed(admin_engine)
    run_id = str(uuid.uuid4())
    async with tenant_tx(app_engine, ws) as conn:
        await admit_run(
            conn,
            NewRun(
                id=run_id,
                workspace_id=ws,
                flow_id=flow,
                flow_version=3,
                trigger_type="schedule",
                idempotency_key=f"k-{run_id}",
                metadata={"source": "test"},
            ),
            audit=RunAudit(metadata={"extra": 1}),
        )
    async with admin_engine.connect() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT status, trigger_type, flow_version, idempotency_key, metadata,"
                    " input_ref, replay_of_run_id FROM runs WHERE id = :id"
                ),
                {"id": run_id},
            )
        ).one()
    assert row.status == "queued"
    assert str(row.trigger_type) == "schedule"
    assert row.flow_version == 3
    assert row.idempotency_key == f"k-{run_id}"
    assert row.metadata == {"source": "test"}
    assert row.input_ref is None and row.replay_of_run_id is None

    (audit,) = await _audit_rows(admin_engine, ws)
    assert audit.actor_role == "system"
    assert (audit.target_type, str(audit.target_id)) == ("flow", flow)
    metadata = audit.metadata if isinstance(audit.metadata, dict) else json.loads(audit.metadata)
    assert metadata == {"run_id": run_id, "trigger": "schedule", "extra": 1}


async def test_admit_run_attributes_the_audit_row_to_its_actor(
    admin_engine: AsyncEngine, app_engine: AsyncEngine
) -> None:
    ws, flow = await _seed(admin_engine)
    run_id = str(uuid.uuid4())
    ctx = WorkspaceContext(workspace_id=ws, principal="webhook:/h/x", role=None, scopes=[])
    async with tenant_tx(app_engine, ws) as conn:
        await admit_run(
            conn,
            NewRun(
                id=run_id, workspace_id=ws, flow_id=flow, flow_version=1, trigger_type="webhook"
            ),
            audit=RunAudit(ctx=ctx, metadata={"path": "/h/x"}),
        )
    (audit,) = await _audit_rows(admin_engine, ws)
    metadata = audit.metadata if isinstance(audit.metadata, dict) else json.loads(audit.metadata)
    assert metadata["run_id"] == run_id
    assert metadata["trigger"] == "webhook"
    assert metadata["path"] == "/h/x"
    assert metadata["principal"] == "webhook:/h/x"


class _Temporal:
    def __init__(self, error: Exception | None) -> None:
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def start_workflow(self, workflow: Any, arg: Any, **kw: Any) -> None:
        self.calls.append(kw)
        if self.error is not None:
            raise self.error


async def test_start_run_uses_the_run_id_and_tolerates_a_retry() -> None:
    already = WorkflowAlreadyStartedError("run-x", "PipelineWorkflow")
    temporal = _Temporal(already)
    await start_run(temporal, object(), None, run_id="x", task_queue="q")  # type: ignore[arg-type]
    assert temporal.calls == [{"id": "run-x", "task_queue": "q"}]


async def test_start_run_counts_and_reraises_a_failed_start() -> None:
    from prometheus_client import REGISTRY

    def count() -> float:
        return (
            REGISTRY.get_sample_value("tamtree_soft_failures_total", {"site": "runs.start_failed"})
            or 0.0
        )

    before = count()
    temporal = _Temporal(RuntimeError("temporal unreachable"))
    with pytest.raises(RuntimeError, match="unreachable"):
        await start_run(temporal, object(), None, run_id="y", task_queue="q")  # type: ignore[arg-type]
    assert count() == before + 1
