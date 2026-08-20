from __future__ import annotations

import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from app.api.dependencies import get_upload_bid_document_handler
from app.application.ingest_bid_document import UploadBidDocumentHandler
from app.domain.bid_document import BidDocument
from app.domain.ori_document import DocumentFormat
from app.main import create_app
from app.shared.exceptions import ObjectStorageUnavailableError, PersistenceError


VALID_PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
FIXED_UPLOAD_DATE = datetime(2026, 8, 20, 5, 0, tzinfo=UTC)


class FakeBidDocumentRepository:
    def __init__(self, *, should_fail: bool = False) -> None:
        self.documents: list[BidDocument] = []
        self.should_fail = should_fail

    @asynccontextmanager
    async def lock_document_name(self, file_name: str) -> AsyncIterator[None]:
        yield

    async def get_by_file_name_and_hash(
        self,
        file_name: str,
        file_hash: str,
    ) -> BidDocument | None:
        return next(
            (
                item
                for item in self.documents
                if item.file_name == file_name and item.file_hash == file_hash
            ),
            None,
        )

    async def get_latest_version(self, file_name: str) -> int | None:
        versions = [
            item.version for item in self.documents if item.file_name == file_name
        ]
        return max(versions) if versions else None

    async def add(self, document: BidDocument) -> BidDocument:
        if self.should_fail:
            raise PersistenceError("database unavailable")
        self.documents.append(document)
        return document


class FakeObjectStorage:
    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail

    async def put_document(
        self,
        stream: UploadFile,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
        object_key_prefix: str,
    ) -> str:
        if self.should_fail:
            raise ObjectStorageUnavailableError("MinIO unavailable")
        suffix = ".pdf" if file_format is DocumentFormat.PDF else ".docx"
        return f"{object_key_prefix}/{file_hash[:2]}/{file_hash}{suffix}"


def _client(*, storage_failure: bool = False, database_failure: bool = False) -> TestClient:
    handler = UploadBidDocumentHandler(
        repository=FakeBidDocumentRepository(should_fail=database_failure),
        object_storage=FakeObjectStorage(should_fail=storage_failure),
        max_upload_size_bytes=1024,
        upload_chunk_size_bytes=8,
        now=lambda: FIXED_UPLOAD_DATE,
        new_id=uuid4,
    )
    app = create_app()
    app.dependency_overrides[get_upload_bid_document_handler] = lambda: handler
    return TestClient(app)


def test_upload_returns_pending_metadata_and_idempotent_statuses() -> None:
    with _client() as client:
        first = client.post(
            "/api/v1/bid-documents",
            files={"file": ("tender.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )
        retry = client.post(
            "/api/v1/bid-documents",
            files={"file": ("tender.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )

    assert first.status_code == 201
    assert retry.status_code == 200
    body = first.json()
    assert body["file_name"] == "tender.pdf"
    assert body["file_format"] == "PDF"
    assert body["version"] == 1
    assert body["page_count"] is None
    assert body["document_type"] is None
    assert body["message"] == "文件上传成功，等待后续类型识别与解析。"
    assert "analysis_id" not in body
    assert "analysis_status" not in body
    assert retry.json()["id"] == body["id"]


def test_upload_maps_validation_storage_and_database_failures() -> None:
    with _client() as client:
        invalid = client.post(
            "/api/v1/bid-documents",
            files={"file": ("tender.pdf", io.BytesIO(b"invalid"), "application/pdf")},
        )
    with _client(storage_failure=True) as client:
        unavailable = client.post(
            "/api/v1/bid-documents",
            files={"file": ("tender.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )
    with _client(database_failure=True) as client:
        persistence = client.post(
            "/api/v1/bid-documents",
            files={"file": ("tender.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )

    assert invalid.status_code == 422
    assert unavailable.status_code == 503
    assert persistence.status_code == 500


def test_openapi_exposes_file_only_request_and_nullable_two_value_enum() -> None:
    with _client() as client:
        openapi = client.get("/openapi.json").json()
        scalar = client.get("/scalar")

    operation = openapi["paths"]["/api/v1/bid-documents"]["post"]
    request_reference = operation["requestBody"]["content"]["multipart/form-data"][
        "schema"
    ]["$ref"]
    request_schema = openapi["components"]["schemas"][
        request_reference.rsplit("/", maxsplit=1)[-1]
    ]
    response_reference = operation["responses"]["201"]["content"][
        "application/json"
    ]["schema"]["$ref"]
    response_schema = openapi["components"]["schemas"][
        response_reference.rsplit("/", maxsplit=1)[-1]
    ]
    type_schema = response_schema["properties"]["document_type"]
    enum_reference = next(
        item["$ref"] for item in type_schema["anyOf"] if "$ref" in item
    )
    enum_schema = openapi["components"]["schemas"][
        enum_reference.rsplit("/", maxsplit=1)[-1]
    ]

    assert request_schema["required"] == ["file"]
    assert "document_type" not in request_schema["properties"]
    assert enum_schema["enum"] == ["TENDER_DOCUMENT", "DEVICE_PARAMETER_DOCUMENT"]
    assert {item.get("type") for item in type_schema["anyOf"]} >= {"null"}
    assert scalar.status_code == 200
