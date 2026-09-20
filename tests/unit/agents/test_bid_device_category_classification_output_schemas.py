from __future__ import annotations

from uuid import UUID

import pytest
from pydantic import ValidationError

from app.agents.bid_device_category_classification_output_schemas import (
    BidDeviceCategoryAgentOutput,
    BidDeviceSemanticFeatureMappingOutput,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryDecision,
    BidDeviceCategoryReviewReason,
)
from app.domain.category_profile import CategorySemanticAspect


FACT_ID = UUID("00000000-0000-0000-0000-000000000011")
CATEGORY_ID = UUID("00000000-0000-0000-0000-000000000021")


def test_feature_mapping_accepts_sparse_aspects_and_fact_evidence() -> None:
    output = BidDeviceSemanticFeatureMappingOutput.model_validate(
        {
            "features": [
                {"aspect": "功能", "fact_ids": [str(FACT_ID)]},
                {"aspect": "核心技术", "fact_ids": [str(FACT_ID)]},
            ]
        }
    )

    assert tuple(item.aspect for item in output.features) == (
        CategorySemanticAspect.功能,
        CategorySemanticAspect.核心技术,
    )


def test_feature_mapping_rejects_duplicate_aspects() -> None:
    with pytest.raises(ValidationError, match="duplicate aspects"):
        BidDeviceSemanticFeatureMappingOutput.model_validate(
            {
                "features": [
                    {"aspect": "功能", "fact_ids": [str(FACT_ID)]},
                    {"aspect": "功能", "fact_ids": [str(FACT_ID)]},
                ]
            }
        )


def test_category_output_requires_category_id_and_evidence_together() -> None:
    output = BidDeviceCategoryAgentOutput.model_validate(
        {
            "decision": "CATEGORY",
            "category_id": str(CATEGORY_ID),
            "evidence_fact_ids": [str(FACT_ID)],
            "matched_aspects": ["功能"],
            "review_reason": None,
        }
    )

    assert output.decision is BidDeviceCategoryDecision.CATEGORY
    assert output.category_id == CATEGORY_ID


def test_unknown_category_output_requires_a_review_reason_and_no_assignment() -> None:
    output = BidDeviceCategoryAgentOutput.model_validate(
        {
            "decision": "UNKNOWN",
            "category_id": None,
            "evidence_fact_ids": [],
            "matched_aspects": [],
            "review_reason": "LLM_UNKNOWN",
        }
    )

    assert output.review_reason is BidDeviceCategoryReviewReason.LLM_UNKNOWN

    with pytest.raises(ValidationError, match="unknown decision"):
        BidDeviceCategoryAgentOutput.model_validate(
            {
                "decision": "UNKNOWN",
                "category_id": str(CATEGORY_ID),
                "evidence_fact_ids": [],
                "matched_aspects": [],
                "review_reason": "LLM_UNKNOWN",
            }
        )

    with pytest.raises(ValidationError, match="LLM review reason"):
        BidDeviceCategoryAgentOutput.model_validate(
            {
                "decision": "UNKNOWN",
                "category_id": None,
                "evidence_fact_ids": [],
                "matched_aspects": [],
                "review_reason": "LOW_SCORE",
            }
        )
