from __future__ import annotations

import pytest

from app.business.bid_parsing.tender_device_library import (
    CandidateReason,
    LocatedDocumentBlock,
    TenderCrossPageTableGrouper,
    TenderAnnexTableResolver,
    TenderBoldLine,
    TenderDeviceCandidateExtractor,
    TenderDeviceContentSegmenter,
    TenderSectionBodyExtractor,
    TenderSectionBoundaryError,
    TenderSourceFidelityError,
    TenderSourceFidelityValidator,
    TenderTableGridParser,
    TenderTablePromptGridNormalizer,
    TenderTableGridSlicer,
    TenderTableMarkdownSerializer,
    TenderDeviceNameCellMatcher,
    TenderSectionBody,
)
from app.domain.bid_document_section import TenderTopLevelSection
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
    bookmark_names: tuple[str, ...] = (),
    target_bookmark: str | None = None,
    artifact: str = "document.xml",
    source_pointer: str | None = None,
) -> DocumentBlock:
    return DocumentBlock(
        id=block_id,
        type=block_type,
        text=text,
        level=level,
        target_bookmark=target_bookmark,
        source=DocumentBlockSource(
            artifact=artifact,
            source_pointer=source_pointer or f"/{block_id}",
            bookmark_names=bookmark_names,
        ),
    )


def _document(*blocks: DocumentBlock) -> DocumentIR:
    return DocumentIR(
        schema_version="2.0",
        document_id="doc",
        parser_name="test",
        parser_version="1",
        parser_backend="test",
        pages=(DocumentPage(document_order=1, physical_page_number=1, blocks=blocks),),
    )


def test_source_fidelity_rejects_empty_fact_output() -> None:
    """事实证据域保证包含参数时，空输出必须进入原文忠实度重试。"""
    with pytest.raises(TenderSourceFidelityError, match="must not be empty"):
        TenderSourceFidelityValidator.validate_facts(
            (),
            {"source-1": "采样率：1000Hz"},
        )


def test_section_uses_bookmark_and_stops_at_next_same_semantic_unit() -> None:
    document = _document(
        _block("toc", DocumentBlockType.INDEX, "第三章 技术要求", target_bookmark="c3"),
        _block("c3", DocumentBlockType.TITLE, "第三章 技术要求", level=1, bookmark_names=("c3",)),
        _block("sub", DocumentBlockType.TITLE, "第一节 通用要求", level=2),
        _block("text", DocumentBlockType.TEXT, "设备参数"),
        _block("c4", DocumentBlockType.TITLE, "第四章 合同条款", level=1),
        _block("outside", DocumentBlockType.TEXT, "不得进入"),
    )
    selected = TenderTopLevelSection(identifier="第三章", title="技术要求", source_block_id="toc")

    body = TenderSectionBodyExtractor().extract(document, selected)

    assert [item.block.id for item in body.blocks] == ["c3", "sub", "text"]


def test_numeric_section_stops_at_same_depth_and_keeps_children() -> None:
    document = _document(
        _block("start", DocumentBlockType.TITLE, "2.3 技术要求", level=2),
        _block("child", DocumentBlockType.TITLE, "2.3.1 参数", level=3),
        _block("text", DocumentBlockType.TEXT, "内容"),
        _block("end", DocumentBlockType.TITLE, "2.4 商务要求", level=2),
    )
    selected = TenderTopLevelSection(identifier="2.3", title="技术要求", source_block_id="start")

    body = TenderSectionBodyExtractor().extract(document, selected)

    assert [item.block.id for item in body.blocks] == ["start", "child", "text"]


def test_pdf_table_caption_strictly_locates_start_and_excludes_caption_end() -> None:
    """PDF 章节标题被 MinerU 放入 table_caption 时仍须形成完整半开章节区间。"""
    document = _document(
        _block("toc", DocumentBlockType.INDEX, "第四章 设备及主要参数要求"),
        _block(
            "start-caption",
            DocumentBlockType.TEXT,
            "第四章 设备及主要参数要求",
            artifact="content_list.json",
            source_pointer="/476/table_caption/0",
        ),
        _block(
            "parameter-table",
            DocumentBlockType.TABLE,
            "设备 | 参数\n64排CT | 机架孔径≥70cm",
            artifact="content_list.json",
            source_pointer="/476",
        ),
        _block(
            "end-caption",
            DocumentBlockType.TEXT,
            "第五章 合同格式及合同条款",
            artifact="content_list.json",
            source_pointer="/477/table_caption/0",
        ),
        _block("outside", DocumentBlockType.TABLE, "合同 | 内容"),
    )
    selected = TenderTopLevelSection(
        identifier="第四章",
        title="设备及主要参数要求.",
        source_block_id="toc",
    )

    body = TenderSectionBodyExtractor().extract(document, selected)

    assert [item.block.id for item in body.blocks] == [
        "start-caption",
        "parameter-table",
    ]
    assert body.end_boundary is not None
    assert body.end_boundary.block.id == "end-caption"


@pytest.mark.parametrize(
    ("caption_text", "artifact", "source_pointer", "pagination_kind"),
    (
        (
            "技术参数详见第四章 设备及主要参数要求",
            "content_list.json",
            "/476/table_caption/0",
            DocumentPaginationKind.PHYSICAL,
        ),
        (
            "第四章 设备及主要参数要求",
            "content_list.json",
            "/476/text",
            DocumentPaginationKind.PHYSICAL,
        ),
        (
            "第四章 设备及主要参数要求",
            "document.xml",
            "/476/table_caption/0",
            DocumentPaginationKind.PHYSICAL,
        ),
        (
            "第四章 设备及主要参数要求",
            "content_list.json",
            "/476/table_caption/0",
            DocumentPaginationKind.STRUCTURAL,
        ),
    ),
)
def test_non_strict_or_untrusted_table_caption_cannot_locate_pdf_section(
    caption_text: str,
    artifact: str,
    source_pointer: str,
    pagination_kind: DocumentPaginationKind,
) -> None:
    """普通正文、包含式引用、错误来源和非 PDF 分页均不能冒充章节边界。"""
    document = _document(
        _block("toc", DocumentBlockType.INDEX, "第四章 设备及主要参数要求"),
        _block(
            "candidate",
            DocumentBlockType.TEXT,
            caption_text,
            artifact=artifact,
            source_pointer=source_pointer,
        ),
    ).model_copy(update={"pagination_kind": pagination_kind})

    with pytest.raises(TenderSectionBoundaryError):
        TenderSectionBodyExtractor().extract(
            document,
            TenderTopLevelSection(
                identifier="第四章",
                title="设备及主要参数要求",
                source_block_id="toc",
            ),
        )


def test_duplicate_pdf_table_caption_start_or_end_is_ambiguous() -> None:
    """同一章节标识的多个可信 caption 不能按首次出现静默猜测。"""
    selected = TenderTopLevelSection(
        identifier="第四章",
        title="设备及主要参数要求",
        source_block_id="toc",
    )
    duplicate_start = _document(
        _block("toc", DocumentBlockType.INDEX, "第四章 设备及主要参数要求"),
        _block(
            "start-1",
            DocumentBlockType.TEXT,
            "第四章 设备及主要参数要求",
            artifact="content_list.json",
            source_pointer="/1/table_caption/0",
        ),
        _block(
            "start-2",
            DocumentBlockType.TEXT,
            "第四章 设备及主要参数要求",
            artifact="content_list.json",
            source_pointer="/2/table_caption/0",
        ),
    )

    with pytest.raises(TenderSectionBoundaryError):
        TenderSectionBodyExtractor().extract(duplicate_start, selected)

    duplicate_end = _document(
        _block("toc", DocumentBlockType.INDEX, "第四章 设备及主要参数要求"),
        _block(
            "start",
            DocumentBlockType.TEXT,
            "第四章 设备及主要参数要求",
            artifact="content_list.json",
            source_pointer="/1/table_caption/0",
        ),
        _block("table", DocumentBlockType.TABLE, "设备 | 参数"),
        _block(
            "end-1",
            DocumentBlockType.TEXT,
            "第五章 合同格式及合同条款",
            artifact="content_list.json",
            source_pointer="/2/table_caption/0",
        ),
        _block(
            "end-2",
            DocumentBlockType.TEXT,
            "第五章 合同格式及合同条款",
            artifact="content_list.json",
            source_pointer="/3/table_caption/0",
        ),
    )

    with pytest.raises(TenderSectionBoundaryError):
        TenderSectionBodyExtractor().extract(duplicate_end, selected)


def test_pdf_table_caption_start_still_stops_at_normal_title_end() -> None:
    """本次真实 PDF 的第五章仍是 TITLE，新增 caption 起点不得破坏既有结尾规则。"""
    document = _document(
        _block("toc", DocumentBlockType.INDEX, "第四章 设备及主要参数要求"),
        _block(
            "start-caption",
            DocumentBlockType.TEXT,
            "第四章 设备及主要参数要求",
            artifact="content_list.json",
            source_pointer="/476/table_caption/0",
        ),
        _block("parameter-table", DocumentBlockType.TABLE, "设备 | 参数"),
        _block("end-title", DocumentBlockType.TITLE, "第五章 合同格式及合同条款"),
        _block("outside", DocumentBlockType.TEXT, "不得进入"),
    )

    body = TenderSectionBodyExtractor().extract(
        document,
        TenderTopLevelSection(
            identifier="第四章",
            title="设备及主要参数要求",
            source_block_id="toc",
        ),
    )

    assert [item.block.id for item in body.blocks] == [
        "start-caption",
        "parameter-table",
    ]
    assert body.end_boundary is not None
    assert body.end_boundary.block.id == "end-title"


def test_candidates_merge_title_bold_and_keyword_reasons_in_order() -> None:
    document = _document(
        _block("start", DocumentBlockType.TITLE, "第三章 技术要求", level=1),
        _block("plain", DocumentBlockType.TEXT, "普通说明"),
        _block("bold", DocumentBlockType.TEXT, "监护仪"),
        _block("keyword", DocumentBlockType.TEXT, "附表：采购标的"),
        _block("table", DocumentBlockType.TABLE, "设备 | 参数\n监护仪 | 10"),
        _block("end", DocumentBlockType.TITLE, "第四章 合同", level=1),
    )
    selected = TenderTopLevelSection(identifier="第三章", title="技术要求", source_block_id="start")
    body = TenderSectionBodyExtractor().extract(document, selected)

    extractor = TenderDeviceCandidateExtractor()
    annex_candidates = extractor.extract_annex_candidates(body)
    candidates = extractor.extract_heading_bold_candidates(
        body,
        bold_lines=(TenderBoldLine(block_id="bold", line_index=0, text="监护仪"),),
    )

    assert [item.line_id for item in annex_candidates] == ["keyword:0"]
    assert [item.line_id for item in candidates] == ["start:0", "bold:0"]
    assert candidates[0].reasons == (CandidateReason.TITLE,)
    assert candidates[1].reasons == (CandidateReason.BOLD,)
    assert candidates[1].heading_level == 1


def test_annex_candidates_only_match_literal_annex_not_target_keyword() -> None:
    document = _document(
        _block("start", DocumentBlockType.TITLE, "第三章 技术要求", level=1),
        _block("target", DocumentBlockType.TEXT, "采购标的：监护仪"),
        _block("annex", DocumentBlockType.TEXT, "附表：除颤仪"),
    )
    body = TenderSectionBodyExtractor().extract(
        document,
        TenderTopLevelSection(
            identifier="第三章",
            title="技术要求",
            source_block_id="start",
        ),
    )

    candidates = TenderDeviceCandidateExtractor().extract_annex_candidates(body)

    assert [item.line_id for item in candidates] == ["annex:0"]


def test_pdf_embedded_annex_row_is_candidate_and_resolves_its_parameter_subtable() -> None:
    """MinerU 合并多张视觉表时，附表行仍须成为一级候选并切出紧随参数表。"""
    document = _document(
        _block("start", DocumentBlockType.TITLE, "第三章 技术要求", level=1),
        _block(
            "table",
            DocumentBlockType.TABLE,
            "<table>"
            "<tr><td>1</td><td>螺旋CT</td><td>技术要求详见附表一</td></tr>"
            "<tr><td>附表七：自动</td><td>粪便</td>"
            "<td>处理分析系统 是否允许进口：否</td></tr>"
            "<tr><th>参数性质</th><th>序号</th><th>具体技术参数</th></tr>"
            "<tr><td></td><td>1</td><td>设备用途：用于粪便样本全自动检测</td></tr>"
            "<tr><td></td><td>2</td><td>附件配置详见附表A</td></tr>"
            "<tr><td>附表八：离心</td><td>机</td><td>是否允许进口：否</td></tr>"
            "<tr><th>参数性质</th><th>序号</th><th>具体技术参数</th></tr>"
            "<tr><td></td><td>1</td><td>最高转速：4200转/分钟</td></tr>"
            "</table>",
        ),
    )
    body = TenderSectionBodyExtractor().extract(
        document,
        TenderTopLevelSection(
            identifier="第三章",
            title="技术要求",
            source_block_id="start",
        ),
    )

    candidates = TenderDeviceCandidateExtractor().extract_annex_candidates(body)
    binding = TenderAnnexTableResolver().first_after(body, candidates[0])

    assert [item.line_id for item in candidates] == ["table:r1", "table:r5"]
    assert candidates[0].text == "附表七：自动粪便处理分析系统 是否允许进口：否"
    assert candidates[0].source_ref.table_row == 1
    assert binding is not None
    assert binding.binding_id == "table:after-r1"
    assert [[cell.text for cell in row] for row in binding.grid.rows] == [
        ["参数性质", "序号", "具体技术参数"],
        ["", "1", "设备用途：用于粪便样本全自动检测"],
        ["", "2", "附件配置详见附表A"],
    ]


def test_bold_device_inherits_parent_title_and_segment_stops_at_peer_title() -> None:
    document = _document(
        _block("start", DocumentBlockType.TITLE, "第三章 技术要求", level=1),
        _block("group", DocumentBlockType.TITLE, "3.1 监护设备", level=2),
        _block("device", DocumentBlockType.TEXT, "监护仪"),
        _block("fact", DocumentBlockType.TEXT, "用途：监护"),
        _block("child", DocumentBlockType.TITLE, "3.1.1 详细参数", level=3),
        _block("child-fact", DocumentBlockType.TEXT, "采样率：1000Hz"),
        _block("peer", DocumentBlockType.TITLE, "3.2 其他设备", level=2),
        _block("outside", DocumentBlockType.TEXT, "不得进入"),
    )
    body = TenderSectionBodyExtractor().extract(
        document,
        TenderTopLevelSection(
            identifier="第三章",
            title="技术要求",
            source_block_id="start",
        ),
    )
    candidates = TenderDeviceCandidateExtractor().extract_heading_bold_candidates(
        body,
        bold_lines=(
            TenderBoldLine(block_id="device", line_index=0, text="监护仪"),
        ),
    )
    device = next(item for item in candidates if item.line_id == "device:0")

    content_range = TenderDeviceContentSegmenter().locate(body, device, None)

    assert device.heading_level == 2
    assert content_range.start_block_index == 2
    assert content_range.end_block_index == 6


def test_table_grid_supports_pipe_and_html_colspan() -> None:
    parser = TenderTableGridParser()
    pipe = parser.parse(
        _block("pipe", DocumentBlockType.TABLE, "设备 | 参数\n监护仪 | 10")
    )
    html = parser.parse(
        _block(
            "html",
            DocumentBlockType.TABLE,
            "<table><tr><th colspan='2'>设备参数</th></tr>"
            "<tr><td>监护仪</td><td>10</td></tr></table>",
        )
    )

    assert [[cell.text for cell in row] for row in pipe.rows] == [
        ["设备", "参数"],
        ["监护仪", "10"],
    ]
    assert html.rows[0][0].text == "设备参数"
    assert html.rows[0][1].text == "设备参数"
    assert html.rows[1][0].cell_id == "html:r1c0"


def test_prompt_grid_collapses_pdf_colspan_and_whitespace_only_duplicate_cells() -> None:
    """MinerU 把三列表重建成细分列时，外发视图应恢复单份视觉内容。"""
    repeated_header = "否允许进口：否具体技术(参数)要求机架孔径≥70cm"
    repeated_header_with_space = "否允许进口：否具体技术(参数)要 求机架孔径≥70cm"
    repeated_fact = "▲球管焦点到等中心点的距离≤56cm"
    repeated_fact_with_space = "▲球管焦点到等中心点的 距离≤56cm"
    grid = TenderTableGridParser().parse(
        _block(
            "pdf-table",
            DocumentBlockType.TABLE,
            "<table>"
            "<tr><td colspan='2'>参数性质</td><td>序号</td>"
            f"<td>{repeated_header}</td><td>{repeated_header_with_space}</td>"
            f"<td>{repeated_header}</td></tr>"
            "<tr><td colspan='2'></td><td>1</td>"
            f"<td>{repeated_fact}</td><td>{repeated_fact_with_space}</td>"
            f"<td>{repeated_fact}</td></tr>"
            "</table>",
        )
    )

    normalized = TenderTablePromptGridNormalizer().normalize(grid)

    assert [[cell.text for cell in row] for row in normalized.rows] == [
        ["参数性质", "序号", repeated_header],
        ["", "1", repeated_fact],
    ]
    assert [[cell.cell_id for cell in row] for row in normalized.rows] == [
        ["pdf-table:r0c0", "pdf-table:r0c2", "pdf-table:r0c3"],
        ["pdf-table:r1c0", "pdf-table:r1c2", "pdf-table:r1c3"],
    ]


def test_table_markdown_escapes_cells_and_slices_from_each_device_row() -> None:
    grid = TenderTableGridParser().parse(
        _block(
            "table",
            DocumentBlockType.TABLE,
            "设备 | 参数\n说明 | 忽略\\值\n监护仪 | 支持 A\\|B\n参数 | 1000Hz\n除颤仪 | 双相波",
        )
    )

    markdown = TenderTableMarkdownSerializer().serialize(grid)
    slices = TenderTableGridSlicer().slice_by_device_rows(grid, (2, 4))

    assert "| 设备 | 参数 |" in markdown
    assert "忽略\\\\值" in markdown
    assert "支持 A\\|B" in markdown
    assert [[cell.text for cell in row] for row in slices[0].rows] == [
        ["设备", "参数"],
        ["监护仪", "支持 A|B"],
        ["参数", "1000Hz"],
    ]
    assert [[cell.text for cell in row] for row in slices[1].rows] == [
        ["设备", "参数"],
        ["除颤仪", "双相波"],
    ]


def test_cross_page_tables_merge_without_visible_text_and_drop_repeated_header() -> None:
    first = _block(
        "table-1",
        DocumentBlockType.TABLE,
        "设备名称 | 参数\n设备名称：监护仪 | 采样率",
    )
    page_number = _block("page-number", DocumentBlockType.PAGE_NUMBER, "1")
    image = _block("image", DocumentBlockType.IMAGE, "")
    second = _block(
        "table-2",
        DocumentBlockType.TABLE,
        "设备名称 | 参数\n设备名称：除颤仪 | 双相波",
    )
    body = TenderSectionBody(
        blocks=(
            LocatedDocumentBlock(order=0, physical_page_number=1, block=first),
            LocatedDocumentBlock(order=1, physical_page_number=1, block=page_number),
            LocatedDocumentBlock(order=2, physical_page_number=2, block=image),
            LocatedDocumentBlock(order=3, physical_page_number=2, block=second),
        )
    )
    parser = TenderTableGridParser()

    groups = TenderCrossPageTableGrouper().group(
        body,
        {first.id: parser.parse(first), second.id: parser.parse(second)},
    )

    assert len(groups) == 1
    assert [item.block.id for item in groups[0].fragments] == ["table-1", "table-2"]
    assert [[cell.text for cell in row] for row in groups[0].grid.rows] == [
        ["设备名称", "参数"],
        ["设备名称：监护仪", "采样率"],
        ["设备名称：除颤仪", "双相波"],
    ]
    assert groups[0].grid.rows[2][0].row == 2
    assert groups[0].grid.rows[2][0].source_ref.block_id == "table-2"
    assert groups[0].grid.rows[2][0].source_ref.table_row == 1


def test_cross_page_group_breaks_on_visible_text_page_gap_and_same_page_tables() -> None:
    tables = tuple(
        _block(f"table-{index}", DocumentBlockType.TABLE, "设备 | 参数\n监护仪 | 1")
        for index in range(1, 6)
    )
    text = _block("paragraph", DocumentBlockType.TEXT, "其他段落")
    body = TenderSectionBody(
        blocks=(
            LocatedDocumentBlock(order=0, physical_page_number=1, block=tables[0]),
            LocatedDocumentBlock(order=1, physical_page_number=1, block=tables[1]),
            LocatedDocumentBlock(order=2, physical_page_number=2, block=text),
            LocatedDocumentBlock(order=3, physical_page_number=2, block=tables[2]),
            LocatedDocumentBlock(order=4, physical_page_number=4, block=tables[3]),
            LocatedDocumentBlock(order=5, physical_page_number=5, block=tables[4]),
        )
    )
    parser = TenderTableGridParser()

    groups = TenderCrossPageTableGrouper().group(
        body,
        {table.id: parser.parse(table) for table in tables},
    )

    assert [[fragment.block.id for fragment in group.fragments] for group in groups] == [
        ["table-1"],
        ["table-2"],
        ["table-3"],
        ["table-4", "table-5"],
    ]


def test_device_name_cell_matcher_normalizes_compatibility_and_whitespace() -> None:
    grid = TenderTableGridParser().parse(
        _block(
            "table",
            DocumentBlockType.TABLE,
            "字段 | 内容\n设 备 名 称：监护仪 | 采样率\n型号 | ECG-1",
        )
    )

    matches = TenderDeviceNameCellMatcher().find(grid)

    assert [cell.cell_id for cell in matches] == ["table:r1c0"]
    assert matches[0].text == "设 备 名 称：监护仪"


def test_adjacent_device_rows_keep_the_later_row_in_each_consecutive_run() -> None:
    assert TenderTableGridSlicer.prefer_later_adjacent_rows((1, 2, 3, 5, 7, 8)) == (
        3,
        5,
        8,
    )
