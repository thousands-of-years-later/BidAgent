from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.agents.product_model_scope_output_schemas import (
    BodyScopeDecision,
    BodyScopeFragment,
    BodyScopeFragmentCategory,
    BodyScopeInputBlock,
    BodyScopeOutput,
    HeadingScopeDecision,
    HeadingScopeOutput,
)
from app.domain.document_ir import DocumentBlockType


def test_heading_output_enforces_decision_cardinality() -> None:
    with pytest.raises(ValidationError):
        HeadingScopeOutput(
            decision=HeadingScopeDecision.INHERIT,
            models=("M1",),
            evidence_block_id="h1",
            reason="非法",
        )
    with pytest.raises(ValidationError):
        HeadingScopeOutput(
            decision=HeadingScopeDecision.EXPLICIT,
            models=(),
            evidence_block_id="h1",
            reason="非法",
        )


def test_body_input_rejects_non_text_blocks() -> None:
    with pytest.raises(ValidationError):
        BodyScopeInputBlock(
            block_id="table",
            block_type=DocumentBlockType.TABLE,
            text="M1 | 参数",
        )


def test_body_output_enforces_need_more_and_complete_contracts() -> None:
    inherited = BodyScopeFragment(
        category=BodyScopeFragmentCategory.INHERITED,
        content="通用内容",
        models=(),
    )
    with pytest.raises(ValidationError):
        BodyScopeOutput(
            decision=BodyScopeDecision.NEED_MORE,
            fragments=(inherited,),
            evidence_block_ids=("t1",),
            reason="非法",
        )
    with pytest.raises(ValidationError):
        BodyScopeOutput(
            decision=BodyScopeDecision.COMPLETE,
            fragments=(),
            evidence_block_ids=("t1",),
            reason="非法",
        )


def test_body_fragment_enforces_category_model_contract() -> None:
    with pytest.raises(ValidationError):
        BodyScopeFragment(
            category=BodyScopeFragmentCategory.INHERITED,
            content="内容",
            models=("M1",),
        )
    with pytest.raises(ValidationError):
        BodyScopeFragment(
            category=BodyScopeFragmentCategory.MODEL_FACT,
            content="内容",
            models=(),
        )
