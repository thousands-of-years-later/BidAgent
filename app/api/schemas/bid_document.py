from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
    BidDocumentSectionFailureStage,
)
from app.domain.ori_document import DocumentFormat


class BidDocumentUploadResponse(BaseModel):
    """已按用户指定业务类型保存的上传元数据。"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    file_name: str
    file_format: DocumentFormat
    file_hash: str
    version: int
    upload_date: datetime
    page_count: int | None
    document_type: BidDocumentType
    analysis_id: UUID | None
    analysis_status: BidDocumentSectionAnalysisStatus | None
    message: str

    @classmethod
    def from_domain(
        cls,
        document: BidDocument,
        message: str,
        section_analysis: BidDocumentSectionAnalysis | None = None,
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
            analysis_id=(
                section_analysis.id if section_analysis is not None else None
            ),
            analysis_status=(
                section_analysis.status if section_analysis is not None else None
            ),
            message=message,
        )


class BidDocumentSectionAnalysisResponse(BaseModel):
    """招标文件设备参数章节分析的公开状态，不暴露目录标题。"""

    analysis_id: UUID
    document_id: UUID
    status: BidDocumentSectionAnalysisStatus
    result: str | None
    page_count: int | None
    failure_stage: BidDocumentSectionFailureStage | None
    error_code: str | None
    version: int
    attempt_count: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(
        cls,
        analysis: BidDocumentSectionAnalysis,
    ) -> "BidDocumentSectionAnalysisResponse":
        result: str | None = None
        if analysis.status is BidDocumentSectionAnalysisStatus.COMPLETED:
            result = analysis.selected_section_identifier
        elif (
            analysis.status
            is BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW
        ):
            result = "UNKNOWN"
        return cls(
            analysis_id=analysis.id,
            document_id=analysis.document_id,
            status=analysis.status,
            result=result,
            page_count=analysis.page_count,
            failure_stage=analysis.failure_stage,
            error_code=analysis.error_code,
            version=analysis.version,
            attempt_count=analysis.attempt_count,
            created_at=analysis.created_at,
            updated_at=analysis.updated_at,
        )
