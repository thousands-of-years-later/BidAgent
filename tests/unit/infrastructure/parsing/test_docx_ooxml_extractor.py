from __future__ import annotations

import io
import zipfile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.domain.document_ir import DocumentBlockType, TableLayoutKind
from app.business.bid_parsing.tender_device_library import TenderTableGridParser
from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor


BOOKMARK_ID = "1"
BOOKMARK_NAME = "monitoring-models"
TABLE_HEADER = "型号"
TABLE_VALUE = "IM70"
DIRECT_OUTLINE_LEVEL = "1"
STATIC_TOC_FIRST_HEADING = "A 产品规格"
STATIC_TOC_SECOND_HEADING = "A.1 监护仪类型"


def _build_docx_with_toc_and_content() -> io.BytesIO:
    document = Document()
    toc_style = document.styles.add_style("TOC 1", WD_STYLE_TYPE.PARAGRAPH)
    toc_paragraph = document.add_paragraph(style=toc_style)
    hyperlink = OxmlElement("w:hyperlink")
    hyperlink.set(qn("w:anchor"), BOOKMARK_NAME)
    run = OxmlElement("w:r")
    text = OxmlElement("w:t")
    text.text = "病人监护仪型号"
    run.append(text)
    hyperlink.append(run)
    toc_paragraph._p.append(hyperlink)

    heading = document.add_heading("病人监护仪型号", level=1)
    bookmark_start = OxmlElement("w:bookmarkStart")
    bookmark_start.set(qn("w:id"), BOOKMARK_ID)
    bookmark_start.set(qn("w:name"), BOOKMARK_NAME)
    bookmark_end = OxmlElement("w:bookmarkEnd")
    bookmark_end.set(qn("w:id"), BOOKMARK_ID)
    heading._p.insert(1, bookmark_start)
    heading._p.append(bookmark_end)

    document.add_paragraph("适用型号：IM50、IM70。")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = TABLE_HEADER
    table.cell(0, 1).text = "名称"
    table.cell(1, 0).text = TABLE_VALUE
    table.cell(1, 1).text = "病人监护仪"
    document.add_heading("技术参数", level=2)

    stream = io.BytesIO()
    document.save(stream)
    stream.seek(0)
    return stream


def _save_document(document: Document) -> io.BytesIO:
    """把测试文档保存到内存，避免测试依赖工作区外的真实说明书。"""
    stream = io.BytesIO()
    document.save(stream)
    stream.seek(0)
    return stream


def _build_docx_with_static_paragraph_toc() -> io.BytesIO:
    """模拟 PDF 转 DOCX 后目录域丢失、仅剩点线和页码的目录。"""
    document = Document()
    document.add_paragraph("目 录")
    document.add_paragraph(f"{STATIC_TOC_FIRST_HEADING} .......... 146")
    document.add_paragraph(f"{STATIC_TOC_SECOND_HEADING} .......... 146")
    document.add_heading(STATIC_TOC_FIRST_HEADING, level=1)
    document.add_paragraph("适用型号：iM50、iM60、iM70、iM80。")
    document.add_heading(STATIC_TOC_SECOND_HEADING, level=2)
    return _save_document(document)


def _build_docx_with_static_table_toc() -> io.BytesIO:
    """模拟目录被转换为表格，编号、标题和页码分别位于不同单元格。"""
    document = Document()
    document.add_paragraph("目录")
    document.add_paragraph("精选")
    table = document.add_table(rows=2, cols=3)
    table.cell(0, 0).text = "1.1"
    table.cell(0, 1).text = "产品简介及系统要求................"
    table.cell(0, 2).text = "3"
    table.cell(1, 0).text = "1.2"
    table.cell(1, 1).text = "产品功能特性......................"
    table.cell(1, 2).text = "3"
    document.add_heading("1.1产品简介及系统要求", level=1)
    document.add_paragraph("系统支持 ECG-A 与 ECG-B。")
    document.add_heading("1.2产品功能特性", level=1)
    return _save_document(document)


def test_extracts_toc_heading_body_and_table_in_document_order() -> None:
    extraction = DocxOOXMLExtractor().extract(_build_docx_with_toc_and_content())

    assert [block.type for block in extraction.blocks] == [
        DocumentBlockType.INDEX,
        DocumentBlockType.TITLE,
        DocumentBlockType.TEXT,
        DocumentBlockType.TABLE,
        DocumentBlockType.TITLE,
    ]
    assert extraction.blocks[0].target_bookmark == BOOKMARK_NAME
    assert extraction.blocks[0].level == 1
    assert extraction.blocks[1].source.bookmark_names == (BOOKMARK_NAME,)
    assert extraction.blocks[1].level == 1
    assert extraction.blocks[2].text == "适用型号：IM50、IM70。"
    assert TABLE_HEADER in extraction.blocks[3].text
    assert TABLE_VALUE in extraction.blocks[3].text


def test_keeps_external_hyperlink_text_without_resolving_it() -> None:
    source = _build_docx_with_toc_and_content()
    stream = io.BytesIO()
    relationship = (
        b'<Relationship Id="rIdExternal" '
        b'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
        b'Target="https://example.invalid" TargetMode="External"/>'
    )
    with zipfile.ZipFile(source) as input_archive, zipfile.ZipFile(
        stream, mode="w"
    ) as output_archive:
        for info in input_archive.infolist():
            content = input_archive.read(info.filename)
            if info.filename == "word/_rels/document.xml.rels":
                content = content.replace(b"</Relationships>", relationship + b"</Relationships>")
            output_archive.writestr(info, content)
    stream.seek(0)

    extraction = DocxOOXMLExtractor().extract(stream)

    assert extraction.blocks[0].type is DocumentBlockType.INDEX
    assert extraction.blocks[0].text


def test_extracts_direct_outline_and_short_numbered_headings_without_lists() -> None:
    """部分 DOCX 不使用 Heading 样式，仍要保留可靠的标题结构。"""
    document = Document()
    direct_outline = document.add_paragraph("System overview")
    paragraph_properties = direct_outline._p.get_or_add_pPr()
    outline_level = OxmlElement("w:outlineLvl")
    outline_level.set(qn("w:val"), DIRECT_OUTLINE_LEVEL)
    paragraph_properties.append(outline_level)

    document.add_paragraph("1.2 Supported models")
    body = document.add_paragraph("IM50 and IM70 are supported.")
    numbered_list = document.add_paragraph("1. Connect the power cable")
    list_properties = numbered_list._p.get_or_add_pPr()
    list_properties.append(OxmlElement("w:numPr"))

    stream = io.BytesIO()
    document.save(stream)
    stream.seek(0)

    extraction = DocxOOXMLExtractor().extract(stream)

    assert [block.type for block in extraction.blocks] == [
        DocumentBlockType.TITLE,
        DocumentBlockType.TITLE,
        DocumentBlockType.TEXT,
        DocumentBlockType.LIST,
    ]
    assert extraction.blocks[0].level == 2
    assert extraction.blocks[1].level == 2
    assert extraction.blocks[2].text == body.text


def test_extracts_static_paragraph_toc_entries_as_individual_indexes() -> None:
    extraction = DocxOOXMLExtractor().extract(_build_docx_with_static_paragraph_toc())

    assert [block.type for block in extraction.blocks] == [
        DocumentBlockType.TEXT,
        DocumentBlockType.INDEX,
        DocumentBlockType.INDEX,
        DocumentBlockType.TITLE,
        DocumentBlockType.TEXT,
        DocumentBlockType.TITLE,
    ]
    assert [block.text for block in extraction.blocks[1:3]] == [
        STATIC_TOC_FIRST_HEADING,
        STATIC_TOC_SECOND_HEADING,
    ]
    assert all(block.target_bookmark is None for block in extraction.blocks[1:3])


def test_extracts_each_static_table_toc_row_with_its_own_source_path() -> None:
    extraction = DocxOOXMLExtractor().extract(_build_docx_with_static_table_toc())

    index_blocks = [
        block for block in extraction.blocks if block.type is DocumentBlockType.INDEX
    ]
    assert [block.text for block in index_blocks] == [
        "1.1 产品简介及系统要求",
        "1.2 产品功能特性",
    ]
    assert index_blocks[0].source.source_pointer.endswith("/w:tr[1]")
    assert index_blocks[1].source.source_pointer.endswith("/w:tr[2]")
    assert DocumentBlockType.TABLE not in {
        block.type for block in extraction.blocks
    }


def test_does_not_treat_dotted_body_text_as_toc_without_explicit_marker() -> None:
    document = Document()
    document.add_paragraph("校准结果................ 3")

    extraction = DocxOOXMLExtractor().extract(_save_document(document))

    assert extraction.blocks[0].type is DocumentBlockType.TEXT


def test_recognizes_localized_chinese_toc_style_name() -> None:
    document = Document()
    toc_style = document.styles.add_style("目录 1", WD_STYLE_TYPE.PARAGRAPH)
    document.add_paragraph("产品规格", style=toc_style)

    extraction = DocxOOXMLExtractor().extract(_save_document(document))

    assert extraction.blocks[0].type is DocumentBlockType.INDEX


def test_expands_horizontal_grid_span_into_a_rectangular_logical_table() -> None:
    """真实招标参数表的备注行横跨两列，展开后才能进入 Markdown 流程。"""
    document = Document()
    table = document.add_table(rows=3, cols=3)
    for column, value in enumerate(("设备名称", "序号", "具体技术参数")):
        table.cell(0, column).text = value
    # 附表路径中的设备名位于表格上方，参数表设备名列允许为空；该空首列不能被
    # 管道表的外框清理误删。
    for column, value in enumerate(("", "1", "清洗参数")):
        table.cell(1, column).text = value
    table.cell(2, 0).text = "备注"
    merged = table.cell(2, 1).merge(table.cell(2, 2))
    merged.text = "星号参数需要证明材料"

    extraction = DocxOOXMLExtractor().extract(_save_document(document))
    table_block = extraction.blocks[0]
    grid = TenderTableGridParser().parse(table_block)

    assert [len(row) for row in grid.rows] == [3, 3, 3]
    assert [cell.text for cell in grid.rows[1]] == ["", "1", "清洗参数"]
    assert [cell.text for cell in grid.rows[2]] == [
        "备注",
        "星号参数需要证明材料",
        "星号参数需要证明材料",
    ]


def test_expands_vertical_merge_with_the_restart_cell_text() -> None:
    """纵向合并的续接单元格必须继承起始值，不能生成空设备归属。"""
    document = Document()
    table = document.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "设备名称"
    table.cell(0, 1).text = "参数"
    merged = table.cell(1, 0).merge(table.cell(2, 0))
    merged.text = "血气分析仪"
    table.cell(1, 1).text = "检测项目"
    table.cell(2, 1).text = "样本量"

    extraction = DocxOOXMLExtractor().extract(_save_document(document))
    table_block = extraction.blocks[0]
    grid = TenderTableGridParser().parse(table_block)

    assert [cell.text for cell in grid.rows[1]] == ["血气分析仪", "检测项目"]
    assert [cell.text for cell in grid.rows[2]] == ["血气分析仪", "样本量"]


def test_table_layout_marks_merged_table_for_visual_extraction() -> None:
    """合并关系不能由扁平文本恢复，必须进入视觉参数提取路径。"""
    document = Document()
    plain = document.add_table(rows=2, cols=2)
    plain.cell(0, 0).text = "设备"
    plain.cell(0, 1).text = "参数"
    plain.cell(1, 0).text = "监护仪"
    plain.cell(1, 1).text = "心率"
    merged = document.add_table(rows=2, cols=2)
    merged.cell(0, 0).merge(merged.cell(0, 1)).text = "监护仪"
    merged.cell(1, 0).text = "参数"
    merged.cell(1, 1).text = "心率"

    blocks = DocxOOXMLExtractor().extract(_save_document(document)).blocks

    assert [block.table_layout for block in blocks] == [
        TableLayoutKind.SIMPLE,
        TableLayoutKind.COMPLEX,
    ]
    assert blocks[1].source.source_pointer.endswith("/w:tbl[2]")


def test_empty_docx_table_retains_source_location() -> None:
    """图片或绘图表格即使没有可见文字，也应能从原文定位。"""
    document = Document()
    document.add_table(rows=1, cols=1)

    blocks = DocxOOXMLExtractor().extract(_save_document(document)).blocks

    assert len(blocks) == 1
    assert blocks[0].type is DocumentBlockType.TABLE
    assert blocks[0].text == ""
    assert blocks[0].source.source_pointer.endswith("/w:tbl[1]")
