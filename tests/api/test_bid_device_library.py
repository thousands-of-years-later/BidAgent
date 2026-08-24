from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import (
    get_bid_device_facts_query_handler,
    get_bid_device_library_query_handler,
    get_bid_device_library_retry_handler,
)
from app.application.extract_bid_device_library import BidDeviceLibraryConflictError
from app.domain.bid_device_library import (
    BidDeviceExtractionPath,
    BidDeviceFactKind,
    BidDeviceFactStatus,
    BidDeviceLibraryExtraction,
    BidDeviceLibraryStatus,
    TenderDevice,
    TenderDeviceFact,
    TenderSourceReference,
)
from app.main import create_app


DOCUMENT_ID = uuid4()
EXTRACTION_ID = uuid4()
DEVICE_ID = uuid4()
NOW = datetime(2026, 8, 22, 6, 0, tzinfo=UTC)
SOURCE = TenderSourceReference(
    block_id="device-title",
    source_pointer="/pages/0/blocks/1",
    line_index=0,
)


def _extraction(status: BidDeviceLibraryStatus) -> BidDeviceLibraryExtraction:
    finished = status in {
        BidDeviceLibraryStatus.COMPLETED,
        BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW,
    }
    return BidDeviceLibraryExtraction(
        id=EXTRACTION_ID,
        document_id=DOCUMENT_ID,
        status=status,
        extraction_path=(BidDeviceExtractionPath.TEXT_SEGMENTS if finished else None),
        review_issues=("MULTIPLE_DEVICES_IN_LINE",) if status is BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW else (),
        failure_stage=None,
        error_code=None,
        version=2,
        generation=1,
        attempt_count=1,
        created_at=NOW,
        updated_at=NOW,
    )


DEVICE = TenderDevice(
    id=DEVICE_ID,
    extraction_id=EXTRACTION_ID,
    name="监护仪",
    sequence_no=1,
    source_refs=(SOURCE,),
    fact_count=1,
)
FACT = TenderDeviceFact(
    id=uuid4(),
    device_id=DEVICE_ID,
    sequence_no=1,
    kind=BidDeviceFactKind.KEY_VALUE,
    key_text="用途",
    value_text="临床监护",
    fact_status=BidDeviceFactStatus.CONFIRMED,
    extraction_path=BidDeviceExtractionPath.TEXT_SEGMENTS,
    source_refs=(SOURCE,),
)


class _LibraryHandler:
    async def execute(self, document_id, offset, limit):
        assert (document_id, offset, limit) == (DOCUMENT_ID, 0, 50)
        return _extraction(BidDeviceLibraryStatus.NEEDS_HUMAN_REVIEW), 1, (DEVICE,)


class _FactsHandler:
    async def execute(self, document_id, device_id, offset, limit):
        assert (document_id, device_id, offset, limit) == (DOCUMENT_ID, DEVICE_ID, 0, 50)
        return 1, (FACT,)


class _RetryHandler:
    def __init__(self, *, conflict: bool = False) -> None:
        self._conflict = conflict

    async def execute(self, document_id):
        assert document_id == DOCUMENT_ID
        if self._conflict:
            raise BidDeviceLibraryConflictError("only FAILED tasks can retry")
        return _extraction(BidDeviceLibraryStatus.WAITING_FOR_SECTION)


def _client(*, retry_conflict: bool = False) -> TestClient:
    app = create_app()
    app.dependency_overrides[get_bid_device_library_query_handler] = lambda: _LibraryHandler()
    app.dependency_overrides[get_bid_device_facts_query_handler] = lambda: _FactsHandler()
    app.dependency_overrides[get_bid_device_library_retry_handler] = lambda: _RetryHandler(
        conflict=retry_conflict
    )
    return TestClient(app)


def test_partial_library_and_strict_fact_sources_are_queryable() -> None:
    with _client() as client:
        library = client.get(f"/api/v1/bid-documents/{DOCUMENT_ID}/device-library")
        facts = client.get(
            f"/api/v1/bid-documents/{DOCUMENT_ID}/device-library/devices/{DEVICE_ID}/facts"
        )

    assert library.status_code == 200
    assert library.json()["partial"] is True
    assert library.json()["review_codes"] == ["MULTIPLE_DEVICES_IN_LINE"]
    assert library.json()["total"] == 1
    assert library.json()["items"][0]["name"] == "监护仪"
    assert facts.status_code == 200
    assert facts.json()["items"][0]["key_text"] == "用途"
    assert facts.json()["items"][0]["source_refs"][0]["block_id"] == "device-title"


def test_retry_conflict_and_openapi_contract() -> None:
    with _client(retry_conflict=True) as client:
        retry = client.post(f"/api/v1/bid-documents/{DOCUMENT_ID}/device-library/retry")
        openapi = client.get("/openapi.json").json()
        paths = openapi["paths"]

    assert retry.status_code == 409
    base = "/api/v1/bid-documents/{document_id}/device-library"
    assert base in paths
    assert f"{base}/devices/{{device_id}}/facts" in paths
    assert f"{base}/retry" in paths
    assert "VISION" in openapi["components"]["schemas"][
        "BidDeviceLibraryFailureStage"
    ]["enum"]
    assert "PARSER" in openapi["components"]["schemas"][
        "BidDeviceLibraryFailureStage"
    ]["enum"]
    assert "QUEUED" in openapi["components"]["schemas"][
        "BidDeviceLibraryStatus"
    ]["enum"]
