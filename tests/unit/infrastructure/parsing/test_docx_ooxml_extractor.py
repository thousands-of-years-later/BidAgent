from __future__ import annotations

import io
import zipfile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.domain.document_ir import DocumentBlockType
from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor


BOOKMARK_ID = "1"
BOOKMARK_NAME = "monitoring-models"
TABLE_HEADER = "型号"
TABLE_VALUE = "IM70"
DIRECT_OUTLINE_LEVEL = "1"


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
