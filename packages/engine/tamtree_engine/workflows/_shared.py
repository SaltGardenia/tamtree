"""What several workflow modules share: retry and timeout policies, patch IDs,
error helpers and the error-flow start. Workflow code: it runs inside the replay.
"""

from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    ChildWorkflowError,
    is_cancelled_exception,
)

with workflow.unsafe.imports_passed_through():
    from tamtree_kernel.errors import ErrorCategory, RunError

    from tamtree_engine.activities.boundary import run_error_of
    from tamtree_engine.activities.guardrails import GuardrailActivities
    from tamtree_engine.models import (
        AsyncGuardrailInput,
        RunOutput,
    )


# What `maximum_attempts` now means.
#
# Since, a non-retryable `ApplicationError` short-circuits Temporal's
# retries whatever the policy says, and every deterministic classification is
# non-retryable. So an attempt budget is no longer "how many times to repeat
# any failure" — it is "how many times to repeat a `transient.*` one", which
# is what these numbers were always trying to express.
#
# Worth recording because the plan for this task assumed the opposite: these
# policies were said to specify "only `maximum_attempts`" and therefore to hot-
# retry. They do not. `RetryPolicy(maximum_attempts=N)` already carries
# temporalio's defaults of a 1 s initial interval and a 2.0 backoff
# coefficient, so the backoff the plan wanted to add has been there all along.
# The one thing genuinely missing was a ceiling: with no `maximum_interval`,
# raising an attempt budget later would stretch the wait without bound.
_RETRY_CEILING = timedelta(seconds=30)

#: DB/network-dominated work: retry a `transient.*` a handful of times with
#: backoff. The default for anything that mostly talks to Postgres.
_TRANSIENT_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=1),
    backoff_coefficient=2.0,
    maximum_interval=_RETRY_CEILING,
    maximum_attempts=5,
)

_HOUSEKEEPING_TIMEOUT = timedelta(seconds=30)
# Housekeeping is exactly that shape — a short transaction against the run
# tables — so it takes the transient policy unchanged.
_HOUSEKEEPING_RETRY = _TRANSIENT_RETRY
# Async guardrail tier (catalog: 300 s / 3 retries). Best-effort like
# memory extraction: verdicts land in guardrail_events after the response
# already streamed, so a judge outage never fails a finished step or run.
_ASYNC_GUARDRAIL_TIMEOUT = timedelta(seconds=300)
_ASYNC_GUARDRAIL_RETRY = RetryPolicy(maximum_attempts=3)


async def _run_async_guardrails(inp: AsyncGuardrailInput) -> None:
    """Fire the post-response guardrail tier, swallowing any failure."""
    try:
        await workflow.execute_activity_method(
            GuardrailActivities.run_async_guardrails,
            inp,
            start_to_close_timeout=_ASYNC_GUARDRAIL_TIMEOUT,
            heartbeat_timeout=timedelta(seconds=90),
            retry_policy=_ASYNC_GUARDRAIL_RETRY,
        )
    except ActivityError:
        workflow.logger.warning("async guardrail activity failed", exc_info=True)


def _error_message(error: ActivityError) -> str:
    cause = error.cause
    return str(cause.message) if isinstance(cause, ApplicationError) else str(cause or error)


def _run_error(error: BaseException) -> RunError:
    """The classified `RunError` behind a failure, rehydrated.

    The activity boundary put it in the `ApplicationError`'s details, so this
    walks the Temporal cause chain looking for it. A cause that predates the
    boundary — an in-flight run across a deploy, or a failure raised by
    workflow code itself — has none, and falls back to a sanitized
    `platform.unexpected`: the safe default, and never the raw text.
    """
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        seen.add(id(cause))
        found = run_error_of(cause)
        if found is not None:
            return found
        cause = getattr(cause, "cause", None) or cause.__cause__
    return RunError.sanitized("platform.unexpected")


def _failed_unless_cancelled(
    run_id: str, error: ActivityError | ChildWorkflowError, message: str
) -> RunOutput:
    """A failure as a `failed` RunOutput for on_error; a cancel propagates to `run`."""
    if is_cancelled_exception(error):
        raise error
    return RunOutput(run_id=run_id, status="failed", error=message)


def _budget_cancelled(child: RunOutput) -> bool:
    """A child run cancelled because the workspace budget ran out: the
    parent cancels too rather than routing it through on_error."""
    return child.status == "cancelled" and child.error == "budget_exceeded"


def _is_tenant_fault(error: RunError) -> bool:
    """Whose failure this is, and therefore whether the *workflow*
    failed or merely reported a business outcome.

    A tenant's typo and our schema drift must not look the same in Temporal's
    workflow-failure metrics — otherwise you cannot alert on either.
    """
    return error.category in (ErrorCategory.WORKFLOW, ErrorCategory.RESOURCE)


#: Crew step mode: why a member's child stopped short of a reply, when the
#: lead's run has to stop with it (`_tool_calls_resume`).
_MEMBER_STOPS = ("budget_exceeded", "cost_capped")
