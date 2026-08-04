from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile, status
from fastapi.responses import JSONResponse

from app.api.dependencies import (
    get_start_product_scope_analysis_handler,
    get_upload_product_document_handler,
)
from app.api.schemas.product import ProductDocumentUploadResponse
from app.application.classify_product_document_scope import (
    StartProductScopeAnalysisHandler,
)
from app.application.ingest_document import (
    UploadProductDocumentCommand,
    UploadProductDocumentHandler,
)


router = APIRouter(prefix="/products", tags=["Product documents"])


@router.post(
    "/documents",
    response_model=ProductDocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload an original product PDF or DOCX",
    responses={
        status.HTTP_200_OK: {
            "model": ProductDocumentUploadResponse,
            "description": "Idempotent retry of an existing document version.",
        },
        status.HTTP_422_UNPROCESSABLE_CONTENT: {
            "description": (
                "The file is not an accepted PDF or DOCX, or exceeds the configured limit."
            )
        },
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "description": "MinIO is temporarily unavailable."
        },
    },
)
async def upload_product_document(
    file: Annotated[UploadFile, File(description="Original product PDF or DOCX")],
    handler: Annotated[
        UploadProductDocumentHandler, Depends(get_upload_product_document_handler)
    ],
    analysis_handler: Annotated[
        StartProductScopeAnalysisHandler,
        Depends(get_start_product_scope_analysis_handler),
    ],
) -> JSONResponse:
    """存储产品 PDF 或 DOCX；内容变化时创建下一个内部版本。"""
    result = await handler.execute(UploadProductDocumentCommand(file=file))
    analysis = await analysis_handler.execute(result.document.id)
    response_status = (
        status.HTTP_201_CREATED if result.created else status.HTTP_200_OK
    )
    return JSONResponse(
        status_code=response_status,
        content=ProductDocumentUploadResponse(
            id=result.document.id,
            file_name=result.document.file_name,
            file_format=result.document.file_format,
            file_hash=result.document.file_hash,
            version=result.document.version,
            upload_date=result.document.upload_date,
            page_count=result.document.page_count,
            analysis_id=analysis.id,
            analysis_status=analysis.status,
            message="产品文档上传成功，已进入异步解析。",
        ).model_dump(mode="json"),
    )
