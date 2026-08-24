from __future__ import annotations

import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi.testclient import TestClient
from starlette.datastructures import UploadFile

from app.api.dependencies import get_upload_bid_document_handler
from app.application.ingest_bid_document import UploadBidDocumentHandler
from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.bid_document_section import (
    BidDocumentSectionAnalysis,
    BidDocumentSectionAnalysisStatus,
)
from app.domain.bid_device_library import (
    BidDeviceLibraryExtraction,
    BidDeviceLibraryStatus,
)
from app.domain.ori_document import DocumentFormat
from app.main import create_app
from app.shared.exceptions import ObjectStorageUnavailableError, PersistenceError


VALID_PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
DOCX_REQUIRED_PARTS = (
    "[Content_Types].xml",
    "_rels/.rels",
    "word/document.xml",
)
FIXED_UPLOAD_DATE = datetime(2026, 8, 20, 5, 0, tzinfo=UTC)


def _build_valid_docx() -> bytes:
    stream = io.BytesIO()
    with ZipFile(stream, mode="w", compression=ZIP_DEFLATED) as archive:
        for part_name in DOCX_REQUIRED_PARTS:
            archive.writestr(part_name, "<xml/>")
    return stream.getvalue()


VALID_DOCX = _build_valid_docx()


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

    async def set_document_type(
        self,
        document_id: UUID,
        document_type: BidDocumentType,
    ) -> BidDocument:
        if self.should_fail:
            raise PersistenceError("database unavailable")
        for index, document in enumerate(self.documents):
            if document.id == document_id:
                updated = replace(document, document_type=document_type)
                self.documents[index] = updated
                return updated
        raise AssertionError("test document to classify was not found")


class FakeObjectStorage:
    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.uploads: list[str] = []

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
        object_key = f"{object_key_prefix}/{file_hash[:2]}/{file_hash}{suffix}"
        self.uploads.append(object_key)
        return object_key


class FakeBidDocumentSectionAnalysisRepository:
    def __init__(self) -> None:
        self.analyses: dict[UUID, BidDocumentSectionAnalysis] = {}

    async def create_or_get(
        self,
        document_id: UUID,
    ) -> BidDocumentSectionAnalysis:
        if document_id not in self.analyses:
            self.analyses[document_id] = BidDocumentSectionAnalysis(
                id=uuid4(),
                document_id=document_id,
                status=BidDocumentSectionAnalysisStatus.QUEUED,
                version=1,
                attempt_count=0,
                created_at=FIXED_UPLOAD_DATE,
                updated_at=FIXED_UPLOAD_DATE,
            )
        return self.analyses[document_id]


class FakeBidDeviceLibraryRepository:
    def __init__(self) -> None:
        self.extractions: dict[UUID, BidDeviceLibraryExtraction] = {}

    async def create_or_get(self, document_id, document_type):
        if document_id not in self.extractions:
            status = (
                BidDeviceLibraryStatus.WAITING_FOR_SECTION
                if document_type is BidDocumentType.TENDER_DOCUMENT
                else BidDeviceLibraryStatus.QUEUED
            )
            self.extractions[document_id] = BidDeviceLibraryExtraction(
                id=uuid4(),
                document_id=document_id,
                status=status,
                version=1,
                generation=1,
                attempt_count=0,
                created_at=FIXED_UPLOAD_DATE,
                updated_at=FIXED_UPLOAD_DATE,
            )
        return self.extractions[document_id]


def _client(
    *,
    storage_failure: bool = False,
    database_failure: bool = False,
    repository: FakeBidDocumentRepository | None = None,
    storage: FakeObjectStorage | None = None,
) -> TestClient:
    repository = repository or FakeBidDocumentRepository(
        should_fail=database_failure
    )
    storage = storage or FakeObjectStorage(should_fail=storage_failure)
    handler = UploadBidDocumentHandler(
        repository=repository,
        analysis_repository=FakeBidDocumentSectionAnalysisRepository(),
        device_library_repository=FakeBidDeviceLibraryRepository(),
        object_storage=storage,
        max_upload_size_bytes=1024,
        upload_chunk_size_bytes=8,
        now=lambda: FIXED_UPLOAD_DATE,
        new_id=uuid4,
    )
    app = create_app()
    app.dependency_overrides[get_upload_bid_document_handler] = lambda: handler
    return TestClient(app)


def test_upload_uses_user_selected_type_and_preserves_idempotent_statuses() -> None:
    with _client() as client:
        first = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "DEVICE_PARAMETER_DOCUMENT"},
            files={
                "file": (
                    "项目招标文件.pdf",
                    io.BytesIO(VALID_PDF),
                    "application/pdf",
                )
            },
        )
        retry = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "DEVICE_PARAMETER_DOCUMENT"},
            files={
                "file": (
                    "项目招标文件.pdf",
                    io.BytesIO(VALID_PDF),
                    "application/pdf",
                )
            },
        )
        tender = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "TENDER_DOCUMENT"},
            files={
                "file": (
                    "器械参数.pdf",
                    io.BytesIO(VALID_PDF),
                    "application/pdf",
                )
            },
        )

    assert first.status_code == 201
    assert retry.status_code == 200
    assert tender.status_code == 201
    body = first.json()
    assert body["file_name"] == "项目招标文件.pdf"
    assert body["file_format"] == "PDF"
    assert body["version"] == 1
    assert body["page_count"] is None
    assert body["document_type"] == "DEVICE_PARAMETER_DOCUMENT"
    assert body["message"] == "文件上传成功，设备参数解析与设备信息提取已排队。"
    assert body["analysis_id"] is None
    assert body["analysis_status"] is None
    assert body["device_library_analysis_id"] is not None
    assert body["device_library_status"] == "QUEUED"
    assert retry.json()["id"] == body["id"]
    assert tender.json()["document_type"] == "TENDER_DOCUMENT"
    assert tender.json()["analysis_id"] is not None
    assert tender.json()["analysis_status"] == "QUEUED"


def test_upload_docx_returns_detected_docx_file_format() -> None:
    with _client() as client:
        response = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "DEVICE_PARAMETER_DOCUMENT"},
            files={
                "file": (
                    "器械参数.docx",
                    io.BytesIO(VALID_DOCX),
                    DOCX_CONTENT_TYPE,
                )
            },
        )

    assert response.status_code == 201
    assert response.json()["file_format"] == "DOCX"


def test_unsupported_file_format_returns_422_without_side_effects() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    with _client(repository=repository, storage=storage) as client:
        response = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "TENDER_DOCUMENT"},
            files={"file": ("招标文件.txt", io.BytesIO(b"plain text"), "text/plain")},
        )

    assert response.status_code == 422
    assert repository.documents == []
    assert storage.uploads == []


def test_missing_or_invalid_document_type_returns_422_without_side_effects() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    with _client(repository=repository, storage=storage) as client:
        missing = client.post(
            "/api/v1/bid-documents",
            files={"file": ("missing.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )
        invalid = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "UNKNOWN_DOCUMENT"},
            files={"file": ("invalid.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )

    assert missing.status_code == 422
    assert invalid.status_code == 422
    assert repository.documents == []
    assert storage.uploads == []


def test_same_file_with_different_user_selected_type_returns_409() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    with _client(repository=repository, storage=storage) as client:
        first = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "DEVICE_PARAMETER_DOCUMENT"},
            files={
                "file": ("ambiguous.pdf", io.BytesIO(VALID_PDF), "application/pdf")
            },
        )
        conflict = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "TENDER_DOCUMENT"},
            files={
                "file": ("ambiguous.pdf", io.BytesIO(VALID_PDF), "application/pdf")
            },
        )

    assert first.status_code == 201
    assert conflict.status_code == 409
    assert conflict.json() == {
        "detail": "同名同内容文件已存在，且指定的 document_type 与现有记录不一致。"
    }
    assert len(repository.documents) == 1
    assert (
        repository.documents[0].document_type
        is BidDocumentType.DEVICE_PARAMETER_DOCUMENT
    )
    assert len(storage.uploads) == 1


def test_upload_maps_validation_storage_and_database_failures() -> None:
    with _client() as client:
        invalid = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "TENDER_DOCUMENT"},
            files={"file": ("tender.pdf", io.BytesIO(b"invalid"), "application/pdf")},
        )
    with _client(storage_failure=True) as client:
        unavailable = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "TENDER_DOCUMENT"},
            files={"file": ("tender.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )
    with _client(database_failure=True) as client:
        persistence = client.post(
            "/api/v1/bid-documents",
            data={"document_type": "TENDER_DOCUMENT"},
            files={"file": ("tender.pdf", io.BytesIO(VALID_PDF), "application/pdf")},
        )

    assert invalid.status_code == 422
    assert unavailable.status_code == 503
    assert persistence.status_code == 500


def test_openapi_requires_file_and_user_selected_two_value_enum() -> None:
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
    enum_reference = type_schema["$ref"]
    enum_schema = openapi["components"]["schemas"][
        enum_reference.rsplit("/", maxsplit=1)[-1]
    ]
    format_schema = response_schema["properties"]["file_format"]
    format_enum_reference = format_schema["$ref"]
    format_enum_schema = openapi["components"]["schemas"][
        format_enum_reference.rsplit("/", maxsplit=1)[-1]
    ]

    assert set(request_schema["required"]) == {"file", "document_type"}
    request_type_reference = request_schema["properties"]["document_type"]["$ref"]
    assert request_type_reference == enum_reference
    assert enum_schema["enum"] == ["TENDER_DOCUMENT", "DEVICE_PARAMETER_DOCUMENT"]
    assert "document_type" in response_schema["required"]
    assert "anyOf" not in type_schema
    assert "file_format" in response_schema["required"]
    assert format_enum_schema["enum"] == ["PDF", "DOCX"]
    assert "409" in operation["responses"]
    assert scalar.status_code == 200
