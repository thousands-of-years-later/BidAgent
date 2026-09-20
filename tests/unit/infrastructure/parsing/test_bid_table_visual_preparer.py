from __future__ import annotations

from io import BytesIO

import pytest
from docx import Document
from PIL import Image

from app.business.bid_parsing.tender_device_library import LocatedDocumentBlock
from app.domain.document_ir import DocumentBlock, DocumentBlockSource, DocumentBlockType
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.bid_table_visual_preparer import BidTableVisualImagePreparer
from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor
from app.infrastructure.parsing.pdfium_table_renderer import (
    PdfiumIsolatedTableRenderer,
    PdfiumTenderTableRenderer,
)


def _pdf() -> bytes:
    image = Image.new("RGB", (100, 100), "white")
    output = BytesIO()
    image.save(output, format="PDF")
    image.close()
    return output.getvalue()


class _Converter:
    def __init__(self) -> None:
        self.table_text: str | None = None

    def convert(self, docx_bytes: bytes) -> bytes:
        document = Document(BytesIO(docx_bytes))
        assert len(document.tables) == 1
        assert len(document.paragraphs) == 0
        self.table_text = document.tables[0].cell(0, 0).text
        return _pdf()


@pytest.mark.asyncio
async def test_preparer_isolates_docx_source_table_before_rendering() -> None:
    document = Document()
    document.add_paragraph("原文前言")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).merge(table.cell(0, 1)).text = "目标参数表"
    source = BytesIO()
    document.save(source)
    block = next(
        block
        for block in DocxOOXMLExtractor().extract(BytesIO(source.getvalue())).blocks
        if block.type is DocumentBlockType.TABLE
    )
    converter = _Converter()
    preparer = BidTableVisualImagePreparer(
        pdf_renderer=PdfiumTenderTableRenderer(),
        docx_pdf_renderer=PdfiumIsolatedTableRenderer(),
        converter=converter,
    )

    images = await preparer.prepare(
        BytesIO(source.getvalue()),
        LocatedDocumentBlock(order=0, physical_page_number=None, block=block),
        DocumentFormat.DOCX,
    )

    assert converter.table_text == "目标参数表"
    assert len(images) == 1
    assert images[0].source_block_id == block.id
    assert images[0].original_page_number is None


@pytest.mark.asyncio
async def test_preparer_crops_pdf_table_even_without_text_grid() -> None:
    block = DocumentBlock(
        id="pdf-table",
        type=DocumentBlockType.TABLE,
        text="",
        bbox=(100, 100, 900, 900),
        source=DocumentBlockSource(artifact="content_list.json", source_pointer="/1"),
    )
    preparer = BidTableVisualImagePreparer(
        pdf_renderer=PdfiumTenderTableRenderer(),
        docx_pdf_renderer=PdfiumIsolatedTableRenderer(),
        converter=_Converter(),
    )

    images = await preparer.prepare(
        BytesIO(_pdf()),
        LocatedDocumentBlock(order=0, physical_page_number=1, block=block),
        DocumentFormat.PDF,
    )

    assert len(images) == 1
    assert images[0].source_block_id == "pdf-table"
    assert images[0].original_page_number == 1
