from __future__ import annotations

import pytest

from app.agents.product_profile_output_schemas import ProductProfileExtractionOutput


def test_profile_extraction_requires_evidence_for_content() -> None:
    output = ProductProfileExtractionOutput(
        content="连续监测多项生命体征",
        evidence_document_ids=["product-semantic:1:1"],
    )
    assert output.content == "连续监测多项生命体征"

    with pytest.raises(ValueError, match="requires evidence"):
        ProductProfileExtractionOutput(content="监测生命体征", evidence_document_ids=[])


def test_profile_extraction_unknown_has_no_evidence_and_rejects_duplicates() -> None:
    assert ProductProfileExtractionOutput(
        content=None,
        evidence_document_ids=[],
    ).content is None
    with pytest.raises(ValueError, match="unknown extraction"):
        ProductProfileExtractionOutput(
            content=None,
            evidence_document_ids=["product-semantic:1:1"],
        )
    with pytest.raises(ValueError, match="distinct"):
        ProductProfileExtractionOutput(
            content="监测生命体征",
            evidence_document_ids=[
                "product-semantic:1:1",
                "product-semantic:1:1",
            ],
        )
