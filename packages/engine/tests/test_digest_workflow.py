"""DigestWorkflow under a time-skipping Temporal: when a key releases, that it
releases once, and that nothing is lost when adds race a release or admission
says no. The real `DigestActivities` run over the in-memory store; the
`PipelineWorkflow` a release starts is a stub that records its input.

Each add is what the Add to Digest step does — insert the row, then
`signal_with_start` — with the row's `added_at` taken from the environment's
clock, so a row's age and the workflow's `now()` agree under time skipping."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from tamtree_engine import TQ_IO, EngineSettings, InMemoryObjectStore, RuntimeContext
from tamtree_engine.activities.digest import DigestActivities
from tamtree_engine.digest import (
    DigestSignaller,
    InMemoryDigestStore,
    digest_key_hash,
    digest_workflow_id,
)
from tamtree_engine.models import (
    DigestKey,
    DigestSweepInput,
    DigestWorkflowInput,
    RunInput,
    RunOutput,
)
from tamtree_engine.workflows.triggers import DigestWorkflow
from tamtree_kernel import PluginRegistry
from temporalio import workflow
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import ActivityEnvironment, WorkflowEnvironment
from temporalio.worker import Replayer, UnsandboxedWorkflowRunner, Worker

WS = "00000000-0000-0000-0000-000000000001"
STARTED: list[RunInput] = []


@workflow.defn(name="PipelineWorkflow")
class StubPipelineWorkflow:
    @workflow.run
    async def run(self, inp: RunInput) -> RunOutput:
        STARTED.append(inp)
        return RunOutput(run_id=inp.run_id, status="succeeded")


@pytest.fixture
async def env() -> AsyncIterator[WorkflowEnvironment]:
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=pydantic_data_converter
    )
    try:
        yield environment
    finally:
        await environment.shutdown()


class Harness:
    def __init__(self, env: WorkflowEnvironment, **config: object) -> None:
        self.env = env
        self.client: Client = env.client
        self.now = datetime(2026, 10, 8, tzinfo=UTC)
        self.store = InMemoryDigestStore()
        self.store.clock = lambda: self.now
        self.store.register(
            WS,
            "comments",
            flow_id="flow-b",
            config={
                "digest_name": "comments",
                "quiet_seconds": 900,
                "max_wait_seconds": 3600,
                "max_items": 100,
                **config,
            },
        )
        self.store.triggers[(WS, "comments")].task_queue = TQ_IO

        async def client_factory() -> Client:
            return self.client

        self.signal = DigestSignaller(client_factory)
        ctx = RuntimeContext(
            registry=PluginRegistry(),
            settings=EngineSettings(),
            object_store=InMemoryObjectStore(),
            digests=self.store,
        )
        self.activities = DigestActivities(ctx, signaller=self.signal)
        self.refs = 0

    def worker(self) -> Worker:
        return Worker(
            self.client,
            task_queue=TQ_IO,
            workflows=[DigestWorkflow, StubPipelineWorkflow],
            activities=[
                self.activities.digest_status,
                self.activities.release_digest,
                self.activities.sweep_digests,
            ],
            workflow_runner=UnsandboxedWorkflowRunner(),
        )

    def key(self, key: str = "s1") -> DigestKey:
        return DigestKey(workspace_id=WS, digest_name="comments", key_hash=digest_key_hash(key))

    async def tick(self) -> None:
        self.now = await self.env.get_current_time()

    async def add(self, key: str = "s1", *, signal: bool = True) -> None:
        await self.tick()
        self.refs += 1
        await self.store.add(
            WS,
            "comments",
            key=key,
            key_hash=digest_key_hash(key),
            payload={"n": self.refs},
            source_ref=f"ref-{self.refs}",
        )
        if signal:
            await self.signal(self.key(key), self.now)

    async def sleep(self, seconds: float) -> None:
        await self.env.sleep(timedelta(seconds=seconds))

    async def waiting(self, key: str = "s1") -> int:
        return (await self.store.status(self.key(key))).count

    async def finished(self, key: str = "s1") -> int:
        handle = self.client.get_workflow_handle(digest_workflow_id(self.key(key)))
        return int(await handle.result())

    def releases(self) -> int:
        """Runs the releases created — read off the store, not the stub child,
        which may not have run yet when a test looks."""
        return len(self.store.runs)


@pytest.fixture(autouse=True)
def _clear() -> None:
    STARTED.clear()


async def test_one_item_releases_after_the_quiet_period(env: WorkflowEnvironment) -> None:
    h = Harness(env)
    async with h.worker():
        await h.add()
        await h.sleep(600)
        assert h.releases() == 0 and await h.waiting() == 1
        await h.sleep(400)
        assert await h.finished() == 1
        (run,) = h.store.runs.values()
        await h.client.get_workflow_handle(f"run-{run.run_id}").result()
    assert [started.flow_id for started in STARTED] == ["flow-b"]
    assert await h.waiting() == 0


async def test_a_burst_releases_once_at_last_plus_quiet(env: WorkflowEnvironment) -> None:
    h = Harness(env)
    async with h.worker():
        for _ in range(4):
            await h.add()
            await h.sleep(300)  # gaps under the quiet period
        # 300 s after the last add: not yet (900 s quiet).
        assert h.releases() == 0
        await h.sleep(700)
        assert await h.finished() == 1
    assert h.releases() == 1
    assert await h.waiting() == 0


async def test_a_stream_that_never_stops_releases_at_max_wait(env: WorkflowEnvironment) -> None:
    h = Harness(env, quiet_seconds=900, max_wait_seconds=1800)
    async with h.worker():
        for _ in range(5):
            await h.add()
            await h.sleep(500)
        # 2,500 s since the first item: max wait (1,800 s) has passed, though
        # no gap ever reached the quiet period.
        assert h.releases() >= 1


async def test_max_items_releases_at_once_and_the_overflow_follows(
    env: WorkflowEnvironment,
) -> None:
    h = Harness(env, max_items=3)
    async with h.worker():
        for _ in range(5):
            await h.add(signal=False)
        await h.signal(h.key(), h.now)
        assert await h.finished() == 2
    assert h.releases() == 2  # three, then the two left over, straight away
    assert await h.waiting() == 0


async def test_concurrent_adds_land_in_the_same_release(env: WorkflowEnvironment) -> None:
    h = Harness(env)
    async with h.worker():
        await h.add()
        await h.add()
        await h.add()
        await h.sleep(1000)
        assert await h.finished() == 1
    assert h.releases() == 1


async def test_keys_release_independently(env: WorkflowEnvironment) -> None:
    h = Harness(env)
    async with h.worker():
        await h.add("s1")
        await h.sleep(600)
        await h.add("s2")
        await h.sleep(400)
        assert await h.finished("s1") == 1
        assert await h.waiting("s2") == 1
        await h.sleep(600)
        assert await h.finished("s2") == 1


async def test_admission_refused_keeps_the_rows_and_retries(env: WorkflowEnvironment) -> None:
    h = Harness(env, quiet_seconds=60, max_wait_seconds=60)
    h.store.admit = False
    async with h.worker():
        await h.add()
        await h.sleep(120)
        assert h.releases() == 0
        assert await h.waiting() == 1
        h.store.admit = True
        await h.sleep(120)
        assert await h.finished() == 1
    assert h.releases() == 1


async def test_release_now_skips_the_wait(env: WorkflowEnvironment) -> None:
    h = Harness(env)
    async with h.worker():
        await h.add()
        await h.client.get_workflow_handle(digest_workflow_id(h.key())).signal("release_now")
        assert await h.finished() == 1


async def test_deactivated_digest_keeps_its_rows_until_reactivated(
    env: WorkflowEnvironment,
) -> None:
    h = Harness(env, quiet_seconds=60, max_wait_seconds=60)
    async with h.worker():
        await h.add()
        h.store.triggers[(WS, "comments")].active = False
        await h.sleep(120)
        assert await h.finished() == 0  # ended, nothing released
        assert await h.waiting() == 1
        h.store.triggers[(WS, "comments")].active = True
        # What activation does: start a workflow for each waiting key.
        await h.signal(h.key(), h.now)
        await h.sleep(120)
        assert await h.finished() == 1
    assert h.releases() == 1


async def test_a_stranded_row_is_picked_up_by_the_sweep(env: WorkflowEnvironment) -> None:
    h = Harness(env, quiet_seconds=60, max_wait_seconds=60)
    async with h.worker():
        await h.add(signal=False)  # the row is stored, but its signal is lost
        await h.sleep(60 + 600 + 60)  # past max_wait plus the sweep's grace
        await h.tick()
        result = await ActivityEnvironment().run(h.activities.sweep_digests, DigestSweepInput())
        assert result.resignalled == 1
        assert await h.finished() == 1
    assert h.releases() == 1


async def test_digest_workflow_history_replays(env: WorkflowEnvironment) -> None:
    h = Harness(env)
    async with h.worker():
        await h.add()
        await h.add()
        await h.sleep(1000)
        await h.finished()
        history = await h.client.get_workflow_handle(digest_workflow_id(h.key())).fetch_history()
    replayer = Replayer(
        workflows=[DigestWorkflow, StubPipelineWorkflow],
        workflow_runner=UnsandboxedWorkflowRunner(),
        data_converter=pydantic_data_converter,
    )
    await replayer.replay_workflow(history)


async def test_a_finished_key_starts_afresh_on_the_next_add(env: WorkflowEnvironment) -> None:
    h = Harness(env, quiet_seconds=60, max_wait_seconds=60)
    async with h.worker():
        await h.add()
        await h.sleep(120)
        assert await h.finished() == 1
        await h.add()
        handle = h.client.get_workflow_handle(digest_workflow_id(h.key()))
        assert (await handle.describe()).status == WorkflowExecutionStatus.RUNNING
        await h.sleep(120)
        assert await h.finished() == 1
    assert h.releases() == 2


def test_workflow_input_carries_only_the_release_counter() -> None:
    inp = DigestWorkflowInput(
        key=DigestKey(workspace_id=WS, digest_name="d", key_hash="h"), release_seq=3
    )
    assert set(inp.model_dump()) == {"key", "release_seq"}
