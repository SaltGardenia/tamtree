"""One writer for `usage_ledger`, and the vocabulary of node-id namespaces.

Before this module the same `INSERT … WHERE NOT EXISTS` was hand-written in
three places (`runstore.record_step`, `host_services.ledger`,
`knowledge_indexing.ledger_embedding`), and five modules that spend real money
— guardrails, evals, skill generation, the Composer, code generation — wrote
nothing at all. Guardrails run on **every** run, so that was the largest hidden
line item in the product.

Two things this file fixes that a fourth copy would not:

**`run_id` is optional here.** `host.ledger`'s `UsageEntry` requires one, which
suits a plugin ledgering inside a step and suits nothing else. Authoring spend —
generating a skill, asking the Composer, generating code — happens outside any
run, and knowledge ingest already writes `run_id IS NULL` rows for the same
reason. Forcing a synthetic run id would have made those rows joinable to a run
that does not exist.

**Rows are priced here, not by the caller.** None of these five gateways has a
models seam; each has an engine and a token count. Leaving pricing to them left
every gateway row `NULL` forever — honest, and useless. `record_usage`
walks `tamtree_kernel.pricing.resolve_cost` itself, so a guardrail check and an
agent step land on the same ladder and are labelled with the same vocabulary.

**The node-id namespaces are declared, not improvised.** The dedupe guard is
`(run_id, node_id, attempt)`, so a namespace that collides silently drops the
second row's spend and a namespace that is accidentally unique per call defeats
the guard entirely. They are constants here so both properties are inspectable
in one place.

`attempt` (decision 5) is a step-retry counter and every writer here leaves it
at its default of 1: none of these gateways runs under a Temporal retry policy
that would re-spend under the same node id, so for them the key is the
`(run_id, node_id)` pair it has always been.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from tamtree_kernel.pricing import CostSource, PriceRow, resolve_cost

from tamtree_server.db.tenant import set_tenant
from tamtree_server.platform.telemetry import record_soft_failure

logger = logging.getLogger(__name__)

# Node-id namespaces. Each must be stable across an at-least-once
# retry of the same logical work and distinct from every other namespace —
# that is what makes the `NOT EXISTS` guard both idempotent and non-lossy.
NS_GUARDRAIL = "guardrail"
NS_EVAL = "eval"
NS_SKILLGEN = "skillgen"
NS_COMPOSER = "composer"
NS_CODEGEN = "codegen"
# An ephemeral Test step — editor spend with no run.
NS_STEP_TEST = "steptest"
NS_SCHEMA_INFER = "schema-infer"


def node_id(namespace: str, *parts: str) -> str:
    """`namespace:part:part` — the ledger's dedupe key for non-step spend."""
    return ":".join([namespace, *(str(part) for part in parts)])


async def record_usage(
    engine: AsyncEngine,
    *,
    workspace_id: str,
    node_id: str,
    provider: str = "",
    model: str = "",
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost_usd: Decimal | float | None = None,
    cost_source: str | None = None,
    run_id: str | None = None,
) -> None:
    """Append one `usage_ledger` row.

    **Best-effort by contract**, like every other ledger writer in the codebase:
    a failed write is logged and swallowed. Losing a cost row must never be the
    reason a guardrail check, an eval or a generated skill fails — the user
    would lose the work over the accounting for it.

    A call with no tokens is a no-op. Callers that *made* a model call and got
    no usage back should say so in their own logs, the way `harness.py` does for
    a crew segment; a zero row here would be indistinguishable from an
    unpriced one.

    `cost_usd` defaults to `None`, not `0`. Writing a zero for a call
    nobody priced said "this was free" when what happened was "nobody priced
    it"; `NULL` says the second, and `cost_source` names which rung of
    `tamtree_kernel.pricing.resolve_cost` produced the figure.

    **This writer prices its own rows.** None of the five gateways has a models
    seam to price through — they are server-side call sites with an engine and
    nothing else — so leaving it to the caller left every one of them writing
    `NULL` forever, which is honest and useless. Guardrails fire on *every*
    run, so that was the largest unpriced line item left in the product.
    `cost_usd` passed in is therefore the provider's **billed** figure and
    short-circuits the ladder; omitted, this walks the same ladder the engine's
    `_price_usage` does — the workspace's `model_pricing` row, then `free`, then
    litellm's catalog, then `unpriced`.

    One rung is missing here that the engine has: a profile pointed at a local
    `base_url` prices at the public rate rather than `free`, because a gateway
    reports a provider and a model and not the URL it called. That is the same
    open `is_local` hole `resolve_cost` documents, not a new one.
    """
    if not (tokens_in or tokens_out):
        return
    if cost_usd is None and cost_source is None:
        cost_usd, cost_source = await _price(
            engine,
            workspace_id=workspace_id,
            provider=provider,
            model=model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
        )
    elif cost_source is None:
        # A caller that hands over a figure got it from the provider.
        cost_source = "billed"
    try:
        async with engine.begin() as conn:
            await set_tenant(conn, workspace_id)
            await conn.execute(
                text(
                    "INSERT INTO usage_ledger (workspace_id, run_id, node_id,"
                    " provider, model, tokens_in, tokens_out, cost_usd,"
                    " cost_source)"
                    " SELECT :ws, :run_id, :node_id, :provider, :model,"
                    " :tokens_in, :tokens_out, :cost_usd, :cost_source"
                    " WHERE NOT EXISTS (SELECT 1 FROM usage_ledger"
                    # `IS NOT DISTINCT FROM`, not `=`: these rows carry a NULL
                    # `run_id` whenever the spend happened outside a run, and
                    # `NULL = NULL` is NULL — with `=` the guard would always
                    # pass and stop deduplicating for exactly those rows.
                    " WHERE run_id IS NOT DISTINCT FROM :run_id"
                    " AND node_id = :node_id AND workspace_id = :ws)"
                ),
                {
                    "ws": workspace_id,
                    "run_id": run_id,
                    "node_id": node_id,
                    "provider": provider,
                    "model": model,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "cost_usd": cost_usd,
                    "cost_source": cost_source,
                },
            )
    except Exception as exc:  # never fail a caller over a cost row
        logger.warning("usage_ledger write failed for %s: %s", node_id, exc)
        record_soft_failure("money.usage_ledger")


async def _price(
    engine: AsyncEngine,
    *,
    workspace_id: str,
    provider: str,
    model: str,
    tokens_in: int,
    tokens_out: int,
) -> tuple[Decimal | None, CostSource]:
    """Walk the ladder for one gateway row.

    In its own transaction, ahead of the insert, rather than sharing the
    writer's: a statement that raises poisons the transaction it ran in, and a
    price book that is unreadable must cost us the *price*, never the row.
    """
    listed: PriceRow | None = None
    listed_source: CostSource = "listed"
    try:
        async with engine.begin() as conn:
            row = await _listed_price(conn, provider, model)
        if row is not None:
            listed, listed_source = row
    except Exception as exc:
        logger.warning("model_pricing read failed for %s/%s: %s", provider, model, exc)
    try:
        return resolve_cost(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            provider=provider,
            model=model,
            listed=listed,
            listed_source=listed_source,
        )
    except Exception as exc:  # a negative token count, or a broken catalog
        logger.warning("pricing failed for %s/%s: %s", provider, model, exc)
        return None, "unpriced"


async def _listed_price(
    conn: AsyncConnection, provider: str, model: str
) -> tuple[PriceRow, CostSource] | None:
    """This model's price-book row, and what kind of row it is.

    `model_pricing` is global, not workspace-scoped, which is why this
    takes no workspace id — the same read `modelresolver.resolve_pricing` does,
    reachable from a plain connection so a gateway needs no models seam.

    The source rides along because a refreshed catalog rate sits in this
    table beside rates a person typed, and pricing at `listed` because of where
    the number was found would count an estimate as exact.
    """
    if not provider or not model:
        return None
    row = (
        await conn.execute(
            text(
                "SELECT input_per_1k, output_per_1k, source FROM model_pricing"
                " WHERE provider = :provider AND model = :model LIMIT 1"
            ),
            {"provider": provider, "model": model},
        )
    ).first()
    if row is None:
        return None
    rates: PriceRow = {"input_per_1k": row.input_per_1k, "output_per_1k": row.output_per_1k}
    return rates, ("catalog" if row.source == "catalog" else "listed")
