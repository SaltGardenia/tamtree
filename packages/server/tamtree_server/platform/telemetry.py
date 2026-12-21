"""Observability: OpenTelemetry traces + Prometheus metrics.

**Off by default (no phone-home).** Prometheus counters/histograms are
always live (they cost nothing until scraped), but no span *leaves the box*
until the operator names an exporter via env (`OTEL_TRACES_EXPORTER=console|otlp`
plus the standard `OTEL_EXPORTER_OTLP_ENDPOINT`). With no exporter configured
`_TRACER` stays `None` and every span call is a no-op.

**Replay-safe.** Emission is driven from `PostgresRunStore.transition_run`
(terminal) and `record_step`, plus the persistent event sink's flush for
`llm_call` spans — all of which only ever run inside a Temporal *activity* or an
HTTP handler, never a workflow body, so recorded histories replay unchanged
(a hard constraint).

**"A run is a trace, steps are spans."** A run executes across many activities
and worker processes, so there is no live parent span to propagate. Instead
every span id is a pure function of the run coordinates, and each span names
its parent by computing that same id:

    run (sha256(run_id)[16:24])
     └── step (sha256("{run_id}:{node_id}")[:8])
          └── gen_ai.chat (sha256("{run_id}:{node_id}:{seq}")[:8])

This replaced the earlier shape — where steps were *siblings* of the run span under
a synthetic extra root — with real nesting. Emission order across processes
still does not matter: the backend assembles the tree from ids, so a step span
exported before its run span reads correctly once both arrive.

The one rule the id scheme cannot express is *absence*: a crew segment is an
agent loop, not a graph node, so it records no `StepRecord` and its step span is
never emitted. Its model calls therefore hang off the **run** span directly
(`_llm_parent_span_id`) — computing the usual step id there would name a parent
that never arrives, which a collector reads as a broken trace.

Minting a span with a chosen id needs an `IdGenerator`, which OTel consults at
`start_span` time. `_ForcedIdGenerator` reads a `ContextVar` set immediately
around that call, so concurrent emitters on one worker cannot take each other's
id (a plain attribute would race under the batch processor).
"""

from __future__ import annotations

import hashlib
import logging
import os
import time
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlparse

from prometheus_client import Counter, Histogram
from tamtree_kernel.events import CREW_STEP_ID

if TYPE_CHECKING:
    from tamtree_engine import StepRecord
    from tamtree_kernel.guardrails import GuardrailEventRecord

logger = logging.getLogger("tamtree.telemetry")

# -- Prometheus metrics (always registered; the default registry backs /metrics) --

_RUNS = Counter("tamtree_runs_total", "Runs that reached a terminal status.", ["status"])
_RUN_DURATION = Histogram(
    "tamtree_run_duration_seconds",
    "Wall-clock duration of a completed run.",
    buckets=(0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600, 1800),
)
_STEPS = Counter(
    "tamtree_steps_total",
    "Run steps recorded, by node type and terminal status.",
    ["node_type", "status"],
)
_TOKENS = Counter("tamtree_tokens_total", "LLM tokens consumed.", ["direction"])
_COST = Counter("tamtree_cost_usd_total", "Model + tool cost in USD.")

# Code-node package cache. `result` is hit (served warm), miss
# (built on this call), or failed (build errored). The hit rate is
# hit/(hit+miss); the histogram times only the builds (a hit is ~free).
_PKG_CACHE = Counter(
    "tamtree_code_package_cache_total",
    "Code-node package cache lookups, by outcome.",
    ["language", "result"],
)
_PKG_BUILD_DURATION = Histogram(
    "tamtree_code_package_build_seconds",
    "Wall-clock duration of a Code-node package cache build (install).",
    ["language"],
    buckets=(0.5, 1, 2, 5, 10, 20, 30, 45, 60),
)

# The trust layer's operator-facing signal. `guardrail_events`
# feeds the Trust page, but a page nobody is watching is not an alerting story —
# these are what an operator can page on. Label cardinality is bounded: `action`
# is the closed applied-action vocabulary (7 values), `tier` is 2, and
# `detector` is the set of *installed* detector plugins, which an operator
# chooses.
_GUARDRAIL_EVENTS = Counter(
    "tamtree_guardrail_events_total",
    "Guardrail decisions recorded, by detector, applied action and tier.",
    ["detector", "action", "tier"],
)
# A detector that crashes and is not fail-closed lets the text through with a
# warning event — the failure mode that is invisible in the product but changes
# what the platform is actually enforcing. Fail-*closed* errors need no counter
# of their own: they arrive above as `action="block"`.
_GUARDRAIL_FAIL_OPEN = Counter(
    "tamtree_guardrail_fail_open_total",
    "Guardrail detectors that errored and let the text through (fail-open).",
    ["detector"],
)

# A failure the code swallows on purpose (a cost
# row, an audit row, a rate limit that fails open) used to leave only a log
# line, so a trace sink dropping rows for a week or a limiter off since a Redis
# failover told nobody. Each such site increments this; one alert watches its
# rate. `site` is one of `SOFT_FAILURE_SITES`, a closed set, so the label stays
# bounded.
_SOFT_FAILURES = Counter(
    "tamtree_soft_failures_total",
    "Failures swallowed on purpose (fail-soft or fail-open), by site.",
    ["site"],
)
SOFT_FAILURE_SITES: frozenset[str] = frozenset(
    {
        "audit.sink",  # an audit entry was dropped
        "audit.run_store",  # a run lifecycle audit row was not written
        "audit.sweep",
        "limits.login_throttle",  # login throttle fell back to this process
        "limits.claim_once",  # an idempotency claim admitted without Redis
        "limits.rate_limit",  # a rate limit failed open
        "money.usage_ledger",  # a cost row was not written
        "money.host_ledger",
        "money.embedding_spend",
        "money.rerank_spend",
        "money.query_transform_spend",
        # A run was admitted but its workflow did not start. Re-raised, not
        # swallowed; counted because the row waits for the stranded-run sweep.
        "runs.start_failed",
    }
)


def record_soft_failure(site: str) -> None:
    """Count one swallowed failure at `site`. The caller still logs."""
    if site not in SOFT_FAILURE_SITES:
        raise ValueError(f"unknown soft-failure site {site!r}; add it to SOFT_FAILURE_SITES")
    _SOFT_FAILURES.labels(site=site).inc()


_TERMINAL_STEP = frozenset({"succeeded", "failed", "skipped"})

# Names blocked outcomes alongside failures as span-status `ERROR`:
# something the platform refused to let through is what an operator wants a
# trace view to surface. Nothing else in the applied-action vocabulary
# qualifies — `redact` and `flag` are the check doing its job while the run
# carried on, and `regenerate`/`escalate_to_human` are remediations rather than
# refusals. Painting those red is the mistake avoided for `cancelled`.
_BLOCKING_ACTIONS = frozenset({"block"})

# -- OpenTelemetry tracer (lazily configured; None ⇒ tracing is a no-op) --

_TRACER: Any = None
_CONFIGURED = False
_RECORDER: ExportRecorder | None = None
#: The process's provider, kept so a workspace router's processors can be added
#: after the application extension boots. `None` until one is built.
_PROVIDER: Any = None
#: What a provider built later is labelled with; set by `configure_telemetry`.
_RESOURCE: dict[str, str] = {}
#: The `WorkspaceSpanRouter` whose processors were installed, or `None`.
_WORKSPACE_ROUTER: Any = None

# Set immediately around a `start_span` call so `_ForcedIdGenerator` mints the
# id we computed rather than a random one. A ContextVar, not an attribute:
# several emitters share one process and must not take each other's id.
_forced_span_id: ContextVar[int | None] = ContextVar("tamtree_forced_span_id", default=None)
_forced_trace_id: ContextVar[int | None] = ContextVar("tamtree_forced_trace_id", default=None)

# Prometheus: trace-export health, surfaced on /metrics and's status.
_TRACE_EXPORTS = Counter(
    "tamtree_trace_export_total",
    "Span-export batches, by outcome.",
    ["outcome"],
)


class ExportRecorder:
    """What the exporter last did, for the Settings → Observability page.

    Process-local and deliberately so — it answers "is *this* process reaching
    the collector?", which is the question an operator debugging a silent
    pipeline actually has. Nothing here is persisted or aggregated across
    processes."""

    def __init__(self, exporter: Any, *, kind: str, endpoint: str) -> None:
        self.exporter = exporter
        self.kind = kind
        self.endpoint = endpoint
        self.last_export_at: float | None = None
        self.last_ok: bool | None = None
        self.last_error: str | None = None
        self.spans_exported = 0

    def export(self, spans: Any) -> Any:
        """`SpanExporter.export`, wrapped. An exporter that raises is recorded
        and swallowed: a failing collector must never propagate into the run
        that produced the span."""
        self.last_export_at = time.time()
        try:
            result = self.exporter.export(spans)
        except Exception as error:  # pragma: no cover - defensive
            self.last_ok = False
            self.last_error = str(error)[:500]
            _TRACE_EXPORTS.labels(outcome="error").inc()
            from opentelemetry.sdk.trace.export import SpanExportResult

            return SpanExportResult.FAILURE
        from opentelemetry.sdk.trace.export import SpanExportResult

        self.last_ok = result is SpanExportResult.SUCCESS
        if self.last_ok:
            self.last_error = None
            self.spans_exported += len(list(spans))
        _TRACE_EXPORTS.labels(outcome="ok" if self.last_ok else "error").inc()
        return result

    def shutdown(self) -> None:
        self.exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        flush = getattr(self.exporter, "force_flush", None)
        return bool(flush(timeout_millis)) if flush is not None else True


def _build_exporter(kind: str, settings: Any, registry: Any) -> tuple[Any, str]:
    """Resolve `OTEL_TRACES_EXPORTER` to an exporter plus its endpoint host.

    Core ships `console` and `otlp` in-tree; anything else is looked up in the
    `tamtree.telemetry_exporters` registry. An unknown name raises, and
    the caller turns that into "tracing disabled" rather than a failed boot.
    """
    if kind == "console":
        from opentelemetry.sdk.trace.export import ConsoleSpanExporter

        return ConsoleSpanExporter(), ""
    if kind == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        # The OTel SDK reads OTEL_EXPORTER_OTLP_HEADERS from the environment
        # itself, so auth headers reach the exporter without Tamtree ever
        # handling — or logging — the credential.
        endpoint = _otlp_traces_endpoint(getattr(settings, "otel_exporter_otlp_endpoint", ""))
        exporter = OTLPSpanExporter(endpoint=endpoint) if endpoint else OTLPSpanExporter()
        return exporter, _endpoint_host(endpoint or getattr(exporter, "_endpoint", "") or "")
    plugins = registry.telemetry_exporters() if registry is not None else {}
    plugin = plugins.get(kind)
    if plugin is None:
        raise LookupError(f"no telemetry exporter named {kind!r}")
    return plugin.build(dict(os.environ)), ""


def _otlp_traces_endpoint(base: str) -> str:
    """Resolve the URL the OTLP/HTTP span exporter should POST to.

    `OTEL_EXPORTER_OTLP_ENDPOINT` is a **base** endpoint by the OTLP spec: the
    per-signal path (`/v1/traces`) is appended to it. The SDK only applies that
    rule when it reads the env var itself — passing `endpoint=` overrides the
    whole URL, path included. So a plain `http://collector:4318` would POST to
    the collector root and 404 every batch. Two rules, both the SDK's own:

    * `OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is signal-specific — verbatim, and it
      outranks the base endpoint.
    * a base endpoint gets `/v1/traces` appended, unless it already names a path.

    The second rule is a *guess*, and only safe here: an operator's env var may
    be either form and nothing else knows which. The presets declare the
    form instead, so the enterprise edition's `resolve_endpoint` deliberately does
    not share this rule — see the deviation note there.
    """
    signal = os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "").strip()
    if signal:
        return signal
    base = (base or "").strip()
    if not base:
        return ""
    path = urlparse(base if "//" in base else f"//{base}").path.strip("/")
    return base if path else f"{base.rstrip('/')}/v1/traces"


def endpoint_host(endpoint: str) -> str:
    """Host (and port) only — never the full URL, and never the headers. Both
    routinely embed credentials, and this value is shown in the UI.

    Public since: a workspace connector's endpoint is shown under the
    same rule, and one redaction is worth more than two."""
    if not endpoint:
        return ""
    parsed = urlparse(endpoint if "//" in endpoint else f"//{endpoint}")
    return parsed.netloc or ""


#: The w1 name, kept so existing call sites and their tests keep pinning the
#: same function rather than a copy of it.
_endpoint_host = endpoint_host


# -- content split ----------------------------------------------------
# The operator's half of the per-consumer content split, and the span filter
# every consumer uses. Here rather than in the edition's connector module: the
# operator's pipeline needs them in every edition.

#: Span attributes that carry user text. Everything else on a Tamtree span is
#: metadata — ids, timings, token counts, verdicts — and rides to every
#: destination. Kept beside the emitters that set them (`telemetry.py`).
CONTENT_ATTRIBUTES = frozenset(
    {
        "gen_ai.prompt",
        "gen_ai.completion",
        "tamtree.tool.result_summary",
    }
)


class FilteredSpan:
    """A read-only view of a span with its content attributes removed.

    A proxy rather than a copy: `ReadableSpan` is the SDK's own type and
    rebuilding one would mean tracking every field it grows. Delegation keeps
    this correct as the SDK moves, and the two things we override are the two
    that can carry user text — the attributes, and the status *description*
    (an error string routinely quotes the input that caused it, which is why
    w1 gated it on the content flag in the first place).
    """

    __slots__ = ("_attributes", "_span")

    def __init__(self, span: Any) -> None:
        self._span = span
        attributes = dict(getattr(span, "attributes", None) or {})
        self._attributes = {
            key: value for key, value in attributes.items() if key not in CONTENT_ATTRIBUTES
        }

    def __getattr__(self, name: str) -> Any:
        return getattr(self._span, name)

    @property
    def attributes(self) -> dict[str, Any]:
        return self._attributes

    @property
    def status(self) -> Any:
        status = self._span.status
        description = getattr(status, "description", None)
        if not description:
            return status
        from opentelemetry.trace import Status

        return Status(status_code=status.status_code)


def filter_content(span: Any, *, allow_content: bool) -> Any:
    if allow_content:
        return span
    return FilteredSpan(span)


class OperatorContentFilter:
    """The operator's half of the content split.

    w1 decided at emission time; with fan-out the span carries the text
    in-process, so this restores the operator's exact wire behaviour — nothing
    reaches the operator's collector unless `TAMTREE_OTEL_CONTENT` is set.
    """

    def __init__(self, exporter: Any) -> None:
        self._exporter = exporter

    def export(self, spans: Any) -> Any:
        if otel_content_enabled():
            return self._exporter.export(spans)
        return self._exporter.export([FilteredSpan(span) for span in spans])

    def shutdown(self) -> None:
        self._exporter.shutdown()

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        flush = getattr(self._exporter, "force_flush", None)
        return bool(flush(timeout_millis)) if flush is not None else True


def configure_telemetry(settings: Any, *, component: str, registry: Any = None) -> None:
    """Wire the operator's OTel pipeline once per process, at API/worker boot.

    Builds a provider only when the operator named an exporter
    (`OTEL_TRACES_EXPORTER`). A workspace's own destinations are added
    later, by `install_workspace_span_router`, once the application extension
    has booted and could have registered a router: the extension boots
    after this runs, so asking for its router here would ask too early.

    Neither ⇒ `_TRACER` stays `None` and every span call is a no-op, exactly as
    before. Never raises: a broken telemetry config must not stop a boot.
    """
    global _TRACER, _CONFIGURED, _RECORDER, _PROVIDER
    if _CONFIGURED:
        return
    _CONFIGURED = True
    _RESOURCE.update(
        {
            "service.name": getattr(settings, "otel_service_name", "tamtree"),
            "tamtree.component": component,
        }
    )
    kind = (getattr(settings, "otel_traces_exporter", "") or "").strip().lower()
    if kind in ("", "none"):
        return  # The operator named no destination ⇒ traces stay local no-ops
    try:
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = _new_provider()
        exporter, exporter_host = _build_exporter(kind, settings, registry)
        # The content filter sits *under* the recorder so what the recorder
        # counts is what was sent. It restores w1's exact wire behaviour now
        # that content is stripped per consumer rather than at emission.
        _RECORDER = ExportRecorder(
            OperatorContentFilter(exporter), kind=kind, endpoint=exporter_host
        )
        provider.add_span_processor(BatchSpanProcessor(cast(Any, _RECORDER)))
        _activate(provider)
        logger.info("otel traces enabled (exporter=%s, component=%s)", kind, component)
    except Exception:  # pragma: no cover - defensive: telemetry is never fatal
        logger.exception("otel setup failed; traces disabled")
        _TRACER = None
        _RECORDER = None
        _PROVIDER = None


def install_workspace_span_router(router: Any) -> None:
    """Add a `WorkspaceSpanRouter`'s processors beside the operator's.

    Called once per process after the application extension has booted. A
    router with no processors (the community default) changes nothing: no
    provider is built, and `content_wanted` keeps answering from the operator's
    switch alone. Otherwise a provider is built if the operator did not ask for
    one, because a workspace destination needs spans even with no collector of
    the operator's own. Alongside, never instead of: nothing a workspace
    configures can change what the operator's collector receives.
    Never raises.
    """
    global _WORKSPACE_ROUTER, _TRACER, _PROVIDER
    if router is None or _WORKSPACE_ROUTER is not None:
        return
    try:
        processors = list(router.span_processors())
        if not processors:
            return
        provider = _PROVIDER
        if provider is None:
            provider = _new_provider()
            _activate(provider)
        for processor in processors:
            provider.add_span_processor(processor)
        _WORKSPACE_ROUTER = router
        logger.info(
            "otel workspace span routing enabled (processors=%d, component=%s)",
            len(processors),
            _RESOURCE.get("tamtree.component", ""),
        )
    except Exception:  # pragma: no cover - defensive: telemetry is never fatal
        logger.exception("workspace span routing setup failed; workspace export disabled")
        _WORKSPACE_ROUTER = None


def _new_provider() -> Any:
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    # Structurally typed, not subclassed: this module imports opentelemetry
    # lazily on purpose, so `_ForcedIdGenerator` and `ExportRecorder` cannot
    # inherit from SDK base classes at definition time. Both implement the
    # full interface OTel calls.
    resource = Resource.create(dict(_RESOURCE) or {"service.name": "tamtree"})
    return TracerProvider(resource=resource, id_generator=cast(Any, _ForcedIdGenerator()))


def _activate(provider: Any) -> None:
    global _TRACER, _PROVIDER
    from opentelemetry import trace

    trace.set_tracer_provider(provider)
    _PROVIDER = provider
    _TRACER = trace.get_tracer("tamtree.runs")


def export_status() -> dict[str, Any]:
    """What this process's export pipeline is doing. Endpoint host only."""
    if _RECORDER is None:
        return {
            "exporter": "",
            "endpoint_host": "",
            "last_export_at": None,
            "last_ok": None,
            "last_error": None,
            "spans_exported": 0,
        }
    return {
        "exporter": _RECORDER.kind,
        "endpoint_host": _RECORDER.endpoint,
        "last_export_at": _RECORDER.last_export_at,
        "last_ok": _RECORDER.last_ok,
        "last_error": _RECORDER.last_error,
        "spans_exported": _RECORDER.spans_exported,
    }


def _run_trace_ids(run_id: str) -> tuple[int, int]:
    """Deterministic (trace_id, run-span id) for a run — so spans recorded from
    different activities/workers group into one trace without a live parent to
    propagate. Non-zero by OTel's validity rule."""
    digest = hashlib.sha256(run_id.encode()).digest()
    trace_id = int.from_bytes(digest[:16], "big") or 1
    run_span_id = int.from_bytes(digest[16:24], "big") or 1
    return trace_id, run_span_id


def _step_span_id(run_id: str, node_id: str) -> int:
    """The step span's id, computed the same way by whoever needs it — the step
    emitting itself, and later an `llm_call` naming it as parent."""
    digest = hashlib.sha256(f"{run_id}:{node_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") or 1


def _llm_parent_span_id(run_id: str, step_id: str) -> int:
    """The span a model call hangs off.

    Its step, when that step is a graph node that emits a span of its own —
    otherwise the run span. A crew segment (`CREW_STEP_ID`) records no
    `StepRecord`, so naming a step id for it would point at a span that is never
    emitted; the same goes for a call that arrives with no step at all.
    """
    if not step_id or step_id == CREW_STEP_ID:
        return _run_trace_ids(run_id)[1]
    return _step_span_id(run_id, step_id)


def _child_span_id(run_id: str, node_id: str, seq: int) -> int:
    """An in-step child (one model call). `seq` is the trace event's per-run
    sequence, so a retried export reproduces the same id."""
    digest = hashlib.sha256(f"{run_id}:{node_id}:{seq}".encode()).digest()
    return int.from_bytes(digest[:8], "big") or 1


def _tool_span_id(run_id: str, step_id: str, seq: int) -> int:
    """A tool call's span id, keyed on the `act` event's per-run sequence — the
    one coordinate that is stable across a re-export and unique per call, even
    when a model asks for the same tool twice in one iteration."""
    digest = hashlib.sha256(f"{run_id}:{step_id}:tool:{seq}".encode()).digest()
    return int.from_bytes(digest[:8], "big") or 1


def _guardrail_span_id(run_id: str, step_id: str, event_id: str) -> int:
    """A guardrail verdict's span id — the same scheme with a `guardrail`
    namespace, so a verdict and a model call in one step can never collide.

    Keyed on the `guardrail_events` row id, because a decision's *shape* is not
    an identity: one detector firing twice in a step produces two decisions with
    identical `(detector, direction, tier, action)`, and two spans sharing an id
    are one span to any backend.
    """
    digest = hashlib.sha256(f"{run_id}:{step_id}:guardrail:{event_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") or 1


class _ForcedIdGenerator:
    """`IdGenerator` that hands back the id the caller just computed.

    OTel calls this at `start_span`; `_emit_span` sets the ContextVars around
    exactly that call and clears them after, so any span minted outside this
    seam still gets random ids.
    """

    def is_trace_id_random(self) -> bool:
        """The SDK calls this when it mints a *root* span, to decide whether the
        W3C `random` trace-flag may be set. Our trace ids are sha256 of the run
        id — well distributed, but a pure function of the run rather than
        random, so the honest answer is False. It costs only that flag;
        probability samplers fall back to their non-random path."""
        return False

    def generate_span_id(self) -> int:
        forced = _forced_span_id.get()
        if forced is not None:
            return forced
        return int.from_bytes(os.urandom(8), "big") or 1

    def generate_trace_id(self) -> int:
        forced = _forced_trace_id.get()
        if forced is not None:
            return forced
        return int.from_bytes(os.urandom(16), "big") or 1


def _emit_span(
    run_id: str,
    name: str,
    attributes: dict[str, Any],
    start_ns: int,
    end_ns: int,
    *,
    span_id: int,
    parent_span_id: int | None,
    error: str | None = None,
) -> None:
    """One span with a chosen id, parented by id rather than by a live context.

    `parent_span_id=None` makes this the trace root (the run span). Everything
    else names its parent through a `NonRecordingSpan`, which is how a span can
    hang off a parent this process never saw.

    `error` **not None** marks the span `StatusCode.ERROR` — the signal
    every external platform keys its error UX and alerting on, and which v1
    never set, leaving a failed run indistinguishable from a clean one. Pass
    `""` for "this failed and no text is available"; the text itself becomes the
    status *description* only under `otel_content_enabled()`, because error
    strings routinely quote the input that broke (same logic as prompts).
    """
    if _TRACER is None:
        return
    from opentelemetry.trace import (
        NonRecordingSpan,
        SpanContext,
        Status,
        StatusCode,
        TraceFlags,
        set_span_in_context,
    )

    trace_id, _run_span_id = _run_trace_ids(run_id)
    ctx = None
    if parent_span_id is not None:
        parent = SpanContext(
            trace_id=trace_id,
            span_id=parent_span_id,
            is_remote=True,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )
        ctx = set_span_in_context(NonRecordingSpan(parent))
    span_token = _forced_span_id.set(span_id)
    trace_token = _forced_trace_id.set(trace_id)
    try:
        span = _TRACER.start_span(name, context=ctx, start_time=start_ns, attributes=attributes)
        if error is not None:
            workspace_id = str((attributes or {}).get("tamtree.workspace_id", ""))
            description = error[:500] if (error and content_wanted(workspace_id)) else None
            span.set_status(Status(StatusCode.ERROR, description))
        span.end(end_time=end_ns)
    finally:
        _forced_span_id.reset(span_token)
        _forced_trace_id.reset(trace_token)


def run_trace_id_hex(run_id: str) -> str:
    """The run's trace id as a vendor writes it: 32 lowercase hex digits.

    The trace link needs this on the wire so a deep link can be built without the
    browser re-deriving it. It is deliberately a formatting of `_run_trace_ids`
    rather than a second implementation of the hash — two of those would drift,
    and a drifted trace id points at a page that does not exist.
    """
    trace_id, _ = _run_trace_ids(run_id)
    return f"{trace_id:032x}"


def _error_text(error: dict[str, str] | None) -> str:
    """The `{"code", "message"}` error dict as one line for a span's status
    description. Always safe to call: the caller decides *whether* a span is an
    error, and `_emit_span` decides whether this text may leave the box."""
    if not error:
        return ""
    code = error.get("code", "")
    message = error.get("message", "")
    return f"{code}: {message}" if code and message else (code or message)


# -- emission seams (called from PostgresRunStore; all fail-soft) --


def record_step_finished(record: StepRecord) -> None:
    """One run step reached a terminal status: count it and, if tracing is on,
    emit a gen_ai span carrying the model/token/cost detail."""
    if record.status not in _TERMINAL_STEP:
        return
    try:
        _STEPS.labels(node_type=record.node_type, status=record.status).inc()
        if _TRACER is not None:
            end_ns = time.time_ns()
            start_ns = end_ns - (record.duration_ms or 0) * 1_000_000
            attrs: dict[str, Any] = {
                "tamtree.run_id": record.run_id,
                "tamtree.workspace_id": record.workspace_id,
                "tamtree.node_id": record.node_id,
                "tamtree.node_type": record.node_type,
                "tamtree.step_index": record.step_index,
                "tamtree.status": record.status,
                # `cost_usd` is nullable — an unpriced step has no number.
                # The span reports 0 rather than dropping the attribute so the
                # shape stays stable; `tamtree.cost_source` carries the caveat.
                "tamtree.cost_usd": float(record.cost_usd or 0),
                "tamtree.cost_source": record.cost_source or "",
                "gen_ai.usage.input_tokens": record.tokens_in,
                "gen_ai.usage.output_tokens": record.tokens_out,
            }
            if record.provider:
                attrs["gen_ai.system"] = record.provider
            if record.model:
                attrs["gen_ai.request.model"] = record.model
            _, run_span_id = _run_trace_ids(record.run_id)
            _emit_span(
                record.run_id,
                record.node_type,
                attrs,
                start_ns,
                end_ns,
                span_id=_step_span_id(record.run_id, record.node_id),
                parent_span_id=run_span_id,
                error=_error_text(record.error) if record.status == "failed" else None,
            )
    except Exception:  # pragma: no cover - defensive
        logger.debug("step telemetry failed", exc_info=True)


def record_llm_call(
    *,
    run_id: str,
    workspace_id: str,
    step_id: str,
    seq: int,
    model: str,
    provider: str,
    tokens_in: int,
    tokens_out: int,
    cost_usd: float,
    duration_ms: int,
    messages: list[dict[str, Any]] | None = None,
    completion: Any | None = None,
) -> None:
    """One model call as a `gen_ai.chat` span nested under its step.

    Called from the persistent event sink's flush — activity-side and
    replay-safe — because `llm_call` data reaches the server on the event
    stream, not through `PostgresRunStore`.

    **Prompt content is a second, separate opt-in.** Storing prompts
    keeps them on the box; putting them on an exported span sends them to
    whoever the operator pointed the exporter at. Token counts, costs and
    timings always export; the words only when `TAMTREE_OTEL_CONTENT=1` is
    *also* set. Saying yes once must not mean yes twice.
    """
    if _TRACER is None:
        return
    try:
        end_ns = time.time_ns()
        start_ns = end_ns - duration_ms * 1_000_000
        attrs: dict[str, Any] = {
            "tamtree.run_id": run_id,
            "tamtree.workspace_id": workspace_id,
            "tamtree.step_id": step_id,
            "tamtree.cost_usd": cost_usd,
            "gen_ai.operation.name": "chat",
            "gen_ai.usage.input_tokens": tokens_in,
            "gen_ai.usage.output_tokens": tokens_out,
        }
        if provider:
            attrs["gen_ai.system"] = provider
        if model:
            attrs["gen_ai.request.model"] = model
        if content_wanted(workspace_id):
            if messages is not None:
                attrs["gen_ai.prompt"] = _json_attr(messages)
            if completion is not None:
                # A stored completion is the provider's message object, not a
                # string; span attributes take primitives only.
                attrs["gen_ai.completion"] = (
                    completion if isinstance(completion, str) else _json_attr(completion)
                )
        _emit_span(
            run_id,
            "gen_ai.chat",
            attrs,
            start_ns,
            end_ns,
            span_id=_child_span_id(run_id, step_id, seq),
            parent_span_id=_llm_parent_span_id(run_id, step_id),
        )
    except Exception:  # pragma: no cover - defensive
        logger.debug("llm call telemetry failed", exc_info=True)


def record_tool_call(
    *,
    run_id: str,
    workspace_id: str,
    step_id: str,
    seq: int,
    tool_name: str,
    act_type: str,
    start_ns: int,
    end_ns: int,
    member: str | None = None,
    observed: bool = True,
    summary: str | None = None,
) -> None:
    """One tool call as a gen_ai `execute_tool` span.

    Tool calls were in the persisted agent trace but nowhere on the wire, so an
    exported trace showed the model calls of an agent loop and nothing about
    what the agent actually *did* — usually the slow part.

    Called from the event sink's flush, which pairs the `act` that started the
    call with the `observe` that ended it (activity-side, replay-safe).
    `observed=False` marks an act with no observe — a run that died mid-tool.
    That span is worth exporting: "the last thing this run did was call X and
    never come back" is the whole diagnosis, and dropping it hides exactly the
    failure the operator is chasing.

    The result summary is tool *output* and exports only under
    `otel_content_enabled()` — a tool that reads a record returns that record.
    The tool's name is metadata and always exports.
    """
    if _TRACER is None:
        return
    try:
        attrs: dict[str, Any] = {
            "tamtree.run_id": run_id,
            "tamtree.workspace_id": workspace_id,
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": tool_name,
            "gen_ai.tool.type": act_type,
        }
        if step_id:
            attrs["tamtree.step_id"] = step_id
        if member:
            attrs["tamtree.crew.member"] = member
        if not observed:
            attrs["tamtree.tool.observed"] = False
        if summary and content_wanted(workspace_id):
            attrs["tamtree.tool.result_summary"] = summary[:500]
        _emit_span(
            run_id,
            f"execute_tool {tool_name}",
            attrs,
            start_ns,
            end_ns,
            span_id=_tool_span_id(run_id, step_id, seq),
            parent_span_id=_llm_parent_span_id(run_id, step_id),
        )
    except Exception:  # pragma: no cover - defensive
        logger.debug("tool call telemetry failed", exc_info=True)


def record_guardrail_event(record: GuardrailEventRecord, *, event_id: str | None = None) -> None:
    """One guardrail decision, counted and traced.

    Called from `PgGuardrailGateway.record_event` after the INSERT commits, so
    both planes describe decisions that are actually in the log. `event_id` is
    that row's id — the span identity (see `_guardrail_span_id`). Fail-soft and
    Prometheus-free on the gateway side: a metrics problem must never fail a
    guardrail write, and the trust plane must never depend on telemetry being
    configured.

    The two planes fail independently, deliberately: a tracer problem must not
    silently stop the counter an operator alerts on, and vice versa.

    The record's `detail` may quote the matched text and never leaves
    this module — only the decision's shape becomes a label or an attribute.
    """
    try:
        _GUARDRAIL_EVENTS.labels(
            detector=record.detector, action=record.action, tier=record.tier
        ).inc()
        if record.detector_error and record.action != "block":
            _GUARDRAIL_FAIL_OPEN.labels(detector=record.detector).inc()
    except Exception:  # pragma: no cover - defensive
        logger.debug("guardrail telemetry failed", exc_info=True)
    _emit_guardrail_span(record, event_id)


def _emit_guardrail_span(record: GuardrailEventRecord, event_id: str | None) -> None:
    """One verdict as a `guardrail.{detector}` span in its run's trace.

    **A child span, for both tiers** — wrote inline verdicts as span
    *events* on the step span, which turns out to be impossible: `record_step`
    ends that span before the verdict is recorded, and a span cannot gain an
    event after it ends. Async-tier verdicts have it worse, arriving from a
    different activity after the whole run span shipped. The deterministic-id
    scheme is what makes the late child honest anyway: the backend assembles the
    trace from ids, so a span exported minutes after its parent still lands in
    the right place.

    A verdict outside a run is counted but not traced: a trace *is* a run here,
    and minting a trace id for a decision with no run would scatter orphan
    single-span traces through the operator's backend.
    """
    if _TRACER is None or not record.run_id:
        return
    try:
        step_id = record.step_id or ""
        # A point in time, not an interval: the record carries the decision, not
        # how long the detector took (that is the runner's timeout budget, and
        # nothing persists it today).
        now_ns = time.time_ns()
        attrs: dict[str, Any] = {
            "tamtree.run_id": record.run_id,
            "tamtree.workspace_id": record.workspace_id,
            "tamtree.guardrail.detector": record.detector,
            "tamtree.guardrail.action": record.action,
            "tamtree.guardrail.tier": record.tier,
            "tamtree.guardrail.direction": record.direction,
            "tamtree.guardrail.confidence": record.confidence,
            "tamtree.guardrail.detector_error": record.detector_error,
        }
        if step_id:
            attrs["tamtree.step_id"] = step_id
        # The same attribute names the run span carries, so one
        # key groups a flow's verdicts and its runs. `flow_version` guards on
        # `is not None` — 0 is a real version, not a missing one.
        if record.flow_id:
            attrs["tamtree.flow_id"] = record.flow_id
        if record.flow_version is not None:
            attrs["tamtree.flow_version"] = record.flow_version
        _emit_span(
            record.run_id,
            f"guardrail.{record.detector}",
            attrs,
            now_ns,
            now_ns,
            # No row id in hand means no stable identity to compute one from;
            # a random id duplicates a re-export, where a derived one would
            # collide with a sibling verdict — and a merged span is the worse
            # failure. The gateway always passes the id.
            span_id=(
                _guardrail_span_id(record.run_id, step_id, event_id)
                if event_id
                else int.from_bytes(os.urandom(8), "big") or 1
            ),
            parent_span_id=_llm_parent_span_id(record.run_id, step_id),
            # `""`, never the detail: the status marks the block, and the
            # description would be the matched text.
            error="" if record.action in _BLOCKING_ACTIONS else None,
        )
    except Exception:  # pragma: no cover - defensive
        logger.debug("guardrail span emission failed", exc_info=True)


def send_test_span(*, workspace_id: str) -> dict[str, Any]:
    """Prove the export pipeline end to end.

    Emits one span marked `tamtree.test = true` and force-flushes, so the
    result reflects what the collector actually said rather than what is
    sitting in the batch queue. With no exporter configured this reports
    `not_configured` — the default, not a failure, which is why the route
    around it answers 200.

    A workspace connector's own test is the enterprise edition's,
    built on `emit_test_span`.
    """
    if _TRACER is None or _RECORDER is None:
        return {"sent": False, "ok": None, "error": None, "reason": "not_configured"}
    try:
        now_ns = time.time_ns()
        span_id = int.from_bytes(os.urandom(8), "big") or 1
        _emit_span(
            f"test-{workspace_id}",
            "tamtree.test_trace",
            {"tamtree.test": True, "tamtree.workspace_id": workspace_id},
            now_ns,
            now_ns + 1_000_000,
            span_id=span_id,
            parent_span_id=None,
        )
        from opentelemetry import trace

        provider = trace.get_tracer_provider()
        flush = getattr(provider, "force_flush", None)
        if flush is not None:
            flush(5_000)
        return {
            "sent": True,
            "ok": _RECORDER.last_ok,
            "error": _RECORDER.last_error,
            "reason": None,
        }
    except Exception as error:  # pragma: no cover - defensive
        logger.debug("test trace failed", exc_info=True)
        return {"sent": True, "ok": False, "error": str(error)[:500], "reason": None}


def emit_test_span(workspace_id: str) -> bool:
    """Emit one `tamtree.test_trace` span carrying `workspace_id`, so it passes
    through the operator's pipeline and the workspace's span router alike.

    False, and nothing emitted, when this process has no tracer. The caller
    flushes whatever it wants to read the result of."""
    if _TRACER is None:
        return False
    now_ns = time.time_ns()
    _emit_span(
        f"test-{workspace_id}",
        "tamtree.test_trace",
        {"tamtree.test": True, "tamtree.workspace_id": workspace_id},
        now_ns,
        now_ns + 1_000_000,
        span_id=int.from_bytes(os.urandom(8), "big") or 1,
        parent_span_id=None,
    )
    return True


def otel_content_enabled() -> bool:
    """`TAMTREE_OTEL_CONTENT=1` — the operator's separate yes to *exporting*
    prompt text, on top of the workspace's yes to storing it.

    Governs the **operator's** exporter only, now and after: a
    workspace connector answers for itself through `export_content`."""
    return os.environ.get("TAMTREE_OTEL_CONTENT", "").strip().lower() in ("1", "true", "yes")


def content_wanted(workspace_id: str) -> bool:
    """Whether prompt text should be *attached* to a span at all.

    True when the operator's exporter may see it, or when any of this
    workspace's connectors asked for it. Attaching is not exporting:
    each consumer strips what it may not have — the operator's pipeline unless
    `TAMTREE_OTEL_CONTENT`, a connector unless its own `export_content` — so a
    yes here never widens who can read the text, only who *can be* shown it.
    """
    if otel_content_enabled():
        return True
    if not workspace_id:
        return False
    # Asked of the installed `WorkspaceSpanRouter`; none installed means
    # no workspace destination, so only the operator's switch above counts.
    router = _WORKSPACE_ROUTER
    return bool(router is not None and router.wants_content(workspace_id))


def _json_attr(value: Any) -> str:
    import json

    return json.dumps(value, default=str)[:8192]


def record_package_cache(language: str, result: str, duration_s: float | None = None) -> None:
    """Install telemetry: count a package-cache lookup by outcome
    (`hit` | `miss` | `failed`) and time the builds. Never raises — an
    observability counter must not be able to fail an install."""
    try:
        _PKG_CACHE.labels(language=language, result=result).inc()
        if result == "miss" and duration_s is not None:
            _PKG_BUILD_DURATION.labels(language=language).observe(duration_s)
    except Exception:  # pragma: no cover - defensive
        logger.debug("package cache telemetry failed", exc_info=True)


def record_run_finished(
    *,
    run_id: str,
    workspace_id: str,
    flow_id: str | None,
    status: str,
    duration_seconds: float | None,
    tokens_in: int,
    tokens_out: int,
    cost_usd: float,
    error: dict[str, str] | None = None,
    flow_version: int | None = None,
    conversation_id: str | None = None,
    end_user_id: str | None = None,
    trust_status: str | None = None,
) -> None:
    """A run reached a terminal status: the authoritative per-run rollup feeds
    the run counter, duration histogram and token/cost counters (once, from the
    committed run row — retry-safe), plus the run's root trace span.

    A `failed` run's root span carries `StatusCode.ERROR`. `cancelled`
    does not — a run someone stopped on purpose is an outcome, not a fault, and
    marking it red would train operators to ignore the colour.

    The three dimensions external platforms segment on. `flow_version`
    is what "did this regress in v7?" needs; the other two go out under
    `session.id` and `user.id` rather than `tamtree.*` names, because Langfuse
    and LangSmith build their session and user views on those exact keys — a
    bespoke key exports the value and leaves the grouping empty. All three are
    opaque internal ids, never names or text, so they need no content gate; the
    caller passes only what the committed run row already holds.

    `tamtree.trust_status` is the guardrail rollup as it stood when the
    run ended. Deliberately not a status of its own — a blocked run can still
    have *succeeded* (the platform substituted a refusal and the flow finished),
    and conflating the two would hide either the outcome or the intervention."""
    try:
        _RUNS.labels(status=status).inc()
        if duration_seconds is not None and duration_seconds >= 0:
            _RUN_DURATION.observe(duration_seconds)
        if tokens_in:
            _TOKENS.labels(direction="input").inc(tokens_in)
        if tokens_out:
            _TOKENS.labels(direction="output").inc(tokens_out)
        if cost_usd:
            _COST.inc(cost_usd)
        if _TRACER is not None:
            end_ns = time.time_ns()
            start_ns = end_ns - int((duration_seconds or 0) * 1_000_000_000)
            attrs: dict[str, Any] = {
                "tamtree.run_id": run_id,
                "tamtree.workspace_id": workspace_id,
                "tamtree.status": status,
                "tamtree.cost_usd": cost_usd,
                "gen_ai.usage.input_tokens": tokens_in,
                "gen_ai.usage.output_tokens": tokens_out,
            }
            if flow_id:
                attrs["tamtree.flow_id"] = flow_id
            if flow_version is not None:
                # Not `if flow_version:` — version 0 is a real version (the
                # `runs` default for a flow with none published), and dropping
                # it would read as "unversioned".
                attrs["tamtree.flow_version"] = flow_version
            if conversation_id:
                attrs["session.id"] = conversation_id
            if end_user_id:
                attrs["user.id"] = end_user_id
            if trust_status:
                attrs["tamtree.trust_status"] = trust_status
            # The run span *is* the trace root now — no parent, and no
            # synthetic extra root above it as in v1.
            _, run_span_id = _run_trace_ids(run_id)
            _emit_span(
                run_id,
                "run",
                attrs,
                start_ns,
                end_ns,
                span_id=run_span_id,
                parent_span_id=None,
                error=_error_text(error) if status == "failed" else None,
            )
    except Exception:  # pragma: no cover - defensive
        logger.debug("run telemetry failed", exc_info=True)
