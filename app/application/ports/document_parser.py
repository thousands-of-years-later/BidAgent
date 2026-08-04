from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from app.domain.document_ir import DocumentIR
from app.domain.ori_document import OriDocument


@dataclass(frozen=True, slots=True)
class ParsedDocumentArtifacts:
    """全文解析后持久化的统一结构及可选原始解析产物对象键。"""

    document_ir: DocumentIR
    middle_json_object_key: str | None
    content_list_object_key: str | None
    document_ir_object_key: str


@runtime_checkable
class DocumentParser(Protocol):
    """全文 PDF 或 DOCX 解析端口。"""

    async def parse(self, document: OriDocument) -> ParsedDocumentArtifacts: ...
