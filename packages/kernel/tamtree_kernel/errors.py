"""Run-error taxonomy: the one vocabulary every layer names failures in.

A fault raised while executing a tenant's workflow is classified here into a
small closed set of `category.reason` codes. The category decides two things
that used to be decided ad hoc at each callsite:

- **retryability** — only `transient` is worth retrying; a deterministic
  config error retried three times is three identical failures, and an
  unclassified error is assumed deterministic (retrying an unknown bug is the
  failure mode this taxonomy exists to end);
- **blame** — `workflow`/`resource` are the tenant's to fix and carry full
  domain detail; `platform`/`transient` are ours and carry a sanitized
  sentence plus an `ERR-` reference that resolves to the operator-only detail
  record.

The module lives in the SDK (the bottom layer) so engine, ai and server
share one vocabulary, and it classifies driver exceptions by *module name*
rather than by importing sqlalchemy/asyncpg/httpx — the SDK stays
dependency-thin and the engine never grows a DB import.

Codes are a persisted contract: they land in `runs.error` rows, SSE payloads
and support tickets. Treat the table as append-only.
"""

from __future__ import annotations

import socket
from enum import StrEnum

from pydantic import BaseModel, Field
from tamtree_plugin_sdk.http_client import EgressPolicyError, ResponseTooLargeError

from tamtree_kernel.ids import uuid7

__all__ = [
    "CODE_CATEGORIES",
    "ErrorCategory",
    "ErrorRecord",
    "RunError",
    "TamtreeRunError",
    "category_of",
    "classify",
    "exception_chain",
    "new_error_ref",
    "sanitized_message",
    "unresolvable_agent",
]


class ErrorCategory(StrEnum):
    """Who a failure belongs to — and therefore whether retrying it can help."""

    WORKFLOW = "workflow"  # tenant-authored config is wrong
    RESOURCE = "resource"  # referenced entity missing/unpublished
    PLATFORM = "platform"  # our bug — never the tenant's fault
    TRANSIENT = "transient"  # infra hiccup — retry is meaningful


#: The closed code set. Extend **here** (append-only) and nowhere else: the
#: frontend degrades an unknown code to its category's copy, so adding one is a
#: single-file change.
CODE_CATEGORIES: dict[str, ErrorCategory] = {
    # tenant-authored definition problems
    "workflow.invalid_definition": ErrorCategory.WORKFLOW,
    "workflow.missing_agent_root": ErrorCategory.WORKFLOW,
    "workflow.invalid_expression": ErrorCategory.WORKFLOW,
    "workflow.egress_blocked": ErrorCategory.WORKFLOW,
    "workflow.response_too_large": ErrorCategory.WORKFLOW,
    # a step that ran on the tenant's behalf and failed on its own terms — the
    # node already wrote the sentence, and `workflow` is what stops it being
    # sanitized into an apology for an outage that did not happen
    "workflow.step_failed": ErrorCategory.WORKFLOW,
    # A suspended step's callback or poll did not finish before the
    # step's own `max_wait` — the author's deadline, so theirs to read
    "workflow.wait_timeout": ErrorCategory.WORKFLOW,
    # A crew run reached the cost cap its author set for one run — their
    # limit, working as intended, so never retried
    "workflow.cost_limit": ErrorCategory.WORKFLOW,
    # An agent's answer still missed the step's `output_schema` after its
    # one corrective turn — the author's shape, so theirs to read
    "workflow.output_schema_mismatch": ErrorCategory.WORKFLOW,
    # A crew's input held no message at all — the author's wiring, and
    # failed before any model call rather than answered with a guess
    "workflow.crew_no_message": ErrorCategory.WORKFLOW,
    # A crew's lead or one of its members names no agent — refused at
    # publish. Not `missing_agent_root`: that is a crew with no Agent at all
    "workflow.crew_agent_missing": ErrorCategory.WORKFLOW,
    # A crew used every turn its author allowed without answering, and its
    # lead's "When the limit is reached" says fail — their limit, never retried
    "workflow.turn_limit": ErrorCategory.WORKFLOW,
    # Nobody answered a crew's question in time, and its lead's "If nobody
    # replies" says fail (approval timeouts reject instead)
    "workflow.human_timeout": ErrorCategory.WORKFLOW,
    # A model provider refused the request itself (HTTP 400/413/422): the
    # context window, its content filter, or a param it does not take — the
    # author's prompt or settings, so theirs to read. Raised by `tamtree_ai`'s
    # `provider_failure`, never matched here: the kernel cannot see LiteLLM
    "workflow.model_request_rejected": ErrorCategory.WORKFLOW,
    # An agent repeated a tool call that kept failing the same way (or kept
    # returning the same result) after the loop guard refused it once
    # (`tamtree_ai.tools.loop_guard`) — a retry would loop again
    "workflow.tool_loop": ErrorCategory.WORKFLOW,
    # referenced entities the tenant owns but that do not resolve
    "resource.agent_unresolvable": ErrorCategory.RESOURCE,
    "resource.flow_unpublished": ErrorCategory.RESOURCE,
    "resource.missing": ErrorCategory.RESOURCE,
    # A model provider refused a profile's credential or permissions (401/403,
    # an IAM or Marketplace denial, a bad key) — the workspace's provider
    # account to fix, and the provider's own sentence says how
    "resource.model_access_denied": ErrorCategory.RESOURCE,
    # The profile names a model the provider does not offer to this account or
    # region (404, an unknown or not-enabled model id or inference profile)
    "resource.model_not_found": ErrorCategory.RESOURCE,
    # our faults
    "platform.schema_drift": ErrorCategory.PLATFORM,
    "platform.worker_misconfigured": ErrorCategory.PLATFORM,
    "platform.unexpected": ErrorCategory.PLATFORM,
    # infra hiccups worth another attempt
    "transient.database": ErrorCategory.TRANSIENT,
    "transient.llm_provider": ErrorCategory.TRANSIENT,
    "transient.network": ErrorCategory.TRANSIENT,
    # A crew segment that made no progress for its stall budget, cancelled by
    # its own watchdog (`tamtree_ai.crew.progress`) so the retry is not raced
    "transient.segment_stalled": ErrorCategory.TRANSIENT,
}

#: Default when nothing matches. Non-retryable on purpose.
UNCLASSIFIED_CODE = "platform.unexpected"

#: What a tenant is told when the fault is ours. The original exception text
#: never reaches this string for `platform`/`transient` codes — it lives in the
#: operator-only error report under the ref.
_PLATFORM_MESSAGE = (
    "An internal error occurred while running this workflow. This is not caused "
    "by your workflow configuration. Ref: {ref}."
)
_TRANSIENT_MESSAGE = (
    "This run hit a temporary infrastructure problem and could not finish. It is "
    "not caused by your workflow configuration. Re-running may succeed. Ref: {ref}."
)


def category_of(code: str) -> ErrorCategory:
    """The category a code belongs to, derived from its prefix for codes the
    table does not know (forward compatibility: a newer worker's code still
    classifies correctly on an older reader)."""
    known = CODE_CATEGORIES.get(code)
    if known is not None:
        return known
    prefix = code.split(".", 1)[0]
    try:
        return ErrorCategory(prefix)
    except ValueError:
        return ErrorCategory.PLATFORM


def new_error_ref() -> str:
    """A fresh support handle: `ERR-<uuid7 hex>`.

    Time-ordered (uuid7) so refs sort by when they happened, and no new
    dependency for a ULID that would buy nothing over it.
    """
    return f"ERR-{uuid7().hex}"


def sanitized_message(code: str, ref: str) -> str:
    """The tenant-facing sentence for a fault that is not theirs."""
    category = category_of(code)
    template = _TRANSIENT_MESSAGE if category is ErrorCategory.TRANSIENT else _PLATFORM_MESSAGE
    return template.format(ref=ref)


class ErrorRecord(BaseModel):
    """One classified defect, addressed to whoever can act on it.

    Shared by run failures (`RunError`) and publish-time validation issues —
    the editor and the run banner render the same shape, so a flow that fails
    publish and a flow that fails at 3am speak one language.
    """

    code: str  # "category.reason", e.g. "platform.schema_drift"
    category: ErrorCategory
    message: str  # audience-appropriate sentence
    node_id: str | None = None  # workflow coordinates when known — lets the
    field: str | None = None  # editor highlight the failing node/param

    def problem_details(self) -> dict[str, object]:
        """RFC 9457 Problem Details view for HTTP consumers: `code` becomes the
        `type` URN and `message` the `detail`. Publish-time validation issues
        and run failures render through the same method, which is what makes a
        422 from the publish gate and a failed run one language."""
        problem: dict[str, object] = {
            "type": f"tamtree:error:{self.code}",
            "title": self.code,
            "detail": self.message,
            "category": str(self.category),
        }
        if self.node_id is not None:
            problem["node_id"] = self.node_id
        if self.field is not None:
            problem["field"] = self.field
        return problem


class RunError(ErrorRecord):
    """An `ErrorRecord` that happened inside a run, so it has a support handle."""

    retryable: bool  # derived from category, materialized for the record
    ref: str = Field(default_factory=new_error_ref)  # resolves to error_reports
    attempt: int = 1  # the activity attempt this classification came from
    # The model profile (its name, what the Router routes by) a provider
    # refused, so the banner can link to the one place that reproduces and
    # confirms the fix: the profile's Test connection. Additive and optional,
    # like `field`; every other failure leaves it unset.
    model_profile: str | None = None

    @classmethod
    def of(
        cls,
        code: str,
        message: str,
        *,
        ref: str | None = None,
        node_id: str | None = None,
        field: str | None = None,
        attempt: int = 1,
        model_profile: str | None = None,
    ) -> RunError:
        """Build a `RunError` with category and retryability derived from the
        code — the only supported way to mint one, so the two can never
        disagree."""
        category = category_of(code)
        return cls(
            code=code,
            category=category,
            message=message,
            retryable=category is ErrorCategory.TRANSIENT,
            ref=ref or new_error_ref(),
            node_id=node_id,
            field=field,
            attempt=attempt,
            model_profile=model_profile,
        )

    @classmethod
    def sanitized(
        cls,
        code: str,
        *,
        ref: str | None = None,
        node_id: str | None = None,
        attempt: int = 1,
    ) -> RunError:
        """A platform/transient error carrying the fixed template message —
        never the original exception text."""
        handle = ref or new_error_ref()
        return cls.of(
            code,
            sanitized_message(code, handle),
            ref=handle,
            node_id=node_id,
            attempt=attempt,
        )

    def problem_details(self) -> dict[str, object]:
        """The base view plus `instance` — the `ERR-` ref, which only a fault
        that actually happened inside a run has (a publish-time issue has no
        report row to point at)."""
        return {**super().problem_details(), "instance": self.ref}


class TamtreeRunError(Exception):
    """Raised by product code that already knows its classification.

    The one exception type worth raising deliberately: `resolve_agent` raising
    `resource.agent_unresolvable` beats returning half a config and letting the
    boundary guess. The activity boundary passes `.error` straight through.
    """

    def __init__(self, error: RunError) -> None:
        super().__init__(error.message)
        self.error = error

    @classmethod
    def of(
        cls,
        code: str,
        message: str,
        *,
        node_id: str | None = None,
        field: str | None = None,
        model_profile: str | None = None,
    ) -> TamtreeRunError:
        return cls(
            RunError.of(code, message, node_id=node_id, field=field, model_profile=model_profile)
        )


#: The sentence an author reads when a flow names an agent the workspace does
#: not publish. It lives here, beside the taxonomy, because the *same* words and
#: the *same* code have to come back from two places — the publish gate that
#: refuses the flow and the run that would otherwise have died on it —
#: and two copies of a sentence is how two surfaces start disagreeing about
#: whether they are describing one problem.
_UNRESOLVABLE_AGENT = (
    "agent {agent_id!r} is not published in this workspace (deleted, or its "
    "published version withdrawn) — publish the agent, or point this at another"
)


def unresolvable_agent(agent_id: str, *, node_id: str | None = None) -> TamtreeRunError:
    """`resource.agent_unresolvable`, anchored to the node that names the agent."""
    return TamtreeRunError.of(
        "resource.agent_unresolvable",
        _UNRESOLVABLE_AGENT.format(agent_id=agent_id),
        node_id=node_id,
        field="agent_id",
    )


# -- classification ---------------------------------------------------------
#
# Driver exceptions are recognized by the *string* `module.ClassName`, never by
# importing the driver: the SDK has no sqlalchemy/asyncpg/httpx dependency and
# the engine must not grow one. The cost is that a driver renaming a
# class silently demotes it to `platform.unexpected` — which is safe (non-
# retryable, operator-visible) and pinned against the real types by a server
# test that does import them.

#: Postgres "the schema is not what the code expects" errors — the incident
#: class this taxonomy was written for. Deterministic: never retry.
_SCHEMA_DRIFT_CLASSES = frozenset(
    {
        "UndefinedColumnError",
        "UndefinedTableError",
        "UndefinedFunctionError",
        "UndefinedObjectError",
        "UndefinedParameterError",
        "InvalidColumnReferenceError",
        "DatatypeMismatchError",
    }
)

#: Connectivity/timeout failures: another attempt can genuinely succeed.
_TRANSIENT_DB_CLASSES = frozenset(
    {
        # sqlalchemy
        "OperationalError",
        "InterfaceError",
        "TimeoutError",
        "DisconnectionError",
        "DBAPIError",
        # asyncpg
        "ConnectionDoesNotExistError",
        "ConnectionFailureError",
        "CannotConnectNowError",
        "TooManyConnectionsError",
        "PostgresConnectionError",
        "QueryCanceledError",
        "AdminShutdownError",
        "CrashShutdownError",
    }
)

_DB_MODULES = ("sqlalchemy", "asyncpg", "psycopg")
_NETWORK_MODULES = ("httpx", "aiohttp", "httpcore", "urllib3", "requests")

#: httpx/aiohttp classes that mean "the far end did not answer", as opposed to
#: an answer we did not like (a 4xx is not transient).
_NETWORK_TRANSIENT_MARKERS = ("Timeout", "Connect", "Network", "Disconnect", "Proxy", "Read")

#: `SafeHttpClient`'s own refusals, matched by *class*: they are
#: the plugin contract's own types, a dependency rather than a third-party
#: driver, so the docstring's by-name rule does not apply. They were once
#: matched by module-root string, which a move of `http_client` silently broke.
#: These are the *tenant's* fault, not ours: the workflow
#: pointed at a scheme we don't speak, a host off the egress allowlist, a
#: private address, or a response past the size cap. Their messages name the
#: host, scheme or byte cap and never a URL, query string or header, so
#: `workflow` category showing the sentence verbatim leaks nothing.
_EGRESS_REFUSAL_CODES: dict[type[BaseException], str] = {
    EgressPolicyError: "workflow.egress_blocked",
    ResponseTooLargeError: "workflow.response_too_large",
}


def _module_root(exc: BaseException) -> str:
    return type(exc).__module__.split(".", 1)[0]


def exception_chain(exc: BaseException, *, limit: int = 20) -> list[BaseException]:
    """The exception and its causes, outermost first.

    Follows `__cause__` (explicit `raise … from`) and falls back to
    `__context__` (implicit re-raise) — sqlalchemy wraps driver errors through
    both. Bounded and cycle-guarded: a chain is untrusted input here.
    """
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and len(chain) < limit and id(current) not in seen:
        seen.add(id(current))
        chain.append(current)
        current = current.__cause__ or current.__context__
    return chain


def _code_for(exc: BaseException, *, hint: str | None) -> str | None:
    """The taxonomy code one link of the chain implies, or None for "no opinion"."""
    module = _module_root(exc)
    name = type(exc).__name__

    if module in _DB_MODULES:
        if name in _SCHEMA_DRIFT_CLASSES:
            return "platform.schema_drift"
        if name in _TRANSIENT_DB_CLASSES:
            return "transient.database"
        # A ProgrammingError/IntegrityError we did not foresee is our bug, and
        # replaying it cannot change the outcome.
        return "platform.unexpected"

    if module in _NETWORK_MODULES:
        if any(marker in name for marker in _NETWORK_TRANSIENT_MARKERS):
            return "transient.network"
        return "platform.unexpected"

    # Our egress guard refusing the tenant's own URL is the tenant's to fix.
    # Unclassified, these read as `platform.unexpected` — we apologise for an
    # outage that never happened, mark it non-retryable, and *sanitize away* the
    # one sentence that says which host was blocked. Note this is only reached
    # when the refusal is the innermost link: `_resolve_host` chains a real
    # `gaierror` underneath, and innermost-wins keeps an unresolvable host
    # `transient.network`, where a retry can genuinely help.
    if type(exc) in _EGRESS_REFUSAL_CODES:
        return _EGRESS_REFUSAL_CODES[type(exc)]

    # Real pydantic ValidationErrors are raised from the Rust core, so their
    # `__module__` is `pydantic_core._pydantic_core`, not `pydantic`.
    if module in ("pydantic", "pydantic_core") and name == "ValidationError":
        # Only the boundary knows *what* was being parsed; a flow snapshot
        # failing validation is the tenant's definition, anything else is ours.
        return "workflow.invalid_definition" if hint == "flow_definition" else None

    if isinstance(exc, TimeoutError):  # builtin/asyncio timeout
        return "transient.network"

    # A database or service that is simply not answering surfaces as a bare
    # socket error with no driver wrapper at all — `ConnectionRefusedError`
    # when Postgres is down, for instance. That is the textbook transient, and
    # calling it a deterministic bug would kill runs a retry would have saved.
    if isinstance(exc, ConnectionError | socket.gaierror):
        return "transient.network"

    return None


def classify(
    exc: BaseException,
    *,
    ref: str | None = None,
    node_id: str | None = None,
    field: str | None = None,
    attempt: int = 1,
    hint: str | None = None,
) -> RunError:
    """Classify an exception raised while running tenant work.

    `hint` names what the caller was doing when it raised (currently only
    `"flow_definition"`), which is the difference between a pydantic error that
    is the tenant's flow and one that is our model.

    Anything unrecognized becomes `platform.unexpected`: non-retryable,
    sanitized, and loud in the operator's log — the safe default, because
    retrying an unknown deterministic bug is the failure mode this exists to
    end.
    """
    handle = ref or new_error_ref()
    chain = exception_chain(exc)

    # A deliberate classification anywhere in the chain wins outright: the code
    # that raised it knew more than any string match can.
    for link in chain:
        if isinstance(link, TamtreeRunError):
            deliberate = link.error.model_copy(
                update={
                    "ref": link.error.ref or handle,
                    "attempt": attempt,
                    "node_id": link.error.node_id or node_id,
                    "field": link.error.field or field,
                }
            )
            if deliberate.category in (ErrorCategory.PLATFORM, ErrorCategory.TRANSIENT):
                # The raiser knew the code but wrote the message for us, not for
                # the tenant ("worker booted without a flow provider"). Keep the
                # code, swap the sentence — the original survives in the report.
                return deliberate.model_copy(
                    update={"message": sanitized_message(deliberate.code, deliberate.ref)}
                )
            return deliberate

    # Innermost first: the driver's own error is more specific than the wrapper
    # sqlalchemy raised around it.
    code = UNCLASSIFIED_CODE
    for link in reversed(chain):
        matched = _code_for(link, hint=hint)
        if matched is not None:
            code = matched
            break

    category = category_of(code)
    if category in (ErrorCategory.PLATFORM, ErrorCategory.TRANSIENT):
        # The original text never reaches the tenant — it goes to the
        # error report under this ref.
        return RunError.sanitized(code, ref=handle, node_id=node_id, attempt=attempt)
    return RunError.of(code, str(exc), ref=handle, node_id=node_id, field=field, attempt=attempt)
