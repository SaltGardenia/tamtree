"""Spans, for an extension that routes a workspace's spans somewhere.

An extension registers a `WorkspaceSpanRouter` (the kernel hook) at boot; the
core installs its processors beside the operator's pipeline. These are the
pieces such a router needs from that pipeline: the recorder that counts what an
exporter sent, the content filter that strips prompt text from a span, the host
of an endpoint for display, a run's trace id for building links, and a test
span to check a destination with.
"""

from tamtree_server.platform.telemetry import (
    ExportRecorder,
    emit_test_span,
    endpoint_host,
    filter_content,
    run_trace_id_hex,
)

__all__ = [
    "ExportRecorder",
    "emit_test_span",
    "endpoint_host",
    "filter_content",
    "run_trace_id_hex",
]
