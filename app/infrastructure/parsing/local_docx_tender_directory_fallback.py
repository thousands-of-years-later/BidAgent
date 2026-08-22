from __future__ import annotations

import tempfile

from app.application.ports.document_parser import ParsableDocument
from app.application.ports.object_storage import ObjectStorage
from app.business.bid_parsing.docx_tender_directory_fallback import (
    DocxTenderDirectoryFallbackExtractor,
)
from app.domain.bid_document_section import TenderTopLevelSection
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.docx_document_parser import (
    DEFAULT_SPOOLED_DOCUMENT_MEMORY_BYTES,
)
from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor


class LocalDocxTenderDirectoryFallback:
    """重新读取 MinIO 中的 DOCX，提取带字符偏移的有序行和目录候选。"""

    def __init__(
        self,
        *,
        storage: ObjectStorage,
        ooxml_extractor: DocxOOXMLExtractor | None = None,
        directory_extractor: DocxTenderDirectoryFallbackExtractor | None = None,
        spooled_document_memory_bytes: int = DEFAULT_SPOOLED_DOCUMENT_MEMORY_BYTES,
    ) -> None:
        self._storage = storage
        self._ooxml_extractor = ooxml_extractor or DocxOOXMLExtractor()
        self._directory_extractor = (
            directory_extractor or DocxTenderDirectoryFallbackExtractor()
        )
        self._spooled_document_memory_bytes = spooled_document_memory_bytes

    async def extract(
        self,
        document: ParsableDocument,
    ) -> tuple[TenderTopLevelSection, ...]:
        if document.file_format is not DocumentFormat.DOCX:
            raise ValueError("local DOCX directory fallback only supports DOCX")
        with tempfile.SpooledTemporaryFile(
            max_size=self._spooled_document_memory_bytes,
            mode="w+b",
        ) as document_stream:
            await self._storage.download_to(document.object_key, document_stream)
            document_stream.seek(0)
            evidence = self._ooxml_extractor.extract_paginated_lines(
                document_stream
            )
        return self._directory_extractor.extract(evidence)
