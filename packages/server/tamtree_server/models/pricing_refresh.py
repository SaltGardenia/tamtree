"""Pull today's public catalog rates into `model_pricing`.

The catalog rung of `tamtree_kernel.pricing.resolve_cost` reads litellm's cost map
straight out of the installed wheel — `pin_catalog()` makes sure of it, so a
worker start is never a call to a third party. The cost of that pin is
staleness: the map only moves when the wheel does, and vendors reprice more
often than this product releases.

This is the other half of that trade. It walks the models a deployment has
actually used, asks litellm what each costs *now*, and writes the answer into
`model_pricing` as a `catalog`-sourced row. Three properties make it safe to
run on a schedule:

**It never touches an operator's row.** `source = 'operator'` is a rate somebody
negotiated, and it is the only pricing input Tamtree cannot derive. The upsert's
`WHERE source = 'catalog'` clause is the whole guarantee; without it a nightly
job would quietly replace a discount with a list price.

**A refreshed row stays an estimate.** It resolves at the `catalog` rung, not
`listed`, so `cost_bands` keeps counting it as *estimated*. Landing in this
table changes where the number is read from and how visible it is — not how
much it is trusted.

**It only prices what is used.** litellm's map has thousands of entries and
copying it wholesale would bury the handful of rows an operator cares about in
a screen they can no longer read. The candidate set is the models this
deployment has configured (`model_profiles`) or actually called
(`usage_ledger`), which is also exactly the set where a stale rate costs money.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_kernel.pricing import catalog_rates, pin_catalog

logger = logging.getLogger(__name__)

__all__ = ["RefreshResult", "refresh_catalog_pricing"]

pin_catalog()

#: litellm quotes per *token*; `model_pricing` is per 1,000 of them.
_PER_1K = Decimal(1000)

#: The models worth pricing: configured, or actually called. `usage_ledger` is
#: partitioned by `created_at`, so the window is bounded rather than a full scan
#: — a model nothing has touched in a year does not need today's rate.
_CANDIDATES = (
    "SELECT DISTINCT provider, model FROM model_profiles"
    " WHERE provider <> '' AND model <> ''"
    " UNION"
    " SELECT DISTINCT provider, model FROM usage_ledger"
    " WHERE provider <> '' AND model <> ''"
    "   AND created_at >= now() - make_interval(days => :days)"
)

#: Insert a catalog rate, or update the one already there — but only if the row
#: it would overwrite is also the catalog's. `DO UPDATE ... WHERE` is what makes
#: an operator's row untouchable: the conflict is absorbed and nothing changes.
_UPSERT = (
    "INSERT INTO model_pricing (provider, model, input_per_1k, output_per_1k, source)"
    " VALUES (:provider, :model, :input, :output, 'catalog')"
    " ON CONFLICT (provider, model) DO UPDATE"
    " SET input_per_1k = EXCLUDED.input_per_1k,"
    "     output_per_1k = EXCLUDED.output_per_1k,"
    "     updated_at = now()"
    " WHERE model_pricing.source = 'catalog'"
    "   AND (model_pricing.input_per_1k IS DISTINCT FROM EXCLUDED.input_per_1k"
    "        OR model_pricing.output_per_1k IS DISTINCT FROM EXCLUDED.output_per_1k)"
    " RETURNING (xmax = 0) AS inserted"
)


@dataclass(frozen=True)
class RefreshResult:
    """What a refresh did, in the terms an operator reading the log cares about.

    `unknown` is the interesting number: those are the models this deployment
    runs that even the catalog cannot price, and every one of them is a row
    somebody has to type by hand before its spend appears in a total.
    """

    considered: int
    added: int
    updated: int
    unchanged: int
    kept_operator: int
    unknown: tuple[tuple[str, str], ...]

    def summary(self) -> str:
        parts = [
            f"{self.considered} model(s) considered",
            f"{self.added} added",
            f"{self.updated} updated",
            f"{self.unchanged} already current",
            f"{self.kept_operator} left alone (priced by an operator)",
        ]
        if self.unknown:
            names = ", ".join(f"{p}/{m}" for p, m in self.unknown[:5])
            more = f" (+{len(self.unknown) - 5} more)" if len(self.unknown) > 5 else ""
            parts.append(f"{len(self.unknown)} the catalog cannot price: {names}{more}")
        return "; ".join(parts)


def _catalog_rates(provider: str, model: str) -> tuple[Decimal, Decimal] | None:
    """litellm's per-1K rates for one model, under the key shapes its map uses.

    Reads `tamtree_kernel.pricing.catalog_rates` — the same seam `resolve_cost`'s
    catalog rung reads, so this and the ladder agree by construction about what
    the catalog says and which key shape said it. That seam prices from a copy
    of litellm's map frozen before any Router can poison it; this function used
    to call `cost_per_token` against the live map and had the bug in a sharper
    form than the ladder did, because a poisoned first key returned a zero and
    it **gave up** rather than trying the next shape — reporting every routed
    model as one the catalog cannot price.

    A model litellm knows but prices at nothing never reaches here: a zero-rate
    entry is not admitted to the snapshot at all. That is deliberate and
    unchanged in effect — `resolve_cost` answers a genuinely free provider at
    its own `free` rung, and writing a zero row here would shadow an exact
    `free` with a `catalog`-estimated rate.
    """
    rates = catalog_rates(provider, model)
    if rates is None:
        return None
    input_per_token, output_per_token = rates
    return (
        (input_per_token * _PER_1K).quantize(Decimal("0.000001")),
        (output_per_token * _PER_1K).quantize(Decimal("0.000001")),
    )


async def refresh_catalog_pricing(engine: AsyncEngine, *, days: int = 90) -> RefreshResult:
    """Write today's catalog rates for the models this deployment uses.

    Runs on the owner/admin engine: `model_pricing` is global and has no RLS,
    and the candidate scan spans every workspace deliberately — the price book
    is deployment-wide, so a model one workspace uses is priced for all of them.
    """
    async with engine.begin() as conn:
        candidates = [
            (str(row.provider), str(row.model))
            for row in (await conn.execute(text(_CANDIDATES), {"days": days})).all()
        ]

    added = updated = unchanged = kept = 0
    unknown: list[tuple[str, str]] = []
    for provider, model in candidates:
        rates = _catalog_rates(provider, model)
        if rates is None:
            unknown.append((provider, model))
            continue
        async with engine.begin() as conn:
            row = (
                await conn.execute(
                    text(_UPSERT),
                    {
                        "provider": provider,
                        "model": model,
                        "input": rates[0],
                        "output": rates[1],
                    },
                )
            ).first()
            if row is None:
                # The conflict was absorbed: either an operator owns this row,
                # or the catalog row already says exactly this. Which of the two
                # needs a second look, and it is a cheap one.
                owner = (
                    await conn.execute(
                        text(
                            "SELECT source FROM model_pricing"
                            " WHERE provider = :provider AND model = :model"
                        ),
                        {"provider": provider, "model": model},
                    )
                ).scalar_one_or_none()
                if owner == "operator":
                    kept += 1
                else:
                    unchanged += 1
            elif row.inserted:
                added += 1
            else:
                updated += 1

    result = RefreshResult(
        considered=len(candidates),
        added=added,
        updated=updated,
        unchanged=unchanged,
        kept_operator=kept,
        unknown=tuple(unknown),
    )
    logger.info("model pricing refresh: %s", result.summary())
    return result
