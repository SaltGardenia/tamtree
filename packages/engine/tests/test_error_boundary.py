"""The activity fault barrier.

Two things are proved here. First, that *every* registered activity goes
through the boundary: an unwrapped one is this bug recurring, and nothing else
in the build would notice. Second, that the boundary itself behaves — it
classifies, captures before it sanitizes, logs once, severs the cause chain,
and never touches Temporal's own control flow.
"""

import logging
from datetime import timedelta
from typing import Any

import pytest
from tamtree_engine import EngineSettings, RuntimeContext
from tamtree_engine.activities.boundary import (
    findings_detail,
    findings_of,
    is_bounded,
    run_error_boundary,
    run_error_of,
    worker_misconfigured,
)
from tamtree_engine.models import ErrorReport
from tamtree_engine.temporal import worker_activities
from tamtree_kernel import PluginRegistry
from tamtree_kernel.errors import RunError, TamtreeRunError
from temporalio.exceptions import ApplicationError


class RecordingReporter:
    """Seam double: keeps every capture so a test can assert the operator
    view holds what the tenant view deliberately does not."""

    def __init__(self, *, broken: bool = False) -> None:
        self.reports: list[ErrorReport] = []
        self._broken = broken

    async def report(self, report: ErrorReport) -> None:
        if self._broken:
            raise RuntimeError("error_reports insert failed")
        self.reports.append(report)


class Activities:
    """A stand-in activity class: the boundary only needs `self._ctx`."""

    def __init__(self, reporter: Any = None) -> None:
        self._ctx = RuntimeContext(
            registry=PluginRegistry(), settings=EngineSettings(), errors=reporter
        )

    @run_error_boundary
    async def explodes(self, inp: Any) -> str:
        raise RuntimeError("something internal broke")

    @run_error_boundary
    async def schema_drift(self, inp: Any) -> str:
        drift: type[Exception] = type(
            "UndefinedColumnError", (Exception,), {"__module__": "asyncpg.exceptions"}
        )
        raise drift("column at.allow_autonomous does not exist")

    @run_error_boundary
    async def tenant_fault(self, inp: Any) -> str:
        raise TamtreeRunError.of(
            "workflow.missing_agent_root", "crew flow f1 has no Agent root node", node_id="lead"
        )

    @run_error_boundary
    async def misconfigured(self, inp: Any) -> str:
        raise worker_misconfigured("a crew segment runner")

    @run_error_boundary
    async def already_typed(self, inp: Any) -> str:
        raise ApplicationError("at the heavy-activity cap", type="WorkspaceBusyError")

    @run_error_boundary
    async def cancelled(self, inp: Any) -> str:
        raise TimeoutError("slow")  # a classified transient, for the retry test

    @run_error_boundary
    async def rate_limited(self, inp: Any) -> str:
        # H-5b: what `tamtree_ai.providers.rate_limits` raises for a parked provider key.
        error = TamtreeRunError.of("transient.llm_provider", "rate limited; trying again")
        error.retry_after_s = 12.5  # type: ignore[attr-defined]
        raise error

    @run_error_boundary
    async def refused_with_a_hint(self, inp: Any) -> str:
        error = TamtreeRunError.of("resource.model_access_denied", "no access")
        error.retry_after_s = 30  # type: ignore[attr-defined]
        raise error

    @run_error_boundary
    async def succeeds(self, inp: Any) -> str:
        return "ok"


class Payload:
    """An activity input carrying coordinates the way the real ones do."""

    def __init__(self, workspace_id: str = "ws-1", run_id: str = "run-1") -> None:
        self.workspace_id = workspace_id
        self.run_id = run_id


class NestedPayload:
    def __init__(self) -> None:
        self.run = Payload("ws-2", "run-2")


# -- the invariant: nothing escapes unwrapped ---------------------------------


def _registered() -> list[Any]:
    """The worker's own registration list — not a re-derived one, so an
    activity that is registered but unwrapped cannot slip past."""
    ctx = RuntimeContext(registry=PluginRegistry(), settings=EngineSettings())
    return worker_activities(ctx)


def test_every_registered_activity_is_bounded() -> None:
    """The reflection test the plan calls for: an activity added without the
    decorator fails here rather than in production at 3am."""
    unwrapped = [fn.__qualname__ for fn in _registered() if not is_bounded(fn)]
    assert not unwrapped, f"activities missing run_error_boundary: {unwrapped}"


def test_the_reflection_test_is_actually_looking_at_something() -> None:
    """Guards the test above from silently passing over an empty list."""
    registered = _registered()
    assert len(registered) >= 40
    assert any(fn.__name__ == "run_crew_segment" for fn in registered)


def _defined() -> dict[str, str]:
    """Every `@activity.defn` this package declares, by activity name → where.

    Discovered by walking the modules rather than from a list, so a whole new
    activity *class* is covered the moment it exists.
    """
    import importlib
    import inspect
    import pkgutil

    import tamtree_engine.activities as activities_pkg
    import tamtree_engine.temporal as temporal_mod
    from temporalio import activity

    modules = [temporal_mod] + [
        importlib.import_module(f"{activities_pkg.__name__}.{found.name}")
        for found in pkgutil.iter_modules(activities_pkg.__path__)
    ]
    defined: dict[str, str] = {}
    for module in modules:
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ != module.__name__:  # re-exports, not declarations
                continue
            for name, fn in inspect.getmembers(cls, inspect.isfunction):
                definition = activity._Definition.from_callable(fn)
                # `name` is None only for a dynamic activity; this package has none.
                if definition is not None and definition.name is not None:
                    defined[definition.name] = f"{cls.__name__}.{name}"
    return defined


def test_every_defined_activity_is_registered() -> None:
    """The mirror of the test above, and the second way this fails at 3am: an
    activity that exists, is bounded, and is *never registered*. A workflow
    calling it dies with "activity type not registered" — which no test sees
    unless it drives that workflow through a worker, so the three system
    Schedules (traces, partitions, drift) failed daily on a green suite.
    """
    from temporalio import activity

    registered = {activity._Definition.must_from_callable(fn).name for fn in _registered()}
    missing = {name: where for name, where in _defined().items() if name not in registered}
    assert not missing, f"activities defined but not served by the worker: {missing}"


def test_the_registration_test_is_actually_looking_at_something() -> None:
    """Same guard as above: an empty `_defined()` would pass vacuously."""
    defined = _defined()
    assert len(defined) >= 50
    assert defined["purge_expired_traces"] == "PipelineActivities.purge_expired_traces"


def test_an_unwrapped_activity_would_be_caught() -> None:
    """The negative case the reflection test exists for."""

    async def unwrapped(self: Any, inp: Any) -> None: ...

    assert not is_bounded(unwrapped)


# -- classification and sanitization -----------------------------------------


async def test_unclassified_failure_becomes_a_typed_non_retryable_error() -> None:
    with pytest.raises(ApplicationError) as raised:
        await Activities().explodes(Payload())
    assert raised.value.type == "platform.unexpected"
    assert raised.value.non_retryable


async def test_the_incident_class_is_schema_drift_and_leaks_nothing() -> None:
    with pytest.raises(ApplicationError) as raised:
        await Activities().schema_drift(Payload())
    assert raised.value.type == "platform.schema_drift"
    assert raised.value.non_retryable
    assert "allow_autonomous" not in str(raised.value.message)


async def test_the_cause_chain_is_severed() -> None:
    """Without `from None` the original exception — SQL text and all — rides
    into the Temporal failure payload and shows up in the Temporal UI.

    Temporal's failure converter serializes `__cause__`, falling back to
    `__context__` only when the context is not suppressed — so those two
    attributes are exactly what has to be clear.
    """
    with pytest.raises(ApplicationError) as raised:
        await Activities().schema_drift(Payload())
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True


async def test_tenant_faults_keep_their_domain_detail() -> None:
    with pytest.raises(ApplicationError) as raised:
        await Activities().tenant_fault(Payload())
    assert raised.value.type == "workflow.missing_agent_root"
    assert "no Agent root node" in str(raised.value.message)
    error = run_error_of(raised.value)
    assert error is not None
    assert error.node_id == "lead"


async def test_worker_misconfiguration_is_ours_and_says_so() -> None:
    reporter = RecordingReporter()
    with pytest.raises(ApplicationError) as raised:
        await Activities(reporter).misconfigured(Payload())
    assert raised.value.type == "platform.worker_misconfigured"
    # The operator's sentence names the missing seam; the tenant's does not.
    assert "segment runner" not in str(raised.value.message)
    assert "segment runner" in reporter.reports[0].message


async def test_a_transient_stays_retryable() -> None:
    with pytest.raises(ApplicationError) as raised:
        await Activities().cancelled(Payload())
    assert raised.value.type == "transient.network"
    assert not raised.value.non_retryable


async def test_a_retry_after_hint_sets_the_next_retry_delay() -> None:
    """H-5b: a provider's 429 wait (or the shared limiter's) is honoured by
    Temporal's next attempt, in place of the policy's own backoff."""
    with pytest.raises(ApplicationError) as raised:
        await Activities().rate_limited(Payload())
    assert not raised.value.non_retryable
    assert raised.value.next_retry_delay == timedelta(seconds=12.5)


async def test_no_hint_and_no_retry_leave_the_policy_alone() -> None:
    with pytest.raises(ApplicationError) as transient:
        await Activities().cancelled(Payload())
    assert transient.value.next_retry_delay is None
    with pytest.raises(ApplicationError) as final:
        await Activities().refused_with_a_hint(Payload())
    assert final.value.non_retryable
    assert final.value.next_retry_delay is None


# -- pass-throughs the boundary must not touch --------------------------------


async def test_an_already_typed_application_error_passes_through() -> None:
    with pytest.raises(ApplicationError) as raised:
        await Activities().already_typed(Payload())
    assert raised.value.type == "WorkspaceBusyError"


async def test_cancellation_is_never_classified() -> None:
    import asyncio

    class Cancelling:
        _ctx = None

        @run_error_boundary
        async def act(self, inp: Any) -> None:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await Cancelling().act(Payload())


async def test_success_is_untouched() -> None:
    assert await Activities().succeeds(Payload()) == "ok"


# -- capture-once ---------------------------------------------------


async def test_every_failure_is_captured_before_it_is_sanitized() -> None:
    reporter = RecordingReporter()
    with pytest.raises(ApplicationError) as raised:
        await Activities(reporter).schema_drift(Payload())

    assert len(reporter.reports) == 1
    report = reporter.reports[0]
    error = run_error_of(raised.value)
    assert error is not None
    assert report.ref == error.ref  # the tenant's handle resolves to this row
    assert report.code == "platform.schema_drift"
    assert report.workspace_id == "ws-1"
    assert report.run_id == "run-1"
    assert "allow_autonomous" in report.message  # the operator sees everything
    assert "asyncpg.exceptions.UndefinedColumnError" in report.exception_class
    assert "Traceback" in report.traceback


async def test_coordinates_are_found_through_a_nested_payload() -> None:
    reporter = RecordingReporter()
    with pytest.raises(ApplicationError):
        await Activities(reporter).explodes(NestedPayload())
    assert reporter.reports[0].workspace_id == "ws-2"
    assert reporter.reports[0].run_id == "run-2"


async def test_a_failed_report_insert_falls_back_to_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """No error is hidden. If the table cannot be written the identical
    payload goes to the log, so the ref still resolves *somewhere*."""
    caplog.set_level(logging.WARNING)
    with pytest.raises(ApplicationError) as raised:
        await Activities(RecordingReporter(broken=True)).schema_drift(Payload())

    error = run_error_of(raised.value)
    assert error is not None
    fallback = [r for r in caplog.records if "unreported run error" in r.getMessage()]
    assert len(fallback) == 1
    assert error.ref in fallback[0].getMessage()
    assert "allow_autonomous" in fallback[0].getMessage()


async def test_a_missing_reporter_does_not_break_the_boundary() -> None:
    with pytest.raises(ApplicationError) as raised:
        await Activities(None).explodes(Payload())
    assert raised.value.type == "platform.unexpected"


# -- log hygiene ---------------------------------------------------------


async def test_one_warning_line_per_failure_with_the_traceback_at_debug(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ApplicationError):
        await Activities(RecordingReporter()).schema_drift(Payload())

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    line = warnings[0].getMessage()
    for token in ("code=platform.schema_drift", "category=platform", "ref=ERR-"):
        assert token in line
    assert "workspace=ws-1" in line and "run=run-1" in line
    assert "Traceback" not in line

    debugs = [r for r in caplog.records if r.levelno == logging.DEBUG and r.exc_info]
    assert len(debugs) == 1


# -- The rehydration contract (used by workflows) ---------------------


async def test_the_run_error_rides_in_the_application_error_details() -> None:
    with pytest.raises(ApplicationError) as raised:
        await Activities().schema_drift(Payload())
    error = run_error_of(raised.value)
    assert error is not None
    assert error.code == "platform.schema_drift"
    assert error.category == "platform"
    assert error.retryable is False
    assert error.ref.startswith("ERR-")


def test_run_error_of_ignores_anything_else() -> None:
    assert run_error_of(RuntimeError("x")) is None
    assert run_error_of(ApplicationError("no details")) is None


def test_findings_ride_beside_the_run_error_without_disturbing_it() -> None:
    """The workflow reads both off one failure; neither reader trips on
    the other's detail."""
    found = [{"level": "error", "message": "june leaves the safe area"}]
    run_error = RunError.of("workflow.step_failed", "boom")
    error = ApplicationError("boom", run_error, *findings_detail(found))
    assert findings_of(error) == found
    assert run_error_of(error) == run_error
    assert findings_detail(None) == findings_detail([]) == ()
    assert findings_of(ApplicationError("boom", run_error)) is None
    assert findings_of(RuntimeError("x")) is None
