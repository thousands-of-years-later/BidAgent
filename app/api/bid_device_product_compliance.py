from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from app.api.dependencies import (
    get_bid_device_product_compliance_history_handler,
    get_bid_device_product_compliance_product_handler,
    get_bid_device_product_compliance_query_handler,
    get_bid_device_product_compliance_retry_handler,
    get_bid_device_product_compliance_review_handler,
    get_bid_device_product_compliance_start_handler,
)
from app.api.schemas.bid_device_product_compliance import (
    BidDeviceProductComplianceHistoryResponse,
    BidDeviceProductComplianceProductResponse,
    BidDeviceProductComplianceResponse,
    BidDeviceProductComplianceReviewRequest,
)
from app.application.manage_bid_device_product_compliance import (
    GetBidDeviceProductComplianceHandler,
    GetBidDeviceProductComplianceHistoryHandler,
    GetBidDeviceProductComplianceProductHandler,
    RetryBidDeviceProductComplianceHandler,
    ReviewBidDeviceProductComplianceHandler,
    StartBidDeviceProductComplianceHandler,
)
from app.shared.exceptions import BidDeviceProductComplianceNotFoundError


router = APIRouter(
    prefix=(
        "/bid-documents/{document_id}/device-library/devices/{device_id}/"
        "product-compliance"
    ),
    tags=["Bid device product compliance"],
)


def _required(value):
    if value is None:
        raise BidDeviceProductComplianceNotFoundError(
            "Product compliance resource was not found"
        )
    return value


def _as_response(response_type, value):
    """领域只读模型与 API 专用模型同构，但不能依赖子类实例强转。"""
    return response_type.model_validate(value.model_dump(mode="python"))


@router.post(
    "",
    response_model=BidDeviceProductComplianceResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start matching one classified bid device against same-category products",
)
async def start_bid_device_product_compliance(
    document_id: UUID,
    device_id: UUID,
    handler: Annotated[
        StartBidDeviceProductComplianceHandler,
        Depends(get_bid_device_product_compliance_start_handler),
    ],
) -> BidDeviceProductComplianceResponse:
    return _as_response(
        BidDeviceProductComplianceResponse,
        await handler.handle(document_id, device_id),
    )


@router.get(
    "",
    response_model=BidDeviceProductComplianceResponse,
    summary="Get current device, product, and per-requirement compliance results",
)
async def get_bid_device_product_compliance(
    document_id: UUID,
    device_id: UUID,
    handler: Annotated[
        GetBidDeviceProductComplianceHandler,
        Depends(get_bid_device_product_compliance_query_handler),
    ],
) -> BidDeviceProductComplianceResponse:
    return _as_response(
        BidDeviceProductComplianceResponse,
        _required(await handler.handle(document_id, device_id)),
    )


@router.get(
    "/products/{product_id}",
    response_model=BidDeviceProductComplianceProductResponse,
    summary="Get all requirement decisions for one candidate product",
)
async def get_bid_device_product_compliance_product(
    document_id: UUID,
    device_id: UUID,
    product_id: UUID,
    handler: Annotated[
        GetBidDeviceProductComplianceProductHandler,
        Depends(get_bid_device_product_compliance_product_handler),
    ],
) -> BidDeviceProductComplianceProductResponse:
    return _as_response(
        BidDeviceProductComplianceProductResponse,
        _required(await handler.handle(document_id, device_id, product_id)),
    )


@router.get(
    "/products/{product_id}/requirements/{fact_id}/history",
    response_model=BidDeviceProductComplianceHistoryResponse,
    summary="Get immutable human review history for one product requirement",
)
async def get_bid_device_product_compliance_history(
    document_id: UUID,
    device_id: UUID,
    product_id: UUID,
    fact_id: UUID,
    handler: Annotated[
        GetBidDeviceProductComplianceHistoryHandler,
        Depends(get_bid_device_product_compliance_history_handler),
    ],
) -> BidDeviceProductComplianceHistoryResponse:
    return _as_response(
        BidDeviceProductComplianceHistoryResponse,
        _required(
            await handler.handle(document_id, device_id, product_id, fact_id)
        ),
    )


@router.put(
    "/products/{product_id}/requirements/{fact_id}/human-review",
    response_model=BidDeviceProductComplianceResponse,
    summary="Override one requirement with a versioned human decision",
)
async def review_bid_device_product_compliance(
    document_id: UUID,
    device_id: UUID,
    product_id: UUID,
    fact_id: UUID,
    request: BidDeviceProductComplianceReviewRequest,
    handler: Annotated[
        ReviewBidDeviceProductComplianceHandler,
        Depends(get_bid_device_product_compliance_review_handler),
    ],
) -> BidDeviceProductComplianceResponse:
    return _as_response(
        BidDeviceProductComplianceResponse,
        await handler.handle(
            document_id,
            device_id,
            product_id,
            fact_id,
            expected_task_version=request.expected_task_version,
            decision=request.decision,
            reason_code=request.reason_code,
            product_source_ids=request.product_source_ids,
            product_quote=request.product_quote,
        )
    )


@router.post(
    "/retry",
    response_model=BidDeviceProductComplianceResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry only technically failed candidate product tasks",
)
async def retry_bid_device_product_compliance(
    document_id: UUID,
    device_id: UUID,
    handler: Annotated[
        RetryBidDeviceProductComplianceHandler,
        Depends(get_bid_device_product_compliance_retry_handler),
    ],
) -> BidDeviceProductComplianceResponse:
    return _as_response(
        BidDeviceProductComplianceResponse,
        _required(await handler.handle(document_id, device_id)),
    )
