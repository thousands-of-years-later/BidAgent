from __future__ import annotations

from io import BytesIO

from docx import Document
from docx.enum.style import WD_STYLE_TYPE

from app.domain.document_ir import DocumentIR, DocumentPage
from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor
from app.infrastructure.parsing.tender_typography import DocxTenderTypographyExtractor


def _parse(stream: BytesIO) -> tuple[DocumentIR, BytesIO]:
    stream.seek(0)
    blocks = DocxOOXMLExtractor().extract(stream).blocks
    document = DocumentIR(
        schema_version="2.0",
        document_id="doc",
        parser_name="python-docx",
        parser_version="1",
        parser_backend="ooxml",
        pages=(DocumentPage(document_order=1, physical_page_number=None, blocks=blocks),),
    )
    stream.seek(0)
    return document, stream


def test_extracts_only_lines_whose_visible_runs_are_all_bold() -> None:
    source = Document()
    fully_bold = source.add_paragraph()
    fully_bold.add_run("监护仪").bold = True
    mixed = source.add_paragraph()
    mixed.add_run("部分").bold = True
    mixed.add_run("普通")
    stream = BytesIO()
    source.save(stream)
    document, stream = _parse(stream)

    result = DocxTenderTypographyExtractor().extract(stream, document)

    assert [(item.block_id, item.line_index, item.text) for item in result.bold_lines] == [
        (document.pages[0].blocks[0].id, 0, "监护仪")
    ]


def test_resolves_paragraph_style_and_explicit_run_override() -> None:
    source = Document()
    style = source.styles.add_style("FullBold", WD_STYLE_TYPE.PARAGRAPH)
    style.font.bold = True
    inherited = source.add_paragraph("超声诊断仪", style=style)
    overridden = source.add_paragraph(style=style)
    overridden.add_run("明确关闭").bold = False
    assert inherited.text
    stream = BytesIO()
    source.save(stream)
    document, stream = _parse(stream)

    result = DocxTenderTypographyExtractor().extract(stream, document)

    assert [item.text for item in result.bold_lines] == ["超声诊断仪"]
