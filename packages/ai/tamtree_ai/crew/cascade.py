"""Cascade coordinator — pure control flow over an ordered candidate list.

This module is mechanism-agnostic: it knows nothing about langchain or
LiteLLM (and must never import them). It is generic over the candidate type
``T`` (a model profile, a chat model, …) and the result type ``R`` (a
completion, an ``AIMessage``, …). The chat-model binding lives in
``providers.py`` (`CascadingChatModel`), which is where langchain is allowed.
"""

from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

__all__ = [
    "AttemptRecord",
    "CascadeExhaustedError",
    "CascadeOutcome",
    "ResponseJudge",
    "run_cascade",
]

# Type parameters (PEP 695, enforced by ruff UP046/UP047):
#   T — a candidate (e.g. a model profile / a chat model)
#   R — a result (e.g. a completion / an AIMessage)


@dataclass
class AttemptRecord[T]:
    """One cascade attempt and how it ended."""

    candidate: T
    outcome: str  # "accepted" | "escalated" | "error"
    error: str | None = None  # populated when outcome == "error"


@dataclass
class CascadeOutcome[T, R]:
    result: R
    candidate: T  # the candidate whose result was accepted (or the last tried)
    attempts: list[AttemptRecord[T]] = field(default_factory=list)

    @property
    def escalated(self) -> bool:
        """True if more than one candidate was tried."""
        return len(self.attempts) > 1


class CascadeExhaustedError(Exception):
    """Raised when EVERY candidate raised — carries the last underlying error."""

    def __init__(self, attempts: list[AttemptRecord[Any]], last_error: BaseException) -> None:
        self.attempts = attempts
        self.last_error = last_error
        super().__init__(
            f"cascade exhausted: all {len(attempts)} candidate(s) raised; "
            f"last error: {last_error!r}"
        )


@runtime_checkable
class ResponseJudge(Protocol):
    """Seam: score a completed model result; return True to REJECT (escalate).

    v1 ships no judge; the EvalJudge layer plugs in here. Kept in cascade.py so
    both the node path and the crew path share one seam."""

    def rejects(self, text: str) -> bool: ...


async def run_cascade[T, R](
    candidates: Sequence[T],
    attempt: Callable[[T], Awaitable[R]],
    should_escalate: Callable[[R], bool] = lambda _r: False,
) -> CascadeOutcome[T, R]:
    """Try candidates in order until one is accepted.

    For each candidate, ``await attempt(candidate)``:

    - If it raises an ``Exception``: record an ``"error"`` attempt, remember
      the exception, and continue to the next candidate.
    - If it succeeds and ``should_escalate(result)`` is True AND this is not
      the last candidate: record an ``"escalated"`` attempt and continue.
    - Otherwise (success, and either not escalating or nowhere left to go):
      record an ``"accepted"`` attempt and return the outcome. If the LAST
      candidate succeeds but the judge would still escalate, it is accepted
      anyway — recorded as ``"accepted"``, not ``"escalated"``.
    - If every candidate raised: raise ``CascadeExhaustedError`` carrying the
      full attempt trail and the last underlying error.

    ``attempt`` is called at most once per candidate. Non-``Exception``
    ``BaseException``s (e.g. ``asyncio.CancelledError``) propagate immediately
    without being recorded.
    """
    if not candidates:
        raise ValueError("run_cascade needs at least one candidate")
    attempts: list[AttemptRecord[T]] = []
    last_error: Exception | None = None
    last_index = len(candidates) - 1
    for index, candidate in enumerate(candidates):
        try:
            result = await attempt(candidate)
        except Exception as error:
            attempts.append(AttemptRecord(candidate, "error", str(error)))
            last_error = error
            continue
        if index < last_index and should_escalate(result):
            attempts.append(AttemptRecord(candidate, "escalated"))
            continue
        attempts.append(AttemptRecord(candidate, "accepted"))
        return CascadeOutcome(result, candidate, attempts)
    assert last_error is not None  # the loop only falls through when every attempt raised
    raise CascadeExhaustedError(list(attempts), last_error)
