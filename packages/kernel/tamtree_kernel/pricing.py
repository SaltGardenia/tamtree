"""Pricing math: tokens → USD against a `model_pricing` row.

Money is `Decimal` end to end — the numeric columns round-trip exactly and step
costs sum without float drift when they roll up to the run. Lives in the sdk
(not `packages/ai`) because the engine's ledger writes ("SDK ledger
contract") price steps without importing the AI layer.

`resolve_cost` is the one resolution ladder: a provider's own **billed**
figure beats the operator's **listed** rate, which beats a public **catalog**
rate, and a model that none of those can price is **unpriced** — `None`, never
a zero. The distinction is the whole point: a zero that means "free" and a zero
that means "we could not price this" are indistinguishable in a sum, which is
how 464,710 real tokens came to be billed at $0.000000.
"""

import os
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

__all__ = [
    "CATALOG_PIN_ENV",
    "COST_SOURCES",
    "CostSource",
    "PriceRow",
    "catalog_keys",
    "catalog_rates",
    "pin_catalog",
    "resolve_cost",
    "snapshot_catalog",
    "step_cost_usd",
    "weakest_source",
]

#: litellm reads this at **import time**: with it set, the cost map is the one
#: bundled in the installed wheel; without it, litellm fetches the map from the
#: network the first time it is imported.
CATALOG_PIN_ENV = "LITELLM_LOCAL_MODEL_COST_MAP"


def pin_catalog() -> None:
    """Pin the catalog rung to the map that shipped with the install.

    A network fetch at import turns *every* worker start into a call to a third
    party: it is a startup dependency for a number that is an estimate anyway
    (the `catalog` rung, by definition not the provider's bill), and when the
    fetch is slow or blocked the worker pays for it before it can run anything.

    The cost is staleness — a pinned map only moves when the wheel does. That
    is the half of the trade this deployment answers elsewhere: `tamtree
    pricing refresh` writes today's catalog rates into `model_pricing` as
    `catalog`-sourced rows, so the effective book is inspectable in the UI and
    refreshable without a release. See `https://docs.tamtree.io/self-hosting/size-and-cost/costs/`.

    `setdefault`, so an operator who wants the fetch can still ask for it by
    setting the variable to anything else. Must run **before** litellm is
    imported anywhere in the process, which is why `tamtree_ai/__init__` calls
    it and why this module — the one that reaches for the catalog — does too.
    """
    os.environ.setdefault(CATALOG_PIN_ENV, "True")


pin_catalog()

#: The catalog rung's own copy of litellm's rate map: `key -> (input_per_token,
#: output_per_token)`. `None` until `snapshot_catalog()` has run.
_CATALOG: dict[str, tuple[Decimal, Decimal]] | None = None


def snapshot_catalog() -> None:
    """Freeze litellm's cost map, so the catalog rung cannot be poisoned.

    `litellm.model_cost` is **process-global and third-party mutable**, and one
    of the things that mutates it is our own router: `Router.__init__` calls
    `register_model` on every deployment, which inserts each routed model's key
    with **zero rates** when litellm's built-in map has never heard of it
    (`register_model: … cache cost fields will default to 0`). A worker or API
    process builds a Router and then prices usage through the same map, so
    `provider/model` — the first shape `catalog_keys` tries — silently stopped
    raising and started answering `$0`. A zero labelled `catalog` is worse than
    no answer at all: `cost_bands` counts it as estimated spend,
    `budgets.unpriced_block_count` cannot see it, and the UI prints **free**
    over real tokens. Ten days of ledger rows read `$0.00` that way.

    So the rung reads a copy taken before any Router can exist, not the live
    map. Two properties do the work:

    * **Taken early.** `packages/ai/tamtree_ai/providers/models.py` calls this at import,
      immediately after it imports litellm and therefore before `build_router`
      — the only place in the codebase a `Router` is constructed — can run. A
      process that never imports the AI layer snapshots lazily on first use,
      which is safe precisely because it has no Router in it either.
    * **Zero-rate entries are not admitted.** Reject-zero, folded into the
      snapshot: an entry with no usable input *or* output rate never enters the
      copy, so even a snapshot taken too late cannot return a poisoned `$0`. It
      falls through to the next key shape, and to `unpriced` if every shape
      fails. A genuinely free provider is answered by the `free` rung *above*
      this one, so no true zero needs this path.

    Rates are flattened to `(input, output)` Decimals at snapshot time rather
    than the entry dicts being copied: litellm's own entries stay mutable and a
    shallow `dict()` copy would still share them. Idempotent — the first call
    wins, later ones are no-ops, so an early snapshot is never overwritten by a
    lazy one.
    """
    global _CATALOG
    if _CATALOG is not None:
        return
    try:
        import litellm
    except ImportError:  # pragma: no cover - litellm ships with packages/ai
        return
    catalog: dict[str, tuple[Decimal, Decimal]] = {}
    for key, entry in dict(litellm.model_cost).items():
        if not isinstance(entry, Mapping):
            continue
        rates = _entry_rates(entry)
        if rates is not None:
            catalog[str(key)] = rates
    _CATALOG = catalog


def _entry_rates(entry: Mapping[str, object]) -> tuple[Decimal, Decimal] | None:
    """One map entry's `(input, output)` per-token rates, or `None`.

    `None` when neither rate is usable — absent, unparseable, or zero. Either
    one alone is enough: an embedding model prices input and has no output
    rate, and that is a real rate card, not a poisoned entry.
    """
    input_rate = _rate(entry.get("input_cost_per_token"))
    output_rate = _rate(entry.get("output_cost_per_token"))
    if not input_rate and not output_rate:
        return None
    return input_rate, output_rate


def _rate(value: object) -> Decimal:
    """A map rate as a Decimal — `0` for anything that is not a finite number.

    Via `str`, never `Decimal(float)`: the map quotes rates as floats and the
    binary noise would land in the ledger as a false twentieth decimal place.
    """
    if value is None or isinstance(value, bool):
        return Decimal(0)
    try:
        rate = Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        return Decimal(0)
    return rate if rate.is_finite() and rate > 0 else Decimal(0)


def catalog_rates(provider: str, model: str) -> tuple[Decimal, Decimal] | None:
    """The catalog's per-**token** `(input, output)` rates for one model.

    The shared seam under both catalog readers — `resolve_cost`'s catalog rung
    and `tamtree pricing refresh` — so the two agree by construction about what
    the catalog says and which key shape said it. Walks `catalog_keys` in
    order and returns the first shape present in the snapshot; `None` when no
    shape is.
    """
    snapshot_catalog()
    catalog = _CATALOG or {}
    for key in catalog_keys(provider, model):
        rates = catalog.get(key)
        if rates is not None:
            return rates
    return None


_PER = Decimal(1000)
_CENT_MICRO = Decimal("0.000001")  # numeric(12,6) — the legacy column scale
#  widens the money columns to numeric(18,10); `resolve_cost` already
# quantizes to that scale so a sub-micro-dollar call survives the round trip.
_SCALE = Decimal("0.0000000001")

type CostSource = Literal["billed", "listed", "catalog", "free", "unpriced"]

#: The ladder `resolve_cost` walks, strongest first.
COST_SOURCES: tuple[CostSource, ...] = ("billed", "listed", "free", "catalog", "unpriced")

#: How much a source is to be *trusted*, most first — which is not the ladder
#: order. `free` is an exact zero, so it belongs beside `billed` here even
#: though `listed` outranks it when both could price the same call. A step that
#: mixes sources reports the weakest one it contains, so a step which
#: priced four calls exactly and one not at all is never presented as exact.
_WEAKNESS: tuple[CostSource, ...] = ("billed", "free", "listed", "catalog", "unpriced")

#: A `model_pricing` row: `{"input_per_1k": Decimal, "output_per_1k": Decimal}`.
type PriceRow = Mapping[str, Decimal]

#: Providers that never bill. `fake` is the dev provider; `ollama` is local.
_FREE_PROVIDERS = frozenset({"fake", "ollama"})


def step_cost_usd(
    tokens_in: int,
    tokens_out: int,
    *,
    input_per_1k: Decimal,
    output_per_1k: Decimal,
) -> Decimal:
    """Cost of one step, quantized to the 6-decimal column scale."""
    if tokens_in < 0 or tokens_out < 0:
        raise ValueError("token counts cannot be negative")
    cost = (Decimal(tokens_in) * input_per_1k + Decimal(tokens_out) * output_per_1k) / _PER
    return cost.quantize(_CENT_MICRO, rounding=ROUND_HALF_UP)


def resolve_cost(
    *,
    tokens_in: int,
    tokens_out: int,
    provider: str,
    model: str,
    billed_usd: Decimal | None = None,
    listed: PriceRow | None = None,
    listed_source: CostSource = "listed",
    is_local: bool = False,
) -> tuple[Decimal | None, CostSource]:
    """Price one model call, returning `(cost, source)`.

    The ladder, strongest first:

    1. **`billed`** — the provider told us what it charged. Returned unchanged,
       with no arithmetic done to it: it already carries caching, BYOK and
       routing discounts (measured 1.8x cheaper than list on this workspace's
       own data).
    2. **`listed`** — a `model_pricing` row. This is where an operator's
       negotiated rate lives, so it wins everywhere a billed figure does not
       exist — which is exactly the direct-vendor case where such rates apply.

       `listed_source` is what the row *is*, not where it was found. A
       scheduled refresh writes public catalog rates into the same table so the
       effective book is one inspectable place; those rows are still estimates
       and must price at `catalog`, or `cost_bands` would count them as exact
       and the estimate would be laundered into a precise-looking figure.
       Defaults to `listed`, so a caller with no notion of row provenance —
       every test fake, and every seam written before — keeps the old
       meaning, which is the right one for a rate a person typed.
    3. **`free`** — the `fake` dev provider, `ollama`, or a profile pointed at a
       local `base_url`. Exactly zero, and labelled so.
    4. **`catalog`** — litellm's public price map.
    5. **`unpriced`** — `(None, "unpriced")`. **Never** `Decimal(0)`: a NULL
       sums to nothing and can be counted, a zero cannot be told from free.

    `free` is checked before `catalog` — a deviation,
    which ordered them the other way. litellm carries a zero row for `ollama/*`
    but knows nothing of `fake`, so the plan's order would have labelled two
    local providers differently for the same zero. `listed` still outranks
    `free`, so an operator who prices their self-hosted capacity gets that.
    """
    if tokens_in < 0 or tokens_out < 0:
        raise ValueError("token counts cannot be negative")

    if billed_usd is not None:
        return _quantize(billed_usd), "billed"

    if tokens_in == 0 and tokens_out == 0:
        # Every rung below `billed` is a per-token rate, and a rate times zero
        # tokens is a `$0` that means "we measured nothing", not "it was free".
        # A speech, video or image generation reports no tokens by nature, and
        # a model in the price book or the catalog would otherwise be charged
        # at exactly zero and rendered `free` — the third time that word was
        # printed over real spend.
        if is_local or provider in _FREE_PROVIDERS:
            return Decimal(0), "free"
        return None, "unpriced"

    if listed is not None:
        return (
            _from_rates(tokens_in, tokens_out, listed["input_per_1k"], listed["output_per_1k"]),
            listed_source,
        )

    if is_local or provider in _FREE_PROVIDERS:
        return Decimal(0), "free"

    catalog = _catalog_cost(tokens_in, tokens_out, provider, model)
    if catalog is not None:
        return catalog, "catalog"

    return None, "unpriced"


def weakest_source(sources: "list[CostSource] | tuple[CostSource, ...]") -> CostSource:
    """The weakest source in a step. Empty means nothing was priced."""
    if not sources:
        return "unpriced"
    return max(sources, key=_WEAKNESS.index)


def _quantize(cost: Decimal) -> Decimal:
    return cost.quantize(_SCALE, rounding=ROUND_HALF_UP)


def _from_rates(
    tokens_in: int, tokens_out: int, input_per_1k: Decimal, output_per_1k: Decimal
) -> Decimal:
    cost = (Decimal(tokens_in) * input_per_1k + Decimal(tokens_out) * output_per_1k) / _PER
    return _quantize(cost)


def _catalog_cost(tokens_in: int, tokens_out: int, provider: str, model: str) -> Decimal | None:
    """litellm's public price map, tried under the key shapes its map uses.

    Priced from `snapshot_catalog`'s frozen copy rather than by calling
    `cost_per_token`, because the live map is mutated under us — see
    `snapshot_catalog` for what does the mutating and what it cost. The
    arithmetic is the same multiplication `cost_per_token` performs for a plain
    prompt/completion pair; the key shapes it resolves are covered by
    `catalog_keys` (verified against litellm 1.91.0 for OpenRouter, OpenAI,
    Anthropic, region-prefixed Bedrock and Azure).

    litellm is not an sdk dependency — it arrives with `packages/ai` and is
    always present in a worker, so the snapshot's import is lazy and a missing
    litellm simply means this rung of the ladder does not exist.
    """
    rates = catalog_rates(provider, model)
    if rates is None:
        return None
    input_rate, output_rate = rates
    return _quantize(Decimal(tokens_in) * input_rate + Decimal(tokens_out) * output_rate)


def catalog_keys(provider: str, model: str) -> list[str]:
    """`provider/model` → `model` → the part of `model` after its own prefix.

    The last shape is what an OpenRouter model needs: it arrives already
    namespaced (`anthropic/claude-sonnet-4.5`), so the vendor's own key is the
    tail. The matrix shows this sequence covers every tested
    shape for Anthropic, OpenAI, Bedrock and Ollama, and 3 of 4 for OpenRouter.

    `provider/model` stays first even though it is the shape the Router
    poisoned: it is also the shape that carries a *reseller's* own rate when
    the catalog has one (`openrouter/anthropic/claude-sonnet-4.5` is a real map
    entry, and what OpenRouter charges is closer to the truth than what the
    vendor lists). What made it dangerous was reading it out of a mutable map,
    which `snapshot_catalog` fixes; the order is right on its own terms.
    """
    candidates = [f"{provider}/{model}" if provider else model, model]
    if "/" in model:
        candidates.append(model.split("/", 1)[1])
    keys: list[str] = []
    for candidate in candidates:
        if candidate and candidate not in keys:
            keys.append(candidate)
    return keys
