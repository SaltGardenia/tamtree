"""Keep capability URLs out of the HTTP access log.

Two webhook routes carry a bearer capability in the path itself:
`/webhook/resume/{token}` (whoever holds it can resume a waiting step
once) and `/webhook/test/{token}` (a step's listen-for-a-test-event
window). uvicorn's access line is the full request line, so without this every
callback would write a live token to the log, and from there to Loki and to
anyone who can read it. The token is replaced before the record is formatted;
the route, method and status stay, which is what the line is for.

Caddy's access log gets the same treatment in `deploy/docker/Caddyfile`.
"""

import logging
import re

__all__ = ["CapabilityPathFilter", "redact_access_log", "redact_path"]

_CAPABILITY = re.compile(r"(/webhook/(?:resume|test)/)[^/?#\s\"]+")
_ACCESS_LOGGER = "uvicorn.access"


def redact_path(path: str) -> str:
    return _CAPABILITY.sub(r"\1[redacted]", path)


class CapabilityPathFilter(logging.Filter):
    """Rewrites the path in uvicorn's access record, `(client, method, path,
    http_version, status)`, and never drops a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str):
            record.args = (*args[:2], redact_path(args[2]), *args[3:])
        elif isinstance(record.msg, str):
            record.msg = redact_path(record.msg)
        return True


def redact_access_log() -> None:
    """Install the filter on uvicorn's access logger, once. Called when the
    apps are built, which is after uvicorn has configured its loggers."""
    logger = logging.getLogger(_ACCESS_LOGGER)
    if not any(isinstance(f, CapabilityPathFilter) for f in logger.filters):
        logger.addFilter(CapabilityPathFilter())
