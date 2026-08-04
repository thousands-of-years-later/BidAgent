from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status
from fastapi.responses import JSONResponse

from app.api.dependencies import get_upload_product_document_handler
from app.api.schemas.product import OriDocumentResponse
from app.application.ingest_document import (
    UploadProductDocumentCommand,
    UploadProductDocumentHandler,
)


router = APIRouter(prefix="/products", tags=["Product documents"])


@router.post(
    "/documents",
    response_model=OriDocumentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload an original product PDF",
    responses={
        status.HTTP_200_OK: {
            "model": OriDocumentResponse,
            "description": "Idempotent retry of an existing document version.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": "The file is not an accepted PDF or exceeds the configured limit."
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "MinIO is temporarily unavailable."
        },
    },
)
async def upload_product_document(
    file: Annotated[UploadFile, File(description="Original product PDF")],
    handler: Annotated[
        UploadProductDocumentHandler, Depends(get_upload_product_document_handler)
    ],
) -> JSONResponse:
    """存储产品 PDF；内容变化时创建下一个内部版本。"""
    result = await handler.execute(UploadProductDocumentCommand(file=file))
    response_status = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    return JSONResponse(
        status_code=response_status,
        content=OriDocumentResponse.from_domain(result.document).model_dump(mode="json"),
    )
