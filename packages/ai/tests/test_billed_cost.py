"""A provider's own billed figure reaches the ledger.

OpenRouter has been returning the exact cost of every call all along — LiteLLM
carries it through to the same object the node already reads two token counts
from — and Tamtree discarded it, then priced the tokens at nothing. These tests
cover the reading of it; `resolve_cost` decides what to do with it.
"""

import uuid
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from tamtree_ai import nodes as ai_nodes
from tamtree_ai.nodes import EmbedNode, LlmChatNode
from tamtree_ai.providers import openrouter_cost
from tamtree_ai.providers.models import billed_cost, billed_cost_of_response
from tamtree_kernel.testing import FakeRunContext


def _ctx(params: dict[str, Any], *, provider: str = "fake") -> FakeRunContext:
    profile: dict[str, Any] = {
        "id": str(uuid.uuid5(uuid.NAMESPACE_OID, provider)),
        "name": "billed default",
        "provider": provider,
        "model": "some-model",
        "params": {},
        "api_key": None,
        "is_default": True,
    }
    return FakeRunContext(params=params, model_profiles={"billed default": profile})


def _provider_frame(cost: Any) -> None:
    """What litellm's OpenRouter chunk parser does with the provider's own frame:
    the capture box gets its `cost`. The node trusts only this, not `usage.cost`
    (litellm 1.101 puts its own estimate there when the provider priced nothing)."""
    box = openrouter_cost._CURRENT.get()
    if box is not None and cost is not None:
        box.raw = cost


class _BilledRouter:
    """A Router whose final frame carries OpenRouter's `cost`, on the provider's
    frame (the capture) and on the usage frame litellm hands back."""

    def __init__(self, cost: Any) -> None:
        self.cost = cost

    async def acompletion(self, **kwargs: Any) -> Any:
        async def gen() -> Any:
            yield SimpleNamespace(
                choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))], usage=None
            )
            _provider_frame(self.cost)
            yield SimpleNamespace(
                choices=[],
                usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4, cost=self.cost),
            )

        return gen()


async def test_the_streamed_cost_frame_reaches_report_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: _BilledRouter(0.00042))
    ctx = _ctx({"prompt": "ping"})
    await LlmChatNode().execute(ctx)
    [record] = ctx.usage
    assert record["cost_usd"] == Decimal("0.00042")
    assert (record["tokens_in"], record["tokens_out"]) == (9, 4)


async def test_a_provider_that_offers_no_cost_reports_none_not_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`None` falls through to the rest of the ladder. A zero would stop it,
    and would be indistinguishable from a genuinely free call."""
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: _BilledRouter(None))
    ctx = _ctx({"prompt": "ping"})
    await LlmChatNode().execute(ctx)
    assert ctx.usage[0]["cost_usd"] is None


async def test_the_last_usage_frame_wins_so_a_repeat_never_doubles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _RepeatingRouter:
        async def acompletion(self, **kwargs: Any) -> Any:
            async def gen() -> Any:
                _provider_frame(0.001)
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))],
                    usage=SimpleNamespace(prompt_tokens=5, completion_tokens=1, cost=0.001),
                )
                _provider_frame(0.002)
                yield SimpleNamespace(
                    choices=[],
                    usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4, cost=0.002),
                )

            return gen()

    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: _RepeatingRouter())
    ctx = _ctx({"prompt": "ping"})
    await LlmChatNode().execute(ctx)
    assert ctx.usage[0]["cost_usd"] == Decimal("0.002")


def test_the_float_is_read_through_str_not_decimal_of_float() -> None:
    """`Decimal(0.1)` is 0.1000000000000000055511151231257827; `Decimal("0.1")`
    is 0.1. The ledger stores ten decimals, so the difference is visible."""
    assert billed_cost(0.1) == Decimal("0.1")


@pytest.mark.parametrize("value", [None, "", "not-a-number", float("nan"), -1.0, True])
def test_a_figure_that_is_not_a_usable_cost_is_no_figure(value: Any) -> None:
    """A bad value must fall through to the ladder, never poison the ledger.
    `True` is in here because `bool` is an `int` and would price at $1."""
    assert billed_cost(value) is None


def test_the_non_streaming_cost_lives_in_litellm_s_hidden_header() -> None:
    """LiteLLM parks the non-streamed figure in `_hidden_params` instead of on
    `usage`, so the two shapes need two readers."""
    response = SimpleNamespace(
        _hidden_params={"additional_headers": {"llm_provider-x-litellm-response-cost": 0.00007}}
    )
    assert billed_cost_of_response(response) == Decimal("0.00007")


@pytest.mark.parametrize(
    "response",
    [
        SimpleNamespace(),
        SimpleNamespace(_hidden_params=None),
        SimpleNamespace(_hidden_params={}),
        SimpleNamespace(_hidden_params={"additional_headers": {}}),
        SimpleNamespace(_hidden_params={"additional_headers": None}),
    ],
)
def test_a_response_without_the_header_is_unpriced_here(response: Any) -> None:
    assert billed_cost_of_response(response) is None


async def test_embed_reports_the_billed_cost_of_a_non_streamed_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _EmbeddingRouter:
        async def aembedding(self, **kwargs: Any) -> Any:
            return SimpleNamespace(
                data=[{"embedding": [0.1, 0.2]}],
                usage=SimpleNamespace(prompt_tokens=12),
                _hidden_params={
                    "additional_headers": {"llm_provider-x-litellm-response-cost": 0.000015}
                },
            )

    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: _EmbeddingRouter())
    ctx = _ctx({"text": "hello"}, provider="openrouter")
    await EmbedNode().execute(ctx)
    [record] = ctx.usage
    assert record["cost_usd"] == Decimal("0.000015")
    assert record["tokens_in"] == 12


async def test_a_failover_does_not_carry_the_dead_candidate_s_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each candidate in a route starts from nothing. A cost read from a
    provider that then failed before its first token belongs to no call, and
    billing it to the candidate that actually answered would be a fabrication."""

    class _BillsThenFails:
        async def acompletion(self, **kwargs: Any) -> Any:
            async def gen() -> Any:
                yield SimpleNamespace(
                    choices=[],
                    usage=SimpleNamespace(prompt_tokens=99, completion_tokens=99, cost=9.99),
                )
                raise RuntimeError("provider down")

            return gen()

    class _Answers:
        async def acompletion(self, **kwargs: Any) -> Any:
            async def gen() -> Any:
                yield SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))],
                    usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1),
                )

            return gen()

    routers: dict[str, Any] = {"cheap": _BillsThenFails(), "smart": _Answers()}
    monkeypatch.setattr(ai_nodes, "build_router", lambda profiles: routers[profiles[0].name])
    ctx = FakeRunContext(
        params={"prompt": "ping", "model_tier": "balanced"},
        model_profiles={
            name: {
                "id": str(uuid.uuid5(uuid.NAMESPACE_OID, name)),
                "name": name,
                "provider": "fake",
                "model": "fakemodel",
                "params": {},
                "api_key": None,
                "is_default": False,
            }
            for name in ("cheap", "smart")
        },
        model_collections={"balanced": ["cheap", "smart"]},
    )

    await LlmChatNode().execute(ctx)
    [record] = ctx.usage
    assert record["cost_usd"] is None
    assert (record["tokens_in"], record["tokens_out"]) == (2, 1)
