from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_bid_device_category_classification_history_handler,
    get_bid_device_category_classification_list_handler,
    get_bid_device_category_classification_query_handler,
    get_bid_device_category_classification_retry_handler,
    get_bid_device_category_classification_review_handler,
)
from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAnalysis,
    BidDeviceCategoryClassificationStatus,
    BidDeviceCategoryDecision,
    BidDeviceCategoryDecisionSource,
    BidDeviceCategoryReviewReason,
)
from app.main import create_app


NOW = datetime(2026, 9, 3, tzinfo=UTC)
DOCUMENT_ID = UUID(int=201)
DEVICE_ID = UUID(int=202)
ANALYSIS_ID = UUID(int=203)
CATEGORY_ID = UUID(int=204)


def _analysis(
    *,
    status: BidDeviceCategoryClassificationStatus = (
        BidDeviceCategoryClassificationStatus.NEEDS_HUMAN_REVIEW
    ),
    version: int = 2,
    final_decision: BidDeviceCategoryDecision = BidDeviceCategoryDecision.UNKNOWN,
) -> BidDeviceCategoryAnalysis:
    category_id = (
        CATEGORY_ID
        if final_decision is BidDeviceCategoryDecision.CATEGORY
        else None
    )
    return BidDeviceCategoryAnalysis(
        id=ANALYSIS_ID,
        device_id=DEVICE_ID,
        status=status,
        machine_decision=BidDeviceCategoryDecision.UNKNOWN,
        final_decision=final_decision,
        final_category_id=category_id,
        decision_source=(
            BidDeviceCategoryDecisionSource.HUMAN_REVIEW
            if final_decision is not BidDeviceCategoryDecision.UNKNOWN
            else None
        ),
        review_reason=BidDeviceCategoryReviewReason.LOW_SCORE,
        version=version,
        generation=1,
        run_count=1,
        attempt_count=1,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeListHandler:
    async def handle(self, document_id, *, offset, limit):
        assert (document_id, offset, limit) == (DOCUMENT_ID, 0, 50)
        return 1, (_analysis(),)


class FakeQueryHandler:
    async def handle(self, document_id, device_id):
        assert (document_id, device_id) == (DOCUMENT_ID, DEVICE_ID)
        return _analysis()


class FakeHistoryHandler:
    async def handle(self, document_id, device_id, *, limit):
        assert (document_id, device_id) == (DOCUMENT_ID, DEVICE_ID)
        assert limit in {1, 20}
        return _analysis(), (), ()


class FakeReviewHandler:
    def __init__(self) -> None:
        self.request = None

    async def handle(self, document_id, device_id, **kwargs):
        assert (document_id, device_id) == (DOCUMENT_ID, DEVICE_ID)
        self.request = kwargs
        return _analysis(
            status=BidDeviceCategoryClassificationStatus.COMPLETED,
            version=3,
            final_decision=BidDeviceCategoryDecision.CATEGORY,
        )


class FakeRetryHandler:
    async def handle(self, document_id, device_id):
        assert (document_id, device_id) == (DOCUMENT_ID, DEVICE_ID)
        return _analysis(
            status=BidDeviceCategoryClassificationStatus.QUEUED,
            version=3,
        )


def _client(review_handler: FakeReviewHandler | None = None) -> TestClient:
    app = create_app()
    app.dependency_overrides[
        get_bid_device_category_classification_list_handler
    ] = lambda: FakeListHandler()
    app.dependency_overrides[
        get_bid_device_category_classification_query_handler
    ] = lambda: FakeQueryHandler()
    app.dependency_overrides[
        get_bid_device_category_classification_history_handler
    ] = lambda: FakeHistoryHandler()
    app.dependency_overrides[
        get_bid_device_category_classification_review_handler
    ] = lambda: review_handler or FakeReviewHandler()
    app.dependency_overrides[
        get_bid_device_category_classification_retry_handler
    ] = lambda: FakeRetryHandler()
    return TestClient(app)


def test_list_detail_and_history_expose_device_category_contract() -> None:
    base = f"/api/v1/bid-documents/{DOCUMENT_ID}/device-library"
    with _client() as client:
        listing = client.get(f"{base}/category-classifications")
        detail = client.get(f"{base}/devices/{DEVICE_ID}/category-classification")
        history = client.get(
            f"{base}/devices/{DEVICE_ID}/category-classification/history"
        )

    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["review_reason"] == "LOW_SCORE"
    assert detail.status_code == 200
    assert detail.json()["latest_run"] is None
    assert history.status_code == 200
    assert history.json() == {"runs": [], "human_reviews": []}


def test_review_retry_and_scalar_openapi_contracts() -> None:
    review_handler = FakeReviewHandler()
    base = f"/api/v1/bid-documents/{DOCUMENT_ID}/device-library/devices/{DEVICE_ID}/category-classification"
    with _client(review_handler) as client:
        reviewed = client.put(
            f"{base}/human-review",
            json={
                "analysis_version": 2,
                "decision": "CATEGORY",
                "category_id": str(CATEGORY_ID),
            },
        )
        retried = client.post(f"{base}/retry")
        paths = client.get("/openapi.json").json()["paths"]

    assert reviewed.status_code == 200
    assert reviewed.json()["final_category_id"] == str(CATEGORY_ID)
    assert review_handler.request == {
        "analysis_version": 2,
        "decision": BidDeviceCategoryDecision.CATEGORY,
        "category_id": CATEGORY_ID,
    }
    assert retried.status_code == 202
    openapi_base = (
        "/api/v1/bid-documents/{document_id}/device-library/devices/"
        "{device_id}/category-classification"
    )
    assert (
        "/api/v1/bid-documents/{document_id}/device-library/"
        "category-classifications"
    ) in paths
    assert openapi_base in paths
    assert f"{openapi_base}/history" in paths
    assert f"{openapi_base}/human-review" in paths
    assert f"{openapi_base}/retry" in paths
