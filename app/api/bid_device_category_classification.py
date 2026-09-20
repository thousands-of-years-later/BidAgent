from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.api.dependencies import (
    get_bid_device_category_classification_history_handler,
    get_bid_device_category_classification_list_handler,
    get_bid_device_category_classification_query_handler,
    get_bid_device_category_classification_retry_handler,
    get_bid_device_category_classification_review_handler,
)
from app.api.schemas.bid_device_category_classification import (
    BidDeviceCategoryClassificationHistoryResponse,
    BidDeviceCategoryClassificationPageResponse,
    BidDeviceCategoryClassificationResponse,
    BidDeviceCategoryHumanReviewRequest,
)
from app.application.classify_bid_device_category import (
    GetBidDeviceCategoryClassificationHandler,
    GetBidDeviceCategoryClassificationHistoryHandler,
    ListBidDeviceCategoryClassificationsHandler,
    RetryBidDeviceCategoryClassificationHandler,
    ReviewBidDeviceCategoryClassificationHandler,
)
from app.shared.constants import (
    DEFAULT_BID_DEVICE_API_PAGE_SIZE,
    DEFAULT_BID_DEVICE_CATEGORY_HISTORY_PAGE_SIZE,
    MAX_BID_DEVICE_API_PAGE_SIZE,
    MAX_BID_DEVICE_CATEGORY_HISTORY_PAGE_SIZE,
)
from app.shared.exceptions import BidDeviceCategoryClassificationNotFoundError


router = APIRouter(
    prefix="/bid-documents/{document_id}/device-library",
    tags=["Bid device category classification"],
)


def _require_analysis(analysis):
    if analysis is None:
        raise BidDeviceCategoryClassificationNotFoundError(
            "Device category classification does not exist in this document"
        )
    return analysis


@router.get(
    "/category-classifications",
    response_model=BidDeviceCategoryClassificationPageResponse,
    summary="List current category classifications for extracted bid devices",
)
async def list_bid_device_category_classifications(
    document_id: UUID,
    handler: Annotated[
        ListBidDeviceCategoryClassificationsHandler,
        Depends(get_bid_device_category_classification_list_handler),
    ],
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[
        int,
        Query(ge=1, le=MAX_BID_DEVICE_API_PAGE_SIZE),
    ] = DEFAULT_BID_DEVICE_API_PAGE_SIZE,
) -> BidDeviceCategoryClassificationPageResponse:
    total, analyses = await handler.handle(
        document_id,
        offset=offset,
        limit=limit,
    )
    return BidDeviceCategoryClassificationPageResponse(
        document_id=document_id,
        total=total,
        offset=offset,
        limit=limit,
        items=tuple(
            BidDeviceCategoryClassificationResponse.from_domain(item)
            for item in analyses
        ),
    )


@router.get(
    "/devices/{device_id}/category-classification",
    response_model=BidDeviceCategoryClassificationResponse,
    summary="Get the current category classification for an extracted bid device",
)
async def get_bid_device_category_classification(
    document_id: UUID,
    device_id: UUID,
    query_handler: Annotated[
        GetBidDeviceCategoryClassificationHandler,
        Depends(get_bid_device_category_classification_query_handler),
    ],
    history_handler: Annotated[
        GetBidDeviceCategoryClassificationHistoryHandler,
        Depends(get_bid_device_category_classification_history_handler),
    ],
) -> BidDeviceCategoryClassificationResponse:
    analysis = _require_analysis(await query_handler.handle(document_id, device_id))
    history = await history_handler.handle(document_id, device_id, limit=1)
    latest_run = history[1][0] if history is not None and history[1] else None
    return BidDeviceCategoryClassificationResponse.from_domain(
        analysis,
        latest_run,
    )


@router.get(
    "/devices/{device_id}/category-classification/history",
    response_model=BidDeviceCategoryClassificationHistoryResponse,
    summary="List the immutable classification history for a bid device",
)
async def get_bid_device_category_classification_history(
    document_id: UUID,
    device_id: UUID,
    handler: Annotated[
        GetBidDeviceCategoryClassificationHistoryHandler,
        Depends(get_bid_device_category_classification_history_handler),
    ],
    limit: Annotated[
        int,
        Query(ge=1, le=MAX_BID_DEVICE_CATEGORY_HISTORY_PAGE_SIZE),
    ] = DEFAULT_BID_DEVICE_CATEGORY_HISTORY_PAGE_SIZE,
) -> BidDeviceCategoryClassificationHistoryResponse:
    history = _require_analysis(
        await handler.handle(document_id, device_id, limit=limit)
    )
    return BidDeviceCategoryClassificationHistoryResponse(
        runs=history[1],
        human_reviews=history[2],
    )


@router.put(
    "/devices/{device_id}/category-classification/human-review",
    response_model=BidDeviceCategoryClassificationResponse,
    summary="Submit a human category decision for an uncertain bid device",
)
async def review_bid_device_category_classification(
    document_id: UUID,
    device_id: UUID,
    request: BidDeviceCategoryHumanReviewRequest,
    handler: Annotated[
        ReviewBidDeviceCategoryClassificationHandler,
        Depends(get_bid_device_category_classification_review_handler),
    ],
) -> BidDeviceCategoryClassificationResponse:
    analysis = _require_analysis(
        await handler.handle(
            document_id,
            device_id,
            analysis_version=request.analysis_version,
            decision=request.decision,
            category_id=request.category_id,
        )
    )
    return BidDeviceCategoryClassificationResponse.from_domain(analysis)


@router.post(
    "/devices/{device_id}/category-classification/retry",
    response_model=BidDeviceCategoryClassificationResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry a technically failed bid device category classification",
)
async def retry_bid_device_category_classification(
    document_id: UUID,
    device_id: UUID,
    handler: Annotated[
        RetryBidDeviceCategoryClassificationHandler,
        Depends(get_bid_device_category_classification_retry_handler),
    ],
) -> BidDeviceCategoryClassificationResponse:
    analysis = _require_analysis(await handler.handle(document_id, device_id))
    return BidDeviceCategoryClassificationResponse.from_domain(analysis)
