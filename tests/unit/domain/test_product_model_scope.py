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


def test_scoped_document_block_json_round_trip_preserves_source_block_ids() -> None:
    """派生 JSON 必须能被重新加载校验，且保留原始证据块 ID。"""
    block = ScopedDocumentBlock(
        id="p0001-cl0000-scope-01",
        type=DocumentBlockType.TEXT,
        text="M1 支持自动分析。",
        applicable_models=("M1", "M2"),
        source_blocks=(
            _source_reference("p0001-cl0000"),
            _source_reference("p0001-cl0001"),
        ),
    )
    payload = block.model_dump(mode="json")
    restored = ScopedDocumentBlock.model_validate(payload)

    assert restored.source_block_ids == ("p0001-cl0000", "p0001-cl0001")
    assert restored == block


def test_scoped_document_block_rejects_source_block_ids_mismatch() -> None:
    """显式提供的 source_block_ids 必须与 source_blocks 顺序一致。"""
    with pytest.raises(ValidationError):
        ScopedDocumentBlock(
            id="invalid",
            type=DocumentBlockType.TEXT,
            text="内容",
            applicable_models=("M1", "M2"),
            source_blocks=(_source_reference("p0001-cl0000"),),
            source_block_ids=("p0001-cl0001",),
        )


def test_scoped_document_ir_json_round_trip_is_loadable() -> None:
    """ScopedDocumentIR 的持久化 JSON 产物必须能被重新加载校验。"""
    document = ScopedDocumentIR(
        schema_version="1.0",
        source_document_ir_schema_version="2.0",
        document_id=str(uuid4()),
        parser_name="python-docx",
        parser_version="1.2.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        models=("M1", "M2"),
        pages=(
            ScopedDocumentPage(
                document_order=1,
                blocks=(
                    ScopedDocumentBlock(
                        id="b1-scope-01",
                        type=DocumentBlockType.TEXT,
                        text="内容",
                        applicable_models=("M1",),
                        source_blocks=(_source_reference("b1"),),
                    ),
                ),
            ),
        ),
    )
    payload = document.model_dump(mode="json")
    restored = ScopedDocumentIR.model_validate(payload)

    assert restored.models == ("M1", "M2")
    assert restored.pages[0].blocks[0].source_block_ids == ("b1",)
    assert restored == document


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
