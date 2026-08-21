from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, UploadFile, status
from fastapi.responses import JSONResponse

from app.api.dependencies import (
    get_bid_document_section_analysis_query_handler,
    get_bid_document_section_analysis_retry_handler,
    get_upload_bid_document_handler,
)
from app.api.schemas.bid_document import (
    BidDocumentSectionAnalysisResponse,
    BidDocumentUploadResponse,
)
from app.application.classify_bid_document_section import (
    GetBidDocumentSectionAnalysisHandler,
    RetryBidDocumentSectionAnalysisHandler,
)
from app.application.ingest_bid_document import (
    UploadBidDocumentCommand,
    UploadBidDocumentHandler,
)
from app.domain.bid_document import BidDocumentType


BID_DOCUMENT_UPLOAD_SUCCESS_MESSAGE = "文件上传成功，已按用户指定类型保存。"
BID_DOCUMENT_UPLOAD_QUEUED_MESSAGE = "文件上传成功，招标文件章节分析已排队。"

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
    """保存投标输入源文件，并为招标文件原子创建后台章节任务。"""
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
            else BID_DOCUMENT_UPLOAD_SUCCESS_MESSAGE
        ),
        result.section_analysis,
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
