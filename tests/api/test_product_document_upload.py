from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

from fastapi.testclient import TestClient

from app.api.dependencies import get_upload_product_document_handler
from app.api.dependencies import get_start_product_scope_analysis_handler
from app.application.ingest_document import UploadProductDocumentHandler
from app.domain.ori_document import DocumentFormat, OriDocument
from app.domain.product_document_scope import (
    ProductScopeAnalysis,
    ProductScopeAnalysisStatus,
)
from app.main import create_app
from app.shared.exceptions import ObjectStorageUnavailableError


PDF_CONTENT = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
FIXED_UPLOAD_DATE = datetime(2026, 8, 2, 5, 0, tzinfo=UTC)
MAX_UPLOAD_SIZE_BYTES = 1024
UPLOAD_CHUNK_SIZE_BYTES = 8


def build_docx_content() -> bytes:
    """构造用于 HTTP 契约测试的最小 DOCX 容器。"""
    destination = io.BytesIO()
    with zipfile.ZipFile(destination, mode="w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("_rels/.rels", "<Relationships/>")
        archive.writestr("word/document.xml", "<w:document/>")
    return destination.getvalue()


VALID_DOCX = build_docx_content()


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

    async def put_document(
        self,
        stream: io.BytesIO,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
    ) -> str:
        if self.should_fail:
            raise ObjectStorageUnavailableError("MinIO is unavailable")
        file_extension = ".pdf" if file_format is DocumentFormat.PDF else ".docx"
        return f"ori-documents/{file_hash[:2]}/{file_hash}{file_extension}"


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
    async def start_analysis(document_id: object) -> ProductScopeAnalysis:
        return ProductScopeAnalysis(
            id=uuid4(),
            document_id=document_id,
            status=ProductScopeAnalysisStatus.QUEUED,
            version=1,
            created_at=FIXED_UPLOAD_DATE,
            updated_at=FIXED_UPLOAD_DATE,
        )

    class FakeStartHandler:
        execute = staticmethod(start_analysis)

    app.dependency_overrides[get_start_product_scope_analysis_handler] = (
        lambda: FakeStartHandler()
    )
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
        docx_response = client.post(
            "/api/v1/products/documents",
            files={"file": ("monitor.docx", io.BytesIO(VALID_DOCX), DOCX_CONTENT_TYPE)},
        )

    assert first_response.status_code == 201
    assert retry_response.status_code == 200
    body = first_response.json()
    assert body["file_name"] == "monitor.pdf"
    assert body["file_format"] == "PDF"
    assert body["version"] == 1
    assert body["page_count"] is None
    assert body["analysis_status"] == "QUEUED"
    assert "异步" in body["message"]
    assert retry_response.json()["id"] == body["id"]
    assert docx_response.status_code == 201
    assert docx_response.json()["file_name"] == "monitor.docx"
    assert docx_response.json()["file_format"] == "DOCX"


def test_upload_endpoint_maps_invalid_document_and_storage_failure() -> None:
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
    upload_operation = openapi_response.json()["paths"]["/api/v1/products/documents"][
        "post"
    ]
    assert upload_operation["summary"] == "Upload an original product PDF or DOCX"
    request_schema_reference = upload_operation["requestBody"]["content"][
        "multipart/form-data"
    ]["schema"]["$ref"]
    request_schema_name = request_schema_reference.rsplit("/", maxsplit=1)[-1]
    request_schema = openapi_response.json()["components"]["schemas"][
        request_schema_name
    ]
    assert "PDF or DOCX" in request_schema["properties"]["file"]["description"]
    assert scalar_response.status_code == 200
    assert "Scalar" in scalar_response.text
    assert swagger_response.status_code == 404
    assert redoc_response.status_code == 404
