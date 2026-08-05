from __future__ import annotations

import pytest

from app.business.product_parsing.scope_evidence_builder import ScopeEvidenceBuilder
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
    DocumentPaginationKind,
    DocumentSourceLocatorKind,
)


PRIMARY_STRUCTURE_LIMIT = 10
EXPANDED_STRUCTURE_LIMIT = 20
FINAL_STRUCTURE_LIMIT = 30


def _docx_document(
    title_count: int,
    *,
    include_index: bool = False,
) -> DocumentIR:
    pages = tuple(
        DocumentPage(
            document_order=index,
            physical_page_number=None,
            blocks=(
                *(
                    (
                        DocumentBlock(
                            id="index-model",
                            type=DocumentBlockType.INDEX,
                            text="型号目录",
                            source=DocumentBlockSource(
                                artifact="word/document.xml",
                                locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                                source_pointer="/w:document/w:body/w:p[0]",
                            ),
                        ),
                    )
                    if include_index and index == 1
                    else ()
                ),
                DocumentBlock(
                    id=f"title-{index}",
                    type=DocumentBlockType.TITLE,
                    text=f"第{index}章",
                    level=1,
                    source=DocumentBlockSource(
                        artifact="word/document.xml",
                        locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                        source_pointer=f"/w:document/w:body/w:p[{index}]",
                    ),
                ),
            ),
        )
        for index in range(1, title_count + 1)
    )
    return DocumentIR(
        schema_version="2.0",
        document_id="docx-1",
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=pages,
    )


def _docx_document_with_mixed_candidates(candidate_count: int) -> DocumentIR:
    """构造目录项与正文标题交错的结构候选，验证窗口按统一文档顺序计数。"""
    candidate_types = tuple(
        DocumentBlockType.INDEX if position % 2 else DocumentBlockType.TITLE
        for position in range(1, candidate_count + 1)
    )
    return _docx_document_with_candidate_types(candidate_types)


def _docx_document_with_candidate_types(
    candidate_types: tuple[DocumentBlockType, ...],
) -> DocumentIR:
    pages = tuple(
        DocumentPage(
            document_order=position,
            physical_page_number=None,
            blocks=(
                DocumentBlock(
                    id=f"candidate-{position}",
                    type=candidate_type,
                    text=f"第{position}个结构候选",
                    level=1 if candidate_type is DocumentBlockType.TITLE else None,
                    source=DocumentBlockSource(
                        artifact="word/document.xml",
                        locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                        source_pointer=f"/w:document/w:body/w:p[{position}]",
                    ),
                ),
            ),
        )
        for position, candidate_type in enumerate(candidate_types, start=1)
    )
    return DocumentIR(
        schema_version="2.0",
        document_id="docx-mixed-candidates",
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=pages,
    )


@pytest.mark.parametrize(
    "candidate_type",
    (DocumentBlockType.INDEX, DocumentBlockType.TITLE),
)
def test_docx_candidate_window_limits_single_candidate_type(
    candidate_type: DocumentBlockType,
) -> None:
    candidate_count = PRIMARY_STRUCTURE_LIMIT + 1
    builder = ScopeEvidenceBuilder(
        _docx_document_with_candidate_types((candidate_type,) * candidate_count)
    )

    candidates = builder.collect_candidates_for_structure_range(
        first_structure_number=1,
        last_structure_number=PRIMARY_STRUCTURE_LIMIT,
    )

    assert len(candidates) == PRIMARY_STRUCTURE_LIMIT
    assert all(candidate.block_type is candidate_type for candidate in candidates)
    assert builder.has_more_structural_candidates(PRIMARY_STRUCTURE_LIMIT)
    assert not builder.has_more_structural_candidates(candidate_count)


def test_docx_candidate_windows_use_disjoint_mixed_structure_ranges() -> None:
    builder = ScopeEvidenceBuilder(_docx_document_with_mixed_candidates(31))

    primary = builder.collect_candidates_for_structure_range(
        first_structure_number=1,
        last_structure_number=PRIMARY_STRUCTURE_LIMIT,
    )
    expanded = builder.collect_candidates_for_structure_range(
        first_structure_number=PRIMARY_STRUCTURE_LIMIT + 1,
        last_structure_number=EXPANDED_STRUCTURE_LIMIT,
    )
    final = builder.collect_candidates_for_structure_range(
        first_structure_number=EXPANDED_STRUCTURE_LIMIT + 1,
        last_structure_number=FINAL_STRUCTURE_LIMIT,
    )

    assert [candidate.block_id for candidate in primary] == [
        f"candidate-{position}" for position in range(1, PRIMARY_STRUCTURE_LIMIT + 1)
    ]
    assert [candidate.block_id for candidate in expanded] == [
        f"candidate-{position}"
        for position in range(
            PRIMARY_STRUCTURE_LIMIT + 1,
            EXPANDED_STRUCTURE_LIMIT + 1,
        )
    ]
    assert [candidate.block_id for candidate in final] == [
        f"candidate-{position}"
        for position in range(
            EXPANDED_STRUCTURE_LIMIT + 1,
            FINAL_STRUCTURE_LIMIT + 1,
        )
    ]
    assert [candidate.block_type for candidate in primary] == [
        DocumentBlockType.INDEX,
        DocumentBlockType.TITLE,
    ] * 5
    assert builder.has_more_structural_candidates(FINAL_STRUCTURE_LIMIT)


@pytest.mark.parametrize(
    ("first_structure_number", "last_structure_number"),
    (
        (0, PRIMARY_STRUCTURE_LIMIT),
        (EXPANDED_STRUCTURE_LIMIT, PRIMARY_STRUCTURE_LIMIT),
    ),
)
def test_docx_candidate_windows_reject_invalid_structure_ranges(
    first_structure_number: int,
    last_structure_number: int,
) -> None:
    builder = ScopeEvidenceBuilder(_docx_document(title_count=PRIMARY_STRUCTURE_LIMIT))

    with pytest.raises(ValueError, match="structural candidate range"):
        builder.collect_candidates_for_structure_range(
            first_structure_number=first_structure_number,
            last_structure_number=last_structure_number,
        )


def test_docx_index_uses_bookmark_target_without_inventing_a_page_number() -> None:
    """DOCX 目录通过书签跳转到标题，不能复用 PDF 的印刷页码映射。"""
    document = DocumentIR(
        schema_version="2.0",
        document_id="docx-index",
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    DocumentBlock(
                        id="index-model",
                        type=DocumentBlockType.INDEX,
                        text="Model details",
                        target_bookmark="model-details",
                        source=DocumentBlockSource(
                            artifact="word/document.xml",
                            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                            source_pointer="/w:document/w:body/w:p[1]",
                        ),
                    ),
                    DocumentBlock(
                        id="title-model",
                        type=DocumentBlockType.TITLE,
                        text="Model details",
                        level=1,
                        source=DocumentBlockSource(
                            artifact="word/document.xml",
                            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                            source_pointer="/w:document/w:body/w:p[2]",
                            bookmark_names=("model-details",),
                        ),
                    ),
                    DocumentBlock(
                        id="body-model",
                        type=DocumentBlockType.TEXT,
                        text="Supported model: ECG-A",
                        source=DocumentBlockSource(
                            artifact="word/document.xml",
                            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                            source_pointer="/w:document/w:body/w:p[3]",
                        ),
                    ),
                ),
            ),
        ),
    )

    evidence = ScopeEvidenceBuilder(document).build_index_evidence("index-model")

    assert evidence.heading == "Model details"
    assert evidence.content == "Supported model: ECG-A"
    assert evidence.block_ids == ("index-model", "title-model", "body-model")
    assert evidence.target_physical_pages == ()


def test_static_docx_index_uses_unique_normalized_title_target() -> None:
    """静态目录没有书签时，只允许规范化后唯一匹配的正文标题作为证据。"""
    document = DocumentIR(
        schema_version="2.0",
        document_id="docx-static-index",
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    DocumentBlock(
                        id="index-specification",
                        type=DocumentBlockType.INDEX,
                        text="A 产品规格",
                        source=DocumentBlockSource(
                            artifact="word/document.xml",
                            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                            source_pointer="/w:document/w:body/w:p[1]",
                        ),
                    ),
                    DocumentBlock(
                        id="title-specification",
                        type=DocumentBlockType.TITLE,
                        text="Ａ　产品规格",
                        level=1,
                        source=DocumentBlockSource(
                            artifact="word/document.xml",
                            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                            source_pointer="/w:document/w:body/w:p[2]",
                        ),
                    ),
                    DocumentBlock(
                        id="body-specification",
                        type=DocumentBlockType.TEXT,
                        text="适用型号：iM50、iM60、iM70、iM80。",
                        source=DocumentBlockSource(
                            artifact="word/document.xml",
                            locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
                            source_pointer="/w:document/w:body/w:p[3]",
                        ),
                    ),
                ),
            ),
        ),
    )

    evidence = ScopeEvidenceBuilder(document).build_index_evidence(
        "index-specification"
    )

    assert evidence.heading == "A 产品规格"
    assert evidence.content == "适用型号：iM50、iM60、iM70、iM80。"
    assert evidence.block_ids == (
        "index-specification",
        "title-specification",
        "body-specification",
    )


def test_static_docx_index_rejects_ambiguous_title_targets() -> None:
    source = DocumentBlockSource(
        artifact="word/document.xml",
        locator_kind=DocumentSourceLocatorKind.OOXML_PATH,
        source_pointer="/w:document/w:body/w:p[1]",
    )
    document = DocumentIR(
        schema_version="2.0",
        document_id="docx-ambiguous-index",
        parser_name="python-docx",
        parser_version="1.0",
        parser_backend="ooxml",
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=None,
                blocks=(
                    DocumentBlock(
                        id="index-model",
                        type=DocumentBlockType.INDEX,
                        text="产品规格",
                        source=source,
                    ),
                    DocumentBlock(
                        id="title-model-1",
                        type=DocumentBlockType.TITLE,
                        text="产品规格",
                        level=1,
                        source=source,
                    ),
                    DocumentBlock(
                        id="title-model-2",
                        type=DocumentBlockType.TITLE,
                        text="产品规格",
                        level=1,
                        source=source,
                    ),
                ),
            ),
        ),
    )

    with pytest.raises(ValueError, match="static index must map to exactly one title"):
        ScopeEvidenceBuilder(document).build_index_evidence("index-model")
