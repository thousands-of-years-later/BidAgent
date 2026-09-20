from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_bid_device_product_compliance_review_handler,
    get_bid_device_product_compliance_start_handler,
)
from app.domain.bid_device_product_compliance import (
    ComplianceAnalysis,
    ComplianceAnalysisStatus,
    ComplianceAnalysisView,
    DeviceComplianceVerdict,
)
from app.main import create_app


DOCUMENT_ID = UUID("00000000-0000-0000-0000-000000000001")
DEVICE_ID = UUID("00000000-0000-0000-0000-000000000002")
PRODUCT_ID = UUID("00000000-0000-0000-0000-000000000003")
FACT_ID = UUID("00000000-0000-0000-0000-000000000004")
CATEGORY_ID = UUID("00000000-0000-0000-0000-000000000005")


def _view() -> ComplianceAnalysisView:
    timestamp = datetime(2026, 9, 3, tzinfo=UTC)
    return ComplianceAnalysisView(
        analysis=ComplianceAnalysis(
            id=UUID("00000000-0000-0000-0000-000000000006"),
            document_id=DOCUMENT_ID,
            device_id=DEVICE_ID,
            category_id=CATEGORY_ID,
            status=ComplianceAnalysisStatus.QUEUED,
            verdict=DeviceComplianceVerdict.UNKNOWN,
            passing_product_ids=(),
            device_input_fingerprint="a" * 64,
            product_scope_fingerprint="b" * 64,
            version=1,
            created_at=timestamp,
            updated_at=timestamp,
        )
    )


def test_explicit_start_returns_accepted_current_snapshot() -> None:
    class Handler:
        async def handle(self, document_id, device_id):
            assert document_id == DOCUMENT_ID
            assert device_id == DEVICE_ID
            return _view()

    app = create_app()
    app.dependency_overrides[get_bid_device_product_compliance_start_handler] = (
        lambda: Handler()
    )

    with TestClient(app) as client:
        response = client.post(
            f"/api/v1/bid-documents/{DOCUMENT_ID}/device-library/"
            f"devices/{DEVICE_ID}/product-compliance"
        )

    assert response.status_code == 202
    assert response.json()["analysis"]["status"] == "QUEUED"


def test_conclusive_human_review_without_product_evidence_is_rejected() -> None:
    class Handler:
        async def handle(self, *_args, **_kwargs):
            raise AssertionError("invalid request must not reach the handler")

    app = create_app()
    app.dependency_overrides[get_bid_device_product_compliance_review_handler] = (
        lambda: Handler()
    )

    with TestClient(app) as client:
        response = client.put(
            f"/api/v1/bid-documents/{DOCUMENT_ID}/device-library/"
            f"devices/{DEVICE_ID}/product-compliance/products/{PRODUCT_ID}/"
            f"requirements/{FACT_ID}/human-review",
            json={
                "expected_task_version": 1,
                "decision": "SATISFIED",
                "reason_code": "HUMAN_CONFIRMED",
                "product_source_ids": [],
            },
        )

    assert response.status_code == 422
