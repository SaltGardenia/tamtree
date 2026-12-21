"""Capability URLs stay out of the HTTP access log (review)."""

import logging

from tamtree_server.audit.access_log import CapabilityPathFilter, redact_access_log, redact_path


def test_resume_and_test_capture_tokens_are_redacted() -> None:
    assert redact_path("/webhook/resume/rt_abc-DEF_123") == "/webhook/resume/[redacted]"
    assert redact_path("/webhook/test/tok_9?x=1") == "/webhook/test/[redacted]?x=1"
    # A trigger path is a name the user chose, not a capability.
    assert redact_path("/webhook/orders") == "/webhook/orders"
    assert redact_path("/api/runs/abc") == "/api/runs/abc"


def test_the_access_record_is_rewritten_before_formatting() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "POST", "/webhook/resume/rt_secret", "1.1", 202),
        None,
    )
    assert CapabilityPathFilter().filter(record)
    line = record.getMessage()
    assert "rt_secret" not in line
    assert '"POST /webhook/resume/[redacted] HTTP/1.1" 202' in line


def test_installing_twice_adds_one_filter() -> None:
    redact_access_log()
    redact_access_log()
    access = logging.getLogger("uvicorn.access")
    assert sum(isinstance(f, CapabilityPathFilter) for f in access.filters) == 1
