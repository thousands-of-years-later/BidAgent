from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_bid_document_section_analysis_query_handler,
    get_bid_document_section_analysis_retry_handler,
)
from app.application.classify_bid_document_section import (
    BidDocumentSectionAnalysisConflictError,
)
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
)
from app.main import create_app


DOCUMENT_ID = uuid4()
ANALYSIS_ID = uuid4()
NOW = datetime(2026, 8, 21, 5, 0, tzinfo=UTC)


def _analysis(
    status: BidDocumentSectionAnalysisStatus,
    *,
    identifier: str | None = None,
) -> BidDocumentSectionAnalysis:
    return BidDocumentSectionAnalysis(
        id=ANALYSIS_ID,
        document_id=DOCUMENT_ID,
        status=status,
        selected_section_identifier=identifier,
        page_count=42,
        version=3,
        attempt_count=1,
        created_at=NOW,
        updated_at=NOW,
    )


class FakeQueryHandler:
    def __init__(self, analysis: BidDocumentSectionAnalysis) -> None:
        self.analysis = analysis

    async def execute(self, document_id):
        assert document_id == DOCUMENT_ID
        return self.analysis


class FakeRetryHandler:
    def __init__(self, *, conflict: bool = False) -> None:
        self.conflict = conflict

    async def execute(self, document_id):
        assert document_id == DOCUMENT_ID
        if self.conflict:
            raise BidDocumentSectionAnalysisConflictError("Only FAILED can be retried")
        return _analysis(BidDocumentSectionAnalysisStatus.QUEUED)


def _client(
    analysis: BidDocumentSectionAnalysis,
    *,
    retry_conflict: bool = False,
) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_bid_document_section_analysis_query_handler] = (
        lambda: FakeQueryHandler(analysis)
    )
    app.dependency_overrides[get_bid_document_section_analysis_retry_handler] = (
        lambda: FakeRetryHandler(conflict=retry_conflict)
    )
    return TestClient(app)


def test_get_completed_analysis_exposes_only_exact_section_identifier() -> None:
    with _client(
        _analysis(BidDocumentSectionAnalysisStatus.COMPLETED, identifier="第三章")
    ) as client:
        response = client.get(
            f"/api/v1/bid-documents/{DOCUMENT_ID}/section-analysis"
        )

    assert response.status_code == 200
    assert response.json()["result"] == "第三章"
    assert "title" not in response.json()
    assert "candidates" not in response.json()


def test_get_human_review_analysis_exposes_unknown() -> None:
    with _client(
        _analysis(BidDocumentSectionAnalysisStatus.NEEDS_HUMAN_REVIEW)
    ) as client:
        response = client.get(
            f"/api/v1/bid-documents/{DOCUMENT_ID}/section-analysis"
        )

    assert response.status_code == 200
    assert response.json()["status"] == "NEEDS_HUMAN_REVIEW"
    assert response.json()["result"] == "UNKNOWN"


def test_retry_returns_202_and_queued_result() -> None:
    with _client(_analysis(BidDocumentSectionAnalysisStatus.FAILED)) as client:
        response = client.post(
            f"/api/v1/bid-documents/{DOCUMENT_ID}/section-analysis/retry"
        )

    assert response.status_code == 202
    assert response.json()["status"] == "QUEUED"
    assert response.json()["result"] is None


def test_retry_conflict_returns_409() -> None:
    with _client(
        _analysis(BidDocumentSectionAnalysisStatus.COMPLETED, identifier="第三章"),
        retry_conflict=True,
    ) as client:
        response = client.post(
            f"/api/v1/bid-documents/{DOCUMENT_ID}/section-analysis/retry"
        )

    assert response.status_code == 409


def test_openapi_contains_query_and_retry_in_scalar_contract() -> None:
    with _client(_analysis(BidDocumentSectionAnalysisStatus.QUEUED)) as client:
        paths = client.get("/openapi.json").json()["paths"]
        scalar = client.get("/scalar")

    base_path = "/api/v1/bid-documents/{document_id}/section-analysis"
    assert base_path in paths
    assert f"{base_path}/retry" in paths
    assert scalar.status_code == 200

