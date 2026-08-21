from __future__ import annotations

import tempfile

from app.application.ports.document_parser import ParsableDocument, ParsedDocumentArtifacts
from app.application.ports.object_storage import ObjectStorage
from app.domain.ori_document import DocumentFormat
from app.infrastructure.parsing.mineru_client import MinerUApiClient
from app.infrastructure.parsing.mineru_document_ir_normalizer import (
    MinerUDocumentIRNormalizer,
)


DEFAULT_PARSER_ARTIFACT_PREFIX = "product-scope"
DOCUMENT_IR_FILE_NAME_TEMPLATE = "document_ir-v{schema_version}.json"
DEFAULT_SPOOLED_PDF_MEMORY_BYTES = 8 * 1024 * 1024


class MinerUDocumentParser:
    """从对象存储取得 PDF，调用官方 MinerU 并保存可追溯 JSON 产物。"""

    def __init__(
        self,
        *,
        storage: ObjectStorage,
        client: MinerUApiClient,
        normalizer: MinerUDocumentIRNormalizer | None = None,
        spooled_pdf_memory_bytes: int = DEFAULT_SPOOLED_PDF_MEMORY_BYTES,
        artifact_prefix: str = DEFAULT_PARSER_ARTIFACT_PREFIX,
    ) -> None:
        self._storage = storage
        self._client = client
        self._normalizer = normalizer or MinerUDocumentIRNormalizer()
        self._spooled_pdf_memory_bytes = spooled_pdf_memory_bytes
        self._artifact_prefix = artifact_prefix.strip("/")
        if not self._artifact_prefix:
            raise ValueError("artifact_prefix must not be blank")

    async def parse(self, document: ParsableDocument) -> ParsedDocumentArtifacts:
        """解析整份源文档；超过内存阈值时临时流自动落盘并在结束时删除。"""
        if document.file_format is not DocumentFormat.PDF:
            raise ValueError("MinerUDocumentParser only supports PDF documents")
        with tempfile.SpooledTemporaryFile(
            max_size=self._spooled_pdf_memory_bytes,
            mode="w+b",
        ) as document_stream:
            await self._storage.download_to(document.object_key, document_stream)
            document_stream.seek(0)
            result = await self._client.parse_document(
                document.file_name,
                document_stream,
                document.file_format,
            )

        document_ir = self._normalizer.normalize(
            document_id=str(document.id),
            content_list=result.content_list,
            middle_json=result.middle_json,
            parser_version=result.parser_version,
            parser_backend=result.parser_backend,
        )
        parser_version = self._safe_path_component(document_ir.parser_version)
        artifact_prefix = (
            f"{self._artifact_prefix}/{document.id}/mineru-{parser_version}"
        )
        middle_key = await self._storage.put_json(
            f"{artifact_prefix}/middle.json", result.middle_json
        )
        content_list_key = await self._storage.put_json(
            f"{artifact_prefix}/content_list.json", result.content_list
        )
        document_ir_key = await self._storage.put_json(
            f"{artifact_prefix}/"
            f"{DOCUMENT_IR_FILE_NAME_TEMPLATE.format(schema_version=document_ir.schema_version)}",
            document_ir.model_dump(mode="json"),
        )
        return ParsedDocumentArtifacts(
            document_ir=document_ir,
            middle_json_object_key=middle_key,
            content_list_object_key=content_list_key,
            document_ir_object_key=document_ir_key,
        )

    @staticmethod
    def _safe_path_component(value: str) -> str:
        safe_value = "".join(
            character
            for character in value
            if character.isalnum() or character in {"-", ".", "_"}
        )
        return safe_value or "unknown"
