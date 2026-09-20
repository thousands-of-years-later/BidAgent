from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from app.domain.bid_device_product_compliance import (
    ComplianceDecision,
    ComplianceEvidence,
    aggregate_device_verdict,
    aggregate_product_verdict,
)


PRODUCT_SOURCE_ID = UUID("00000000-0000-0000-0000-000000000101")
TENDER_FACT_ID = UUID("00000000-0000-0000-0000-000000000201")


@pytest.mark.parametrize(
    ("requirements", "expected"),
    [
        ((ComplianceDecision.SATISFIED,), "PASS"),
        (
            (ComplianceDecision.SATISFIED, ComplianceDecision.NOT_SATISFIED),
            "FAIL",
        ),
        ((ComplianceDecision.SATISFIED, ComplianceDecision.UNKNOWN), "UNKNOWN"),
        ((), "UNKNOWN"),
    ],
)
def test_product_verdict_uses_conservative_three_state_aggregation(
    requirements: tuple[ComplianceDecision, ...],
    expected: str,
) -> None:
    assert aggregate_product_verdict(requirements).value == expected


@pytest.mark.parametrize(
    ("products", "expected"),
    [
        (("PASS", "FAIL"), "PASS"),
        (("FAIL", "FAIL"), "FAIL"),
        (("FAIL", "UNKNOWN"), "UNKNOWN"),
        ((), "UNKNOWN"),
    ],
)
def test_device_verdict_passes_when_any_product_passes(
    products: tuple[str, ...],
    expected: str,
) -> None:
    assert aggregate_device_verdict(products).value == expected


def test_conclusive_evidence_requires_both_tender_and_product_sources() -> None:
    evidence = ComplianceEvidence(
        tender_fact_id=TENDER_FACT_ID,
        product_source_ids=(PRODUCT_SOURCE_ID,),
        product_quote="额定流量 20 L/min",
    )

    assert evidence.tender_fact_id == TENDER_FACT_ID

    with pytest.raises(ValidationError):
        ComplianceEvidence(
            tender_fact_id=TENDER_FACT_ID,
            product_source_ids=(),
            product_quote="额定流量 20 L/min",
        )

