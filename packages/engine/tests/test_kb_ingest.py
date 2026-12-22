"""KbIngestWorkflow: orchestration over the KbStore + Ingestor seams.

The heavy pipeline and DB writes live behind seams, so these tests prove the
workflow shape — prepare → run → complete on success, and prepare → run →
fail (then re-raise) when ingestion errors — with time-skipping and fakes."""

import contextlib
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from tamtree_engine import EngineSettings, RuntimeContext
from tamtree_engine.models import (
    IngestPlan,
    IngestResult,
    KbIngestComplete,
    KbIngestFail,
    KbIngestInput,
)
from tamtree_engine.runtime import TQ_DEFAULT
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.jobs import KbIngestWorkflow, _ingest_error_message
from tamtree_kernel import PluginRegistry
from temporalio.client import Client, WorkflowFailureError
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.exceptions import ActivityError, ApplicationError, TimeoutType
from temporalio.exceptions import TimeoutError as ActivityTimeoutError
from temporalio.testing import WorkflowEnvironment


class FakeKbStore:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []
        self.completed: list[KbIngestComplete] = []
        self.failed: list[KbIngestFail] = []

    async def prepare_ingest(self, workspace_id: str, document_id: str) -> IngestPlan:
        self.events.append(("prepare", document_id))
        return IngestPlan(
            workspace_id=workspace_id,
            kb_id="kb-1",
            document_id=document_id,
            embed_profile="fake",
            chunk_target_tokens=800,
            chunk_overlap_pct=15,
            source_kind="upload",
            source_config={"content_ref": "obj-1"},
        )

    async def complete_ingest(
        self, workspace_id: str, document_id: str, *, chunk_count: int
    ) -> None:
        self.events.append(("complete", document_id))
        self.completed.append(
            KbIngestComplete(
                workspace_id=workspace_id, document_id=document_id, chunk_count=chunk_count
            )
        )

    async def fail_ingest(self, workspace_id: str, document_id: str, *, error: str) -> None:
        self.events.append(("fail", document_id))
        self.failed.append(
            KbIngestFail(workspace_id=workspace_id, document_id=document_id, error=error)
        )


class FakeIngestor:
    def __init__(self, *, result: IngestResult | None = None, error: str | None = None) -> None:
        self._result = result or IngestResult(chunk_count=3, embed_dim=8)
        self._error = error
        self.calls = 0
        #: What `run_ingest` handed down the seam on each call. A `None` here
        #: means the activity dropped the heartbeat — the defect this branch
        #: exists to fix — so the fake records it rather than ignoring it.
        self.heartbeats: list[Callable[[], None] | None] = []

    async def ingest(
        self, plan: IngestPlan, *, heartbeat: Callable[[], None] | None = None
    ) -> IngestResult:
        self.calls += 1
        self.heartbeats.append(heartbeat)
        if heartbeat is not None:
            # Called, not just recorded: a callable that raises outside an
            # activity context would be no use to the real ingestor, and this
            # runs in exactly the context the real one does.
            heartbeat()
        if self._error is not None:
            raise ApplicationError(self._error, non_retryable=True)
        return self._result


def _ctx(kb: FakeKbStore, ingestor: FakeIngestor) -> RuntimeContext:
    return RuntimeContext(
        registry=PluginRegistry(),
        settings=EngineSettings(),
        knowledge=kb,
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
async def _worker(client: Client, ctx: RuntimeContext) -> AsyncIterator[None]:
    async with create_worker(client, ctx, TQ_DEFAULT):
        yield


async def test_ingest_success_records_ready(client: Client) -> None:
    kb = FakeKbStore()
    ingestor = FakeIngestor(result=IngestResult(chunk_count=5, embed_dim=8))
    async with _worker(client, _ctx(kb, ingestor)):
        result = await client.execute_workflow(
            KbIngestWorkflow.run,
            KbIngestInput(workspace_id="ws-1", document_id="doc-1"),
            id="kb-ingest-ok",
            task_queue=TQ_DEFAULT,
        )
    assert result.chunk_count == 5
    assert ingestor.calls == 1
    assert [name for name, _ in kb.events] == ["prepare", "complete"]
    assert kb.completed[0].chunk_count == 5
    assert kb.failed == []


async def test_run_ingest_hands_the_activity_heartbeat_to_the_seam(client: Client) -> None:
    """The activity declares `heartbeat_timeout=90s`; the seam must be able to
    feed it.

    Regression: for the whole of it declared that window and passed nothing
    down, so the real ceiling for one document was 90 s of wall clock rather
    than the 30-minute `start_to_close` beside it — a 20 MB PDF failed as a bare
    `Heartbeat timeout`, three attempts running. The fake calls what it is given
    (see `FakeIngestor.ingest`), so this fails if the callable stops arriving
    *or* stops working inside the activity context.
    """
    kb = FakeKbStore()
    ingestor = FakeIngestor()
    async with _worker(client, _ctx(kb, ingestor)):
        await client.execute_workflow(
            KbIngestWorkflow.run,
            KbIngestInput(workspace_id="ws-1", document_id="doc-hb"),
            id="kb-ingest-heartbeat",
            task_queue=TQ_DEFAULT,
        )
    assert ingestor.heartbeats and all(beat is not None for beat in ingestor.heartbeats)


def _activity_error(cause: BaseException) -> ActivityError:
    """An `ActivityError` wrapping `cause`, with the event bookkeeping Temporal
    requires and this test does not care about."""
    error = ActivityError(
        "activity failed",
        scheduled_event_id=1,
        started_event_id=2,
        identity="test",
        activity_type="run_ingest",
        activity_id="1",
        retry_state=None,
    )
    error.__cause__ = cause
    return error


def _plan(**overrides: Any) -> IngestPlan:
    return IngestPlan(
        workspace_id="ws-1",
        kb_id="kb-1",
        document_id="doc-1",
        embed_profile="fake",
        chunk_target_tokens=800,
        chunk_overlap_pct=15,
        source_kind="upload",
        source_config={},
        **overrides,
    )


def test_a_timeout_is_reported_as_a_size_problem_not_a_temporal_one() -> None:
    """What reached the user was `activity Heartbeat timeout`.

    That names a Temporal mechanism, says nothing about their document, and
    gives no hint that size was the cause — and `_INGEST_RETRY` printed it three
    times. The replacement has to name the document and say what to do about it.
    """
    # Temporal's TimeoutError, deliberately — it is **not** a subclass of the
    # builtin, so a test written against the builtin passes while the real
    # heartbeat timeout falls through and prints the string this replaces. That
    # is exactly the bug this assertion caught during the build.
    message = _ingest_error_message(
        _activity_error(
            ActivityTimeoutError(
                "activity Heartbeat timeout", type=TimeoutType.HEARTBEAT, last_heartbeat_details=[]
            )
        ),
        _plan(title="Medical Diagnosis Manual"),
    )

    assert "Medical Diagnosis Manual" in message
    assert "30 minutes" in message
    assert "Heartbeat" not in message
    assert "timeout" not in message.lower() or "took too long" in message


def test_a_non_timeout_failure_keeps_the_pipelines_own_message() -> None:
    """Everything else already reads better as whatever was raised — the drift
    guard's "re-index this knowledge base" being the clearest example."""
    failed = _activity_error(ApplicationError("Embedding model changed (was a, now b)."))
    assert _ingest_error_message(failed, _plan()) == "Embedding model changed (was a, now b)."


async def test_ingest_failure_records_error_and_raises(client: Client) -> None:
    kb = FakeKbStore()
    ingestor = FakeIngestor(error="parse blew up")
    async with _worker(client, _ctx(kb, ingestor)):
        with pytest.raises(WorkflowFailureError):
            await client.execute_workflow(
                KbIngestWorkflow.run,
                KbIngestInput(workspace_id="ws-1", document_id="doc-2"),
                id="kb-ingest-fail",
                task_queue=TQ_DEFAULT,
            )
    assert [name for name, _ in kb.events] == ["prepare", "fail"]
    assert "parse blew up" in kb.failed[0].error
    assert kb.completed == []
