from __future__ import annotations

import pytest

from app.business.product_parsing.scope_evidence_builder import ScopeEvidenceBuilder
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
)


def _block(
    block_id: str,
    block_type: DocumentBlockType,
    text: str,
    *,
    level: int | None = None,
) -> DocumentBlock:
    return DocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        level=level,
        bbox=None,
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer=f"/{block_id}",
            mineru_page_idx=0,
        ),
    )


def _document() -> DocumentIR:
    pages: list[DocumentPage] = []
    for page_number in range(1, 22):
        blocks: list[DocumentBlock] = []
        if page_number == 1:
            blocks.extend(
                [
                    _block("title-1", DocumentBlockType.TITLE, "产品型号", level=1),
                    _block("body-1", DocumentBlockType.TEXT, "型号 ECG-A"),
                    _block("title-2", DocumentBlockType.TITLE, "安全说明", level=1),
                    _block("body-2", DocumentBlockType.TEXT, "请可靠接地"),
                    _block(
                        "index-1",
                        DocumentBlockType.INDEX,
                        "ECG-B 详细参数 ........ 18",
                    ),
                ]
            )
        if page_number == 15:
            blocks.append(
                _block("title-15", DocumentBlockType.TITLE, "第十五页标题", level=1)
            )
        if page_number == 20:
            blocks.append(_block("body-20", DocumentBlockType.TEXT, "ECG-B 参数正文"))
        pages.append(
            DocumentPage(
                physical_page_number=page_number,
                printed_page_label=(
                    "18"
                    if page_number == 20
                    else "16"
                    if page_number == 18
                    else str(page_number)
                ),
                blocks=tuple(blocks),
            )
        )
    return DocumentIR(
        schema_version="1.0",
        document_id="doc-1",
        parser_name="MinerU",
        parser_version="3.4.4",
        parser_backend="pipeline",
        pages=tuple(pages),
    )


def test_collect_candidates_uses_disjoint_physical_page_windows() -> None:
    builder = ScopeEvidenceBuilder(_document())

    first_ten = builder.collect_candidates(
        first_page_number=1,
        last_page_number=10,
    )
    second_ten = builder.collect_candidates(
        first_page_number=11,
        last_page_number=20,
    )

    assert [candidate.block_id for candidate in first_ten] == [
        "title-1",
        "title-2",
        "index-1",
    ]
    assert [candidate.block_id for candidate in second_ten] == ["title-15"]


@pytest.mark.parametrize(
    ("first_page_number", "last_page_number"),
    ((0, 10), (11, 10)),
)
def test_collect_candidates_rejects_invalid_physical_page_window(
    first_page_number: int,
    last_page_number: int,
) -> None:
    builder = ScopeEvidenceBuilder(_document())

    with pytest.raises(ValueError, match="page window"):
        builder.collect_candidates(
            first_page_number=first_page_number,
            last_page_number=last_page_number,
        )


def test_title_body_stops_at_next_same_or_higher_level_title() -> None:
    builder = ScopeEvidenceBuilder(_document())

    evidence = builder.build_title_evidence("title-1")

    assert evidence.heading == "产品型号"
    assert evidence.content == "型号 ECG-A"
    assert evidence.block_ids == ("title-1", "body-1")


def test_index_uses_printed_page_mapping_even_when_physical_page_differs() -> None:
    builder = ScopeEvidenceBuilder(_document())

    evidence = builder.build_index_evidence("index-1")

    assert evidence.target_physical_pages == (20,)
    assert "ECG-B 参数正文" in evidence.content
    assert "body-20" in evidence.block_ids


def test_index_without_unique_printed_page_mapping_is_unknown() -> None:
    document = _document()
    duplicated_pages = list(document.pages)
    duplicated_pages[18] = duplicated_pages[18].model_copy(
        update={"printed_page_label": "18"}
    )
    builder = ScopeEvidenceBuilder(document.model_copy(update={"pages": duplicated_pages}))

    try:
        builder.build_index_evidence("index-1")
    except ValueError as error:
        assert "unique" in str(error).lower()
    else:
        raise AssertionError("ambiguous printed page mapping must be rejected")
