from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.domain.document_ir import (
    DocumentBlockSource,
    DocumentBlockType,
    DocumentPaginationKind,
)
from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
    ScopedBlockSourceReference,
    ScopedDocumentBlock,
    ScopedDocumentIR,
    ScopedDocumentPage,
)


def _source_reference(block_id: str = "p0001-cl0000") -> ScopedBlockSourceReference:
    return ScopedBlockSourceReference(
        block_id=block_id,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer="/0",
            mineru_page_idx=0,
        ),
    )


def test_scoped_document_block_requires_concrete_distinct_models_and_sources() -> None:
    block = ScopedDocumentBlock(
        id="p0001-cl0000-scope-01",
        type=DocumentBlockType.TEXT,
        text="M1 支持自动分析。",
        applicable_models=("M1", "M2"),
        source_blocks=(_source_reference(),),
    )

    assert block.applicable_models == ("M1", "M2")
    assert block.source_block_ids == ("p0001-cl0000",)

    with pytest.raises(ValidationError):
        ScopedDocumentBlock(
            id="invalid",
            type=DocumentBlockType.TEXT,
            text="内容",
            applicable_models=("M1", " m1 "),
            source_blocks=(_source_reference(),),
        )

    with pytest.raises(ValidationError):
        ScopedDocumentBlock(
            id="invalid",
            type=DocumentBlockType.TEXT,
            text="内容",
            applicable_models=(),
            source_blocks=(),
        )


def test_scoped_document_ir_rejects_block_models_outside_document_whitelist() -> None:
    page = ScopedDocumentPage(
        document_order=1,
        physical_page_number=1,
        blocks=(
            ScopedDocumentBlock(
                id="p0001-cl0000-scope-01",
                type=DocumentBlockType.TEXT,
                text="内容",
                applicable_models=("M3",),
                source_blocks=(_source_reference(),),
            ),
        ),
    )

    with pytest.raises(ValidationError):
        ScopedDocumentIR(
            schema_version="1.0",
            source_document_ir_schema_version="2.0",
            document_id=str(uuid4()),
            parser_name="MinerU",
            parser_version="3.4.4",
            parser_backend="pipeline",
            pagination_kind=DocumentPaginationKind.PHYSICAL,
            models=("M1", "M2"),
            pages=(page,),
        )


def test_product_model_scope_analysis_requires_multiple_model_snapshot() -> None:
    now = datetime.now(UTC)
    analysis = ProductModelScopeAnalysis(
        id=uuid4(),
        product_scope_analysis_id=uuid4(),
        status=ProductModelScopeAnalysisStatus.QUEUED,
        models=("M1", "M2"),
        version=1,
        attempt_count=0,
        created_at=now,
        updated_at=now,
    )

    assert analysis.result_object_key is None

    with pytest.raises(ValidationError):
        ProductModelScopeAnalysis(
            id=uuid4(),
            product_scope_analysis_id=uuid4(),
            status=ProductModelScopeAnalysisStatus.QUEUED,
            models=("M1",),
            version=1,
            attempt_count=0,
            created_at=now,
            updated_at=now,
        )
