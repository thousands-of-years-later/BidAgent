from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.domain.ori_document import DocumentFormat, OriDocument
from app.domain.product_document_scope import ProductScopeAnalysisStatus


class OriDocumentResponse(BaseModel):
    """已上传 PDF 或 DOCX 原始产品文档的公开元数据。"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    file_name: str
    file_format: DocumentFormat
    file_hash: str
    version: int
    upload_date: datetime
    page_count: int | None

    @classmethod
    def from_domain(cls, document: OriDocument) -> "OriDocumentResponse":
        return cls(
            id=document.id,
            file_name=document.file_name,
            file_format=document.file_format,
            file_hash=document.file_hash,
            version=document.version,
            upload_date=document.upload_date,
            page_count=document.page_count,
        )


class ProductDocumentUploadResponse(OriDocumentResponse):
    """上传元数据及自动创建的异步分析任务提示。"""

    analysis_id: UUID
    analysis_status: ProductScopeAnalysisStatus
    message: str
