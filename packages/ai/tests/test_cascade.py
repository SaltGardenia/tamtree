"""The pure cascade coordinator — semantics of accept / escalate /
error / exhausted over plain async fakes (no langchain, no litellm)."""

import asyncio
from collections import Counter
from collections.abc import Awaitable, Callable

import pytest
from tamtree_ai.crew.cascade import (
    AttemptRecord,
    CascadeExhaustedError,
    CascadeOutcome,
    ResponseJudge,
    run_cascade,
)


def _attempt_over(
    replies: dict[str, str | Exception],
) -> tuple[Counter[str], Callable[[str], Awaitable[str]]]:
    """An attempt fn scripted per candidate: a str reply or an exception to raise."""
    calls: Counter[str] = Counter()

    async def attempt(candidate: str) -> str:
        calls[candidate] += 1
        scripted = replies[candidate]
        if isinstance(scripted, Exception):
            raise scripted
        return scripted

    return calls, attempt


async def test_single_candidate_accepted() -> None:
    _calls, attempt = _attempt_over({"small": "fine"})
    outcome = await run_cascade(["small"], attempt)
    assert outcome.result == "fine"
    assert outcome.candidate == "small"
    assert outcome.attempts == [AttemptRecord("small", "accepted")]
    assert outcome.escalated is False


async def test_first_escalates_then_second_accepted() -> None:
    _calls, attempt = _attempt_over({"small": "weak answer", "big": "strong answer"})
    outcome = await run_cascade(
        ["small", "big"], attempt, should_escalate=lambda text: text == "weak answer"
    )
    assert outcome.result == "strong answer"
    assert outcome.candidate == "big"
    assert outcome.escalated is True


async def test_escalation_records_attempts_in_order() -> None:
    _calls, attempt = _attempt_over({"small": "weak", "medium": "weak", "big": "good"})
    outcome = await run_cascade(
        ["small", "medium", "big"], attempt, should_escalate=lambda text: text == "weak"
    )
    assert outcome.attempts == [
        AttemptRecord("small", "escalated"),
        AttemptRecord("medium", "escalated"),
        AttemptRecord("big", "accepted"),
    ]


async def test_first_raises_then_second_accepted() -> None:
    _calls, attempt = _attempt_over({"small": RuntimeError("provider down"), "big": "rescued"})
    outcome = await run_cascade(["small", "big"], attempt)
    assert outcome.result == "rescued"
    assert outcome.candidate == "big"
    assert outcome.attempts == [
        AttemptRecord("small", "error", "provider down"),
        AttemptRecord("big", "accepted"),
    ]


async def test_all_raise_raises_cascade_exhausted() -> None:
    last = RuntimeError("big down too")
    _calls, attempt = _attempt_over({"small": RuntimeError("small down"), "big": last})
    with pytest.raises(CascadeExhaustedError) as excinfo:
        await run_cascade(["small", "big"], attempt)
    error = excinfo.value
    assert error.last_error is last
    assert [record.outcome for record in error.attempts] == ["error", "error"]
    assert [record.error for record in error.attempts] == ["small down", "big down too"]
    assert "big down too" in str(error)


async def test_last_candidate_escalating_is_still_accepted() -> None:
    _calls, attempt = _attempt_over({"small": "weak", "big": "still weak"})
    outcome = await run_cascade(["small", "big"], attempt, should_escalate=lambda _t: True)
    assert outcome.result == "still weak"
    assert outcome.candidate == "big"
    assert outcome.attempts[-1] == AttemptRecord("big", "accepted")


async def test_empty_candidates_raises_value_error() -> None:
    async def attempt(candidate: str) -> str:
        return candidate

    with pytest.raises(ValueError, match="at least one candidate"):
        await run_cascade([], attempt)


async def test_escalated_property() -> None:
    single: CascadeOutcome[str, str] = CascadeOutcome(
        "ok", "small", [AttemptRecord("small", "accepted")]
    )
    assert single.escalated is False
    multi: CascadeOutcome[str, str] = CascadeOutcome(
        "ok", "big", [AttemptRecord("small", "error", "boom"), AttemptRecord("big", "accepted")]
    )
    assert multi.escalated is True


async def test_attempt_called_exactly_once_per_candidate() -> None:
    calls, attempt = _attempt_over({"small": RuntimeError("down"), "medium": "weak", "big": "ok"})
    await run_cascade(
        ["small", "medium", "big"], attempt, should_escalate=lambda text: text == "weak"
    )
    assert calls == Counter({"small": 1, "medium": 1, "big": 1})


async def test_base_exception_propagates_immediately() -> None:
    calls: Counter[str] = Counter()

    async def attempt(candidate: str) -> str:
        calls[candidate] += 1
        if candidate == "small":
            raise asyncio.CancelledError
        return "ok"

    with pytest.raises(asyncio.CancelledError):
        await run_cascade(["small", "big"], attempt)
    assert calls == Counter({"small": 1})  # "big" was never tried


def test_response_judge_is_runtime_checkable() -> None:
    class AlwaysHappy:
        def rejects(self, text: str) -> bool:
            return False

    assert isinstance(AlwaysHappy(), ResponseJudge)
    assert not isinstance(object(), ResponseJudge)
