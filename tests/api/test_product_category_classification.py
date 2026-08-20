from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_product_category_classification_history_handler,
    get_product_category_classification_query_handler,
    get_product_category_classification_retry_handler,
    get_product_category_classification_review_handler,
)
from app.domain.product_category_classification import (
    ProductCategoryClassificationAnalysis,
    ProductCategoryClassificationStatus,
    ProductCategoryDecision,
    ProductCategoryProjectionStatus,
)
from app.main import create_app


NOW = datetime(2026, 8, 20, tzinfo=UTC)
PRODUCT_ID = UUID(int=100)
ANALYSIS_ID = UUID(int=101)


def _analysis(*, status=ProductCategoryClassificationStatus.NEEDS_HUMAN_REVIEW, version=3, decision=ProductCategoryDecision.UNKNOWN):
    return ProductCategoryClassificationAnalysis(
        id=ANALYSIS_ID, product_id=PRODUCT_ID, status=status,
        machine_decision=ProductCategoryDecision.UNKNOWN,
        final_decision=decision, version=version, run_count=1, attempt_count=1,
        projection_status=ProductCategoryProjectionStatus.NOT_DONE,
        created_at=NOW, updated_at=NOW,
    )


class FakeQueryHandler:
    async def handle(self, product_id):
        assert product_id == PRODUCT_ID
        return _analysis()


class FakeHistoryHandler:
    async def handle(self, product_id, *, limit, before_run_number=None):
        assert product_id == PRODUCT_ID
        return (), ()


class FakeReviewHandler:
    def __init__(self) -> None:
        self.request = None

    async def handle(self, product_id, **kwargs):
        self.request = kwargs
        return _analysis(
            status=ProductCategoryClassificationStatus.COMPLETED,
            version=4,
            decision=ProductCategoryDecision.OTHER,
        )


class FakeRetryHandler:
    async def handle(self, product_id):
        return _analysis(status=ProductCategoryClassificationStatus.QUEUED, version=4)


def _client(review_handler=None):
    app = create_app()
    app.dependency_overrides[get_product_category_classification_query_handler] = lambda: FakeQueryHandler()
    app.dependency_overrides[get_product_category_classification_history_handler] = lambda: FakeHistoryHandler()
    app.dependency_overrides[get_product_category_classification_review_handler] = lambda: review_handler or FakeReviewHandler()
    app.dependency_overrides[get_product_category_classification_retry_handler] = lambda: FakeRetryHandler()
    return TestClient(app)


def test_get_and_history_expose_current_classification_contract() -> None:
    with _client() as client:
        current = client.get(f"/api/v1/products/{PRODUCT_ID}/category-classification")
        history = client.get(f"/api/v1/products/{PRODUCT_ID}/category-classification/history")
    assert current.status_code == 200
    assert current.json()["status"] == "NEEDS_HUMAN_REVIEW"
    assert current.json()["latest_run"] is None
    assert history.status_code == 200


def test_human_other_and_retry_contracts() -> None:
    review = FakeReviewHandler()
    with _client(review) as client:
        reviewed = client.put(
            f"/api/v1/products/{PRODUCT_ID}/category-classification/human-review",
            json={"analysis_version": 3, "decision": "OTHER"},
        )
        retried = client.post(f"/api/v1/products/{PRODUCT_ID}/category-classification/retry")
    assert reviewed.status_code == 200
    assert reviewed.json()["final_decision"] == "OTHER"
    assert reviewed.json()["final_category_id"] is None
    assert review.request["category_id"] is None
    assert retried.status_code == 202


def test_four_classification_endpoints_are_in_openapi_for_scalar() -> None:
    with _client() as client:
        paths = client.get("/openapi.json").json()["paths"]
    base = "/api/v1/products/{product_id}/category-classification"
    assert base in paths
    assert f"{base}/history" in paths
    assert f"{base}/human-review" in paths
    assert f"{base}/retry" in paths
