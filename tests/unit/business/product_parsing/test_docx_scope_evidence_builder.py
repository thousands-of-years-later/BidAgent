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


PRIMARY_TITLE_LIMIT = 10
EXPANDED_TITLE_LIMIT = 20
FINAL_TITLE_LIMIT = 30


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


def test_docx_candidate_windows_use_disjoint_title_ranges() -> None:
    builder = ScopeEvidenceBuilder(_docx_document(title_count=31, include_index=True))

    primary = builder.collect_candidates_for_title_range(
        first_title_number=1,
        last_title_number=PRIMARY_TITLE_LIMIT,
        include_indexes=True,
    )
    expanded = builder.collect_candidates_for_title_range(
        first_title_number=PRIMARY_TITLE_LIMIT + 1,
        last_title_number=EXPANDED_TITLE_LIMIT,
        include_indexes=False,
    )
    final = builder.collect_candidates_for_title_range(
        first_title_number=EXPANDED_TITLE_LIMIT + 1,
        last_title_number=FINAL_TITLE_LIMIT,
        include_indexes=False,
    )

    assert [candidate.block_id for candidate in primary] == [
        "index-model",
        *(f"title-{index}" for index in range(1, PRIMARY_TITLE_LIMIT + 1)),
    ]
    assert [candidate.block_id for candidate in expanded] == [
        f"title-{index}"
        for index in range(PRIMARY_TITLE_LIMIT + 1, EXPANDED_TITLE_LIMIT + 1)
    ]
    assert [candidate.block_id for candidate in final] == [
        f"title-{index}"
        for index in range(EXPANDED_TITLE_LIMIT + 1, FINAL_TITLE_LIMIT + 1)
    ]


@pytest.mark.parametrize(
    ("first_title_number", "last_title_number"),
    ((0, PRIMARY_TITLE_LIMIT), (EXPANDED_TITLE_LIMIT, PRIMARY_TITLE_LIMIT)),
)
def test_docx_candidate_windows_reject_invalid_title_ranges(
    first_title_number: int,
    last_title_number: int,
) -> None:
    builder = ScopeEvidenceBuilder(_docx_document(title_count=PRIMARY_TITLE_LIMIT))

    with pytest.raises(ValueError, match="title range"):
        builder.collect_candidates_for_title_range(
            first_title_number=first_title_number,
            last_title_number=last_title_number,
            include_indexes=False,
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
