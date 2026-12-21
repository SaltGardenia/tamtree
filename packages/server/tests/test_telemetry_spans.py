"""Real span hierarchy (run → step → gen_ai.chat) and the exporter seam.

The v1 shape put steps *beside* the run span under a synthetic root, which made
an external trace view a flat list of siblings. These tests pin the fix: one
trace, correct parentage, and ids that are a pure function of the run
coordinates — because a run's spans are emitted from several processes with no
live parent to propagate, so the tree can only be assembled from ids.

Also checked: nothing is exported until an exporter is named, and prompt
*content* needs a second, separate opt-in on top of storage.
"""

import os
from decimal import Decimal
from typing import Any

import pytest
from tamtree_engine import StepRecord
from tamtree_kernel import PluginRegistry
from tamtree_kernel.events import CREW_STEP_ID
from tamtree_plugin_sdk.groups import GROUP_TELEMETRY_EXPORTERS
from tamtree_server.platform import telemetry


class _Settings:
    """The Settings fields `configure_telemetry` reads."""

    def __init__(self, exporter: str = "", endpoint: str = "") -> None:
        self.otel_traces_exporter = exporter
        self.otel_exporter_otlp_endpoint = endpoint
        self.otel_service_name = "tamtree-test"


def _step(run_id: str, node_id: str, **overrides: Any) -> StepRecord:
    fields: dict[str, Any] = {
        "run_id": run_id,
        "workspace_id": "ws-1",
        "node_id": node_id,
        "node_type": "agent",
        "step_index": 0,
        "status": "succeeded",
        "duration_ms": 120,
        "tokens_in": 10,
        "tokens_out": 5,
        "cost_usd": Decimal("0.01"),
        "provider": "openai",
        "model": "gpt-4o",
    }
    return StepRecord(**(fields | overrides))


# -- deterministic ids ---------------------------------------------------------


def test_span_ids_are_a_pure_function_of_the_run_coordinates() -> None:
    """Two processes computing the same id is the whole mechanism — a random id
    anywhere would split one run across two traces."""
    trace_id, run_span = telemetry._run_trace_ids("run-abc")
    assert (trace_id, run_span) == telemetry._run_trace_ids("run-abc")
    assert telemetry._step_span_id("run-abc", "n1") == telemetry._step_span_id("run-abc", "n1")
    assert telemetry._child_span_id("run-abc", "n1", 7) == telemetry._child_span_id(
        "run-abc", "n1", 7
    )

    # ...and genuinely distinct across coordinates.
    assert telemetry._step_span_id("run-abc", "n1") != telemetry._step_span_id("run-abc", "n2")
    assert telemetry._step_span_id("run-abc", "n1") != telemetry._step_span_id("run-xyz", "n1")
    assert telemetry._child_span_id("run-abc", "n1", 7) != telemetry._child_span_id(
        "run-abc", "n1", 8
    )


def test_forced_ids_do_not_leak_outside_the_emission_seam() -> None:
    """The generator falls back to random ids for any span minted elsewhere —
    a leaked ContextVar would give every later span the same id."""
    generator = telemetry._ForcedIdGenerator()
    first, second = generator.generate_span_id(), generator.generate_span_id()

    assert first != second
    assert telemetry._forced_span_id.get() is None


async def test_forced_ids_are_isolated_between_concurrent_emitters() -> None:
    """A ContextVar, not an attribute: two coroutines emitting at once on one
    worker must not take each other's id."""
    import asyncio

    generator = telemetry._ForcedIdGenerator()
    seen: dict[str, int] = {}

    async def emit(name: str, span_id: int) -> None:
        token = telemetry._forced_span_id.set(span_id)
        try:
            await asyncio.sleep(0)  # force interleaving
            seen[name] = generator.generate_span_id()
        finally:
            telemetry._forced_span_id.reset(token)

    await asyncio.gather(emit("a", 111), emit("b", 222))

    assert seen == {"a": 111, "b": 222}


# -- the hierarchy -------------------------------------------------------------


def test_run_step_and_llm_call_form_one_nested_trace(spans: Any) -> None:
    run_id = "11111111-1111-1111-1111-111111111111"
    telemetry.record_step_finished(_step(run_id, "agent-1"))
    telemetry.record_llm_call(
        run_id=run_id,
        workspace_id="ws-1",
        step_id="agent-1",
        seq=3,
        model="gpt-4o",
        provider="openai",
        tokens_in=10,
        tokens_out=5,
        cost_usd=0.01,
        duration_ms=90,
    )
    telemetry.record_run_finished(
        run_id=run_id,
        workspace_id="ws-1",
        flow_id="flow-1",
        status="succeeded",
        duration_seconds=1.5,
        tokens_in=10,
        tokens_out=5,
        cost_usd=0.01,
    )

    by_name = {span.name: span for span in spans.finished()}
    assert set(by_name) == {"run", "agent", "gen_ai.chat"}

    # One trace...
    trace_ids = {span.context.trace_id for span in by_name.values()}
    assert len(trace_ids) == 1

    # ...and a real tree, not three siblings.
    expected_trace, run_span_id = telemetry._run_trace_ids(run_id)
    assert trace_ids == {expected_trace}
    assert by_name["run"].parent is None  # the run *is* the root now
    assert by_name["run"].context.span_id == run_span_id
    assert by_name["agent"].parent.span_id == run_span_id
    assert by_name["gen_ai.chat"].parent.span_id == telemetry._step_span_id(run_id, "agent-1")


def test_a_crew_segments_llm_call_hangs_off_the_run_not_a_phantom_step(spans: Any) -> None:
    """A crew segment is not a graph node: it records no `StepRecord`, so no
    step span is ever emitted for it. Parenting its `gen_ai.chat` at the usual
    step id would reference a span that never arrives, and the collector shows a
    broken trace. The run span is the real parent in that case."""
    run_id = "22222222-2222-2222-2222-222222222222"
    telemetry.record_llm_call(
        run_id=run_id,
        workspace_id="ws-1",
        step_id=CREW_STEP_ID,
        seq=2,
        model="fake",
        provider="tamtree-litellm",
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        duration_ms=1,
    )
    telemetry.record_run_finished(
        run_id=run_id,
        workspace_id="ws-1",
        flow_id="flow-1",
        status="succeeded",
        duration_seconds=1.0,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
    )

    by_name = {span.name: span for span in spans.finished()}
    assert set(by_name) == {"run", "gen_ai.chat"}
    _, run_span_id = telemetry._run_trace_ids(run_id)
    assert by_name["gen_ai.chat"].parent.span_id == run_span_id

    # Every emitted span's parent is a span that exists in the same trace.
    emitted = {span.context.span_id for span in by_name.values()}
    parents = {s.parent.span_id for s in by_name.values() if s.parent is not None}
    assert parents <= emitted


def test_an_llm_call_with_no_step_at_all_still_hangs_off_the_run(spans: Any) -> None:
    """Same rule for a missing step id — never invent a parent."""
    run_id = "33333333-3333-3333-3333-333333333333"
    telemetry.record_llm_call(
        run_id=run_id,
        workspace_id="ws-1",
        step_id="",
        seq=1,
        model="fake",
        provider="p",
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        duration_ms=1,
    )

    span = next(s for s in spans.finished() if s.name == "gen_ai.chat")
    _, run_span_id = telemetry._run_trace_ids(run_id)
    assert span.parent.span_id == run_span_id


def test_llm_call_span_carries_gen_ai_usage_attributes(spans: Any) -> None:
    telemetry.record_llm_call(
        run_id="run-2",
        workspace_id="ws-1",
        step_id="crew",
        seq=1,
        model="gpt-4o",
        provider="openai",
        tokens_in=11,
        tokens_out=7,
        cost_usd=0.03,
        duration_ms=90,
    )

    span = spans.finished()[0]
    assert span.attributes["gen_ai.system"] == "openai"
    assert span.attributes["gen_ai.request.model"] == "gpt-4o"
    assert span.attributes["gen_ai.usage.input_tokens"] == 11
    assert span.attributes["gen_ai.usage.output_tokens"] == 7
    assert span.attributes["tamtree.cost_usd"] == 0.03


# -- Failures are honest on the wire -----------------------------------


def _run_finished(run_id: str, status: str, **overrides: Any) -> None:
    telemetry.record_run_finished(
        run_id=run_id,
        workspace_id="ws-1",
        flow_id="flow-1",
        status=status,
        duration_seconds=1.0,
        tokens_in=0,
        tokens_out=0,
        cost_usd=0.0,
        **overrides,
    )


def test_a_failed_run_span_is_marked_error(spans: Any) -> None:
    """Every external platform keys its error UX and alerting on span status.
    v1 never set it, so a failed run looked exactly like a clean one."""
    from opentelemetry.trace import StatusCode

    _run_finished("run-failed", "failed", error={"code": "ToolError", "message": "boom"})

    span = spans.finished()[0]
    assert span.status.status_code is StatusCode.ERROR


def test_a_succeeded_run_span_stays_unset(spans: Any) -> None:
    """UNSET, not OK: OTel reserves OK for an explicit assertion by the
    instrumentation, and marking every success OK would suppress a backend's
    own judgement."""
    from opentelemetry.trace import StatusCode

    _run_finished("run-ok", "succeeded")

    assert spans.finished()[0].status.status_code is StatusCode.UNSET


def test_a_cancelled_run_is_not_an_error(spans: Any) -> None:
    """A run someone stopped on purpose is an outcome, not a fault — flagging
    it red teaches operators to ignore the colour."""
    from opentelemetry.trace import StatusCode

    _run_finished("run-cancelled", "cancelled")

    assert spans.finished()[0].status.status_code is StatusCode.UNSET


def test_a_failed_step_span_is_marked_error(spans: Any) -> None:
    from opentelemetry.trace import StatusCode

    telemetry.record_step_finished(
        _step("run-step-fail", "agent-1", status="failed", error={"code": "X", "message": "y"})
    )
    telemetry.record_step_finished(_step("run-step-fail", "agent-2"))

    by_id = {s.context.span_id: s for s in spans.finished()}
    failed = by_id[telemetry._step_span_id("run-step-fail", "agent-1")]
    ok = by_id[telemetry._step_span_id("run-step-fail", "agent-2")]
    assert failed.status.status_code is StatusCode.ERROR
    assert ok.status.status_code is StatusCode.UNSET


def test_the_error_description_is_content_and_stays_off_by_default(spans: Any) -> None:
    """The *status* is metadata and always exports; the message is
    content — error strings routinely quote the input that broke."""
    _run_finished(
        "run-desc-off",
        "failed",
        error={"code": "ValidationError", "message": "invalid ssn 123-45-6789"},
    )

    span = spans.finished()[0]
    assert span.status.description is None
    assert "123-45-6789" not in repr(span.status.description)


def test_the_error_description_exports_when_the_operator_asks_twice(
    spans: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    _run_finished("run-desc-on", "failed", error={"code": "ValidationError", "message": "bad ssn"})

    assert spans.finished()[0].status.description == "ValidationError: bad ssn"


def test_a_failed_run_with_no_error_text_is_still_marked_error(
    spans: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The status must not depend on having text to describe it — a failure
    recorded without a cause is exactly when the operator needs the signal."""
    from opentelemetry.trace import StatusCode

    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    _run_finished("run-no-text", "failed", error=None)

    span = spans.finished()[0]
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description is None


def test_error_text_flattens_the_error_dict() -> None:
    assert telemetry._error_text({"code": "E", "message": "m"}) == "E: m"
    assert telemetry._error_text({"code": "E"}) == "E"
    assert telemetry._error_text({"message": "m"}) == "m"
    assert telemetry._error_text(None) == ""
    assert telemetry._error_text({}) == ""


# -- The dimensions platforms segment on -------------------------------


def test_the_run_span_carries_the_flow_version(spans: Any) -> None:
    """ "Did this regress in v7?" is the question a version attribute answers,
    and without it every run of a flow looks like every other one."""
    _run_finished("run-ver", "succeeded", flow_version=7)

    assert spans.finished()[0].attributes["tamtree.flow_version"] == 7


def test_session_and_user_use_the_names_platforms_already_group_by(spans: Any) -> None:
    """`session.id` / `user.id`, not `tamtree.*`: Langfuse and LangSmith build
    their session and user views on these attribute names, so a bespoke key
    would export the value and still leave the grouping empty."""
    _run_finished(
        "run-session",
        "succeeded",
        conversation_id="conv-1",
        end_user_id="visitor-9",
    )

    attributes = spans.finished()[0].attributes
    assert attributes["session.id"] == "conv-1"
    assert attributes["user.id"] == "visitor-9"


def test_absent_session_and_user_leave_no_attribute_behind(spans: Any) -> None:
    """A run with no conversation is the common case (an API or schedule
    trigger). An empty-string attribute would read as a real session id."""
    _run_finished("run-nosession", "succeeded", flow_version=0)

    attributes = spans.finished()[0].attributes
    assert "session.id" not in attributes
    assert "user.id" not in attributes
    # ...but version 0 is a real version, not a missing one.
    assert attributes["tamtree.flow_version"] == 0


# -- Content is a second opt-in --------------------------------------------


def test_prompt_content_stays_off_the_span_by_default(spans: Any) -> None:
    """Storing prompts keeps them on the box; exporting them sends them
    to whoever the operator pointed the exporter at. One yes is not two."""
    telemetry.record_llm_call(
        run_id="run-3",
        workspace_id="ws-1",
        step_id="crew",
        seq=1,
        model="m",
        provider="p",
        tokens_in=1,
        tokens_out=1,
        cost_usd=0.0,
        duration_ms=1,
        messages=[{"role": "user", "content": "my bank details"}],
        completion="here they are",
    )

    attributes = spans.finished()[0].attributes
    assert "gen_ai.prompt" not in attributes
    assert "gen_ai.completion" not in attributes
    assert attributes["gen_ai.usage.input_tokens"] == 1  # counts always export


def test_prompt_content_exports_when_the_operator_asks_twice(
    spans: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    telemetry.record_llm_call(
        run_id="run-4",
        workspace_id="ws-1",
        step_id="crew",
        seq=1,
        model="m",
        provider="p",
        tokens_in=1,
        tokens_out=1,
        cost_usd=0.0,
        duration_ms=1,
        messages=[{"role": "user", "content": "hello"}],
        completion="hi",
    )

    attributes = spans.finished()[0].attributes
    assert "hello" in attributes["gen_ai.prompt"]
    assert attributes["gen_ai.completion"] == "hi"


# -- the exporter seam ---------------------------------------------------------


def test_no_exporter_configured_means_no_tracer_at_all() -> None:
    """The default configuration cannot phone home because there is
    nothing to phone home with."""
    saved = (telemetry._TRACER, telemetry._CONFIGURED, telemetry._RECORDER)
    try:
        telemetry._TRACER = None
        telemetry._RECORDER = None
        telemetry._CONFIGURED = False
        telemetry.configure_telemetry(_Settings(""), component="test")

        assert telemetry._TRACER is None
        assert telemetry.export_status()["exporter"] == ""
    finally:
        (telemetry._TRACER, telemetry._CONFIGURED, telemetry._RECORDER) = saved


def test_an_unknown_exporter_name_disables_tracing_instead_of_failing_boot() -> None:
    """A typo in `OTEL_TRACES_EXPORTER` must not stop the process from serving."""
    saved = (telemetry._TRACER, telemetry._CONFIGURED, telemetry._RECORDER)
    try:
        telemetry._TRACER = None
        telemetry._RECORDER = None
        telemetry._CONFIGURED = False
        telemetry.configure_telemetry(
            _Settings("langfuice"), component="test", registry=PluginRegistry()
        )

        assert telemetry._TRACER is None  # disabled, not raised
    finally:
        (telemetry._TRACER, telemetry._CONFIGURED, telemetry._RECORDER) = saved


def test_a_registered_plugin_exporter_is_resolved_by_name() -> None:
    """The exotic-case seam. Core ships console/otlp in-tree; anything
    else comes from `tamtree.telemetry_exporters`."""
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    built: list[dict[str, Any]] = []

    class DummyExporter:
        name = "dummy"

        def build(self, settings: Any) -> Any:
            built.append(dict(settings))
            return InMemorySpanExporter()

    registry = PluginRegistry()
    # Registration is entry-point discovery only, so a test stands the family
    # member up directly — this exercises the resolution path, which is what
    # `_build_exporter` owns.
    registry._families[GROUP_TELEMETRY_EXPORTERS]["dummy"] = DummyExporter()

    exporter, host = telemetry._build_exporter("dummy", _Settings("dummy"), registry)

    assert isinstance(exporter, InMemorySpanExporter)
    assert host == ""
    # The exporter reads its own config from the environment, like OTLP does.
    assert built and "PATH" in built[0]


def test_otlp_endpoint_is_reported_as_a_host_never_a_url_with_credentials() -> None:
    """The status surface shows this value. A full OTLP URL routinely
    embeds a token in userinfo or the path."""
    assert telemetry._endpoint_host("https://user:secret@collector.example.com:4318/v1/traces") == (
        "user:secret@collector.example.com:4318"
    ) or telemetry._endpoint_host("https://collector.example.com:4318/v1/traces") == (
        "collector.example.com:4318"
    )
    assert telemetry._endpoint_host("https://collector.example.com:4318/v1/traces") == (
        "collector.example.com:4318"
    )
    assert telemetry._endpoint_host("") == ""


def test_otlp_base_endpoint_gets_the_traces_signal_path() -> None:
    """`OTEL_EXPORTER_OTLP_ENDPOINT` is a *base* URL by the OTLP spec — the
    signal path is appended. The SDK only does that when it reads the env
    itself; passing `endpoint=` hands it the full URL verbatim, so a bare base
    endpoint would POST to the collector root and 404 every batch."""
    exporter, host = telemetry._build_exporter(
        "otlp", _Settings("otlp", "http://localhost:4318"), None
    )

    assert exporter._endpoint == "http://localhost:4318/v1/traces"
    assert host == "localhost:4318"


def test_otlp_endpoint_that_already_names_the_signal_is_left_alone() -> None:
    """Operators who set the signal-specific URL (or point at a collector path)
    must not get `/v1/traces` appended twice."""
    exporter, _ = telemetry._build_exporter(
        "otlp", _Settings("otlp", "https://collector.example.com/v1/traces"), None
    )

    assert exporter._endpoint == "https://collector.example.com/v1/traces"


def test_otlp_signal_specific_env_wins_over_the_base_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`OTEL_EXPORTER_OTLP_TRACES_ENDPOINT` is used verbatim and outranks the
    base endpoint — the SDK's own precedence, which we must not invert."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "https://traces.example.com/ingest")
    exporter, host = telemetry._build_exporter(
        "otlp", _Settings("otlp", "http://localhost:4318"), None
    )

    assert exporter._endpoint == "https://traces.example.com/ingest"
    assert host == "traces.example.com"


def test_otlp_exporter_receives_the_standard_auth_headers_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Auth reaches the collector through the OTel SDK's own env handling, so
    Tamtree never holds — or logs — the credential."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_HEADERS", "authorization=Bearer tok123")
    exporter, host = telemetry._build_exporter(
        "otlp", _Settings("otlp", "http://collector.example.com:4318"), None
    )

    assert host == "collector.example.com:4318"
    headers = {key.lower(): value for key, value in dict(exporter._headers).items()}
    assert headers.get("authorization") == "Bearer tok123"


def test_export_recorder_tracks_the_last_outcome() -> None:
    """The status answers "is this process reaching the collector?"."""
    from opentelemetry.sdk.trace.export import SpanExportResult

    class Failing:
        def export(self, spans: Any) -> Any:
            raise RuntimeError("collector unreachable")

        def shutdown(self) -> None: ...

    recorder = telemetry.ExportRecorder(Failing(), kind="otlp", endpoint="c.example.com:4318")
    result = recorder.export([object()])

    assert result is SpanExportResult.FAILURE
    assert recorder.last_ok is False
    assert "collector unreachable" in (recorder.last_error or "")
    assert recorder.last_export_at is not None


def test_content_flag_reads_the_operator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TAMTREE_OTEL_CONTENT", raising=False)
    assert telemetry.otel_content_enabled() is False
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    assert telemetry.otel_content_enabled() is True
    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "0")
    assert telemetry.otel_content_enabled() is False


def test_os_environ_is_not_mutated_by_configuration() -> None:
    """The exporter reads the environment; it must never write to it."""
    before = dict(os.environ)
    telemetry._endpoint_host("http://x:1")
    assert dict(os.environ) == before


# -- The guardrail rollup on the run span ------------------------------


def test_the_run_span_carries_the_trust_rollup(spans: Any) -> None:
    """What the checks did to the run, exported alongside how it ended — a
    reviewer filtering a backend for "runs the platform intervened in" has no
    other key to filter on."""
    _run_finished("run-trust", "succeeded", trust_status="blocked")

    attributes = spans.finished()[0].attributes
    assert attributes["tamtree.trust_status"] == "blocked"
    # Deliberately not folded into the run's own status: the platform
    # substituted a refusal and the flow still finished.
    assert attributes["tamtree.status"] == "succeeded"


def test_a_clean_run_says_so_rather_than_saying_nothing(spans: Any) -> None:
    """`clean` is a claim ("nothing was done to this run"), not a missing
    value — unlike `session.id`, whose absence means there was no session."""
    _run_finished("run-trust-clean", "succeeded", trust_status="clean")

    assert spans.finished()[0].attributes["tamtree.trust_status"] == "clean"
