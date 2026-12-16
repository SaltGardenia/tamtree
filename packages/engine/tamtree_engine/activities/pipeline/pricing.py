"""Pricing a step's reported model usage."""

from decimal import Decimal
from typing import Any, NamedTuple

from tamtree_kernel.pricing import CostSource, PriceRow, resolve_cost, weakest_source

from tamtree_engine.activities.pipeline.base import _PipelineBase


class _ListedPrice(NamedTuple):
    """A `model_pricing` row as the ladder needs it: the rates, and what the row
    *is*. Carried together because reading the rates without the source is
    exactly how a refreshed catalog estimate would come to be labelled exact."""

    rates: PriceRow
    source: CostSource


class _StepUsage:
    """One step's usage as `_execute_step` prices it — the summed
    `report_usage` records with the (last) provider/model that priced them.

    `cost_usd` is the sum over *records*, not one price applied to a token
    total, and it is `None` when nothing in the step could be priced at all.
    `cost_source` is the weakest rung any record landed on, so a step that
    priced four calls exactly and one not at all is never presented as exact."""

    __slots__ = ("cost_source", "cost_usd", "model", "provider", "tokens_in", "tokens_out")

    def __init__(self) -> None:
        self.tokens_in = 0
        self.tokens_out = 0
        self.cost_usd: Decimal | None = None
        self.cost_source: CostSource | None = None
        self.provider = ""
        self.model = ""


class _Pricing(_PipelineBase):
    """Pricing a step's reported model usage."""

    async def _price_usage(self, records: list[dict[str, Any]]) -> "_StepUsage":
        """Price the step's `report_usage` records **one by one** and sum the
        results, through `resolve_cost`'s ladder.

        This used to sum the tokens first and price the total once against a
        single `(provider, model)` pair. Two things broke that:

        - **A billed cost is per call and cannot be multiplied.** It is what the
          provider charged for one request, discounts already applied; there is
          no rate in it to scale.
        - **A step is not one model.** A failover route can legitimately land on
          two providers inside one step, and an agent loop takes several turns.
          Pricing the token total against whichever `(provider, model)` happened
          to be reported last charged every turn at the last turn's rate.

        The step's `cost_source` is therefore the **weakest** rung any record
        landed on, and `cost_usd` is `None` only when *nothing* in the step
        could be priced — a partially-priced step reports what it does know,
        labelled `unpriced` so nobody reads it as the whole bill.
        """
        usage = _StepUsage()
        listed_by_model: dict[tuple[str, str], _ListedPrice | None] = {}
        costs: list[Decimal] = []
        sources: list[CostSource] = []
        for record in records:
            tokens_in, tokens_out = int(record["tokens_in"]), int(record["tokens_out"])
            billed = record.get("cost_usd")
            usage.tokens_in += tokens_in
            usage.tokens_out += tokens_out
            provider = str(record["provider"] or "")
            model = str(record["model"] or "")
            usage.provider = provider or usage.provider
            usage.model = model or usage.model
            # Every record is a call the node made, so every record is priced —
            # including one with no tokens and no billed figure. That shape is
            # what a speech, video or image generation reports when the
            # provider's price lookup has not answered, and it used to be
            # skipped here as "no spend": no ledger row, no `unpriced` label,
            # and `free` on the run.
            # `resolve_cost` prices it `unpriced`, or `free` for a local provider.
            key = (provider, model)
            if key not in listed_by_model:
                # One price-book read per distinct model, not per record: an
                # agent loop reports a record per turn and they are all the
                # same model.
                listed_by_model[key] = await self._listed_price(provider, model)
            row = listed_by_model[key]
            cost, source = resolve_cost(
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                provider=provider,
                model=model,
                billed_usd=billed if isinstance(billed, Decimal) else None,
                listed=None if row is None else row.rates,
                # A refreshed catalog rate lives in the same table as an
                # operator's own, and must not be promoted to `listed` by
                # having been found there.
                listed_source="listed" if row is None else row.source,
            )
            sources.append(source)
            if cost is not None:
                costs.append(cost)
        if sources:
            usage.cost_source = weakest_source(sources)
            usage.cost_usd = sum(costs, Decimal(0)) if costs else None
        return usage

    async def _listed_price(self, provider: str, model: str) -> "_ListedPrice | None":
        """The workspace's `model_pricing` row, or None when there is no models
        seam at all — the ladder then falls through to `free`/`catalog`, which
        is a better answer than the zero this used to produce.

        `source` defaults to `listed` when the seam does not report one: a
        models seam written before only ever served rates a person typed."""
        if self._ctx.models is None:
            return None
        row = await self._ctx.models.resolve_pricing(provider, model)
        if row is None:
            return None
        source = row.get("source")
        return _ListedPrice(
            rates={
                "input_per_1k": row["input_per_1k"],
                "output_per_1k": row["output_per_1k"],
            },
            source="catalog" if source == "catalog" else "listed",
        )
