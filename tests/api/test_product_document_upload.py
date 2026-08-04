from __future__ import annotations

import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import get_upload_product_document_handler
from app.application.ingest_document import UploadProductDocumentHandler
from app.domain.ori_document import OriDocument
from app.main import create_app
from app.shared.exceptions import ObjectStorageUnavailableError


PDF_CONTENT = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
FIXED_UPLOAD_DATE = datetime(2026, 8, 2, 5, 0, tzinfo=UTC)
MAX_UPLOAD_SIZE_BYTES = 1024
UPLOAD_CHUNK_SIZE_BYTES = 8


class FakeOriDocumentRepository:
    def __init__(self) -> None:
        self.documents: list[OriDocument] = []

    @asynccontextmanager
    async def lock_document_name(self, file_name: str) -> AsyncIterator[None]:
        yield

    async def get_by_file_name_and_hash(
        self, file_name: str, file_hash: str
    ) -> OriDocument | None:
        return next(
            (
                document
                for document in self.documents
                if document.file_name == file_name and document.file_hash == file_hash
            ),
            None,
        )

    async def get_latest_version(self, file_name: str) -> int | None:
        versions = [
            document.version
            for document in self.documents
            if document.file_name == file_name
        ]
        return max(versions) if versions else None

    async def add(self, document: OriDocument) -> OriDocument:
        self.documents.append(document)
        return document


class FakeObjectStorage:
    def __init__(self, should_fail: bool = False) -> None:
        self.should_fail = should_fail

    async def put_pdf(
        self, stream: io.BytesIO, content_length: int, file_hash: str
    ) -> str:
        if self.should_fail:
            raise ObjectStorageUnavailableError("MinIO is unavailable")
        return f"ori-documents/{file_hash[:2]}/{file_hash}.pdf"


def create_client(should_fail: bool = False) -> TestClient:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage(should_fail=should_fail)
    handler = UploadProductDocumentHandler(
        repository=repository,
        object_storage=storage,
        max_upload_size_bytes=MAX_UPLOAD_SIZE_BYTES,
        upload_chunk_size_bytes=UPLOAD_CHUNK_SIZE_BYTES,
        now=lambda: FIXED_UPLOAD_DATE,
        new_id=uuid4,
    )
    app = create_app()
    app.dependency_overrides[get_upload_product_document_handler] = lambda: handler
    return TestClient(app)


def test_upload_endpoint_returns_document_metadata_and_idempotent_retry() -> None:
    with create_client() as client:
        first_response = client.post(
            "/api/v1/products/documents",
            files={"file": ("monitor.pdf", io.BytesIO(PDF_CONTENT), "application/pdf")},
        )
        retry_response = client.post(
            "/api/v1/products/documents",
            files={"file": ("monitor.pdf", io.BytesIO(PDF_CONTENT), "application/pdf")},
        )

    assert first_response.status_code == 201
    assert retry_response.status_code == 200
    body = first_response.json()
    assert body["file_name"] == "monitor.pdf"
    assert body["file_format"] == "PDF"
    assert body["version"] == 1
    assert body["page_count"] is None
    assert retry_response.json()["id"] == body["id"]


def test_upload_endpoint_maps_invalid_pdf_and_storage_failure() -> None:
    with create_client() as client:
        invalid_response = client.post(
            "/api/v1/products/documents",
            files={"file": ("monitor.pdf", io.BytesIO(b"not a pdf"), "application/pdf")},
        )

    with create_client(should_fail=True) as client:
        unavailable_response = client.post(
            "/api/v1/products/documents",
            files={"file": ("monitor.pdf", io.BytesIO(PDF_CONTENT), "application/pdf")},
        )

    assert invalid_response.status_code == 422
    assert unavailable_response.status_code == 503


def test_openapi_and_scalar_expose_upload_contract_without_swagger_or_redoc() -> None:
    with create_client() as client:
        openapi_response = client.get("/openapi.json")
        scalar_response = client.get("/scalar")
        swagger_response = client.get("/docs")
        redoc_response = client.get("/redoc")

    assert openapi_response.status_code == 200
    assert "/api/v1/products/documents" in openapi_response.json()["paths"]
    assert scalar_response.status_code == 200
    assert "Scalar" in scalar_response.text
    assert swagger_response.status_code == 404
    assert redoc_response.status_code == 404
