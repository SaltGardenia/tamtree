"""Crew step mode H-5b (Growth item 4): one rate limit per provider
key, shared by every worker.

Ten parallel members on five workers, all calling one OpenRouter key, bring on
a storm of 429s: each worker learns about the limit on its own, and each retry
lands back on the same exhausted key. Two things stop it:

1. **A shared cooldown.** A 429 parks the key, for the provider's
   `Retry-After` (or `DEFAULT_COOLDOWN_S`), in a store every worker reads. The
   next call on that key, on any worker, waits it out instead of asking again.
2. **An optional token bucket.** With a requests-per-minute figure configured
   (`CREW_PROVIDER_RPM`), calls on one key are spaced to it before any 429.

A call that would wait up to `INLINE_WAIT_S` sleeps and goes ahead. A longer
wait fails the step with a retryable `transient.llm_provider` that carries
`retry_after_s`. The activity boundary turns that into Temporal's
`next_retry_delay`, so the retry lands after the wait: never a hot loop.

The store sits behind `ProviderLimiter` (Postgres today; Redis only if the
load test shows contention). It is set per context (`set_provider_limiter`),
by the crew step in step mode only: there, LiteLLM makes one try and Temporal
owns retries. Elsewhere LiteLLM's own retries stay as they were.

Every store failure fails **open**: the limiter protects a provider's budget,
and an unreachable store must not become the outage itself.
"""

import asyncio
import hashlib
import logging
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx
from tamtree_kernel.errors import TamtreeRunError, exception_chain

from tamtree_ai.providers.model_types import ModelProfile

__all__ = [
    "DEFAULT_COOLDOWN_S",
    "INLINE_WAIT_S",
    "Admission",
    "ProviderLimiter",
    "admit_call",
    "note_refusal",
    "rate_key",
    "reset_provider_limiter",
    "retry_after_of",
    "set_provider_limiter",
]

_log = logging.getLogger(__name__)

#: The longest a call sleeps for its turn inside the step. Well under the
#: step's 60 s heartbeat timeout; anything longer goes back to Temporal.
INLINE_WAIT_S = 10.0
#: How long a key is parked after a 429 that names no `Retry-After`.
DEFAULT_COOLDOWN_S = 20.0
#: A provider's `Retry-After` is honoured up to this; a longer one is taken as
#: this, so one odd header cannot park a key for hours.
MAX_COOLDOWN_S = 300.0


@dataclass(frozen=True)
class Admission:
    """`admitted`: the call may go ahead after sleeping `wait_s` (its turn is
    taken). Not admitted: nothing was taken, and `wait_s` is how long until
    it could be."""

    admitted: bool
    wait_s: float = 0.0


class ProviderLimiter(Protocol):
    async def acquire(self, key: str, *, rpm: int | None, max_wait_s: float) -> Admission:
        """Take one call's turn on `key`, atomically across workers. A parked
        key, or (with `rpm`) a bucket whose next turn is more than
        `max_wait_s` away, is not admitted."""
        ...

    async def block(self, key: str, seconds: float) -> None:
        """Park `key` for `seconds` from now (never shortening a longer park)."""
        ...


@dataclass(frozen=True)
class _Limits:
    limiter: ProviderLimiter
    rpm: int | None


_limits: ContextVar[_Limits | None] = ContextVar("tamtree_provider_limiter", default=None)


def set_provider_limiter(
    limiter: ProviderLimiter | None, *, rpm: int | None = None
) -> Token[_Limits | None]:
    """Turn the shared limit on for the model calls made in this context."""
    return _limits.set(None if limiter is None else _Limits(limiter, rpm))


def reset_provider_limiter(token: Token[_Limits | None]) -> None:
    _limits.reset(token)


def rate_key(profile: ModelProfile) -> str:
    """The bucket a profile's calls count against: its provider and the key
    it calls with. Two profiles on one key share a bucket; a profile on the
    platform's own key shares the platform's. Hashed, so no secret (and no
    workspace) is stored."""
    creds = profile.credential_params
    if profile.api_key:
        who = f"key:{profile.api_key}"
    elif creds.get("aws_access_key_id"):
        who = f"aws:{creds['aws_access_key_id']}"
    elif profile.aws_role is not None:
        who = f"role:{profile.aws_role.model_dump_json()}"
    else:
        who = "platform"
    digest = hashlib.sha256(f"{profile.provider}\0{who}".encode()).hexdigest()[:32]
    return f"{profile.provider}:{digest}"


async def admit_call(key: str, model: str) -> None:
    """Before a model call: wait for the key's turn, or fail the step with a
    retryable error that says how long to wait. A no-op outside step mode."""
    limits = _limits.get()
    if limits is None or not key:
        return
    try:
        admission = await limits.limiter.acquire(key, rpm=limits.rpm, max_wait_s=INLINE_WAIT_S)
    except Exception:
        _log.warning("provider limiter unavailable, admitting %s", model, exc_info=True)
        return
    if admission.admitted:
        if admission.wait_s > 0:
            await asyncio.sleep(admission.wait_s)
        return
    error = TamtreeRunError.of(
        "transient.llm_provider",
        f"model profile {model!r} is rate limited by its provider; trying again in"
        f" {admission.wait_s:.0f} s",
    )
    error.retry_after_s = admission.wait_s  # type: ignore[attr-defined]
    raise error


async def note_refusal(key: str, error: BaseException) -> None:
    """After a failed model call: a 429 parks the key for every worker, and
    the error carries the wait so the step's retry honours it."""
    limits = _limits.get()
    if limits is None or not key:
        return
    seconds = retry_after_of(error)
    if seconds is None:
        return
    try:
        await limits.limiter.block(key, seconds)
    except Exception:
        _log.warning("provider limiter unavailable, 429 cooldown not shared", exc_info=True)
    for link in exception_chain(error):
        if isinstance(link, TamtreeRunError):
            link.retry_after_s = seconds  # type: ignore[attr-defined]
            break


def retry_after_of(error: BaseException) -> float | None:
    """The cooldown a provider's 429 asks for, or None when it is no 429."""
    for link in reversed(exception_chain(error)):
        if _status(link) != 429:
            continue
        hint = _header(link, "retry-after")
        seconds = _seconds(hint) if hint is not None else None
        if seconds is None:
            return DEFAULT_COOLDOWN_S
        return min(max(seconds, 1.0), MAX_COOLDOWN_S)
    return None


def _status(link: BaseException) -> int | None:
    if isinstance(link, httpx.HTTPStatusError):
        return link.response.status_code
    status = getattr(link, "status_code", None)
    return status if isinstance(status, int) else None


def _header(link: BaseException, name: str) -> str | None:
    for source in (
        getattr(getattr(link, "response", None), "headers", None),
        getattr(link, "headers", None),
        getattr(link, "litellm_response_headers", None),
    ):
        if source is None:
            continue
        value: Any = None
        try:
            value = source.get(name) or source.get(name.title())
        except Exception:
            continue
        if value is not None:
            return str(value)
    return None


def _seconds(hint: str) -> float | None:
    """`Retry-After` is either delta-seconds or an HTTP date."""
    try:
        return float(hint)
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(hint)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (when - datetime.now(UTC)).total_seconds()
