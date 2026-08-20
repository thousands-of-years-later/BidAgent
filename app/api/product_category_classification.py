from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.api.dependencies import (
    get_product_category_classification_history_handler,
    get_product_category_classification_query_handler,
    get_product_category_classification_retry_handler,
    get_product_category_classification_review_handler,
)
from app.api.schemas.product_category_classification import (
    ProductCategoryClassificationHistoryResponse,
    ProductCategoryClassificationResponse,
    ProductCategoryHumanReviewRequest,
)
from app.application.classify_product_category import (
    GetProductCategoryClassificationHandler,
    GetProductCategoryClassificationHistoryHandler,
    RetryProductCategoryClassificationHandler,
    ReviewProductCategoryClassificationHandler,
)
from app.shared.exceptions import ProductCategoryClassificationNotFoundError


router = APIRouter(prefix="/products", tags=["Product category classification"])


async def _require_current(handler: GetProductCategoryClassificationHandler, product_id: UUID):
    analysis = await handler.handle(product_id)
    if analysis is None:
        raise ProductCategoryClassificationNotFoundError(
            "Product category classification does not exist"
        )
    return analysis


@router.get("/{product_id}/category-classification", response_model=ProductCategoryClassificationResponse, summary="Get current Product category classification")
async def get_product_category_classification(
    product_id: UUID,
    query_handler: Annotated[GetProductCategoryClassificationHandler, Depends(get_product_category_classification_query_handler)],
    history_handler: Annotated[GetProductCategoryClassificationHistoryHandler, Depends(get_product_category_classification_history_handler)],
) -> ProductCategoryClassificationResponse:
    analysis = await _require_current(query_handler, product_id)
    history = await history_handler.handle(product_id, limit=1)
    latest_run = history[0][0] if history is not None and history[0] else None
    return ProductCategoryClassificationResponse.from_domain(analysis, latest_run)


@router.get("/{product_id}/category-classification/history", response_model=ProductCategoryClassificationHistoryResponse, summary="List Product category classification history")
async def get_product_category_classification_history(
    product_id: UUID,
    handler: Annotated[GetProductCategoryClassificationHistoryHandler, Depends(get_product_category_classification_history_handler)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    before_run_number: Annotated[int | None, Query(ge=1)] = None,
) -> ProductCategoryClassificationHistoryResponse:
    history = await handler.handle(product_id, limit=limit, before_run_number=before_run_number)
    if history is None:
        raise ProductCategoryClassificationNotFoundError("Product category classification does not exist")
    return ProductCategoryClassificationHistoryResponse(runs=history[0], human_reviews=history[1])


@router.put("/{product_id}/category-classification/human-review", response_model=ProductCategoryClassificationResponse, summary="Submit Product category human review")
async def review_product_category_classification(
    product_id: UUID,
    request: ProductCategoryHumanReviewRequest,
    handler: Annotated[ReviewProductCategoryClassificationHandler, Depends(get_product_category_classification_review_handler)],
) -> ProductCategoryClassificationResponse:
    analysis = await handler.handle(
        product_id,
        analysis_version=request.analysis_version,
        decision=request.decision,
        category_id=request.category_id,
    )
    if analysis is None:
        raise ProductCategoryClassificationNotFoundError("Product category classification does not exist")
    return ProductCategoryClassificationResponse.from_domain(analysis, None)


@router.post("/{product_id}/category-classification/retry", response_model=ProductCategoryClassificationResponse, status_code=status.HTTP_202_ACCEPTED, summary="Retry a technically failed Product category classification")
async def retry_product_category_classification(
    product_id: UUID,
    handler: Annotated[RetryProductCategoryClassificationHandler, Depends(get_product_category_classification_retry_handler)],
) -> ProductCategoryClassificationResponse:
    analysis = await handler.handle(product_id)
    if analysis is None:
        raise ProductCategoryClassificationNotFoundError("Product category classification does not exist")
    return ProductCategoryClassificationResponse.from_domain(analysis, None)
