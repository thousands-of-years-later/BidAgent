from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.agents.product_scope_output_schemas import ProductExtractionOutput
from app.api.dependencies import (
    get_product_model_scope_analysis_query_handler,
    get_product_scope_analysis_query_handler,
    get_product_scope_analysis_retry_handler,
    get_product_scope_analysis_review_handler,
)
from app.domain.product_document_scope import (
    ProductIdentity,
    ProductScopeAnalysis,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.main import create_app


NOW = datetime(2026, 8, 4, tzinfo=UTC)
DOCUMENT_ID = uuid4()
ANALYSIS_ID = uuid4()


def _analysis(
    *,
    status: ProductScopeAnalysisStatus = ProductScopeAnalysisStatus.NEEDS_HUMAN_REVIEW,
    version: int = 3,
) -> ProductScopeAnalysis:
    return ProductScopeAnalysis(
        id=ANALYSIS_ID,
        document_id=DOCUMENT_ID,
        status=status,
        machine_decision=ProductScopeDecision.UNKNOWN,
        final_decision=ProductScopeDecision.UNKNOWN,
        version=version,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeQueryHandler:
    async def execute(self, document_id: UUID) -> ProductScopeAnalysis:
        assert document_id == DOCUMENT_ID
        return _analysis()


class FakeModelScopeQueryHandler:
    async def execute_for_parent(self, analysis_id: UUID) -> None:
        assert analysis_id == ANALYSIS_ID
        return None


class FakeReviewHandler:
    def __init__(self) -> None:
        self.output: ProductExtractionOutput | None = None

    async def execute(
        self,
        *,
        analysis_id: UUID,
        expected_version: int,
        output: ProductExtractionOutput,
    ) -> ProductScopeAnalysis:
        assert analysis_id == ANALYSIS_ID
        assert expected_version == 3
        self.output = output
        return _analysis(
            status=ProductScopeAnalysisStatus.COMPLETED,
            version=4,
        ).model_copy(
            update={
                "final_decision": output.decision,
                "products": tuple(
                    ProductIdentity(name=product.name, model=product.model)
                    for product in output.products
                ),
            }
        )


class FakeRetryHandler:
    async def execute(self, document_id: UUID) -> ProductScopeAnalysis:
        assert document_id == DOCUMENT_ID
        return _analysis(status=ProductScopeAnalysisStatus.QUEUED, version=4)


def _client(review_handler: FakeReviewHandler | None = None) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_product_scope_analysis_query_handler] = (
        lambda: FakeQueryHandler()
    )
    app.dependency_overrides[get_product_scope_analysis_review_handler] = (
        lambda: review_handler or FakeReviewHandler()
    )
    app.dependency_overrides[get_product_scope_analysis_retry_handler] = (
        lambda: FakeRetryHandler()
    )
    app.dependency_overrides[get_product_model_scope_analysis_query_handler] = (
        lambda: FakeModelScopeQueryHandler()
    )
    return TestClient(app)


def test_get_scope_analysis_exposes_unknown_and_human_review_status() -> None:
    with _client() as client:
        response = client.get(
            f"/api/v1/products/documents/{DOCUMENT_ID}/scope-analysis"
        )

    assert response.status_code == 200
    assert response.json()["analysis_id"] == str(ANALYSIS_ID)
    assert response.json()["status"] == "NEEDS_HUMAN_REVIEW"
    assert response.json()["machine_decision"] == "UNKNOWN"


def test_human_review_requires_two_distinct_models_for_multiple() -> None:
    review_handler = FakeReviewHandler()
    with _client(review_handler) as client:
        invalid_response = client.put(
            f"/api/v1/products/documents/{DOCUMENT_ID}/scope-analysis/human-review",
            json={
                "analysis_version": 3,
                "decision": "MULTIPLE",
                "products": [{"model": "ECG-A"}],
            },
        )
        valid_response = client.put(
            f"/api/v1/products/documents/{DOCUMENT_ID}/scope-analysis/human-review",
            json={
                "analysis_version": 3,
                "decision": "MULTIPLE",
                "products": [{"model": "ECG-A"}, {"model": "ECG-B"}],
            },
        )

    assert invalid_response.status_code == 422
    assert valid_response.status_code == 200
    assert valid_response.json()["final_decision"] == "MULTIPLE"
    assert review_handler.output is not None


def test_retry_endpoint_requeues_failed_analysis_contract() -> None:
    with _client() as client:
        response = client.post(
            f"/api/v1/products/documents/{DOCUMENT_ID}/scope-analysis/retry"
        )

    assert response.status_code == 202
    assert response.json()["status"] == "QUEUED"


def test_scope_endpoints_are_exposed_in_openapi_for_scalar() -> None:
    with _client() as client:
        paths = client.get("/openapi.json").json()["paths"]

    base_path = "/api/v1/products/documents/{document_id}/scope-analysis"
    assert base_path in paths
    assert f"{base_path}/human-review" in paths
    assert f"{base_path}/retry" in paths
