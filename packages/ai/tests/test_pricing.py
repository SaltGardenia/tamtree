"""Accept: pricing math tokens→USD unit tests."""

from decimal import Decimal

import pytest
from tamtree_ai.providers.pricing import step_cost_usd


def test_zero_tokens_cost_nothing() -> None:
    assert step_cost_usd(
        0, 0, input_per_1k=Decimal("0.003"), output_per_1k=Decimal("0.015")
    ) == Decimal("0.000000")


def test_sonnet_rates_exact() -> None:
    # 2,000 in + 1,000 out at $0.003/$0.015 per 1k = 0.006 + 0.015
    assert step_cost_usd(
        2000, 1000, input_per_1k=Decimal("0.003"), output_per_1k=Decimal("0.015")
    ) == Decimal("0.021000")


def test_sub_1k_counts_prorate() -> None:
    # 500 in at $0.001/1k = 0.0005; 250 out at $0.005/1k = 0.00125
    assert step_cost_usd(
        500, 250, input_per_1k=Decimal("0.001"), output_per_1k=Decimal("0.005")
    ) == Decimal("0.001750")


def test_quantizes_to_column_scale() -> None:
    # 1 token at $0.0001/1k = 0.0000001 → rounds half-up to the 6-dp column
    assert step_cost_usd(
        1, 0, input_per_1k=Decimal("0.0001"), output_per_1k=Decimal("0")
    ) == Decimal("0.000000")
    assert step_cost_usd(
        5, 0, input_per_1k=Decimal("0.0001"), output_per_1k=Decimal("0")
    ) == Decimal("0.000001")  # 0.0000005 rounds half-up


def test_free_local_models() -> None:
    assert step_cost_usd(
        1_000_000, 1_000_000, input_per_1k=Decimal("0"), output_per_1k=Decimal("0")
    ) == Decimal("0.000000")


def test_negative_tokens_rejected() -> None:
    with pytest.raises(ValueError):
        step_cost_usd(-1, 0, input_per_1k=Decimal("0.001"), output_per_1k=Decimal("0.001"))


def test_decimal_sums_have_no_float_drift() -> None:
    per_step = step_cost_usd(
        333, 111, input_per_1k=Decimal("0.003"), output_per_1k=Decimal("0.015")
    )
    assert sum(per_step for _ in range(10)) == per_step * 10
