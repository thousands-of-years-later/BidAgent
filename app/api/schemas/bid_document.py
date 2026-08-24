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
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryFailureStage,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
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
    device_library_analysis_id: UUID | None
    device_library_status: BidDeviceLibraryStatus | None
    message: str

    @classmethod
    def from_domain(
        cls,
        document: BidDocument,
        message: str,
        section_analysis: BidDocumentSectionAnalysis | None = None,
        device_library_analysis: BidDeviceLibraryExtraction | None = None,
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
            device_library_analysis_id=(
                device_library_analysis.id
                if device_library_analysis is not None
                else None
            ),
            device_library_status=(
                device_library_analysis.status
                if device_library_analysis is not None
                else None
            ),
            message=message,
        )


class TenderSourceReferenceResponse(BaseModel):
    """可由调用方定位回 DocumentIR 的严格原文来源。"""

    model_config = ConfigDict(from_attributes=True)

    block_id: str
    source_pointer: str
    physical_page_number: int | None
    line_index: int | None
    table_row: int | None
    table_column: int | None


class TenderDeviceSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    sequence_no: int
    fact_count: int
    source_refs: tuple[TenderSourceReferenceResponse, ...]

    @classmethod
    def from_domain(cls, device: TenderDevice) -> "TenderDeviceSummaryResponse":
        return cls.model_validate(device)


class BidDeviceLibraryResponse(BaseModel):
    analysis_id: UUID
    document_id: UUID
    status: BidDeviceLibraryStatus
    partial: bool
    extraction_path: BidDeviceExtractionPath | None
    review_codes: tuple[str, ...]
    failure_stage: BidDeviceLibraryFailureStage | None
    error_code: str | None
    total: int
    offset: int
    limit: int
    items: tuple[TenderDeviceSummaryResponse, ...]

    @classmethod
    def from_domain(
        cls,
        extraction: BidDeviceLibraryExtraction,
        total: int,
        devices: tuple[TenderDevice, ...],
        offset: int,
        limit: int,
    ) -> "BidDeviceLibraryResponse":
        return cls(
            analysis_id=extraction.id,
            document_id=extraction.document_id,
            status=extraction.status,
            partial=extraction.partial,
            extraction_path=extraction.extraction_path,
            review_codes=extraction.review_issues,
            failure_stage=extraction.failure_stage,
            error_code=extraction.error_code,
            total=total,
            offset=offset,
            limit=limit,
            items=tuple(TenderDeviceSummaryResponse.from_domain(item) for item in devices),
        )


class TenderDeviceFactResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    sequence_no: int
    kind: BidDeviceFactKind
    key_text: str | None
    value_text: str | None
    statement_text: str | None
    fact_status: BidDeviceFactStatus
    extraction_path: BidDeviceExtractionPath
    source_refs: tuple[TenderSourceReferenceResponse, ...]

    @classmethod
    def from_domain(cls, fact: TenderDeviceFact) -> "TenderDeviceFactResponse":
        return cls.model_validate(fact)


class TenderDeviceFactPageResponse(BaseModel):
    document_id: UUID
    device_id: UUID
    total: int
    offset: int
    limit: int
    items: tuple[TenderDeviceFactResponse, ...]


class BidDeviceLibraryRetryResponse(BaseModel):
    analysis_id: UUID
    document_id: UUID
    status: BidDeviceLibraryStatus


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
