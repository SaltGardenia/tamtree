"""The operator's content filter: what the instance-wide collector may see.

Kept in the core when per-workspace trace export moved to the enterprise
edition: the operator's pipeline stays here, and so does
the proxy that strips prompts, completions and error text from its spans
unless `TAMTREE_OTEL_CONTENT` is on.
"""

import time
from typing import Any, cast

import pytest
from opentelemetry.sdk.trace.export import SpanExportResult
from opentelemetry.trace import SpanContext, Status, StatusCode, TraceFlags
from tamtree_server.platform.telemetry import FilteredSpan, OperatorContentFilter

WS_A = "11111111-1111-4111-8111-111111111111"


class FakeSpan:
    """The slice of `ReadableSpan` the pipeline touches."""

    def __init__(self, workspace_id: str, **attributes: Any) -> None:
        self.attributes: dict[str, Any] = {"tamtree.workspace_id": workspace_id, **attributes}
        self.name = "run"
        self.status = Status(StatusCode.OK)
        self.context = SpanContext(
            trace_id=1,
            span_id=2,
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        )


class FakeExporter:
    """Records what it was handed, and can be told to misbehave."""

    def __init__(self, *, raises: bool = False, hangs: float = 0.0) -> None:
        self.batches: list[list[Any]] = []
        self.raises = raises
        self.hangs = hangs
        self.shutdown_called = False

    def export(self, spans: Any) -> Any:
        batch = list(spans)
        if self.hangs:
            time.sleep(self.hangs)
        if self.raises:
            raise RuntimeError("collector is on fire")
        self.batches.append(batch)
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        self.shutdown_called = True

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        return True

    @property
    def spans(self) -> list[Any]:
        return [span for batch in self.batches for span in batch]


def _content_span(workspace_id: str) -> FakeSpan:
    span = FakeSpan(
        workspace_id,
        **{
            "gen_ai.prompt": "[{'role': 'user', 'content': 'my salary is'}]",
            "gen_ai.completion": "a completion",
            "tamtree.tool.result_summary": "a customer record",
            "gen_ai.usage.input_tokens": 12,
        },
    )
    span.status = Status(StatusCode.ERROR, "ValueError: the user's email is bad@example.com")
    return span


def test_the_operator_filter_keeps_its_behaviour(monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator's collector sees content only under TAMTREE_OTEL_CONTENT —
    the same wire behaviour as before content moved onto the span."""
    inner = FakeExporter()
    filtered = OperatorContentFilter(inner)

    monkeypatch.delenv("TAMTREE_OTEL_CONTENT", raising=False)
    filtered.export([_content_span(WS_A)])
    assert "gen_ai.prompt" not in inner.spans[0].attributes

    monkeypatch.setenv("TAMTREE_OTEL_CONTENT", "1")
    filtered.export([_content_span(WS_A)])
    assert "gen_ai.prompt" in inner.spans[1].attributes


def test_a_filtered_span_still_encodes_as_otlp() -> None:
    """The proxy has to survive the *real* encoder, not just the fakes above.

    `_FilteredSpan` delegates by `__getattr__` rather than rebuilding a
    `ReadableSpan`, which is only safe while the encoder reads spans through
    public attributes. It does today — this test is what will notice if that
    ever stops being true.
    """
    from opentelemetry.exporter.otlp.proto.common._internal.trace_encoder import (
        encode_spans,
    )
    from opentelemetry.sdk.trace import ReadableSpan
    from opentelemetry.sdk.util.instrumentation import InstrumentationScope

    real = ReadableSpan(
        name="gen_ai.chat",
        context=SpanContext(
            trace_id=0x1234,
            span_id=0x5678,
            is_remote=False,
            trace_flags=TraceFlags(TraceFlags.SAMPLED),
        ),
        attributes={
            "gen_ai.prompt": "the customer's message",
            "gen_ai.usage.input_tokens": 7,
            "tamtree.workspace_id": WS_A,
        },
        status=Status(StatusCode.ERROR, "ValueError: bad@example.com"),
        start_time=1,
        end_time=2,
        instrumentation_scope=InstrumentationScope("tamtree.runs"),
    )

    # The cast is the assertion: the proxy is structural, not a `ReadableSpan`
    # subclass, and the encoder is fine with that because it only ever reads
    # public attributes.
    proxied = cast(Any, FilteredSpan(real))
    encoded = str(encode_spans([proxied]))

    assert "the customer's message" not in encoded
    assert "bad@example.com" not in encoded
    assert "gen_ai.usage.input_tokens" in encoded  # the metadata still ships
