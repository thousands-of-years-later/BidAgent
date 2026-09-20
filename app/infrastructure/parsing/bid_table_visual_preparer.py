from __future__ import annotations

import asyncio
from typing import BinaryIO

from app.application.ports.bid_table_vision import VisualTableImage
from app.business.bid_parsing.tender_device_library import LocatedDocumentBlock
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.docx_table_isolator import DocxTableIsolator
from app.infrastructure.parsing.docx_to_pdf_converter import LibreOfficeDocxToPdfConverter
from app.infrastructure.parsing.pdfium_table_renderer import (
    PdfiumIsolatedTableRenderer,
    PdfiumTenderTableRenderer,
)


class BidTableVisualImagePreparer:
    """从原始 PDF/DOCX 表格位置得到受限 PNG，不在事件循环执行渲染或转换。"""

    def __init__(
        self,
        *,
        pdf_renderer: PdfiumTenderTableRenderer,
        docx_pdf_renderer: PdfiumIsolatedTableRenderer,
        converter: LibreOfficeDocxToPdfConverter,
        isolator: DocxTableIsolator | None = None,
    ) -> None:
        self._pdf_renderer = pdf_renderer
        self._docx_pdf_renderer = docx_pdf_renderer
        self._converter = converter
        self._isolator = isolator or DocxTableIsolator()

    async def prepare(
        self,
        source_stream: BinaryIO,
        located: LocatedDocumentBlock,
        file_format: DocumentFormat,
    ) -> tuple[VisualTableImage, ...]:
        return await asyncio.to_thread(
            self._prepare_sync, source_stream, located, file_format
        )

    def _prepare_sync(
        self,
        source_stream: BinaryIO,
        located: LocatedDocumentBlock,
        file_format: DocumentFormat,
    ) -> tuple[VisualTableImage, ...]:
        if file_format is DocumentFormat.PDF:
            return (self._pdf_renderer.render_visual_block(source_stream, located),)
        if file_format is DocumentFormat.DOCX:
            source_stream.seek(0)
            source = source_stream.read()
            if not isinstance(source, bytes) or not source:
                raise ValueError("source DOCX must not be empty")
            isolated_docx = self._isolator.isolate(source, located.block)
            pdf_bytes = self._converter.convert(isolated_docx)
            return self._docx_pdf_renderer.render(
                pdf_bytes, source_block_id=located.block.id
            )
        raise ValueError("unsupported table source format")
