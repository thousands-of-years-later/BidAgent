from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.ori_document import DocumentFormat


class BidDocumentUploadResponse(BaseModel):
    """待后续识别为招标文件或器械参数文件的上传元数据。"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    file_name: str
    file_format: DocumentFormat
    file_hash: str
    version: int
    upload_date: datetime
    page_count: int | None
    document_type: BidDocumentType | None
    message: str

    @classmethod
    def from_domain(
        cls,
        document: BidDocument,
        message: str,
    ) -> "BidDocumentUploadResponse":
        return cls(
            id=document.id,
            file_name=document.file_name,
            file_format=document.file_format,
            file_hash=document.file_hash,
            version=document.version,
            upload_date=document.upload_date,
            page_count=document.page_count,
            document_type=document.document_type,
            message=message,
        )
