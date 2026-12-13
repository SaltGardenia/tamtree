"""knowledge-plugins B2: per-stage budgets, and the breaker guard around a store."""

import asyncio

import httpx
import pytest
from tamtree_kernel.breaker import BreakerBoard, BreakerPolicy
from tamtree_plugin_sdk.knowledge_provider import StoreUnavailableError
from tamtree_server.retrieval_budget import RetrievalBudget, guarded, is_transient

_FAST = RetrievalBudget(timeout_s=0.05, retries=2, backoff_s=0.001, backoff_max_s=0.002)


async def _no_sleep(_seconds: float) -> None:
    return None


class _Flaky:
    def __init__(self, failures: int, error: Exception) -> None:
        self.calls = 0
        self._failures = failures
        self._error = error

    async def __call__(self) -> str:
        self.calls += 1
        if self.calls <= self._failures:
            raise self._error
        return "ok"


def test_transient_is_about_reachability_not_refusal() -> None:
    assert is_transient(ConnectionError())
    assert is_transient(TimeoutError())
    assert is_transient(httpx.ConnectError("refused"))
    assert is_transient(StoreUnavailableError("x"))
    assert not is_transient(ValueError("bad filter"))
    assert not is_transient(KeyError("missing"))

    class APIConnectionError(Exception):  # LiteLLM's, recognised by name
        pass

    assert is_transient(APIConnectionError())


async def test_a_transient_failure_is_retried_within_the_budget() -> None:
    call = _Flaky(2, ConnectionError("blip"))
    assert await _FAST.run(call, sleep=_no_sleep) == "ok"
    assert call.calls == 3


async def test_a_refusal_is_never_retried() -> None:
    call = _Flaky(5, ValueError("bad filter"))
    with pytest.raises(ValueError):
        await _FAST.run(call, sleep=_no_sleep)
    assert call.calls == 1


async def test_a_slow_call_times_out_per_attempt() -> None:
    attempts = 0

    async def slow() -> str:
        nonlocal attempts
        attempts += 1
        await asyncio.sleep(1)
        return "late"

    with pytest.raises(TimeoutError):
        await _FAST.run(slow, retries=1, sleep=_no_sleep)
    assert attempts == 2


def test_a_kb_overrides_only_what_it_names_and_only_with_sane_values() -> None:
    budget = RetrievalBudget(timeout_s=10, retries=1)
    assert budget.with_overrides({"timeout_s": 3, "retries": 0}).timeout_s == 3
    assert budget.with_overrides({"retries": 0}).retries == 0
    assert budget.with_overrides({"retries": 99, "timeout_s": -1}) == budget
    assert budget.with_overrides("nonsense") == budget


def test_a_store_clients_own_connection_errors_are_transient() -> None:
    """opensearch-py's `ConnectionError` does not subclass the builtin. Missed,
    an unreachable OpenSearch was a raw 500 that never touched the breaker."""
    from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError
    from opensearchpy.exceptions import ConnectionTimeout

    assert is_transient(OpenSearchConnectionError("N/A", "refused", OSError()))
    assert is_transient(ConnectionTimeout("TIMEOUT", "slow", TimeoutError()))


async def test_an_unreachable_opensearch_becomes_store_unavailable() -> None:
    from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

    board = BreakerBoard()
    call = _Flaky(10, OpenSearchConnectionError("N/A", "refused", OSError()))
    with pytest.raises(StoreUnavailableError, match="opensearch connection c2"):
        await guarded(
            board, _FAST, workspace_id="ws", key="c2", target="opensearch connection c2", call=call
        )
    assert board.status("ws", "c2") == "degraded"


async def test_guarded_turns_an_exhausted_budget_into_store_unavailable() -> None:
    board = BreakerBoard()
    call = _Flaky(10, ConnectionError("refused"))
    with pytest.raises(StoreUnavailableError, match="qdrant connection c1"):
        await guarded(
            board, _FAST, workspace_id="ws", key="c1", target="qdrant connection c1", call=call
        )
    assert board.status("ws", "c1") == "degraded"


async def test_the_breaker_opens_and_then_refuses_without_calling() -> None:
    board = BreakerBoard(policy=BreakerPolicy(failure_threshold=2, cooldown_s=60))
    budget = RetrievalBudget(timeout_s=0.05, retries=0)
    call = _Flaky(10, ConnectionError("refused"))
    for _ in range(2):
        with pytest.raises(StoreUnavailableError):
            await guarded(board, budget, workspace_id="ws", key="c1", target="store", call=call)
    assert board.status("ws", "c1") == "open"
    with pytest.raises(StoreUnavailableError, match="not retrying"):
        await guarded(board, budget, workspace_id="ws", key="c1", target="store", call=call)
    assert call.calls == 2, "an open circuit does not call the store"


async def test_a_refusal_does_not_count_against_the_breaker() -> None:
    board = BreakerBoard(policy=BreakerPolicy(failure_threshold=1))
    call = _Flaky(10, ValueError("bad filter"))
    with pytest.raises(ValueError):
        await guarded(board, _FAST, workspace_id="ws", key="c1", target="store", call=call)
    assert board.status("ws", "c1") == "healthy"
