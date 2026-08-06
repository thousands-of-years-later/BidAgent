from __future__ import annotations

import io
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_product_model_scope_analysis_query_handler,
    get_product_model_scope_analysis_retry_handler,
    get_product_model_scope_result_download_handler,
    get_product_scope_analysis_query_handler,
)
from app.domain.product_document_scope import (
    ProductIdentity,
    ProductScopeAnalysis,
    ProductScopeAnalysisStatus,
    ProductScopeDecision,
)
from app.domain.product_model_scope import (
    ProductModelScopeAnalysis,
    ProductModelScopeAnalysisStatus,
)
from app.main import create_app


NOW = datetime(2026, 8, 6, tzinfo=UTC)
DOCUMENT_ID = uuid4()
PARENT_ID = uuid4()
CHILD_ID = uuid4()


def _parent() -> ProductScopeAnalysis:
    return ProductScopeAnalysis(
        id=PARENT_ID,
        document_id=DOCUMENT_ID,
        status=ProductScopeAnalysisStatus.COMPLETED,
        machine_decision=ProductScopeDecision.MULTIPLE,
        final_decision=ProductScopeDecision.MULTIPLE,
        products=(ProductIdentity(model="M1"), ProductIdentity(model="M2")),
        version=2,
        created_at=NOW,
        updated_at=NOW,
    )


def _child(
    status: ProductModelScopeAnalysisStatus,
) -> ProductModelScopeAnalysis:
    return ProductModelScopeAnalysis(
        id=CHILD_ID,
        product_scope_analysis_id=PARENT_ID,
        status=status,
        models=("M1", "M2"),
        result_object_key=("result.json" if status is ProductModelScopeAnalysisStatus.COMPLETED else None),
        error_code=("TimeoutError" if status is ProductModelScopeAnalysisStatus.FAILED else None),
        version=3,
        attempt_count=1,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeParentQuery:
    async def execute(self, document_id: UUID) -> ProductScopeAnalysis:
        assert document_id == DOCUMENT_ID
        return _parent()


class FakeModelScopeQuery:
    async def execute_for_parent(
        self,
        product_scope_analysis_id: UUID,
    ) -> ProductModelScopeAnalysis | None:
        assert product_scope_analysis_id == PARENT_ID
        return _child(ProductModelScopeAnalysisStatus.COMPLETED)


class FakeDownload:
    async def execute(self, document_id: UUID) -> io.BytesIO:
        assert document_id == DOCUMENT_ID
        return io.BytesIO(b'{"schema_version":"1.0"}')


class FakeRetry:
    async def execute(self, document_id: UUID) -> ProductModelScopeAnalysis:
        assert document_id == DOCUMENT_ID
        return _child(ProductModelScopeAnalysisStatus.QUEUED)


def _client() -> TestClient:
    app = create_app()
    app.dependency_overrides[get_product_scope_analysis_query_handler] = (
        lambda: FakeParentQuery()
    )
    app.dependency_overrides[get_product_model_scope_analysis_query_handler] = (
        lambda: FakeModelScopeQuery()
    )
    app.dependency_overrides[get_product_model_scope_result_download_handler] = (
        lambda: FakeDownload()
    )
    app.dependency_overrides[get_product_model_scope_analysis_retry_handler] = (
        lambda: FakeRetry()
    )
    return TestClient(app)


def test_scope_query_exposes_completed_model_scope_status() -> None:
    with _client() as client:
        response = client.get(
            f"/api/v1/products/documents/{DOCUMENT_ID}/scope-analysis"
        )

    assert response.status_code == 200
    assert response.json()["model_scope_status"] == "COMPLETED"
    assert response.json()["model_scope_analysis_version"] == 3
    assert response.json()["model_scope_result_available"] is True


def test_result_download_streams_json_attachment() -> None:
    with _client() as client:
        response = client.get(
            f"/api/v1/products/documents/{DOCUMENT_ID}/model-scope-analysis/result"
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert "attachment" in response.headers["content-disposition"]
    assert response.content == b'{"schema_version":"1.0"}'


def test_model_scope_retry_and_openapi_contract() -> None:
    with _client() as client:
        response = client.post(
            f"/api/v1/products/documents/{DOCUMENT_ID}/model-scope-analysis/retry"
        )
        paths = client.get("/openapi.json").json()["paths"]

    assert response.status_code == 202
    assert response.json()["status"] == "QUEUED"
    base = "/api/v1/products/documents/{document_id}/model-scope-analysis"
    assert f"{base}/result" in paths
    assert f"{base}/retry" in paths
