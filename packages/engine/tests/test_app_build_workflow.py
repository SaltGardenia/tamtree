"""Batch 6 `AppBuildSweepWorkflow`: the fan-out shape over the `AppBuilder`
seam.

The claim, the refusals and the write-back live behind the seam and are tested
against a real database in the server package. What these tests prove is the
*orchestration*, which carries one property the seam cannot: **an App that
cannot be built is not the queue's problem.** A tick that propagated one failing
build would be retried whole by its schedule, rebuilding everyone else's
versions to get back to the one that will fail again — and the publisher whose
App is broken already has the reason on their version row.
"""

import contextlib
from collections.abc import AsyncIterator

import pytest
from tamtree_engine import (
    AppBuildResult,
    AppBuildSweepInput,
    AppBuildTarget,
    AppImageGcInput,
    EngineSettings,
    RuntimeContext,
)
from tamtree_engine.runtime import TQ_DEFAULT
from tamtree_engine.temporal import create_worker
from tamtree_engine.workflows.sweeps import AppBuildSweepWorkflow, AppImageGcWorkflow
from tamtree_kernel import PluginRegistry
from temporalio.client import Client
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.testing import WorkflowEnvironment


class FakeAppBuilder:
    """A build queue that answers however the test needs it to, per version."""

    def __init__(
        self,
        targets: list[AppBuildTarget] | None = None,
        outcomes: dict[str, AppBuildResult | Exception] | None = None,
        collected: int = 0,
    ) -> None:
        self._targets = targets or []
        self._outcomes = outcomes or {}
        self._collected = collected
        self.scanned: list[int] = []
        self.built: list[str] = []
        self.collections = 0

    async def collect(self) -> int:
        self.collections += 1
        return self._collected

    async def scan(self, *, limit: int) -> list[AppBuildTarget]:
        self.scanned.append(limit)
        return list(self._targets)

    async def build(self, workspace_id: str, version_id: str) -> AppBuildResult:
        self.built.append(version_id)
        outcome = self._outcomes.get(version_id)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome or AppBuildResult(version_id=version_id, status="ready")


def _targets(*version_ids: str) -> list[AppBuildTarget]:
    return [AppBuildTarget(workspace_id="ws-1", version_id=v) for v in version_ids]


def _ctx(builder: FakeAppBuilder | None) -> RuntimeContext:
    return RuntimeContext(registry=PluginRegistry(), settings=EngineSettings(), app_builds=builder)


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


async def _sweep(client: Client, ctx: RuntimeContext, *, id: str) -> object:
    async with _worker(client, ctx):
        return await client.execute_workflow(
            AppBuildSweepWorkflow.run,
            AppBuildSweepInput(max_versions=25),
            id=id,
            task_queue=TQ_DEFAULT,
        )


async def test_the_sweep_builds_every_version_the_scan_returned(client: Client) -> None:
    builder = FakeAppBuilder(_targets("v-1", "v-2", "v-3"))

    result = await _sweep(client, _ctx(builder), id="app-build-all")

    assert sorted(builder.built) == ["v-1", "v-2", "v-3"]
    assert (result.scanned, result.built, result.ready) == (3, 3, 3)  # type: ignore[attr-defined]
    assert builder.scanned == [25]


async def test_an_app_that_will_not_build_is_counted_not_raised(client: Client) -> None:
    """The property this workflow exists to hold. A version whose packages will
    not install fails every time it is tried; a tick that raised on it would
    rebuild the whole queue to get back to the same message."""
    builder = FakeAppBuilder(
        _targets("v-1", "v-broken", "v-3"),
        {
            "v-broken": AppBuildResult(
                version_id="v-broken", status="failed", reason="pip: no matching distribution"
            )
        },
    )

    result = await _sweep(client, _ctx(builder), id="app-build-failed")

    assert (result.scanned, result.built, result.ready, result.failed) == (3, 3, 2, 1)  # type: ignore[attr-defined]


async def test_a_builder_that_raised_does_not_take_the_queue_down(client: Client) -> None:
    """A wedged BuildKit is ours, not the App's — counted, and deliberately not
    written to the row from here: a workflow that could not reach the builder
    cannot tell a broken App from a broken worker."""
    builder = FakeAppBuilder(
        _targets("v-1", "v-wedged", "v-3"),
        {"v-wedged": RuntimeError("buildkitd is not answering")},
    )

    result = await _sweep(client, _ctx(builder), id="app-build-wedged")

    assert (result.scanned, result.built, result.failed) == (3, 2, 1)  # type: ignore[attr-defined]
    assert sorted(builder.built)[:2] == ["v-1", "v-3"]


async def test_a_version_someone_else_claimed_is_neither_ready_nor_failed(
    client: Client,
) -> None:
    """Two workers scanning one tick is ordinary. The loser reports the
    version's status rather than pushing the same image again."""
    builder = FakeAppBuilder(
        _targets("v-1"),
        {"v-1": AppBuildResult(version_id="v-1", status="building")},
    )

    result = await _sweep(client, _ctx(builder), id="app-build-claimed")

    assert (result.built, result.ready, result.failed) == (1, 0, 0)  # type: ignore[attr-defined]


async def test_a_worker_with_no_builder_reports_an_empty_tick(client: Client) -> None:
    """Self-host without a build cluster, the CLI local runner, the kernel
    smoke: the tick scans nothing rather than failing its schedule."""
    result = await _sweep(client, _ctx(None), id="app-build-empty")

    assert (result.scanned, result.built, result.failed) == (0, 0, 0)  # type: ignore[attr-defined]


# --- The image GC -------------------------------------------------------


async def _gc(client: Client, ctx: RuntimeContext, *, id: str) -> object:
    async with _worker(client, ctx):
        return await client.execute_workflow(
            AppImageGcWorkflow.run,
            AppImageGcInput(),
            id=id,
            task_queue=TQ_DEFAULT,
        )


async def test_the_gc_runs_once_a_tick_not_once_a_workspace(client: Client) -> None:
    """The opposite fan-out to the build sweep, and deliberately: the sweep
    reads one registry catalog and one keep-map, so splitting it by workspace
    would list the same catalog N times an hour."""
    builder = FakeAppBuilder(collected=7)

    result = await _gc(client, _ctx(builder), id="app-image-gc-once")

    assert builder.collections == 1
    assert result.deleted == 7  # type: ignore[attr-defined]


async def test_a_worker_with_no_builder_collects_nothing(client: Client) -> None:
    result = await _gc(client, _ctx(None), id="app-image-gc-none")

    assert result.deleted == 0  # type: ignore[attr-defined]
