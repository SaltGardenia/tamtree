"""The one definition of the three numbers a spend rollup reports.

A single total cannot be honest any more. A ledger row records *which
rung of the pricing ladder* priced it (`tamtree_kernel.pricing.COST_SOURCES`), and
those rungs are not equally trustworthy:

- **exact** — `billed` (the provider's own figure), `listed` (the workspace's
  own price row) and `free` (a provider that never bills, an exact zero).
- **estimated** — `catalog`, a public rate map that is close but not the bill.
- **neither** — `unpriced`: tokens were spent and nothing could price them.
  Their cost is `NULL`, so they sum to nothing and would otherwise vanish. The
  count is the whole point: it is what stops a total *understating* spend
  silently, which is the bug these bands exist to kill.

Rows written before carry `cost_source IS NULL` — "predates cost sourcing".
They are split by whether they spent tokens: a NULL-source row with tokens is
an unpriced call (the predicate migration 0094 documents); a NULL-source cost
lands in **estimated**, not exact, because nothing recorded where it came from
and claiming precision for it is the same overreach in the other direction.

`cost_exact + cost_estimated` is therefore always the old single total, to the
cent — no money moves, it is only labelled.

Plain SQL fragments rather than a query builder: every caller here composes
`text()` strings by hand, and the four rollups drifting apart is precisely what
one shared definition prevents.
"""

__all__ = ["UNPRICED_PREDICATE", "cost_band_columns"]

#: Sources whose figure is the real one.
_EXACT = "('billed', 'listed', 'free')"

#: A row that spent tokens nothing could price.
#:
#: Two narrowings on migration 0094's wording, both in the same direction — do
#: not count a row we cannot show went unpriced:
#:
#: - *spent tokens*: most NULL-sourced history is steps that never called a
#:   model, and labelling those "unpriced" would inflate the very number that
#:   exists to be trusted;
#: - *and recorded no cost*: a legacy row carrying a real figure was priced by
#:   the code of its day. Its provenance is unknown — which is why it lands in
#:   `cost_estimated` — but it is not missing.
#:
#: A legacy row with tokens and a zero cost is the live bug's own footprint and
#: is counted. It might have been a genuinely free provider; "we do not know"
#: is the honest reading of history and the conservative one.
UNPRICED_PREDICATE = (
    "{p}cost_source = 'unpriced'"
    " OR ({p}cost_source IS NULL AND ({p}tokens_in > 0 OR {p}tokens_out > 0)"
    " AND COALESCE({p}cost_usd, 0) = 0)"
)


def cost_band_columns(alias: str = "") -> str:
    """The three columns — `cost_exact`, `cost_estimated`, `unpriced_calls`.

    `alias` is the `usage_ledger` alias in the caller's FROM clause (`"u"` for
    a join, empty for a bare table). A "call" is a ledger row, which is one
    step's spend on one model — not one HTTP request to the provider.
    """
    p = f"{alias}." if alias else ""
    unpriced = UNPRICED_PREDICATE.format(p=p)
    return (
        f"COALESCE(SUM({p}cost_usd) FILTER (WHERE {p}cost_source IN {_EXACT}), 0)"
        " AS cost_exact,"
        f" COALESCE(SUM({p}cost_usd) FILTER ("
        f"WHERE {p}cost_source = 'catalog' OR {p}cost_source IS NULL), 0)"
        " AS cost_estimated,"
        f" COUNT(*) FILTER (WHERE {unpriced}) AS unpriced_calls"
    )
