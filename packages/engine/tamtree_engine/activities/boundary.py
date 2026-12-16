"""The one fault barrier, at the activity edge.

An activity is the worker's unit of tenant work, so it is the right place to
decide what a failure *is*. Every run-scoped `@activity.defn` runs inside
`run_error_boundary`, which:

1. classifies the exception against the taxonomy (`tamtree_kernel.errors`);
2. captures the full detail — traceback, exception chain, coordinates — to the
   operator-only error report under an `ERR-` ref, **before** anything is
   discarded (capture once, then sanitize; swallowing is structurally
   impossible because the report is written on the way out);
3. emits exactly one structured WARNING, leaving the traceback at DEBUG;
4. re-raises a typed `ApplicationError` carrying the `RunError` in its details,
   marked non-retryable unless the category says another attempt could help.

`raise … from None` matters: without it the original exception — SQL text,
parameters and all — is serialized into the Temporal failure chain and shows
up in the Temporal UI to anyone with namespace access. Severing it is safe
only because step 2 already persisted the chain.

The engine may import temporalio and the SDK may not, which is why the
taxonomy and this decorator live one layer apart.
"""

import asyncio
import functools
import logging
import traceback
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, overload

from tamtree_kernel.errors import RunError, TamtreeRunError, classify, exception_chain
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tamtree_engine.models import ErrorReport
from tamtree_engine.worklog import bind_run_context

__all__ = [
    "BOUNDARY_ATTR",
    "is_bounded",
    "run_error_boundary",
    "run_error_of",
    "worker_misconfigured",
]

#: Marker the reflection test greps for — an unwrapped activity is this bug
#: recurring, and the test that catches it needs something to look at.
BOUNDARY_ATTR = "__tamtree_run_error_boundary__"

_logger = logging.getLogger(__name__)

#: How much of a traceback is worth keeping. Long enough for any real chain,
#: short enough that a runaway recursion cannot fill the table.
_MAX_TRACEBACK_CHARS = 20_000


def is_bounded(fn: object) -> bool:
    """True when `fn` went through `run_error_boundary`."""
    return getattr(fn, BOUNDARY_ATTR, False) is True


def worker_misconfigured(what: str) -> TamtreeRunError:
    """A seam the worker booted without — our deployment's fault, never the
    tenant's, and never fixed by retrying.

    The sentence names an internal component, so it is written for the
    operator: the boundary keeps the code, files the text under the ref, and
    hands the tenant the generic platform sentence instead.
    """
    return TamtreeRunError.of("platform.worker_misconfigured", f"worker booted without {what}")


def run_error_of(error: BaseException) -> RunError | None:
    """The `RunError` a typed `ApplicationError` carries, if any.

    The workflow side rehydrates through this, so the shape the
    boundary writes and the shape workflows read stay defined in one place.
    """
    if not isinstance(error, ApplicationError):
        return None
    for detail in error.details:
        if isinstance(detail, RunError):
            return detail
        if isinstance(detail, dict) and "code" in detail and "category" in detail:
            try:
                return RunError.model_validate(detail)
            except Exception:
                continue
    return None


def findings_detail(findings: list[dict[str, Any]] | None) -> tuple[dict[str, Any], ...]:
    """A failed step's findings as one `ApplicationError` detail, empty when
    the step reported none.

    They ride beside the `RunError` so the workflow can put them on the
    `on_error` item without reading the step row back — the run store is
    write-only from here. `run_error_of` passes over this dict: it has no
    `code`/`category`.
    """
    return ({"findings": findings},) if findings else ()


def findings_of(error: BaseException) -> list[dict[str, Any]] | None:
    """The findings `findings_detail` attached, if any — the workflow side
    reads through this, as it does `run_error_of` for the `RunError`."""
    if not isinstance(error, ApplicationError):
        return None
    for detail in error.details:
        if isinstance(detail, dict) and set(detail) == {"findings"}:
            found = detail["findings"]
            return found if isinstance(found, list) else None
    return None


def _coordinate(payload: object, name: str, *, depth: int = 2) -> str | None:
    """Find `name` on an activity input, following one or two nested payloads.

    Activity inputs are not uniform: some carry `workspace_id` directly, others
    wrap a `RunInput`/`CrewRunInput` under `.run` or a fire under `.fire`. This
    is best-effort context for the log line and the report — never control flow.
    """
    value = getattr(payload, name, None)
    if isinstance(value, str) and value:
        return value
    if depth <= 0:
        return None
    for nested in ("run", "fire", "call", "plan", "case"):
        inner = getattr(payload, nested, None)
        if inner is not None and not isinstance(inner, str):
            found = _coordinate(inner, name, depth=depth - 1)
            if found is not None:
                return found
    return None


def _activity_facts() -> tuple[str | None, int]:
    """(activity name, attempt) when running inside an activity, else defaults.

    The decorator is exercised in plain unit tests too, where there is no
    activity context — the boundary must not fail on its own bookkeeping.
    """
    try:
        info = activity.info()
    except RuntimeError:
        return None, 1
    return info.activity_type, info.attempt


def _traceback_of(exc: BaseException) -> str:
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    if len(text) > _MAX_TRACEBACK_CHARS:
        return text[:_MAX_TRACEBACK_CHARS] + "\n… truncated …"
    return text


async def _report(ctx: Any, report: ErrorReport, error: RunError) -> None:
    """Persist the operator's view, or log it verbatim if that fails.

    Best-effort by design: an error report that cannot be written must not turn
    one failed run into two. The fallback keeps the promise — the ref always
    resolves *somewhere*.
    """
    reporter = getattr(ctx, "errors", None)
    if reporter is not None:
        try:
            await reporter.report(report)
            return
        except Exception:
            _logger.warning("error report insert failed ref=%s", error.ref, exc_info=True)
    _logger.error(
        "unreported run error ref=%s code=%s workspace=%s run=%s activity=%s\n%s",
        report.ref,
        report.code,
        report.workspace_id,
        report.run_id,
        report.activity,
        report.traceback,
    )


@overload
def run_error_boundary[**P, R](fn: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]: ...


@overload
def run_error_boundary[**P, R](
    *, hint: str | None = None
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]: ...


def run_error_boundary[**P, R](
    fn: Callable[P, Awaitable[R]] | None = None, *, hint: str | None = None
) -> Callable[P, Awaitable[R]] | Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Wrap an activity coroutine in the fault barrier.

    Applied *under* `@activity.defn` so the registered callable is the wrapped
    one:

        @activity.defn
        @run_error_boundary
        async def run_crew_segment(self, inp): ...

    `hint` names what the activity was parsing when it raised — currently only
    `"flow_definition"`, which is the difference between a pydantic error that
    is the tenant's flow and one that is our model.
    """

    def decorate(inner: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(inner)
        async def bounded(*args: P.args, **kwargs: P.kwargs) -> R:
            self = args[0] if args else None
            payload = args[1] if len(args) > 1 else None
            activity_name, attempt = _activity_facts()
            # Bind the coordinates for the whole activity, not just for
            # the boundary's own line — the lines an activity emits on its way
            # to failing are usually the ones that explain it.
            with bind_run_context(
                workspace=_coordinate(payload, "workspace_id"),
                run=_coordinate(payload, "run_id"),
                activity=activity_name,
            ):
                try:
                    return await inner(*args, **kwargs)
                except ApplicationError:
                    # Already typed — a boot check, a deliberate business
                    # failure, or a nested boundary. Re-typing it would lose
                    # that intent.
                    raise
                except asyncio.CancelledError:
                    # Temporal's own control flow (cancellation,
                    # heartbeat-carried cancel, worker shutdown). Never a
                    # tenant fault.
                    raise
                except Exception as exc:
                    await _fail(self, payload, exc, hint=hint, attempt=attempt)
                    raise  # unreachable: _fail always raises

        setattr(bounded, BOUNDARY_ATTR, True)
        return bounded

    return decorate if fn is None else decorate(fn)


async def _fail(
    self: Any, payload: object, exc: Exception, *, hint: str | None, attempt: int = 1
) -> None:
    """Classify, capture, log once, and re-raise typed. Never returns."""
    activity_name, _ = _activity_facts()
    workspace_id = _coordinate(payload, "workspace_id")
    run_id = _coordinate(payload, "run_id")
    node_id = _coordinate(payload, "node_id")

    error = classify(exc, node_id=node_id, attempt=attempt, hint=hint)

    chain = exception_chain(exc)
    await _report(
        getattr(self, "_ctx", None),
        ErrorReport(
            ref=error.ref,
            code=error.code,
            category=str(error.category),
            workspace_id=workspace_id,
            run_id=run_id,
            activity=activity_name,
            attempt=attempt,
            exception_class=f"{type(exc).__module__}.{type(exc).__name__}",
            message=str(exc),
            traceback=_traceback_of(exc),
            context={
                "chain": [f"{type(link).__module__}.{type(link).__name__}" for link in chain],
                "node_id": node_id,
                "hint": hint,
            },
        ),
        error,
    )

    # One line, greppable by ref (support ticket -> one lookup) and alertable
    # on `category=platform` (the operator signal). The traceback rides at
    # DEBUG so a default-level worker log stays readable.
    logger = activity.logger if activity_name is not None else _logger
    logger.warning(
        "run activity failed code=%s category=%s ref=%s workspace=%s run=%s activity=%s attempt=%s",
        error.code,
        error.category,
        error.ref,
        workspace_id,
        run_id,
        activity_name,
        attempt,
    )
    logger.debug("run activity failed ref=%s", error.ref, exc_info=exc)

    delay = _retry_after_s(chain) if error.retryable else None
    raise ApplicationError(
        error.message,
        error,
        type=error.code,
        non_retryable=not error.retryable,
        next_retry_delay=timedelta(seconds=delay) if delay is not None else None,
    ) from None  # sever the chain: no raw cause in any Temporal payload


def _retry_after_s(chain: list[BaseException]) -> float | None:
    """Crew step mode H-5b: a failure that knows when trying again could work
    (a provider's 429 `Retry-After`, or the shared limiter's wait, set by
    `tamtree_ai.providers.rate_limits`) says so as `retry_after_s`. The retry then lands
    after it, in place of the policy's own backoff, and never sooner."""
    for link in chain:
        value = getattr(link, "retry_after_s", None)
        if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
            return float(value)
    return None
