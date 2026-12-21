"""Running a declarative operation on behalf of a *user*, safely.

Two endpoints need the same sequence: resolve the workspace's credential, run an
`HttpOperationSpec` through the generic runtime under the workspace egress
policy, and turn whatever happened into something an author can act on. The
probe is one; the dynamic options is the other. They share this module because
two implementations of that sequence is exactly the drift BC-F warns about — and
because the security properties below have to hold identically for both.

**These endpoints are not an egress bypass** (BC-H). They execute author-supplied
specs on the server at a user's request, which is the precise SSRF shape
exists for, so every request goes through `SafeHttpClient` under the same
`egress_block_private_effective()` posture a run gets. There is no "it's only a
test" exception, and each endpoint carries a test proving a private-range URL is
refused.

**No second interpreter.** The operation runs through `execute_operation`, the
same runtime ingest uses — a parallel "validation mode" would be a second reading
of the spec, and two readings that drift is the failure the two-tier model exists
to prevent. Single-page behaviour is achieved by handing the runtime a *copied
spec* with `max_pages=1`, not by adding a flag to the executor.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from tamtree_plugin_sdk.http_client import EgressPolicyError, ResponseTooLargeError, SafeHttpClient
from tamtree_plugin_sdk.manifest import HttpOperationSpec

__all__ = [
    "MAX_SAMPLE_BYTES",
    "MAX_SAMPLE_RECORDS",
    "TRUNCATION_MARKER",
    "OperationOutcome",
    "run_operation_once",
    "single_page",
]

# The response may carry the tenant's own vendor data, which is why these caps
# are small and why both endpoints are workspace-scoped. Truncation is always
# marked — a silently shortened sample would teach an author the wrong shape.
MAX_SAMPLE_RECORDS = 5
MAX_SAMPLE_BYTES = 16 * 1024
TRUNCATION_MARKER = "...truncated"


@dataclass
class OperationOutcome:
    """What happened, in the terms the author needs rather than the runtime's."""

    ok: bool
    status: int | None = None
    records: list[Any] = field(default_factory=list)
    record_count_on_page: int = 0
    truncated: bool = False
    detail: str | None = None


class _StatusRecordingClient(SafeHttpClient):
    """A `SafeHttpClient` that remembers the last status it saw.

    The runtime raises on a 4xx/5xx with the status inside a message string;
    a probe has to *report* the number. Recording it here beats parsing it back
    out of prose, and subclassing keeps every egress control exactly as it is —
    this overrides nothing that enforces policy.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.last_status: int | None = None

    async def request(self, method: str, url: Any, **kwargs: Any) -> Any:
        response = await super().request(method, url, **kwargs)
        self.last_status = response.status_code
        return response


def single_page(operation: HttpOperationSpec) -> HttpOperationSpec:
    """The same operation, walking exactly one page.

    A copy rather than a runtime flag: the executor stays single-purpose, and
    what runs here is a spec the author could have written themselves.
    """
    return operation.model_copy(
        update={"pagination": operation.pagination.model_copy(update={"max_pages": 1})}
    )


def _sample(records: list[Any], *, limit: int, max_bytes: int) -> tuple[list[Any], bool]:
    """At most `limit` records and `max_bytes` serialized, truncation reported."""
    sample = records[:limit]
    truncated = len(records) > limit
    while sample and len(json.dumps(sample, default=str).encode()) > max_bytes:
        sample = sample[:-1]
        truncated = True
    if truncated and len(sample) < len(records):
        sample = [*sample, TRUNCATION_MARKER]
    return sample, truncated


async def run_operation_once(
    operation: HttpOperationSpec,
    *,
    params: dict[str, Any],
    credential: dict[str, str] | None,
    block_private: bool,
    item: dict[str, Any] | None = None,
    limit: int = MAX_SAMPLE_RECORDS,
    max_bytes: int = MAX_SAMPLE_BYTES,
    sample: bool = True,
) -> OperationOutcome:
    """Run one page of `operation` and describe the result.

    Never raises for an *author's* mistake — a bad `record_path`, a 404 from the
    vendor, an unrenderable template all come back as `ok: false` with a detail,
    because each is something to fix in the spec rather than a server fault. An
    egress refusal is deliberately in that same bucket: "this URL is not
    reachable from here" is a fact about the spec, and the request never left.
    """
    from tamtree_nodes.declarative import DeclarativeOperationError

    client = _StatusRecordingClient(block_private=block_private)
    records: list[Any] = []
    try:
        from tamtree_nodes.declarative import execute_operation

        async for record in execute_operation(
            single_page(operation),
            params=params,
            credential=credential,
            item=item,
            http=client,
        ):
            records.append(record)
            if not sample and len(records) > limit:
                break
    except DeclarativeOperationError as error:
        return OperationOutcome(ok=False, status=client.last_status, detail=str(error))
    except (EgressPolicyError, ResponseTooLargeError) as error:
        # The request was refused or cut off by policy, never sent or
        # never finished. It is the author's URL that is wrong, so it reads like
        # every other spec problem rather than as a server fault.
        return OperationOutcome(ok=False, status=None, detail=str(error))
    finally:
        await client.aclose()

    shown, truncated = (
        _sample(records, limit=limit, max_bytes=max_bytes) if sample else (records[:limit], False)
    )
    return OperationOutcome(
        ok=True,
        status=client.last_status,
        records=shown,
        record_count_on_page=len(records),
        truncated=truncated,
    )
