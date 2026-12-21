"""The App schedules are installed only where their feature can act.

Each tick of a tamtree-system Schedule is a whole workflow execution, so a sweep
registered on a box that can never act on it is pure Temporal load. These pin
both branches of `sync_app_build_schedule` — and the predicate it shares with the
worker's builder — so "install it" and "build with it" cannot drift apart.

A fake client rather than `WorkflowEnvironment.start_local()`: what is under
test is which calls are made, not what Temporal does with them.
"""

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from tamtree_server.apps.builds import build_app_build_reconciler
from tamtree_server.platform.settings import Settings
from tamtree_server.runs.system_schedules import (
    APP_BUILD_SCHEDULE_ID,
    APP_RUNTIME_SCHEDULE_ID,
    CONVERSATION_QUEUE_SWEEP_SCHEDULE_ID,
    ensure_app_build_schedule,
    ensure_conversation_queue_sweep_schedule,
    remove_schedule,
    sync_app_build_schedule,
    sync_app_runtime_schedule,
)
from temporalio.client import ScheduleAlreadyRunningError, ScheduleIntervalSpec, ScheduleState
from temporalio.service import RPCError, RPCStatusCode

_BUILDER = {
    "TAMTREE_APP_BUILD_BUILDER_BIN": "/opt/runtime/deploy/build/build_app.py",
    "TAMTREE_APP_BUILD_BUILDKIT_ADDR": "tcp://buildkitd:1234",
    "TAMTREE_APP_BUILD_REGISTRY": "registry.internal:5000",
}


class _Handle:
    def __init__(self, client: "_FakeClient", schedule_id: str) -> None:
        self._client = client
        self._id = schedule_id

    async def delete(self) -> None:
        if self._id not in self._client.schedules:
            raise RPCError("schedule not found", RPCStatusCode.NOT_FOUND, b"")
        del self._client.schedules[self._id]

    async def update(self, updater: Any) -> None:
        current = self._client.schedules[self._id]
        if current is None:  # seeded by id only: nothing to compare against
            return
        result = updater(SimpleNamespace(description=SimpleNamespace(schedule=current)))
        if result is not None:
            self._client.schedules[self._id] = result.schedule
            self._client.writes += 1


class _FakeClient:
    def __init__(self, *existing: str) -> None:
        self.schedules: dict[str, Any] = dict.fromkeys(existing)
        self.writes = 0

    async def create_schedule(self, schedule_id: str, schedule: Any) -> None:
        if schedule_id in self.schedules:
            raise ScheduleAlreadyRunningError()
        self.schedules[schedule_id] = schedule

    def get_schedule_handle(self, schedule_id: str) -> _Handle:
        return _Handle(self, schedule_id)


_RUNTIME = (
    "TAMTREE_DEPLOYMENT_PROFILE",
    "TAMTREE_APP_RUNTIME_ENDPOINT",
    "TAMTREE_APP_RUNTIME_CHART",
)


def _settings(monkeypatch: pytest.MonkeyPatch, **env: str) -> Settings:
    for name in (*_BUILDER, *_RUNTIME):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings()


async def test_a_deployment_with_a_builder_gets_the_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = _settings(monkeypatch, **_BUILDER, TAMTREE_APP_BUILD_INTERVAL_S="45")
    client = _FakeClient()
    await sync_app_build_schedule(client, settings)  # type: ignore[arg-type]
    schedule = client.schedules[APP_BUILD_SCHEDULE_ID]
    [interval] = schedule.spec.intervals
    assert isinstance(interval, ScheduleIntervalSpec)
    assert interval.every.total_seconds() == 45


async def test_a_deployment_with_no_builder_gets_no_sweep(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient()
    await sync_app_build_schedule(client, _settings(monkeypatch))  # type: ignore[arg-type]
    assert APP_BUILD_SCHEDULE_ID not in client.schedules


async def test_a_sweep_left_by_an_earlier_release_is_removed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient(APP_BUILD_SCHEDULE_ID, "tamtree-kb-sync")
    await sync_app_build_schedule(client, _settings(monkeypatch))  # type: ignore[arg-type]
    assert list(client.schedules) == ["tamtree-kb-sync"]


@pytest.mark.parametrize("missing", sorted(_BUILDER))
async def test_two_of_the_three_builder_settings_is_no_builder(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    env = {name: value for name, value in _BUILDER.items() if name != missing}
    settings = _settings(monkeypatch, **env)
    assert not settings.app_builder_configured()
    client = _FakeClient(APP_BUILD_SCHEDULE_ID)
    await sync_app_build_schedule(client, settings)  # type: ignore[arg-type]
    assert APP_BUILD_SCHEDULE_ID not in client.schedules


@pytest.mark.parametrize("configured", [True, False])
def test_the_schedule_and_the_worker_agree_on_what_a_builder_is(
    monkeypatch: pytest.MonkeyPatch, configured: bool
) -> None:
    settings = _settings(monkeypatch, **(_BUILDER if configured else {}))
    reconciler = build_app_build_reconciler(
        None,  # type: ignore[arg-type]  # never queried: only the wiring is read
        settings=settings,
        object_store=None,
    )
    assert settings.app_builder_configured() is configured
    assert (reconciler._builder is not None) is configured


async def test_removing_a_schedule_that_is_not_there_is_not_an_error() -> None:
    await remove_schedule(_FakeClient(), "tamtree-never-created")  # type: ignore[arg-type]


async def test_removing_surfaces_anything_other_than_not_found() -> None:
    class _Down(_FakeClient):
        def get_schedule_handle(self, schedule_id: str) -> _Handle:
            raise RPCError("unavailable", RPCStatusCode.UNAVAILABLE, b"")

    with pytest.raises(RPCError):
        await remove_schedule(_Down(), APP_BUILD_SCHEDULE_ID)  # type: ignore[arg-type]


# --- the App Runtime reconcile -------------------------------------------


async def _no_rows() -> bool:
    return False


async def _rows() -> bool:
    return True


async def _unasked() -> bool:
    raise AssertionError("settings decided; the rows must not be read")


@pytest.mark.parametrize(
    "env",
    [
        {"TAMTREE_DEPLOYMENT_PROFILE": "hosted"},
        {"TAMTREE_APP_RUNTIME_ENDPOINT": "app-runtime:50051"},
        {"TAMTREE_APP_RUNTIME_CHART": "oci://registry.internal/workspace-runtime"},
    ],
    ids=["hosted", "endpoint", "chart"],
)
async def test_settings_that_mean_runtimes_keep_the_reconcile(
    monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    settings = _settings(monkeypatch, **env)
    client = _FakeClient()
    await sync_app_runtime_schedule(client, settings, has_runtimes=_unasked)  # type: ignore[arg-type]
    assert APP_RUNTIME_SCHEDULE_ID in client.schedules


async def test_a_runtime_row_keeps_the_reconcile_on_a_bare_self_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`POST /app-runtime` with no chart or endpoint: the next boot must not
    delete the Schedule that request installed."""
    client = _FakeClient(APP_RUNTIME_SCHEDULE_ID)
    await sync_app_runtime_schedule(client, _settings(monkeypatch), has_runtimes=_rows)  # type: ignore[arg-type]
    assert APP_RUNTIME_SCHEDULE_ID in client.schedules


async def test_no_runtimes_and_none_possible_removes_the_reconcile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _FakeClient(APP_RUNTIME_SCHEDULE_ID)
    await sync_app_runtime_schedule(client, _settings(monkeypatch), has_runtimes=_no_rows)  # type: ignore[arg-type]
    assert APP_RUNTIME_SCHEDULE_ID not in client.schedules


# --- An existing Schedule is brought up to date ------------------------


def _every(client: _FakeClient, schedule_id: str) -> list[timedelta]:
    return [interval.every for interval in client.schedules[schedule_id].spec.intervals]


async def test_a_changed_interval_reaches_an_existing_schedule() -> None:
    client = _FakeClient()
    await ensure_app_build_schedule(client, interval_s=30)  # type: ignore[arg-type]
    await ensure_app_build_schedule(client, interval_s=600)  # type: ignore[arg-type]
    assert _every(client, APP_BUILD_SCHEDULE_ID) == [timedelta(seconds=600)]
    assert client.writes == 1


async def test_an_unchanged_schedule_is_not_rewritten() -> None:
    client = _FakeClient()
    await ensure_app_build_schedule(client, interval_s=30)  # type: ignore[arg-type]
    await ensure_app_build_schedule(client, interval_s=30)  # type: ignore[arg-type]
    assert client.writes == 0


async def test_an_update_keeps_a_pause_an_operator_set() -> None:
    client = _FakeClient()
    await ensure_app_build_schedule(client, interval_s=30)  # type: ignore[arg-type]
    paused = ScheduleState(paused=True, note="paused by the operator")
    client.schedules[APP_BUILD_SCHEDULE_ID].state = paused
    await ensure_app_build_schedule(client, interval_s=600)  # type: ignore[arg-type]
    assert client.schedules[APP_BUILD_SCHEDULE_ID].state == paused
    assert _every(client, APP_BUILD_SCHEDULE_ID) == [timedelta(seconds=600)]


async def test_the_conversation_queue_is_swept_every_minute() -> None:
    """Chat midturn message: a queued turn whose advance was missed waits
    at most a minute, and a slow tick is skipped rather than doubled."""
    client = _FakeClient()
    await ensure_conversation_queue_sweep_schedule(client)  # type: ignore[arg-type]
    schedule = client.schedules[CONVERSATION_QUEUE_SWEEP_SCHEDULE_ID]
    assert _every(client, CONVERSATION_QUEUE_SWEEP_SCHEDULE_ID) == [timedelta(seconds=60)]
    assert schedule.policy.overlap.name == "SKIP"
