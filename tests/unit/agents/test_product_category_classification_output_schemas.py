from __future__ import annotations

import pytest

from app.agents.product_category_classification_output_schemas import (
    ProductCategoryDisambiguationOutput,
)


ALLOWED_CATEGORIES = ("心电采集终端", "动态监测设备与系统")
ALLOWED_DOCUMENTS = (
    "product-semantic:00000000-0000-0000-0000-000000000001:1",
    "product-semantic:00000000-0000-0000-0000-000000000001:2",
)


def test_disambiguation_accepts_only_candidate_name_with_whitelisted_evidence() -> None:
    output = ProductCategoryDisambiguationOutput(
        decision="心电采集终端",
        evidence_document_ids=[ALLOWED_DOCUMENTS[0]],
    ).validate_for_candidates(
        allowed_category_names=ALLOWED_CATEGORIES,
        allowed_document_ids=ALLOWED_DOCUMENTS,
    )

    assert output.decision == "心电采集终端"

    with pytest.raises(ValueError, match="candidate category"):
        ProductCategoryDisambiguationOutput(
            decision="远程医疗服务体系",
            evidence_document_ids=[ALLOWED_DOCUMENTS[0]],
        ).validate_for_candidates(
            allowed_category_names=ALLOWED_CATEGORIES,
            allowed_document_ids=ALLOWED_DOCUMENTS,
        )

    with pytest.raises(ValueError, match="whitelist"):
        ProductCategoryDisambiguationOutput(
            decision="心电采集终端",
            evidence_document_ids=["invented-document"],
        ).validate_for_candidates(
            allowed_category_names=ALLOWED_CATEGORIES,
            allowed_document_ids=ALLOWED_DOCUMENTS,
        )


def test_unknown_is_normalized_and_cannot_claim_evidence() -> None:
    output = ProductCategoryDisambiguationOutput(
        decision="unknown",
        evidence_document_ids=[],
    ).validate_for_candidates(
        allowed_category_names=ALLOWED_CATEGORIES,
        allowed_document_ids=ALLOWED_DOCUMENTS,
    )
    assert output.decision == "UNKNOWN"

    with pytest.raises(ValueError, match="UNKNOWN"):
        ProductCategoryDisambiguationOutput(
            decision="UNKNOWN",
            evidence_document_ids=[ALLOWED_DOCUMENTS[0]],
        )


def test_category_decision_requires_distinct_non_empty_evidence() -> None:
    with pytest.raises(ValueError, match="requires evidence"):
        ProductCategoryDisambiguationOutput(
            decision="心电采集终端",
            evidence_document_ids=[],
        )

    with pytest.raises(ValueError, match="distinct"):
        ProductCategoryDisambiguationOutput(
            decision="心电采集终端",
            evidence_document_ids=[ALLOWED_DOCUMENTS[0], ALLOWED_DOCUMENTS[0]],
        )
