"""Crew step mode H-5b (Growth item 4): the shared per-provider-key
limit, as a model call sees it.

The store is a double here; `packages/server/tests/test_provider_limits.py`
proves the Postgres one. What these pin: the bucket a profile counts against
(and that no secret is in its name), that a call waits for its turn or fails
the step with a retryable error that says how long, that a provider's 429
parks the key for everyone and carries its `Retry-After`, that the limit is
off outside step mode, and that a broken store never stops a call."""

from typing import Any

import httpx
import pytest
from langchain_core.messages import HumanMessage
from litellm import exceptions as litellm_exceptions
from tamtree_ai.providers.chat_model import TamtreeChatModel, get_chat_model
from tamtree_ai.providers.model_types import ModelProfile, translating
from tamtree_ai.providers.rate_limits import (
    DEFAULT_COOLDOWN_S,
    MAX_COOLDOWN_S,
    Admission,
    admit_call,
    note_refusal,
    rate_key,
    reset_provider_limiter,
    retry_after_of,
    set_provider_limiter,
)
from tamtree_kernel.errors import TamtreeRunError


class FakeLimiter:
    def __init__(self, admission: Admission | None = None, *, broken: bool = False) -> None:
        self.admission = admission or Admission(admitted=True)
        self.broken = broken
        self.acquired: list[tuple[str, int | None, float]] = []
        self.blocked: list[tuple[str, float]] = []

    async def acquire(self, key: str, *, rpm: int | None, max_wait_s: float) -> Admission:
        if self.broken:
            raise ConnectionError("store down")
        self.acquired.append((key, rpm, max_wait_s))
        return self.admission

    async def block(self, key: str, seconds: float) -> None:
        if self.broken:
            raise ConnectionError("store down")
        self.blocked.append((key, seconds))


@pytest.fixture
def limiter() -> Any:
    fake = FakeLimiter()
    token = set_provider_limiter(fake, rpm=60)
    yield fake
    reset_provider_limiter(token)


def _profile(**overrides: Any) -> ModelProfile:
    fields: dict[str, Any] = {
        "id": "p1",
        "name": "lead",
        "provider": "openrouter",
        "model": "minimax/minimax-m3",
    }
    fields.update(overrides)
    return ModelProfile(**fields)


def _rate_limit_error(headers: dict[str, str] | None = None) -> litellm_exceptions.RateLimitError:
    response = httpx.Response(
        429, headers=headers or {}, request=httpx.Request("POST", "https://openrouter.ai/x")
    )
    return litellm_exceptions.RateLimitError(
        "slow down", llm_provider="openrouter", model="minimax", response=response
    )


def test_a_bucket_is_the_provider_and_key_never_the_secret() -> None:
    one = rate_key(_profile(api_key="sk-or-secret-1"))
    assert one.startswith("openrouter:")
    assert "secret" not in one
    # Two profiles on one key share a bucket; another key gets its own.
    assert rate_key(_profile(id="p2", name="member", api_key="sk-or-secret-1")) == one
    assert rate_key(_profile(api_key="sk-or-secret-2")) != one
    # The platform's own key (none stored) is one bucket per provider.
    assert rate_key(_profile()) == rate_key(_profile(id="p3", name="other"))
    assert rate_key(_profile()) != rate_key(_profile(provider="anthropic"))


def test_the_chat_model_carries_its_bucket() -> None:
    model = get_chat_model(_profile(api_key="sk-or-secret-1"))
    assert isinstance(model, TamtreeChatModel)
    assert model.rate_key == rate_key(_profile(api_key="sk-or-secret-1"))


async def test_with_no_limiter_wired_nothing_is_asked() -> None:
    await admit_call("openrouter:abc", "lead")  # no limiter set: a no-op
    await note_refusal("openrouter:abc", _rate_limit_error({"retry-after": "5"}))


async def test_an_admitted_call_waits_its_turn(
    limiter: FakeLimiter, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr("tamtree_ai.providers.rate_limits.asyncio.sleep", sleep)
    limiter.admission = Admission(admitted=True, wait_s=2.5)
    await admit_call("openrouter:abc", "lead")
    assert limiter.acquired == [("openrouter:abc", 60, 10.0)]
    assert slept == [2.5]


async def test_a_long_wait_fails_the_step_with_its_retry_delay(limiter: FakeLimiter) -> None:
    limiter.admission = Admission(admitted=False, wait_s=42.0)
    with pytest.raises(TamtreeRunError) as raised:
        await admit_call("openrouter:abc", "lead")
    assert raised.value.error.code == "transient.llm_provider"
    assert raised.value.error.retryable
    assert raised.value.retry_after_s == 42.0  # type: ignore[attr-defined]


async def test_a_429_parks_the_key_for_everyone(limiter: FakeLimiter) -> None:
    """The translated error the step fails with carries the provider's wait,
    so the activity boundary schedules the retry after it."""
    with pytest.raises(TamtreeRunError) as raised, translating("lead", "openrouter"):
        raise _rate_limit_error({"retry-after": "7"})
    await note_refusal("openrouter:abc", raised.value)
    assert limiter.blocked == [("openrouter:abc", 7.0)]
    assert raised.value.retry_after_s == 7.0  # type: ignore[attr-defined]


async def test_another_failure_parks_nothing(limiter: FakeLimiter) -> None:
    await note_refusal("openrouter:abc", RuntimeError("boom"))
    assert limiter.blocked == []


def test_the_retry_after_header_is_read_and_bounded() -> None:
    assert retry_after_of(_rate_limit_error({"retry-after": "3"})) == 3.0
    assert retry_after_of(_rate_limit_error()) == DEFAULT_COOLDOWN_S
    assert retry_after_of(_rate_limit_error({"retry-after": "86400"})) == MAX_COOLDOWN_S
    assert retry_after_of(_rate_limit_error({"retry-after": "not a date"})) == DEFAULT_COOLDOWN_S
    dated = retry_after_of(_rate_limit_error({"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"}))
    assert dated == 1.0  # a date in the past: try again soon, never at once
    assert retry_after_of(RuntimeError("no status")) is None


async def test_a_broken_store_fails_open() -> None:
    token = set_provider_limiter(FakeLimiter(broken=True))
    try:
        await admit_call("openrouter:abc", "lead")
        await note_refusal("openrouter:abc", _rate_limit_error({"retry-after": "5"}))
    finally:
        reset_provider_limiter(token)


async def test_a_model_call_asks_first_and_reports_its_429(
    limiter: FakeLimiter, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = get_chat_model(_profile(api_key="sk-or-secret-1"))
    assert isinstance(model, TamtreeChatModel)

    async def refuse(**_: Any) -> Any:
        raise _rate_limit_error({"retry-after": "9"})

    monkeypatch.setattr(model.router, "acompletion", refuse)
    with pytest.raises(TamtreeRunError) as raised:
        await model.ainvoke([HumanMessage(content="hi")])
    key = rate_key(_profile(api_key="sk-or-secret-1"))
    assert [entry[0] for entry in limiter.acquired] == [key]
    assert limiter.blocked == [(key, 9.0)]
    assert raised.value.retry_after_s == 9.0  # type: ignore[attr-defined]
