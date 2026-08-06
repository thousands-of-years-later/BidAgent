from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.api.dependencies import (
    get_product_model_scope_analysis_query_handler,
    get_product_scope_analysis_query_handler,
    get_product_scope_analysis_retry_handler,
    get_product_scope_analysis_review_handler,
)
from app.api.schemas.product_scope import (
    ProductScopeAnalysisResponse,
    ProductScopeHumanReviewRequest,
)
from app.application.classify_product_document_scope import (
    GetProductScopeAnalysisHandler,
    RetryProductScopeAnalysisHandler,
    ReviewProductScopeAnalysisHandler,
)
from app.application.classify_product_model_scope import (
    GetProductModelScopeAnalysisHandler,
)


router = APIRouter(prefix="/products", tags=["Product document scope"])


@router.get(
    "/documents/{document_id}/scope-analysis",
    response_model=ProductScopeAnalysisResponse,
    summary="Get product document scope analysis",
)
async def get_product_scope_analysis(
    document_id: UUID,
    handler: Annotated[
        GetProductScopeAnalysisHandler,
        Depends(get_product_scope_analysis_query_handler),
    ],
    model_scope_handler: Annotated[
        GetProductModelScopeAnalysisHandler,
        Depends(get_product_model_scope_analysis_query_handler),
    ],
) -> ProductScopeAnalysisResponse:
    analysis = await handler.execute(document_id)
    model_scope = await model_scope_handler.execute_for_parent(analysis.id)
    return ProductScopeAnalysisResponse.from_domain(analysis, model_scope)


@router.put(
    "/documents/{document_id}/scope-analysis/human-review",
    response_model=ProductScopeAnalysisResponse,
    summary="Resolve an unknown product document scope analysis",
)
async def review_product_scope_analysis(
    document_id: UUID,
    request: ProductScopeHumanReviewRequest,
    query_handler: Annotated[
        GetProductScopeAnalysisHandler,
        Depends(get_product_scope_analysis_query_handler),
    ],
    review_handler: Annotated[
        ReviewProductScopeAnalysisHandler,
        Depends(get_product_scope_analysis_review_handler),
    ],
    model_scope_handler: Annotated[
        GetProductModelScopeAnalysisHandler,
        Depends(get_product_model_scope_analysis_query_handler),
    ],
) -> ProductScopeAnalysisResponse:
    current = await query_handler.execute(document_id)
    analysis = await review_handler.execute(
        analysis_id=current.id,
        expected_version=request.analysis_version,
        output=request.to_output(),
    )
    model_scope = await model_scope_handler.execute_for_parent(analysis.id)
    return ProductScopeAnalysisResponse.from_domain(analysis, model_scope)


@router.post(
    "/documents/{document_id}/scope-analysis/retry",
    response_model=ProductScopeAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a failed product document scope analysis",
)
async def retry_product_scope_analysis(
    document_id: UUID,
    handler: Annotated[
        RetryProductScopeAnalysisHandler,
        Depends(get_product_scope_analysis_retry_handler),
    ],
    model_scope_handler: Annotated[
        GetProductModelScopeAnalysisHandler,
        Depends(get_product_model_scope_analysis_query_handler),
    ],
) -> ProductScopeAnalysisResponse:
    analysis = await handler.execute(document_id)
    model_scope = await model_scope_handler.execute_for_parent(analysis.id)
    return ProductScopeAnalysisResponse.from_domain(analysis, model_scope)
