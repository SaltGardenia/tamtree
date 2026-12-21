"""Observability unit tests: the Prometheus /metrics surface, the
fail-soft off-by-default OTel emission, and the deterministic run=trace span
grouping. No database — the run-store integration lives in test_run_store.py."""

from collections.abc import Iterator
from decimal import Decimal
from typing import Any, cast

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY
from tamtree_engine import StepRecord
from tamtree_server.platform import telemetry
from tamtree_server.platform.app import create_app


def _sample(name: str, labels: dict[str, str] | None = None) -> float:
    return REGISTRY.get_sample_value(name, labels) or 0.0


def _step(status: str, **over: object) -> StepRecord:
    base = dict(
        run_id="run-telemetry-1",
        workspace_id="ws-1",
        node_id="n1",
        node_type="tamtree.llm_chat",
        step_index=0,
        status=status,
        tokens_in=100,
        tokens_out=40,
        cost_usd=Decimal("0.5"),
        provider="openai",
        model="gpt-test",
        duration_ms=1200,
    )
    base.update(over)
    return StepRecord(**base)  # type: ignore[arg-type]


async def test_metrics_endpoint_exposes_the_registry() -> None:
    app = create_app()  # no DB needed for /metrics
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        resp = await client.get("/metrics")
    assert resp.status_code == 200
    assert "text/plain" in resp.headers["content-type"]
    body = resp.text
    for name in (
        "tamtree_runs_total",
        "tamtree_run_duration_seconds",
        "tamtree_steps_total",
        "tamtree_tokens_total",
        "tamtree_cost_usd_total",
        # The trust layer is scrapeable, not only visible in the UI.
        "tamtree_guardrail_events_total",
        "tamtree_guardrail_fail_open_total",
    ):
        assert name in body


def test_run_metrics_move_by_the_rollup() -> None:
    before_runs = _sample("tamtree_runs_total", {"status": "succeeded"})
    before_in = _sample("tamtree_tokens_total", {"direction": "input"})
    before_cost = _sample("tamtree_cost_usd_total")
    before_hist = _sample("tamtree_run_duration_seconds_count")

    telemetry.record_run_finished(
        run_id="run-x",
        workspace_id="ws-1",
        flow_id="flow-1",
        status="succeeded",
        duration_seconds=3.0,
        tokens_in=100,
        tokens_out=40,
        cost_usd=0.5,
    )

    assert _sample("tamtree_runs_total", {"status": "succeeded"}) == before_runs + 1
    assert _sample("tamtree_tokens_total", {"direction": "input"}) == before_in + 100
    assert _sample("tamtree_cost_usd_total") == pytest.approx(before_cost + 0.5)
    assert _sample("tamtree_run_duration_seconds_count") == before_hist + 1


def test_step_counter_ignores_non_terminal() -> None:
    labels = {"node_type": "tamtree.llm_chat", "status": "running"}
    before = _sample("tamtree_steps_total", labels)
    telemetry.record_step_finished(_step("running"))
    assert _sample("tamtree_steps_total", labels) == before  # running is not counted

    done = {"node_type": "tamtree.llm_chat", "status": "succeeded"}
    before_done = _sample("tamtree_steps_total", done)
    telemetry.record_step_finished(_step("succeeded"))
    assert _sample("tamtree_steps_total", done) == before_done + 1


def test_tracing_is_a_noop_when_no_exporter_configured() -> None:
    # _TRACER is None by default: emission must not raise and must create
    # no spans.
    assert telemetry._TRACER is None
    telemetry.record_step_finished(_step("succeeded"))
    telemetry.record_run_finished(
        run_id="run-y",
        workspace_id="ws-1",
        flow_id=None,
        status="failed",
        duration_seconds=1.0,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
    )  # no assertion beyond "did not raise"


def test_run_trace_ids_are_deterministic_and_valid() -> None:
    a = telemetry._run_trace_ids("run-abc")
    b = telemetry._run_trace_ids("run-abc")
    c = telemetry._run_trace_ids("run-def")
    assert a == b and a != c
    assert all(x > 0 for x in a)  # OTel rejects zero ids


@pytest.fixture
def in_memory_tracer() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    # Spans are minted with computed ids, which needs the forced-id
    # generator — without it the provider assigns random ones and the
    # parentage assertions below could not hold.
    provider = TracerProvider(id_generator=cast(Any, telemetry._ForcedIdGenerator()))
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    saved = telemetry._TRACER
    telemetry._TRACER = provider.get_tracer("test")
    try:
        yield exporter
    finally:
        telemetry._TRACER = saved


def test_step_and_run_spans_share_one_trace_with_gen_ai_attrs(
    in_memory_tracer: InMemorySpanExporter,
) -> None:
    telemetry.record_step_finished(_step("succeeded", run_id="run-trace"))
    telemetry.record_run_finished(
        run_id="run-trace",
        workspace_id="ws-1",
        flow_id="flow-1",
        status="succeeded",
        duration_seconds=2.5,
        tokens_in=100,
        tokens_out=40,
        cost_usd=0.5,
    )
    spans = in_memory_tracer.get_finished_spans()
    assert {s.name for s in spans} == {"tamtree.llm_chat", "run"}
    # "a run is a trace": both spans carry the run's deterministic trace id.
    # The *shape* changed below them — the run span is now the trace root
    # and the step hangs beneath it, where v1 made the two siblings under a
    # synthetic extra root that no backend could render as a tree.
    trace_id, run_span_id = telemetry._run_trace_ids("run-trace")
    for span in spans:
        assert span.context.trace_id == trace_id

    run_span = next(s for s in spans if s.name == "run")
    step_span = next(s for s in spans if s.name == "tamtree.llm_chat")
    assert run_span.parent is None
    assert run_span.context.span_id == run_span_id
    assert step_span.parent is not None and step_span.parent.span_id == run_span_id

    step = next(s for s in spans if s.name == "tamtree.llm_chat")
    assert step.attributes is not None
    assert step.attributes["gen_ai.system"] == "openai"
    assert step.attributes["gen_ai.request.model"] == "gpt-test"
    assert step.attributes["gen_ai.usage.input_tokens"] == 100
    assert step.attributes["gen_ai.usage.output_tokens"] == 40
    assert step.attributes["tamtree.cost_usd"] == pytest.approx(0.5)

    run = next(s for s in spans if s.name == "run")
    assert run.attributes is not None
    assert run.attributes["tamtree.flow_id"] == "flow-1"
    assert run.attributes["tamtree.status"] == "succeeded"
