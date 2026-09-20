from __future__ import annotations

import tempfile

from app.application.ports.document_parser import ParsableDocument, ParsedDocumentArtifacts
from app.application.ports.object_storage import ObjectStorage
from app.domain.document_ir import (
    DocumentBlock,
    DocumentBlockType,
    DocumentIR,
    DocumentPage,
    DocumentPaginationKind,
)
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.docx_ooxml_extractor import DocxOOXMLExtractor


DOCX_PARSER_NAME = "python-docx"
# 1.2 持久化表格结构判定并保留无可见文字的表，旧 1.1 产物仍可读取。
DOCX_PARSER_VERSION = "1.2"
DOCX_PARSER_BACKEND = "ooxml"
DOCX_DOCUMENT_IR_SCHEMA_VERSION = "2.0"
DEFAULT_DOCX_ARTIFACT_PREFIX = "product-scope"
DOCX_ARTIFACT_DIRECTORY = f"docx-ooxml-{DOCX_PARSER_VERSION}"
DOCUMENT_IR_FILE_NAME_TEMPLATE = "document_ir-v{schema_version}.json"
DEFAULT_SPOOLED_DOCUMENT_MEMORY_BYTES = 8 * 1024 * 1024


class DocxDocumentParser:
    """从 MinIO 下载 DOCX，并用本地 OOXML 解析器生成统一文档结构。"""

    def __init__(
        self,
        *,
        storage: ObjectStorage,
        extractor: DocxOOXMLExtractor | None = None,
        spooled_document_memory_bytes: int = DEFAULT_SPOOLED_DOCUMENT_MEMORY_BYTES,
        artifact_prefix: str = DEFAULT_DOCX_ARTIFACT_PREFIX,
    ) -> None:
        self._storage = storage
        self._extractor = extractor or DocxOOXMLExtractor()
        self._spooled_document_memory_bytes = spooled_document_memory_bytes
        self._artifact_prefix = artifact_prefix.strip("/")
        if not self._artifact_prefix:
            raise ValueError("artifact_prefix must not be blank")

    async def parse(self, document: ParsableDocument) -> ParsedDocumentArtifacts:
        """解析 DOCX 正文；物理页数未知时不伪造或持久化页数。"""
        if document.file_format is not DocumentFormat.DOCX:
            raise ValueError("DocxDocumentParser only supports DOCX documents")
        with tempfile.SpooledTemporaryFile(
            max_size=self._spooled_document_memory_bytes,
            mode="w+b",
        ) as document_stream:
            await self._storage.download_to(document.object_key, document_stream)
            document_stream.seek(0)
            extraction = self._extractor.extract(document_stream)

        document_ir = DocumentIR(
            schema_version=DOCX_DOCUMENT_IR_SCHEMA_VERSION,
            document_id=str(document.id),
            parser_name=DOCX_PARSER_NAME,
            parser_version=DOCX_PARSER_VERSION,
            parser_backend=DOCX_PARSER_BACKEND,
            pagination_kind=DocumentPaginationKind.STRUCTURAL,
            pages=self._structural_units(extraction.blocks),
        )
        artifact_prefix = (
            f"{self._artifact_prefix}/{document.id}/{DOCX_ARTIFACT_DIRECTORY}"
        )
        document_ir_key = await self._storage.put_json(
            f"{artifact_prefix}/"
            f"{DOCUMENT_IR_FILE_NAME_TEMPLATE.format(schema_version=document_ir.schema_version)}",
            document_ir.model_dump(mode="json"),
        )
        return ParsedDocumentArtifacts(
            document_ir=document_ir,
            middle_json_object_key=None,
            content_list_object_key=None,
            document_ir_object_key=document_ir_key,
        )

    @staticmethod
    def _structural_units(
        blocks: tuple[DocumentBlock, ...],
    ) -> tuple[DocumentPage, ...]:
        units: list[list[DocumentBlock]] = []
        current: list[DocumentBlock] = []
        for block in blocks:
            if block.type is DocumentBlockType.TITLE and current:
                units.append(current)
                current = []
            current.append(block)
        if current:
            units.append(current)
        return tuple(
            DocumentPage(
                document_order=unit_index,
                physical_page_number=None,
                blocks=tuple(unit_blocks),
            )
            for unit_index, unit_blocks in enumerate(units, start=1)
        )
