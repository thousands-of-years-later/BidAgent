from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from fastapi.responses import JSONResponse

from app.api.dependencies import (
    get_bid_document_section_analysis_query_handler,
    get_bid_document_section_analysis_retry_handler,
    get_bid_device_facts_query_handler,
    get_bid_device_library_query_handler,
    get_bid_device_library_retry_handler,
    get_upload_bid_document_handler,
)
from app.api.schemas.bid_document import (
    BidDocumentSectionAnalysisResponse,
    BidDocumentUploadResponse,
    BidDeviceLibraryResponse,
    BidDeviceLibraryRetryResponse,
    TenderDeviceFactPageResponse,
    TenderDeviceFactResponse,
)
from app.application.classify_bid_document_section import (
    GetBidDocumentSectionAnalysisHandler,
    RetryBidDocumentSectionAnalysisHandler,
)
from app.application.ingest_bid_document import (
    UploadBidDocumentCommand,
    UploadBidDocumentHandler,
)
from app.application.extract_bid_device_library import (
    GetBidDeviceFactsHandler,
    GetBidDeviceLibraryHandler,
    RetryBidDeviceLibraryHandler,
)
from app.shared.constants import (
    DEFAULT_BID_DEVICE_API_PAGE_SIZE,
    MAX_BID_DEVICE_API_PAGE_SIZE,
)
from app.domain.bid_document import BidDocumentType


BID_DOCUMENT_UPLOAD_SUCCESS_MESSAGE = "文件上传成功，已按用户指定类型保存。"
BID_DOCUMENT_UPLOAD_QUEUED_MESSAGE = "文件上传成功，招标文件章节分析已排队。"
BID_DEVICE_PARAMETER_UPLOAD_QUEUED_MESSAGE = (
    "文件上传成功，设备参数解析与设备信息提取已排队。"
)

router = APIRouter(prefix="/bid-documents", tags=["Bid documents"])


@router.post(
    "",
    response_model=BidDocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a bid input PDF or DOCX",
    responses={
        status.HTTP_200_OK: {
            "model": BidDocumentUploadResponse,
            "description": "Idempotent retry of an existing bid document version.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "The document type is missing or invalid, or the file is not an "
                "accepted PDF or DOCX, or exceeds the configured limit."
            )
        },
        status.HTTP_409_CONFLICT: {
            "description": (
                "The same file already exists with a different document type."
            )
        },
        status.HTTP_500_INTERNAL_SERVER_ERROR: {
            "description": "Document metadata could not be saved."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "MinIO is temporarily unavailable."
        },
    },
)
async def upload_bid_document(
    file: Annotated[
        UploadFile,
        File(description="Bid input PDF or DOCX"),
    ],
    document_type: Annotated[
        BidDocumentType,
        Form(description="User-selected bid input document type"),
    ],
    handler: Annotated[
        UploadBidDocumentHandler,
        Depends(get_upload_bid_document_handler),
    ],
) -> JSONResponse:
    """保存投标输入源文件，并按类型原子创建后台设备提取任务。"""
    result = await handler.execute(
        UploadBidDocumentCommand(file=file, document_type=document_type)
    )
    response_status = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    response = BidDocumentUploadResponse.from_domain(
        result.document,
        (
            BID_DOCUMENT_UPLOAD_QUEUED_MESSAGE
            if result.section_analysis is not None
            else (
                BID_DEVICE_PARAMETER_UPLOAD_QUEUED_MESSAGE
                if result.document.document_type
                is BidDocumentType.DEVICE_PARAMETER_DOCUMENT
                and result.device_library_analysis is not None
                else BID_DOCUMENT_UPLOAD_SUCCESS_MESSAGE
            )
        ),
        result.section_analysis,
        result.device_library_analysis,
    )
    return JSONResponse(
        status_code=response_status,
        content=response.model_dump(mode="json"),
    )


@router.get(
    "/{document_id}/section-analysis",
    response_model=BidDocumentSectionAnalysisResponse,
    summary="Get tender document equipment-parameter section analysis",
)
async def get_bid_document_section_analysis(
    document_id: UUID,
    handler: Annotated[
        GetBidDocumentSectionAnalysisHandler,
        Depends(get_bid_document_section_analysis_query_handler),
    ],
) -> BidDocumentSectionAnalysisResponse:
    analysis = await handler.execute(document_id)
    return BidDocumentSectionAnalysisResponse.from_domain(analysis)


@router.post(
    "/{document_id}/section-analysis/retry",
    response_model=BidDocumentSectionAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed tender document section analysis",
)
async def retry_bid_document_section_analysis(
    document_id: UUID,
    handler: Annotated[
        RetryBidDocumentSectionAnalysisHandler,
        Depends(get_bid_document_section_analysis_retry_handler),
    ],
) -> BidDocumentSectionAnalysisResponse:
    analysis = await handler.execute(document_id)
    return BidDocumentSectionAnalysisResponse.from_domain(analysis)


@router.get(
    "/{document_id}/device-library",
    response_model=BidDeviceLibraryResponse,
    summary="Get extracted medical device library for a bid input document",
)
async def get_bid_device_library(
    document_id: UUID,
    handler: Annotated[
        GetBidDeviceLibraryHandler,
        Depends(get_bid_device_library_query_handler),
    ],
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[
        int,
        Query(ge=1, le=MAX_BID_DEVICE_API_PAGE_SIZE),
    ] = DEFAULT_BID_DEVICE_API_PAGE_SIZE,
) -> BidDeviceLibraryResponse:
    extraction, total, devices = await handler.execute(document_id, offset, limit)
    return BidDeviceLibraryResponse.from_domain(
        extraction,
        total,
        devices,
        offset,
        limit,
    )


@router.get(
    "/{document_id}/device-library/devices/{device_id}/facts",
    response_model=TenderDeviceFactPageResponse,
    summary="Get source-faithful medical device facts from a bid input document",
)
async def get_bid_device_facts(
    document_id: UUID,
    device_id: UUID,
    handler: Annotated[
        GetBidDeviceFactsHandler,
        Depends(get_bid_device_facts_query_handler),
    ],
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[
        int,
        Query(ge=1, le=MAX_BID_DEVICE_API_PAGE_SIZE),
    ] = DEFAULT_BID_DEVICE_API_PAGE_SIZE,
) -> TenderDeviceFactPageResponse:
    total, facts = await handler.execute(document_id, device_id, offset, limit)
    return TenderDeviceFactPageResponse(
        document_id=document_id,
        device_id=device_id,
        total=total,
        offset=offset,
        limit=limit,
        items=tuple(TenderDeviceFactResponse.from_domain(item) for item in facts),
    )


@router.post(
    "/{document_id}/device-library/retry",
    response_model=BidDeviceLibraryRetryResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed tender medical device library extraction",
)
async def retry_bid_device_library(
    document_id: UUID,
    handler: Annotated[
        RetryBidDeviceLibraryHandler,
        Depends(get_bid_device_library_retry_handler),
    ],
) -> BidDeviceLibraryRetryResponse:
    extraction = await handler.execute(document_id)
    return BidDeviceLibraryRetryResponse(
        analysis_id=extraction.id,
        document_id=extraction.document_id,
        status=extraction.status,
    )
