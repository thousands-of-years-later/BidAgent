from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.product_scope_output_schemas import (
    CandidateSelectionOutput,
    ProductExtractionOutput,
    SelectedEvidenceCandidate,
)
from app.domain.document_ir import DocumentBlockType
from app.domain.product_document_scope import ProductScopeDecision


def test_single_requires_exactly_one_name_or_model() -> None:
    output = ProductExtractionOutput.model_validate(
        {
            "decision": "SINGLE",
            "products": [{"name": "心电图机", "model": "ECG-1000"}],
            "evidence_block_ids": ["title-1", "body-1"],
            "reason": "标题和正文只出现一个型号",
        }
    )

    assert output.decision is ProductScopeDecision.SINGLE
    assert output.products[0].model == "ECG-1000"


@pytest.mark.parametrize(
    "payload",
    [
        {
            "decision": "SINGLE",
            "products": [],
            "evidence_block_ids": [],
            "reason": "missing identity",
        },
        {
            "decision": "SINGLE",
            "products": [{"name": "A"}, {"name": "B"}],
            "evidence_block_ids": ["title-1"],
            "reason": "too many products",
        },
        {
            "decision": "MULTIPLE",
            "products": [{"model": "ECG-A"}, {"model": " ecg-a "}],
            "evidence_block_ids": ["title-1"],
            "reason": "duplicates",
        },
        {
            "decision": "MULTIPLE",
            "products": [{"name": "产品A"}, {"name": "产品B"}],
            "evidence_block_ids": ["title-1"],
            "reason": "multiple requires concrete models",
        },
        {
            "decision": "UNKNOWN",
            "products": [{"name": "must be empty"}],
            "evidence_block_ids": [],
            "reason": "invalid unknown",
        },
    ],
)
def test_invalid_decision_product_combinations_are_rejected(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ProductExtractionOutput.model_validate(payload)


def test_candidate_selection_rejects_more_than_three_candidates() -> None:
    with pytest.raises(ValidationError):
        CandidateSelectionOutput(
            selected=[
                SelectedEvidenceCandidate(
                    block_id=f"title-{index}",
                    block_type=DocumentBlockType.TITLE,
                )
                for index in range(1, 5)
            ],
            reason="候选数量超过每轮上限",
        )


def test_candidate_selection_rejects_duplicate_candidates() -> None:
    selected_candidate = SelectedEvidenceCandidate(
        block_id="title-1",
        block_type=DocumentBlockType.TITLE,
    )

    with pytest.raises(ValidationError, match="distinct"):
        CandidateSelectionOutput(
            selected=[selected_candidate, selected_candidate],
            reason="重复选择同一候选",
        )
