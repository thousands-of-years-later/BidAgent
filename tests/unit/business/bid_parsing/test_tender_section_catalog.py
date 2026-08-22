from __future__ import annotations

import pytest

from app.business.bid_parsing.tender_section_catalog import (
    TenderSectionCatalogExtractor,
)
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockSource,
    DocumentBlockType,
    DocumentIR,
    DocumentPaginationKind,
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
        source=DocumentBlockSource(
            artifact="content_list.json",
            source_pointer=f"/{block_id}",
        ),
    )


def _document(*blocks: DocumentBlock) -> DocumentIR:
    return DocumentIR(
        schema_version="2.0",
        document_id="tender-1",
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(
            DocumentPage(
                document_order=1,
                physical_page_number=1,
                blocks=blocks,
            ),
        ),
    )


def _page(
    physical_page_number: int | None,
    *blocks: DocumentBlock,
    document_order: int | None = None,
) -> DocumentPage:
    """构造可显式表达 PDF 物理页边界或 DOCX 结构单元的测试页。"""
    return DocumentPage(
        document_order=document_order or physical_page_number or 1,
        physical_page_number=physical_page_number,
        blocks=blocks,
    )


def _paged_document(
    *pages: DocumentPage,
    pagination_kind: DocumentPaginationKind = DocumentPaginationKind.PHYSICAL,
) -> DocumentIR:
    """构造多页文档，验证目录页范围规则不依赖块文本猜测格式。"""
    return DocumentIR(
        schema_version="2.0",
        document_id="tender-paged",
        parser_name=(
            "MinerU"
            if pagination_kind is DocumentPaginationKind.PHYSICAL
            else "python-docx"
        ),
        parser_version="1",
        parser_backend="test",
        pagination_kind=pagination_kind,
        pages=pages,
    )


def test_extracts_chapter_entries_and_removes_page_numbers() -> None:
    document = _document(
        _block(
            "index-1",
            DocumentBlockType.INDEX,
            "第一章 投标邀请 ........ 1\n"
            "第二章 投标人须知 …… 5\n"
            "第三章 招标内容与技术要求\t12",
        )
    )

    sections = TenderSectionCatalogExtractor().extract(document)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "投标邀请"),
        ("第二章", "投标人须知"),
        ("第三章", "招标内容与技术要求"),
    ]
    assert [section.source_block_id for section in sections] == ["index-1"] * 3


def test_extracts_top_level_parts_and_decodes_html_whitespace() -> None:
    document = _document(
        _block(
            "index-parts",
            DocumentBlockType.INDEX,
            "第一部分 &#x20;招标公告 1\n"
            "第二部分 &#x20;编制和提交采购响应文件须知 3\n"
            "第三部分 &#x20;评分办法和评分标准 8\n"
            "第四部分 &#x20;项目技术规范和服务要求 12\n"
            "第五部分 &#x20;采购合同的一般和特殊条款 20\n"
            "第六部分 &#x20;应提交的有关格式范例 30\n"
            "第七部分 &#x20;采购需求表 40",
        )
    )

    sections = TenderSectionCatalogExtractor().extract(document)

    assert sections[-1].identifier == "第七部分"
    assert sections[-1].title == "采购需求表"
    assert all("&#x20;" not in section.title for section in sections)


def test_prefers_explicit_lowest_toc_level_and_preserves_source_order() -> None:
    document = _document(
        _block("part-1", DocumentBlockType.INDEX, "第一部分 招标公告 1", level=1),
        _block("chapter-1", DocumentBlockType.INDEX, "第一章 范围 2", level=2),
        _block("part-2", DocumentBlockType.INDEX, "第二部分 采购需求 10", level=1),
    )

    sections = TenderSectionCatalogExtractor().extract(document)

    assert [section.identifier for section in sections] == ["第一部分", "第二部分"]


def test_uses_minimum_numeric_depth_when_toc_has_no_level_metadata() -> None:
    document = _document(
        _block(
            "numeric-index",
            DocumentBlockType.INDEX,
            "1 招标公告 1\n1.1 项目范围 2\n2 采购需求 5\n2.1 技术参数 6",
        )
    )

    sections = TenderSectionCatalogExtractor().extract(document)

    assert [(section.identifier, section.title) for section in sections] == [
        ("1", "招标公告"),
        ("2", "采购需求"),
    ]


def test_pdf_extracts_index_from_first_and_third_physical_pages_only() -> None:
    document = _paged_document(
        _page(
            1,
            _block("index-page-1", DocumentBlockType.INDEX, "第一章 投标邀请 1"),
        ),
        _page(
            3,
            _block("index-page-3", DocumentBlockType.INDEX, "第二章 采购需求 8"),
        ),
        _page(
            4,
            _block("index-page-4", DocumentBlockType.INDEX, "第三章 后置假目录 20"),
        ),
    )

    sections = TenderSectionCatalogExtractor().extract(document)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "投标邀请"),
        ("第二章", "采购需求"),
    ]
    assert [section.source_block_id for section in sections] == [
        "index-page-1",
        "index-page-3",
    ]


def test_pdf_ignores_late_technical_parameter_index_blocks() -> None:
    document = _paged_document(
        _page(1, _block("cover", DocumentBlockType.TITLE, "公开招标文件")),
        _page(
            14,
            _block(
                "false-index-page-14",
                DocumentBlockType.INDEX,
                "2.17 存储带反应曲线的样本结果≥5,000个、错误记录≥20,000条,"
                "样本储存≥10,000个。\n"
                "2.18 实时显示样本检测剩余时间。",
            ),
        ),
    )

    assert TenderSectionCatalogExtractor().extract(document) == ()


@pytest.mark.parametrize("invalid_physical_page_number", [None, 0, -1])
def test_pdf_does_not_trust_index_with_invalid_physical_page_number(
    invalid_physical_page_number: int | None,
) -> None:
    document = _paged_document(
        _page(
            invalid_physical_page_number,
            _block("unknown-page-index", DocumentBlockType.INDEX, "第一章 采购需求 1"),
        )
    )

    assert TenderSectionCatalogExtractor().extract(document) == ()


def test_docx_structural_directory_is_not_limited_to_three_units() -> None:
    document = _paged_document(
        _page(
            None,
            _block("docx-index", DocumentBlockType.INDEX, "第一章 采购需求 1"),
            document_order=4,
        ),
        pagination_kind=DocumentPaginationKind.STRUCTURAL,
    )

    sections = TenderSectionCatalogExtractor().extract(document)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "采购需求"),
    ]


def test_does_not_fall_back_to_body_titles_when_directory_is_missing() -> None:
    document = _document(
        _block(
            "title-1",
            DocumentBlockType.TITLE,
            "第三章 招标内容与技术要求",
            level=1,
        )
    )

    assert TenderSectionCatalogExtractor().extract(document) == ()


def test_returns_unreliable_when_index_entries_have_no_separable_identifiers() -> None:
    document = _document(
        _block(
            "index-unknown",
            DocumentBlockType.INDEX,
            "招标公告 ........ 1\n采购需求表 ........ 10",
        )
    )

    assert TenderSectionCatalogExtractor().extract(document) == ()


def test_title_fallback_extracts_only_allowed_semantic_title_candidates() -> None:
    """TITLE 只按允许语义编号过滤，不把普通编号误当作 LLM 目录候选。"""
    document = _document(
        _block(
            "index-unusable",
            DocumentBlockType.INDEX,
            "招标公告 ........ 1",
        ),
        _block(
            "body-lookalike",
            DocumentBlockType.TEXT,
            "第一章 正文中的普通句子",
        ),
        _block(
            "document-title",
            DocumentBlockType.TITLE,
            "某项目招标文件",
            level=1,
        ),
        _block(
            "title-1",
            DocumentBlockType.TITLE,
            "第一章 投标邀请",
            level=1,
        ),
        _block(
            "title-1-1",
            DocumentBlockType.TITLE,
            "1.1 项目概况",
            level=2,
        ),
        _block(
            "title-part-2",
            DocumentBlockType.TITLE,
            "第 ２ 部分 招标内容与技术要求",
            level=1,
        ),
        _block(
            "title-section-3",
            DocumentBlockType.TITLE,
            "附件A：第３节 设备技术参数",
            level=3,
        ),
        _block(
            "title-volume-4",
            DocumentBlockType.TITLE,
            "第四编 合同条款",
            level=1,
        ),
        _block(
            "table-lookalike",
            DocumentBlockType.TABLE,
            "第三章 表格中的普通单元格",
        ),
    )

    sections = TenderSectionCatalogExtractor().extract_body_titles(document)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "投标邀请"),
        ("第2部分", "招标内容与技术要求"),
        ("第3节", "设备技术参数"),
    ]
    assert [section.source_block_id for section in sections] == [
        "title-1",
        "title-part-2",
        "title-section-3",
    ]


def test_title_fallback_preserves_all_allowed_units_without_directory_level_filtering(
) -> None:
    """TITLE 不是目录，不得用目录顶层规则丢弃匹配的章、部分或节。"""
    document = _document(
        _block(
            "document-title",
            DocumentBlockType.TITLE,
            "某项目招标文件",
            level=1,
        ),
        _block(
            "title-1",
            DocumentBlockType.TITLE,
            "第一章 投标邀请",
            level=1,
        ),
        _block(
            "title-1-1",
            DocumentBlockType.TITLE,
            "第一节 项目概况",
            level=2,
        ),
        _block(
            "title-1-1-1",
            DocumentBlockType.TITLE,
            "1.1.1 采购范围",
            level=3,
        ),
        _block(
            "title-2-1",
            DocumentBlockType.TITLE,
            "第二部分 技术参数",
        ),
        _block(
            "duplicate-title-1-1",
            DocumentBlockType.TITLE,
            "第一节 重复项目概况",
            level=2,
        ),
        _block(
            "body-lookalike",
            DocumentBlockType.TEXT,
            "2.2 普通正文不得成为候选",
        ),
        _block(
            "table-lookalike",
            DocumentBlockType.TABLE,
            "2.3 表格内容不得成为候选",
        ),
    )

    sections = TenderSectionCatalogExtractor().extract_body_titles(document)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第一章", "投标邀请"),
        ("第一节", "项目概况"),
        ("第二部分", "技术参数"),
    ]
    assert [section.source_block_id for section in sections] == [
        "title-1",
        "title-1-1",
        "title-2-1",
    ]


def test_body_fallback_normalizes_and_deduplicates_identifiers_in_source_order() -> None:
    document = _document(
        _block(
            "title-first",
            DocumentBlockType.TITLE,
            "第 １ 章 &#x20;采购需求 …… 12",
            level=1,
        ),
        _block(
            "title-duplicate",
            DocumentBlockType.TITLE,
            "第 1 章 重复标题",
            level=1,
        ),
        _block(
            "title-second",
            DocumentBlockType.TITLE,
            "第 ２ 章 技术参数",
            level=1,
        ),
    )

    sections = TenderSectionCatalogExtractor().extract_body_titles(document)

    assert [(section.identifier, section.title) for section in sections] == [
        ("第1章", "采购需求"),
        ("第2章", "技术参数"),
    ]
    assert sections[0].source_block_id == "title-first"


def test_body_fallback_returns_empty_for_blank_invalid_or_unnumbered_titles() -> None:
    document = _document(
        _block("blank-title", DocumentBlockType.TITLE, "", level=1),
        _block(
            "unnumbered-title",
            DocumentBlockType.TITLE,
            "采购需求与技术参数",
            level=1,
        ),
        _block(
            "invalid-title",
            DocumentBlockType.TITLE,
            "章节编号不明确：招标要求",
            level=1,
        ),
        _block(
            "arabic-title",
            DocumentBlockType.TITLE,
            "1.1 技术参数",
            level=2,
        ),
        _block(
            "chinese-enum-title",
            DocumentBlockType.TITLE,
            "一、采购需求",
            level=2,
        ),
        _block(
            "volume-title",
            DocumentBlockType.TITLE,
            "第一编 合同条款",
            level=1,
        ),
        _block(
            "list-lookalike",
            DocumentBlockType.LIST,
            "第二章 不得作为标题候选",
        ),
    )

    assert TenderSectionCatalogExtractor().extract_body_titles(document) == ()
