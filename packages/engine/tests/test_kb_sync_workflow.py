"""`KbSyncSweepWorkflow`: the fan-out shape over the
`KbSyncScanner` seam.

The scan and the stamp live behind the seam and the ingest behind its own two,
so these tests prove the *orchestration* — scan → one abandoned
`KbIngestWorkflow` child per due document on TQ_HEAVY → stamp, in that order —
with time-skipping and fakes. The child really runs: a sweep that enqueued
nothing would otherwise pass every assertion about the sweep.
"""

import contextlib
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import datetime

import pytest
from tamtree_engine import EngineSettings, KbSyncDueKb, KbSyncSweepInput, RuntimeContext
from tamtree_engine.models import IngestPlan, IngestResult
from tamtree_engine.runtime import TQ_DEFAULT, TQ_HEAVY
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.sweeps import KbSyncSweepWorkflow
from tamtree_kernel import PluginRegistry
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment


class FakeKbSyncScanner:
    def __init__(self, due: list[KbSyncDueKb] | None = None) -> None:
        self._due = due or []
        self.scanned: list[int] = []
        self.stamped: list[list[str]] = []

    async def scan_due(self, *, now: datetime, limit: int) -> list[KbSyncDueKb]:
        self.scanned.append(limit)
        return list(self._due)

    async def mark_synced(self, *, now: datetime, kbs: Sequence[KbSyncDueKb]) -> int:
        self.stamped.append([kb.kb_id for kb in kbs])
        return len(kbs)


class FakeKbStore:
    """Enough of the document status machine for the child ingest to complete."""

    def __init__(self) -> None:
        self.prepared: list[str] = []
        self.completed: list[str] = []

    async def prepare_ingest(self, workspace_id: str, document_id: str) -> IngestPlan:
        self.prepared.append(document_id)
        return IngestPlan(
            workspace_id=workspace_id,
            kb_id="kb-1",
            document_id=document_id,
            embed_profile="fake",
            chunk_target_tokens=100,
            chunk_overlap_pct=10,
            source_kind="url",
        )

    async def complete_ingest(
        self, workspace_id: str, document_id: str, *, chunk_count: int
    ) -> None:
        self.completed.append(document_id)

    async def fail_ingest(self, workspace_id: str, document_id: str, *, error: str) -> None:
        raise AssertionError(f"unexpected ingest failure for {document_id}: {error}")


class FakeIngestor:
    def __init__(self) -> None:
        self.ingested: list[str] = []

    async def ingest(
        self, plan: IngestPlan, *, heartbeat: Callable[[], None] | None = None
    ) -> IngestResult:
        self.ingested.append(plan.document_id)
        return IngestResult(chunk_count=3, embed_dim=8, skipped=True)


def _ctx(scanner: FakeKbSyncScanner, store: FakeKbStore, ingestor: FakeIngestor) -> RuntimeContext:
    return RuntimeContext(
        registry=PluginRegistry(),
        settings=EngineSettings(),
        kb_sync=scanner,
        knowledge=store,
        ingestor=ingestor,
    )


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
async def _workers(client: Client, ctx: RuntimeContext) -> AsyncIterator[None]:
    """The sweep ticks on TQ_DEFAULT and its children land on TQ_HEAVY, so a
    test that only ran one of the two would hang rather than fail."""
    async with create_worker(client, ctx, TQ_DEFAULT), create_worker(client, ctx, TQ_HEAVY):
        yield


async def test_sweep_starts_one_ingest_per_due_document_then_stamps(
    client: Client,
) -> None:
    scanner = FakeKbSyncScanner(
        [
            KbSyncDueKb(workspace_id="ws-1", kb_id="kb-a", document_ids=["doc-1", "doc-2"]),
            KbSyncDueKb(workspace_id="ws-1", kb_id="kb-b", document_ids=["doc-3"]),
        ]
    )
    store, ingestor = FakeKbStore(), FakeIngestor()

    documents = ["doc-1", "doc-2", "doc-3"]
    async with _workers(client, _ctx(scanner, store, ingestor)):
        handle = await client.start_workflow(
            KbSyncSweepWorkflow.run,
            KbSyncSweepInput(max_kbs=7),
            id="kb-sync-fanout",
            task_queue=TQ_DEFAULT,
        )
        result = await handle.result()
        # The children are ABANDONed, so they outlive the sweep and the sweep
        # returns without waiting for them — asserting on their side effects
        # straight after `result()` is a race. Await them by the id the workflow
        # derives, which pins the id scheme at the same time.
        for document_id in documents:
            child = client.get_workflow_handle(
                f"kb-sync-{document_id}-{handle.first_execution_run_id}"
            )
            await child.result()

    assert result.knowledge_bases == 2
    assert result.documents == 3
    assert scanner.scanned == [7], "max_kbs must reach the scan as its limit"
    assert sorted(ingestor.ingested) == documents
    assert sorted(store.completed) == documents
    # Stamped once, with exactly what was enqueued — and only after the
    # fan-out, which is what makes a died-mid-sweep tick re-enqueue rather
    # than silently lose a period.
    assert scanner.stamped == [["kb-a", "kb-b"]]


async def test_a_quiet_tick_stamps_nothing(client: Client) -> None:
    """The expected result on most installations: every KB is `manual`, so the
    scan is empty and the sweep must not stamp a `last_synced_at` for work it
    did not do."""
    scanner = FakeKbSyncScanner([])
    store, ingestor = FakeKbStore(), FakeIngestor()

    async with _workers(client, _ctx(scanner, store, ingestor)):
        result = await client.execute_workflow(
            KbSyncSweepWorkflow.run,
            KbSyncSweepInput(),
            id="kb-sync-quiet",
            task_queue=TQ_DEFAULT,
        )

    assert (result.knowledge_bases, result.documents) == (0, 0)
    assert ingestor.ingested == []
    assert scanner.stamped == []


async def test_a_worker_without_the_scan_seam_reports_zero(client: Client) -> None:
    """The CLI local runner and the kernel smoke boot with no scanner. The tick
    must no-op rather than fail the schedule — the same posture as the
    partition and retention sweeps."""
    ctx = RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())

    async with create_worker(client, ctx, TQ_DEFAULT):
        result = await client.execute_workflow(
            KbSyncSweepWorkflow.run,
            KbSyncSweepInput(),
            id="kb-sync-no-seam",
            task_queue=TQ_DEFAULT,
        )

    assert (result.knowledge_bases, result.documents) == (0, 0)
