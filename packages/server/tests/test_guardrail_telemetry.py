"""The trust layer's telemetry seam.

`guardrail_events` has always fed the Trust page, but a page is not an
alerting story: an operator could not see a firing-rate spike, and could not
see a detector silently failing open — the failure mode that quietly changes
what the platform is enforcing. These tests pin the Prometheus counters and
the one seam both tiers reach them through.

The standing constraint here: a decision's *shape* (detector,
action, tier, direction, confidence, error) is metadata and exports; its
`detail` may quote the matched text and never leaves this module.
"""

import uuid
from typing import Any

from prometheus_client import REGISTRY
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.events import CREW_STEP_ID
from tamtree_kernel.guardrails import GuardrailEventRecord
from tamtree_server.guardrails.gateway import PgGuardrailGateway
from tamtree_server.platform import telemetry


def _sample(name: str, labels: dict[str, str] | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def _record(**over: Any) -> GuardrailEventRecord:
    fields: dict[str, Any] = {
        "workspace_id": "ws-1",
        "run_id": None,
        "step_id": None,
        "detector": "pii",
        "direction": "out",
        "tier": "inline",
        "action": "redact",
        "confidence": 0.9,
        "detector_error": False,
    }
    return GuardrailEventRecord(**(fields | over))


def test_a_recorded_decision_counts_by_detector_action_and_tier() -> None:
    labels = {"detector": "pii", "action": "redact", "tier": "inline"}
    before = _sample("tamtree_guardrail_events_total", labels)

    telemetry.record_guardrail_event(_record())

    assert _sample("tamtree_guardrail_events_total", labels) == before + 1


def test_a_detector_that_errored_and_let_the_text_through_counts_as_fail_open() -> None:
    """The silent failure: the detector crashed, the rule was not fail-closed,
    so the text passed with a warning event and nothing in the product says
    the check did not actually run."""
    labels = {"detector": "judge"}
    before = _sample("tamtree_guardrail_fail_open_total", labels)

    telemetry.record_guardrail_event(
        _record(detector="judge", tier="async", action="allow", detector_error=True)
    )

    assert _sample("tamtree_guardrail_fail_open_total", labels) == before + 1


def test_a_fail_closed_detector_error_is_not_a_fail_open() -> None:
    """A fail-closed rule turns a detector error into a block: enforcement
    held. Counting it as fail-open would inflate exactly the alert an operator
    is meant to trust."""
    labels = {"detector": "closed-judge"}
    before = _sample("tamtree_guardrail_fail_open_total", labels)

    telemetry.record_guardrail_event(
        _record(detector="closed-judge", tier="async", action="block", detector_error=True)
    )

    assert _sample("tamtree_guardrail_fail_open_total", labels) == before
    assert (
        _sample(
            "tamtree_guardrail_events_total",
            {"detector": "closed-judge", "action": "block", "tier": "async"},
        )
        == 1
    )


def test_a_clean_decision_does_not_touch_the_fail_open_counter() -> None:
    labels = {"detector": "pii"}
    before = _sample("tamtree_guardrail_fail_open_total", labels)

    telemetry.record_guardrail_event(_record())

    assert _sample("tamtree_guardrail_fail_open_total", labels) == before


def test_the_seam_is_fail_soft() -> None:
    """A metrics problem must never propagate into a guardrail write — the
    check that produced the decision has already been acted on."""

    class Exploding:
        detector = "boom"

        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("no")

    telemetry.record_guardrail_event(Exploding())  # type: ignore[arg-type]


# -- Verdicts on the exported trace ------------------------------------

RUN = "44444444-4444-4444-4444-444444444444"


def _guardrail(run_id: str = RUN, **over: Any) -> GuardrailEventRecord:
    return _record(**({"run_id": run_id, "step_id": "agent-1"} | over))


def test_a_verdict_becomes_a_child_span_under_its_step(spans: Any) -> None:
    """amended: the overview said inline verdicts would be span
    *events*, but the step span is already ended by `record_step_finished` by
    the time a verdict is recorded, and a span cannot gain an event after it
    ends. A child span is the only honest shape for either tier."""
    telemetry.record_guardrail_event(_guardrail(), event_id="e-1")

    span = spans.finished()[0]
    assert span.name == "guardrail.pii"
    assert span.parent.span_id == telemetry._step_span_id(RUN, "agent-1")
    assert span.context.trace_id == telemetry._run_trace_ids(RUN)[0]


def test_a_crew_verdict_hangs_off_the_run_span(spans: Any) -> None:
    """Same rule as `gen_ai.chat`: a crew segment emits no step span, so naming
    a step id as parent would point at a span that never arrives."""
    telemetry.record_guardrail_event(_guardrail(step_id=CREW_STEP_ID), event_id="e-2")

    _, run_span_id = telemetry._run_trace_ids(RUN)
    assert spans.finished()[0].parent.span_id == run_span_id


def test_a_verdict_with_no_step_hangs_off_the_run_span(spans: Any) -> None:
    telemetry.record_guardrail_event(_guardrail(step_id=None), event_id="e-3")

    _, run_span_id = telemetry._run_trace_ids(RUN)
    assert spans.finished()[0].parent.span_id == run_span_id


def test_an_async_verdict_after_the_run_span_still_joins_the_same_trace(spans: Any) -> None:
    """The point of the deterministic-id scheme: an async-tier verdict lands
    from a different activity, long after the run span shipped, and the backend
    still assembles it into the same trace from the ids alone."""
    telemetry.record_run_finished(
        run_id=RUN,
        workspace_id="ws-1",
        flow_id="flow-1",
        status="succeeded",
        duration_seconds=1.0,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
    )
    telemetry.record_guardrail_event(
        _guardrail(detector="judge", tier="async", action="flag"), event_id="e-4"
    )

    finished = spans.finished()
    assert {span.name for span in finished} == {"run", "guardrail.judge"}
    assert len({span.context.trace_id for span in finished}) == 1


def test_the_span_carries_the_decision_shape_and_never_the_detail(spans: Any) -> None:
    """A verdict's shape is metadata and exports; `detail` may quote the
    matched text — the very thing the detector fired on — and never does."""
    telemetry.record_guardrail_event(
        _guardrail(
            detector="pii",
            action="redact",
            direction="out",
            confidence=0.82,
            detail="matched ssn 123-45-6789",
        ),
        event_id="e-5",
    )

    attributes = spans.finished()[0].attributes
    assert attributes["tamtree.guardrail.detector"] == "pii"
    assert attributes["tamtree.guardrail.action"] == "redact"
    assert attributes["tamtree.guardrail.tier"] == "inline"
    assert attributes["tamtree.guardrail.direction"] == "out"
    assert attributes["tamtree.guardrail.confidence"] == 0.82
    assert attributes["tamtree.guardrail.detector_error"] is False
    assert attributes["tamtree.run_id"] == RUN
    assert attributes["tamtree.workspace_id"] == "ws-1"
    assert attributes["tamtree.step_id"] == "agent-1"
    assert "123-45-6789" not in repr(dict(attributes))


def test_the_span_carries_the_flow_attribution_under_the_run_span_names(spans: Any) -> None:
    """The verdict span uses the same `tamtree.flow_id` /
    `tamtree.flow_version` keys the run span carries, so one key groups
    a flow's runs and its verdicts rather than two."""
    telemetry.record_guardrail_event(_guardrail(flow_id="flow-7", flow_version=0), event_id="e-f1")

    attributes = spans.finished()[0].attributes
    assert attributes["tamtree.flow_id"] == "flow-7"
    # Version 0 is a real version (the `runs` default), not a missing one.
    assert attributes["tamtree.flow_version"] == 0


def test_an_unattributed_verdict_omits_the_flow_attributes(spans: Any) -> None:
    """A decision that fired outside a flow says nothing about one — an empty
    attribute would read as a flow whose id happens to be blank."""
    telemetry.record_guardrail_event(_guardrail(), event_id="e-f2")

    attributes = spans.finished()[0].attributes
    assert "tamtree.flow_id" not in attributes
    assert "tamtree.flow_version" not in attributes


def test_the_detail_stays_off_the_span_even_with_content_export_on(
    spans: Any, monkeypatch: Any
) -> None:
    """Unlike a prompt or an error message, a guardrail `detail` has no opt-in
    that lets it out: it is the matched text of a check that fired, so there is
    no configuration in which exporting it is what the operator asked for."""
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    telemetry.record_guardrail_event(_guardrail(detail="matched ssn 123-45-6789"), event_id="e-6")

    span = spans.finished()[0]
    assert "123-45-6789" not in repr(dict(span.attributes))
    assert "123-45-6789" not in repr(span.status.description)


def test_a_blocked_verdict_marks_the_span_error(spans: Any) -> None:
    """Names blocked outcomes alongside failures: something the platform
    refused to let through is what an operator wants their trace view to
    surface."""
    from opentelemetry.trace import StatusCode

    telemetry.record_guardrail_event(_guardrail(action="block"), event_id="e-7")

    assert spans.finished()[0].status.status_code is StatusCode.ERROR


def test_a_non_blocking_verdict_stays_unset(spans: Any) -> None:
    """A redaction did its job and the run carried on; a flag is a note. Neither
    is a fault, and painting them red trains operators to ignore the colour —
    the same reasoning that keeps `cancelled` runs UNSET."""
    from opentelemetry.trace import StatusCode

    telemetry.record_guardrail_event(_guardrail(action="redact"), event_id="e-8a")
    telemetry.record_guardrail_event(_guardrail(action="flag"), event_id="e-8b")

    assert {span.status.status_code for span in spans.finished()} == {StatusCode.UNSET}


def test_two_verdicts_from_one_detector_in_one_step_get_distinct_spans(spans: Any) -> None:
    """The identity has to come from the event row, not from the decision's
    shape: a detector that fires twice in a step produces two identical shapes,
    and two spans sharing an id are one span to any backend."""
    telemetry.record_guardrail_event(_guardrail(), event_id="row-a")
    telemetry.record_guardrail_event(_guardrail(), event_id="row-b")

    finished = spans.finished()
    assert len({span.context.span_id for span in finished}) == 2


def test_the_span_id_is_a_pure_function_of_the_event_row() -> None:
    """Re-exported spans must land on the same id, or one decision shows up
    twice in the trace."""
    assert telemetry._guardrail_span_id(RUN, "agent-1", "row-a") == telemetry._guardrail_span_id(
        RUN, "agent-1", "row-a"
    )
    assert telemetry._guardrail_span_id(RUN, "agent-1", "row-a") != telemetry._guardrail_span_id(
        RUN, "agent-1", "row-b"
    )
    # ...and namespaced away from the model-call children of the same step.
    assert telemetry._guardrail_span_id(RUN, "agent-1", "1") != telemetry._child_span_id(
        RUN, "agent-1", 1
    )


def test_a_verdict_with_no_run_is_counted_but_not_traced(spans: Any) -> None:
    """A trace is a run. A guardrail can fire outside one (the record's `run_id`
    is optional), and there is no trace for that span to join — inventing a
    trace id from nothing would scatter orphan single-span traces across the
    backend."""
    labels = {"detector": "standalone", "action": "redact", "tier": "inline"}
    before = _sample("tamtree_guardrail_events_total", labels)

    telemetry.record_guardrail_event(_record(detector="standalone", run_id=None), event_id="e-9")

    assert spans.finished() == ()
    assert _sample("tamtree_guardrail_events_total", labels) == before + 1


def test_a_span_failure_does_not_cost_the_counters(spans: Any) -> None:
    """The two planes fail independently: a tracer problem must not silently
    stop the metric an operator alerts on."""
    labels = {"detector": "pii", "action": "redact", "tier": "inline"}
    before = _sample("tamtree_guardrail_events_total", labels)

    class Exploding:
        def start_span(self, *args: Any, **kwargs: Any) -> Any:
            raise RuntimeError("tracer down")

    saved = telemetry._TRACER
    telemetry._TRACER = Exploding()
    try:
        telemetry.record_guardrail_event(_guardrail(), event_id="e-10")
    finally:
        telemetry._TRACER = saved

    assert _sample("tamtree_guardrail_events_total", labels) == before + 1


async def test_the_gateway_traces_the_row_it_just_wrote(
    admin_engine: AsyncEngine, spans: Any
) -> None:
    """The span identity is the `guardrail_events` row id, so the INSERT has to
    hand it back — the row is the only stable identity a decision has (the
    record itself carries no seq, and its shape collides)."""
    workspace_id = str(uuid.uuid4())
    run_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'gspan', :slug)"),
            {"id": workspace_id, "slug": f"gspan-{uuid.uuid4().hex[:8]}"},
        )

    gateway = PgGuardrailGateway(admin_engine)
    await gateway.record_event(
        _record(workspace_id=workspace_id, run_id=run_id, step_id="agent-1", detector="pii")
    )

    async with admin_engine.begin() as conn:
        row_id = (
            await conn.execute(
                text(
                    "SELECT id FROM guardrail_events WHERE workspace_id = :ws"
                    " AND created_at >= now() - interval '1 hour'"
                ),
                {"ws": workspace_id},
            )
        ).scalar_one()

    span = spans.finished()[0]
    assert span.name == "guardrail.pii"
    assert span.context.span_id == telemetry._guardrail_span_id(run_id, "agent-1", str(row_id))


async def test_the_writer_roles_may_read_back_the_id_they_just_inserted(
    admin_engine: AsyncEngine, engine_role_engine: AsyncEngine
) -> None:
    """`RETURNING` needs SELECT on the returned column, not just INSERT — and
    the guardrail tiers write as `tamtree_engine`/`tamtree_ai` under forced RLS,
    never as the owner. 0022 grants both roles SELECT, so this holds; the test
    is here because a missing grant would fail only in production, where the
    admin-engine tests above would still be green."""
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'grole', :slug)"),
            {"id": workspace_id, "slug": f"grole-{uuid.uuid4().hex[:8]}"},
        )

    gateway = PgGuardrailGateway(engine_role_engine)
    await gateway.record_event(_record(workspace_id=workspace_id, run_id=str(uuid.uuid4())))


async def test_the_gateway_records_the_decision_after_the_insert_commits(
    admin_engine: AsyncEngine,
) -> None:
    """Both tiers write through `record_event`, so wiring the seam there is
    what makes the trust layer visible at all. Counted after the commit: the
    counters describe decisions that are really in the log."""
    workspace_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'gtel', :slug)"),
            {"id": workspace_id, "slug": f"gtel-{uuid.uuid4().hex[:8]}"},
        )

    labels = {"detector": "prompt_injection", "action": "block", "tier": "inline"}
    before = _sample("tamtree_guardrail_events_total", labels)

    gateway = PgGuardrailGateway(admin_engine)
    await gateway.record_event(
        _record(
            workspace_id=workspace_id,
            detector="prompt_injection",
            action="block",
            direction="in",
            detail="matched: ignore all previous instructions",
        )
    )

    assert _sample("tamtree_guardrail_events_total", labels) == before + 1
    async with admin_engine.begin() as conn:
        stored = (
            await conn.execute(
                text(
                    "SELECT action, detail FROM guardrail_events"
                    " WHERE workspace_id = :ws AND created_at >= now() - interval '1 hour'"
                ),
                {"ws": workspace_id},
            )
        ).all()
    assert [(row.action, row.detail) for row in stored] == [
        ("block", "matched: ignore all previous instructions")
    ]


async def test_the_gateway_persists_the_flow_attribution(admin_engine: AsyncEngine) -> None:
    """Attribution rides the same INSERT the decision already made —
    the record carries it, so the log gains a dimension without gaining a
    round trip."""
    workspace_id = str(uuid.uuid4())
    flow_id = str(uuid.uuid4())
    async with admin_engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, 'gflow', :slug)"),
            {"id": workspace_id, "slug": f"gflow-{uuid.uuid4().hex[:8]}"},
        )

    gateway = PgGuardrailGateway(admin_engine)
    await gateway.record_event(
        _record(
            workspace_id=workspace_id,
            run_id=str(uuid.uuid4()),
            flow_id=flow_id,
            flow_version=3,
            detector="pii",
        )
    )
    # A decision with no flow stays unattributed rather than borrowing one.
    await gateway.record_event(_record(workspace_id=workspace_id, detector="standalone"))

    async with admin_engine.begin() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT detector, flow_id, flow_version FROM guardrail_events"
                    " WHERE workspace_id = :ws AND created_at >= now() - interval '1 hour'"
                ),
                {"ws": workspace_id},
            )
        ).all()
    assert {
        str(row.detector): (str(row.flow_id) if row.flow_id else None, row.flow_version)
        for row in rows
    } == {"pii": (flow_id, 3), "standalone": (None, None)}
