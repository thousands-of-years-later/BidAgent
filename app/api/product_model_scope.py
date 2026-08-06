from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, BinaryIO
from uuid import UUID

from fastapi import APIRouter, Depends, status
from fastapi.responses import StreamingResponse

from app.api.dependencies import (
    get_product_model_scope_analysis_retry_handler,
    get_product_model_scope_result_download_handler,
)
from app.api.schemas.product_scope import ProductModelScopeAnalysisResponse
from app.application.classify_product_model_scope import (
    DownloadProductModelScopeResultHandler,
    RetryProductModelScopeAnalysisHandler,
)
from app.infrastructure.storage.product_model_scope_artifact_store import (
    MODEL_SCOPE_RESULT_FILE_NAME,
)
from app.shared.constants import DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES


router = APIRouter(prefix="/products", tags=["Product model applicability"])


async def _stream_and_close(stream: BinaryIO) -> AsyncIterator[bytes]:
    """分块读取已下载的受限临时流，并确保响应结束后释放资源。"""
    try:
        while chunk := stream.read(DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES):
            yield chunk
    finally:
        stream.close()


@router.get(
    "/documents/{document_id}/model-scope-analysis/result",
    response_class=StreamingResponse,
    responses={
        status.HTTP_200_OK: {
            "content": {"application/json": {}},
            "description": "Derived model applicability DocumentIR",
        }
    },
    summary="Download model applicability analysis result",
)
async def download_product_model_scope_result(
    document_id: UUID,
    handler: Annotated[
        DownloadProductModelScopeResultHandler,
        Depends(get_product_model_scope_result_download_handler),
    ],
) -> StreamingResponse:
    stream = await handler.execute(document_id)
    return StreamingResponse(
        _stream_and_close(stream),
        media_type="application/json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="{MODEL_SCOPE_RESULT_FILE_NAME}"'
            )
        },
    )


@router.post(
    "/documents/{document_id}/model-scope-analysis/retry",
    response_model=ProductModelScopeAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed model applicability analysis",
)
async def retry_product_model_scope_analysis(
    document_id: UUID,
    handler: Annotated[
        RetryProductModelScopeAnalysisHandler,
        Depends(get_product_model_scope_analysis_retry_handler),
    ],
) -> ProductModelScopeAnalysisResponse:
    analysis = await handler.execute(document_id)
    return ProductModelScopeAnalysisResponse.from_domain(analysis)
