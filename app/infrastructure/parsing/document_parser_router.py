from __future__ import annotations

from app.application.ports.document_parser import (
    DocumentParser,
    ParsableDocument,
    ParsedDocumentArtifacts,
)
from app.domain.ori_document import DocumentFormat


class FormatRoutingDocumentParser:
    """按源文档格式选择 PDF MinerU 或本地 DOCX 解析器。"""

    def __init__(
        self,
        *,
        pdf_parser: DocumentParser,
        docx_parser: DocumentParser,
    ) -> None:
        self._pdf_parser = pdf_parser
        self._docx_parser = docx_parser

    async def parse(self, document: ParsableDocument) -> ParsedDocumentArtifacts:
        """把格式路由限定在已上传时校验过的两种文档格式。"""
        if document.file_format is DocumentFormat.PDF:
            return await self._pdf_parser.parse(document)
        if document.file_format is DocumentFormat.DOCX:
            return await self._docx_parser.parse(document)
        raise ValueError(f"Unsupported document format: {document.file_format}")
