"""A run's trust status — the worst thing the guardrails did
to it.

`guardrail_events` has always held every decision, but answering "which runs
did the trust layer act on?" meant joining a partitioned log per run. This is
that answer rolled onto the run row, so the executions list can show it, filter
on it, and the run's trace can carry it.

**A third vocabulary, deliberately.** The SDK's `_APPLIED_ACTIONS` is what a
detector may do; `_BLOCKING_ACTIONS` (telemetry) is what marks a span red;
this ladder is how *outcomes compare*. They are different questions, and
collapsing them would make one of the three wrong: `regenerate` is not a fault
(so no red span) but it is worse than a redaction (so it must win the rollup).

The ladder is ordered from "nothing happened" to "the platform refused":

    clean < flagged < redacted < regenerated < escalated < blocked

A detector *error* never raises the status. An error is operational — the check
did not run — and reporting it as a verdict would tell an operator the platform
enforced something it did not.
"""

from __future__ import annotations

__all__ = [
    "TRUST_STATUSES",
    "TRUST_STATUS_CLEAN",
    "TRUST_STATUS_LADDER",
    "trust_status_for_action",
]

TRUST_STATUS_LADDER = (
    "clean",
    "flagged",
    "redacted",
    "regenerated",
    "escalated",
    "blocked",
)

TRUST_STATUS_CLEAN = TRUST_STATUS_LADDER[0]

TRUST_STATUSES = frozenset(TRUST_STATUS_LADDER)

# Applied action → the status it raises the run to. `allow` is absent on
# purpose: a noted allow is still a run nothing happened to.
_ACTION_TRUST_STATUS = {
    "flag": "flagged",
    "redact": "redacted",
    "regenerate": "regenerated",
    # The chat-surface variant of the same outcome: content was withdrawn and
    # is to be produced again. Two names, one thing that happened to the run.
    "retract_and_regenerate": "regenerated",
    "escalate_to_human": "escalated",
    "block": "blocked",
}


def trust_status_for_action(action: str) -> str | None:
    """The status `action` raises a run to, or None when it raises nothing.

    None for `allow` — and for any action this version does not know about.
    An unrecognised action is a vocabulary the writer has and this reader does
    not; leaving the run where it is understates the rollup, where guessing a
    rung would overstate it, and only one of those two errors is safe.
    """
    return _ACTION_TRUST_STATUS.get(action)
