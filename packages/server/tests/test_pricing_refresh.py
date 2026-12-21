"""`tamtree pricing refresh` against a real Postgres.

The property worth pinning is the one an operator is trusting when they put
this on a cron: **a negotiated rate is never overwritten**. Everything else the
refresh does is recoverable by running it again; that one is not.

litellm's real cost map is the input, so the assertions are about *provenance
and precedence*, never about a particular vendor's price — a test that pinned
Anthropic's rate would fail the next time Anthropic changed it, which is the
whole reason this command exists.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tamtree_server.models.pricing_refresh import _catalog_rates, refresh_catalog_pricing

#: Candidate models to run the refresh against. Discovered rather than pinned:
#: the whole point of `tamtree pricing refresh` is that the catalog's contents
#: move, so a test naming one model is a test that fails on a litellm upgrade
#: for a reason that has nothing to do with this code. The first candidate the
#: installed map can actually price wins.
_CANDIDATE_MODELS = (
    ("openai", "gpt-4o"),
    ("anthropic", "claude-sonnet-4-5"),
    ("openai", "gpt-4o-mini"),
)


def _a_priced_model() -> tuple[str, str]:
    for provider, model in _CANDIDATE_MODELS:
        if _catalog_rates(provider, model) is not None:
            return provider, model
    pytest.skip("the installed litellm cost map prices none of the candidate models")


async def _seed_workspace(engine: AsyncEngine, label: str) -> str:
    workspace_id = str(uuid.uuid4())
    async with engine.begin() as conn:
        await conn.execute(
            text("INSERT INTO workspaces (id, name, slug) VALUES (:id, :name, :slug)"),
            {"id": workspace_id, "name": label, "slug": f"{label}-{uuid.uuid4().hex[:10]}"},
        )
    return workspace_id


async def _seed_profile(engine: AsyncEngine, workspace_id: str, provider: str, model: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_profiles (workspace_id, name, provider, model)"
                " VALUES (:ws, :name, :provider, :model)"
            ),
            {
                "ws": workspace_id,
                "name": f"{model}-{uuid.uuid4().hex[:8]}",
                "provider": provider,
                "model": model,
            },
        )


async def _price_row(engine: AsyncEngine, provider: str, model: str) -> dict[str, object] | None:
    async with engine.begin() as conn:
        row = (
            await conn.execute(
                text(
                    "SELECT input_per_1k, output_per_1k, source FROM model_pricing"
                    " WHERE provider = :provider AND model = :model"
                ),
                {"provider": provider, "model": model},
            )
        ).first()
    return None if row is None else dict(row._mapping)


async def _drop_price(engine: AsyncEngine, provider: str, model: str) -> None:
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM model_pricing WHERE provider = :provider AND model = :model"),
            {"provider": provider, "model": model},
        )


@pytest.mark.asyncio
async def test_refresh_never_overwrites_an_operator_rate(admin_engine: AsyncEngine) -> None:
    """The guarantee the whole command rests on. A negotiated rate is the one
    pricing input Tamtree cannot derive, and a nightly job that replaced it
    with a list price would undo it silently and repeatedly."""
    workspace_id = await _seed_workspace(admin_engine, "refresh-operator")
    provider, model = _a_priced_model()
    await _drop_price(admin_engine, provider, model)
    await _seed_profile(admin_engine, workspace_id, provider, model)
    async with admin_engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO model_pricing (provider, model, input_per_1k, output_per_1k, source)"
                " VALUES (:provider, :model, 0.000001, 0.000002, 'operator')"
            ),
            {"provider": provider, "model": model},
        )

    result = await refresh_catalog_pricing(admin_engine)

    row = await _price_row(admin_engine, provider, model)
    assert row is not None
    assert row["source"] == "operator"
    assert float(row["input_per_1k"]) == 0.000001  # type: ignore[arg-type]
    assert result.kept_operator >= 1
    await _drop_price(admin_engine, provider, model)


@pytest.mark.asyncio
async def test_refresh_adds_a_catalog_row_for_a_configured_model(
    admin_engine: AsyncEngine,
) -> None:
    """A model the deployment runs and the book has never heard of gets a rate,
    labelled `catalog` so it keeps reporting as an estimate."""
    workspace_id = await _seed_workspace(admin_engine, "refresh-catalog")
    provider, model = _a_priced_model()
    await _drop_price(admin_engine, provider, model)
    await _seed_profile(admin_engine, workspace_id, provider, model)

    await refresh_catalog_pricing(admin_engine)

    row = await _price_row(admin_engine, provider, model)
    assert row is not None, f"the catalog priced {provider}/{model} a moment ago"
    assert row["source"] == "catalog"
    assert float(row["input_per_1k"]) > 0  # type: ignore[arg-type]
    await _drop_price(admin_engine, provider, model)


@pytest.mark.asyncio
async def test_refresh_reports_the_models_it_could_not_price(
    admin_engine: AsyncEngine,
) -> None:
    """The number an operator actually needs: models this deployment runs that
    not even the catalog can price, so somebody has to type a rate."""
    workspace_id = await _seed_workspace(admin_engine, "refresh-unknown")
    provider, model = "acme", "no-such-model-anywhere"
    await _seed_profile(admin_engine, workspace_id, provider, model)

    result = await refresh_catalog_pricing(admin_engine)

    assert (provider, model) in result.unknown
    assert await _price_row(admin_engine, provider, model) is None
    assert "cannot price" in result.summary()


@pytest.mark.asyncio
async def test_refresh_is_idempotent(admin_engine: AsyncEngine) -> None:
    """It runs on a cron, so the second run must be a no-op rather than a
    stream of `updated` rows that make a log look like something changed."""
    workspace_id = await _seed_workspace(admin_engine, "refresh-twice")
    provider, model = _a_priced_model()
    await _drop_price(admin_engine, provider, model)
    await _seed_profile(admin_engine, workspace_id, provider, model)

    await refresh_catalog_pricing(admin_engine)
    second = await refresh_catalog_pricing(admin_engine)

    assert second.added == 0
    assert second.updated == 0
    assert second.unchanged >= 1
    await _drop_price(admin_engine, provider, model)
