"""SkillScanWorkflow: orchestration over the SkillScanGateway seam.

The scan, verdict write, detach, and audit live behind the gateway, so these
tests prove the workflow shape — scan → return on success, scan → mark_failed
→ re-raise on error — with time-skipping and a fake gateway."""

import contextlib
from collections.abc import AsyncIterator

import pytest
from tamtree_engine import EngineSettings, RuntimeContext, SkillScanInput, SkillScanResult
from tamtree_engine.runtime import TQ_DEFAULT
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.jobs import SkillScanWorkflow
from tamtree_kernel import PluginRegistry
from temporalio.client import Client, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment


class FakeSkillScanGateway:
    def __init__(self, *, result: SkillScanResult | None = None, error: str | None = None) -> None:
        self._result = result
        self._error = error
        self.scanned: list[str] = []
        self.failed: list[tuple[str, str]] = []

    async def scan(self, workspace_id: str, skill_version_id: str) -> SkillScanResult:
        self.scanned.append(skill_version_id)
        if self._error is not None:
            raise ApplicationError(self._error, non_retryable=True)
        return self._result or SkillScanResult(
            skill_version_id=skill_version_id, status="clean", findings=0
        )

    async def mark_failed(self, workspace_id: str, skill_version_id: str, *, error: str) -> None:
        self.failed.append((skill_version_id, error))


def _ctx(gateway: FakeSkillScanGateway) -> RuntimeContext:
    return RuntimeContext(registry=PluginRegistry(), settings=EngineSettings(), skill_scans=gateway)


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


@contextlib.asynccontextmanager
async def _worker(client: Client, ctx: RuntimeContext) -> AsyncIterator[None]:
    async with create_worker(client, ctx, TQ_DEFAULT):
        yield


async def test_scan_returns_verdict(client: Client) -> None:
    gateway = FakeSkillScanGateway(
        result=SkillScanResult(
            skill_version_id="ver-1", status="quarantined", quarantined=True, detached=2, findings=1
        )
    )
    async with _worker(client, _ctx(gateway)):
        result = await client.execute_workflow(
            SkillScanWorkflow.run,
            SkillScanInput(workspace_id="ws-1", skill_version_id="ver-1"),
            id="skill-scan-ok",
            task_queue=TQ_DEFAULT,
        )
    assert result.status == "quarantined"
    assert result.quarantined is True
    assert result.detached == 2
    assert gateway.scanned == ["ver-1"]
    assert gateway.failed == []


async def test_scan_failure_marks_pending_and_raises(client: Client) -> None:
    gateway = FakeSkillScanGateway(error="scanner blew up")
    async with _worker(client, _ctx(gateway)):
        with pytest.raises(WorkflowFailureError):
            await client.execute_workflow(
                SkillScanWorkflow.run,
                SkillScanInput(workspace_id="ws-1", skill_version_id="ver-2"),
                id="skill-scan-fail",
                task_queue=TQ_DEFAULT,
            )
    assert gateway.scanned == ["ver-2"]
    assert len(gateway.failed) == 1
    assert gateway.failed[0][0] == "ver-2"
    assert "scanner blew up" in gateway.failed[0][1]
