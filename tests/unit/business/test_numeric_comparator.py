from __future__ import annotations

from decimal import Decimal

import pytest

from app.business.product_matching.numeric_comparator import (
    NumericConstraint,
    NumericInterval,
    compare_numeric_requirement,
)
from app.domain.bid_device_product_compliance import ComplianceDecision


@pytest.mark.parametrize(
    ("requirement", "product", "expected"),
    [
        (
            NumericConstraint(operator=">=", value=Decimal("10"), unit="kg"),
            NumericInterval(lower=Decimal("12"), upper=Decimal("12"), unit="kg"),
            ComplianceDecision.SATISFIED,
        ),
        (
            NumericConstraint(operator="<", value=Decimal("10"), unit="kg"),
            NumericInterval(lower=Decimal("10"), upper=Decimal("10"), unit="kg"),
            ComplianceDecision.NOT_SATISFIED,
        ),
        (
            NumericConstraint(
                operator="RANGE",
                lower=Decimal("10"),
                upper=Decimal("20"),
                unit="kg",
            ),
            NumericInterval(lower=Decimal("8"), upper=Decimal("22"), unit="kg"),
            ComplianceDecision.SATISFIED,
        ),
        (
            NumericConstraint(
                operator="RANGE",
                lower=Decimal("10"),
                upper=Decimal("20"),
                unit="kg",
            ),
            NumericInterval(lower=Decimal("12"), upper=Decimal("18"), unit="kg"),
            ComplianceDecision.NOT_SATISFIED,
        ),
    ],
)
def test_numeric_comparison_covers_scalar_and_capability_range(
    requirement: NumericConstraint,
    product: NumericInterval,
    expected: ComplianceDecision,
) -> None:
    assert compare_numeric_requirement(requirement, product).decision is expected


def test_numeric_comparison_returns_unknown_for_incompatible_units() -> None:
    result = compare_numeric_requirement(
        NumericConstraint(operator=">=", value=Decimal("10"), unit="kg"),
        NumericInterval(lower=Decimal("20"), upper=Decimal("20"), unit="s"),
    )

    assert result.decision is ComplianceDecision.UNKNOWN
    assert result.reason_code == "INCOMPATIBLE_UNITS"


def test_numeric_models_reject_non_finite_and_reversed_intervals() -> None:
    with pytest.raises(ValueError):
        NumericConstraint(operator=">=", value=Decimal("NaN"), unit="kg")
    with pytest.raises(ValueError):
        NumericInterval(lower=Decimal("20"), upper=Decimal("10"), unit="kg")
