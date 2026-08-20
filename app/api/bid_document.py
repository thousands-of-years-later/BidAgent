from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status
from fastapi.responses import JSONResponse

from app.api.dependencies import get_upload_bid_document_handler
from app.api.schemas.bid_document import BidDocumentUploadResponse
from app.application.ingest_bid_document import (
    UploadBidDocumentCommand,
    UploadBidDocumentHandler,
)


BID_DOCUMENT_UPLOAD_SUCCESS_MESSAGE = "文件上传成功，等待后续类型识别与解析。"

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
                "The file is not an accepted PDF or DOCX, or exceeds the configured limit."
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
        File(description="Bid input PDF or DOCX; its business type is recognized later"),
    ],
    handler: Annotated[
        UploadBidDocumentHandler,
        Depends(get_upload_bid_document_handler),
    ],
) -> JSONResponse:
    """只保存投标输入源文件及待分类元数据，不创建任何解析任务。"""
    result = await handler.execute(UploadBidDocumentCommand(file=file))
    response_status = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    response = BidDocumentUploadResponse.from_domain(
        result.document,
        BID_DOCUMENT_UPLOAD_SUCCESS_MESSAGE,
    )
    return JSONResponse(
        status_code=response_status,
        content=response.model_dump(mode="json"),
    )
