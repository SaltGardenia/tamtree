"""The catalog rung must survive a LiteLLM Router existing in the process.

`Router.__init__` calls `register_model` on every deployment, which inserts
that deployment's model key into the **process-global** `litellm.model_cost`
with zero rates whenever litellm's built-in map has never heard of it. The
pricing ladder read that same map, so in a worker or API process — the only
processes that both build a Router and price usage — `provider/model` stopped
raising and started answering `$0`, labelled `catalog`.

That label is what made it expensive. `cost_bands` counts `catalog` as
estimated spend, `budgets.unpriced_block_count` cannot see it, and the UI
prints **free** over it, so 19 ledger rows carrying 464,710 real tokens read
`$0.00` for ten days across three surfaces without one test failing.

None could have failed: every test of the rung — including this file's
neighbour, `test_pricing_ladder.py` — priced in a bare process, and the
poisoning is invisible unless a Router is built first. So these tests build
one, and assert the map really is poisoned (for the unpriceable model, since
litellm 1.101) before asserting the price is not.
"""

from decimal import Decimal

import pytest
from tamtree_kernel.pricing import catalog_rates, resolve_cost

pytest.importorskip("litellm.router", reason="litellm ships with packages/ai")

#: The two shapes from the incident: a model the catalog can price under a
#: later key shape, and one it cannot price at all. Both were answered `$0`.
PRICED = "openai/gpt-4o-mini"
UNKNOWN = "minimax/minimax-m3:exacto"


@pytest.fixture(scope="module", autouse=True)
def router() -> object:
    """A Router over OpenRouter-shaped deployments, built once for the module.

    Mocking `cost_per_token` reproduces nothing: the defect is what a real
    `Router.__init__` does to real global state, so the Router has to be real.
    It is never called — construction alone is what poisons the map.

    The poisoning outlives this module (the map is global and litellm offers no
    way back), which is deliberate: every other pricing test in the session
    then runs against a poisoned map too, the condition under which the ladder
    shipped broken.
    """
    from litellm.router import Router

    return Router(
        model_list=[
            {
                "model_name": name,
                "litellm_params": {"model": f"openrouter/{name}", "api_key": "test-key"},
            }
            for name in (PRICED, UNKNOWN)
        ],
        disable_cooldowns=True,
    )


def test_the_router_still_registers_an_unpriceable_deployment_without_rates() -> None:
    """The precondition, asserted so the tests below cannot go quietly vacuous.

    A model litellm cannot price is still inserted into the global map with no
    rates, which is the entry that made the ladder answer `$0`. If a future
    litellm stops doing this, this fails and says so — the moment to ask whether
    the snapshot is still earning its import.
    """
    import litellm

    entry = litellm.model_cost.get(f"openrouter/{UNKNOWN}")
    assert entry is not None, f"openrouter/{UNKNOWN} was not registered by the Router"
    assert not entry.get("input_cost_per_token")
    assert not entry.get("output_cost_per_token")


def test_the_router_now_registers_a_model_litellm_knows_with_its_rates() -> None:
    """Upstream, pinned: up to litellm 1.100.5 the Router also zeroed a model it
    could price under another key (`openai/gpt-4o-mini`, the incident row). From
    1.101 it registers that model with its real rates. The catalog tests below
    still hold either way; this one fails if the zeroing comes back.
    """
    import litellm

    entry = litellm.model_cost.get(f"openrouter/{PRICED}")
    assert entry is not None, f"openrouter/{PRICED} was not registered by the Router"
    assert entry.get("input_cost_per_token")
    assert entry.get("output_cost_per_token")


def test_catalog_still_prices_a_known_model_after_a_router_exists() -> None:
    """The headline regression: this returned `(0, "catalog")` for ten days.

    The figure is the one the rung returns in a bare process — 935 in / 538 out
    of `gpt-4o-mini`, the exact call from the ledger row that started this. The
    poisoned key (`openrouter/openai/gpt-4o-mini`) is skipped because it is not
    in the snapshot, and the vendor's own key prices it.
    """
    cost, source = resolve_cost(tokens_in=935, tokens_out=538, provider="openrouter", model=PRICED)
    assert source == "catalog"
    assert cost == Decimal("0.0004630500")


def test_a_model_the_catalog_cannot_price_stays_unpriced_after_a_router_exists() -> None:
    """The half that flipped silently, and the more dangerous one.

    `unpriced` is a gap the budget gate can count; a `catalog` zero is spend
    the product believes it measured. 315,426 input tokens went through this
    path at $0.
    """
    cost, source = resolve_cost(
        tokens_in=315_426, tokens_out=100, provider="openrouter", model=UNKNOWN
    )
    assert source == "unpriced"
    assert cost is None


def test_catalog_rates_skips_the_poisoned_key_for_the_vendors_own() -> None:
    """The seam `tamtree pricing refresh` shares with the ladder.

    It had the same bug in a sharper form: a zero on the first key shape made
    it give up rather than walk on, so every routed model was reported as one
    the catalog cannot price.
    """
    rates = catalog_rates("openrouter", PRICED)
    assert rates is not None
    input_rate, output_rate = rates
    assert input_rate > 0 and output_rate > 0
    assert catalog_rates("openrouter", UNKNOWN) is None


def test_a_free_provider_is_still_free_not_unpriced() -> None:
    """Reject-zero must not turn an exact zero into a gap. It cannot: the `free`
    rung sits above the catalog one, so no true zero reaches the snapshot."""
    for provider in ("fake", "ollama"):
        cost, source = resolve_cost(
            tokens_in=5000, tokens_out=5000, provider=provider, model="llama3"
        )
        assert source == "free"
        assert cost == Decimal(0)
