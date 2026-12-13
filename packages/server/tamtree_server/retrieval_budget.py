"""knowledge-plugins B2: per-stage time and retry budgets for retrieval.

A search is several calls to things Tamtree does not run — the embedding model,
the customer's store or provider, a re-ranker — and since knowledge lives only in
the customer's store (ADR D1) there is no local copy to fall back on when one of
them is slow. So each stage gets a budget: a timeout, a small number of retries on
*transient* failures, and jittered backoff between them. A non-transient failure
(a bad filter, a missing profile) is never retried: retrying a request the far
side has already refused only delays the error.

Defaults are deployment settings (`TAMTREE_RETRIEVAL_*`); a KB may override them
under `provider_config["budget"]` — the one per-KB config block every backing has.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Any

import httpx
from tamtree_kernel.breaker import BreakerBoard, BreakerOpenError
from tamtree_plugin_sdk.knowledge_provider import StoreUnavailableError

__all__ = ["RetrievalBudget", "guarded", "is_transient"]

#: Transient error classes from LiteLLM and the store clients, by name — named
#: rather than imported so the server's retrieval path does not import the AI
#: package (or any store client) to classify.
_TRANSIENT_NAMES = frozenset(
    {
        "APIConnectionError",
        "Timeout",
        "APITimeoutError",
        "ServiceUnavailableError",
        "InternalServerError",
        "RateLimitError",
        "BadGatewayError",
        # Store clients that define their own connection errors rather than
        # subclassing the builtin: opensearch-py and elasticsearch
        # (`ConnectionError`, `ConnectionTimeout`), requests (`ConnectionError`).
        # Unmatched, an unreachable OpenSearch was a raw 500 that never counted
        # against the breaker, so the store kept reading as healthy.
        "ConnectionError",
        "ConnectionTimeout",
    }
)


def is_transient(error: BaseException) -> bool:
    """Worth retrying, and worth counting against a breaker: the far side was
    unreachable, slow or overloaded — not a request it understood and refused."""
    if isinstance(error, StoreUnavailableError | TimeoutError | ConnectionError):
        return True
    if isinstance(error, httpx.TransportError):
        return True
    if isinstance(error, OSError):
        return True
    return any(cls.__name__ in _TRANSIENT_NAMES for cls in type(error).__mro__)


@dataclass(frozen=True)
class RetrievalBudget:
    #: Per attempt, per stage.
    timeout_s: float = 10.0
    #: Retries after the first attempt, on transient failures only.
    retries: int = 1
    #: Base of the jittered exponential backoff between attempts.
    backoff_s: float = 0.2
    backoff_max_s: float = 2.0

    def with_overrides(self, raw: object) -> RetrievalBudget:
        """This budget with a KB's `provider_config["budget"]` laid over it.
        Unknown keys and non-numeric values are ignored, never fatal."""
        if not isinstance(raw, dict):
            return self
        changes: dict[str, Any] = {}
        for key in ("timeout_s", "backoff_s", "backoff_max_s"):
            value = raw.get(key)
            if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
                changes[key] = float(value)
        retries = raw.get("retries")
        if isinstance(retries, int) and not isinstance(retries, bool) and 0 <= retries <= 5:
            changes["retries"] = retries
        return replace(self, **changes) if changes else self

    async def run[T](
        self,
        call: Callable[[], Awaitable[T]],
        *,
        retries: int | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        jitter: Callable[[], float] = random.random,
    ) -> T:
        """`call()` under the timeout, retried on transient failures."""
        attempts = 1 + (self.retries if retries is None else retries)
        for attempt in range(attempts):
            try:
                return await asyncio.wait_for(call(), timeout=self.timeout_s)
            except Exception as error:
                if attempt == attempts - 1 or not is_transient(error):
                    raise
            delay = min(self.backoff_s * (2**attempt), self.backoff_max_s)
            await sleep(delay * (0.5 + jitter() / 2))
        raise AssertionError("unreachable")  # pragma: no cover


async def guarded[T](
    board: BreakerBoard,
    budget: RetrievalBudget,
    *,
    workspace_id: str,
    key: str,
    target: str,
    call: Callable[[], Awaitable[T]],
) -> T:
    """`call()` behind `key`'s breaker and inside `budget`.

    An open circuit, or transient failures that exhaust the budget, become one
    typed `StoreUnavailableError` naming `target` (ADR D1, decision 7: never an
    empty result). A non-transient error passes through untouched and does not
    count against the breaker — a malformed request says nothing about whether
    the store is up.
    """
    breaker = board.get(workspace_id, key)
    try:
        breaker.before_call(key)
    except BreakerOpenError as error:
        raise StoreUnavailableError(target, str(error)) from error
    try:
        result = await budget.run(call)
    except Exception as error:
        if not is_transient(error):
            raise
        breaker.record_failure()
        if isinstance(error, StoreUnavailableError):
            raise
        detail = "timed out" if isinstance(error, TimeoutError) else type(error).__name__
        raise StoreUnavailableError(target, detail) from error
    breaker.record_success()
    return result
