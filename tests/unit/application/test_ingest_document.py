from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from starlette.datastructures import Headers, UploadFile

from app.application.ingest_document import (
    UploadProductDocumentCommand,
    UploadProductDocumentHandler,
)
from app.domain.ori_document import DocumentFormat, OriDocument
from app.shared.exceptions import (
    FileTooLargeError,
    InvalidDocumentError,
    ObjectStorageUnavailableError,
    PersistenceError,
)


PDF_CONTENT_TYPE = "application/pdf"
DOCX_CONTENT_TYPE = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)
VALID_PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\n"
FIXED_UPLOAD_DATE = datetime(2026, 8, 2, 5, 0, tzinfo=UTC)
MAX_UPLOAD_SIZE_BYTES = 1024
UPLOAD_CHUNK_SIZE_BYTES = 8


def build_docx_content() -> bytes:
    """构造不依赖第三方库的最小合法 DOCX 容器。"""
    destination = io.BytesIO()
    with zipfile.ZipFile(destination, mode="w") as archive:
        archive.writestr(
            "[Content_Types].xml",
            "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"/>",
        )
        archive.writestr(
            "_rels/.rels",
            "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\"/>",
        )
        archive.writestr(
            "word/document.xml",
            "<w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\"/>",
        )
    return destination.getvalue()


def build_non_docx_zip_content() -> bytes:
    """构造 ZIP 文件，验证不能仅凭 ZIP 签名当作 DOCX 接收。"""
    destination = io.BytesIO()
    with zipfile.ZipFile(destination, mode="w") as archive:
        archive.writestr("readme.txt", "not an OOXML Word document")
    return destination.getvalue()


VALID_DOCX = build_docx_content()
NON_DOCX_ZIP = build_non_docx_zip_content()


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
        self.uploads: list[tuple[DocumentFormat, str, bytes, int]] = []

    async def put_document(
        self,
        stream: UploadFile,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
    ) -> str:
        if self.should_fail:
            raise ObjectStorageUnavailableError("MinIO is unavailable")

        self.uploads.append(
            (file_format, file_hash, await stream.read(), content_length)
        )
        await stream.seek(0)
        return f"ori-documents/{file_hash[:2]}/{file_hash}{file_name_suffix(file_format)}"


def file_name_suffix(file_format: DocumentFormat) -> str:
    if file_format is DocumentFormat.PDF:
        return ".pdf"
    if file_format is DocumentFormat.DOCX:
        return ".docx"
    raise AssertionError(f"Unexpected file format: {file_format}")


def make_upload_file(
    content: bytes = VALID_PDF,
    filename: str = "monitor.pdf",
    content_type: str = PDF_CONTENT_TYPE,
) -> UploadFile:
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers=Headers({"content-type": content_type}),
    )


def build_handler(
    repository: FakeOriDocumentRepository,
    storage: FakeObjectStorage,
    max_upload_size_bytes: int = MAX_UPLOAD_SIZE_BYTES,
) -> UploadProductDocumentHandler:
    return UploadProductDocumentHandler(
        repository=repository,
        object_storage=storage,
        max_upload_size_bytes=max_upload_size_bytes,
        upload_chunk_size_bytes=UPLOAD_CHUNK_SIZE_BYTES,
        now=lambda: FIXED_UPLOAD_DATE,
        new_id=uuid4,
    )


@pytest.mark.asyncio
async def test_upload_valid_pdf_fills_metadata_except_page_count() -> None:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage()
    handler = build_handler(repository, storage)

    result = await handler.execute(
        UploadProductDocumentCommand(file=make_upload_file())
    )

    assert result.created is True
    assert result.document.file_name == "monitor.pdf"
    assert result.document.file_format is DocumentFormat.PDF
    assert result.document.file_hash == (
        "fd3658488539b686d28a131d4d469ddfe40d6bc704d7b53d7bc9fef9d3e4d720"
    )
    assert result.document.version == 1
    assert result.document.upload_date == FIXED_UPLOAD_DATE
    assert result.document.page_count is None
    assert storage.uploads == [
        (
            DocumentFormat.PDF,
            result.document.file_hash,
            VALID_PDF,
            len(VALID_PDF),
        )
    ]


@pytest.mark.asyncio
async def test_upload_valid_docx_fills_docx_metadata() -> None:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage()
    handler = build_handler(repository, storage)

    result = await handler.execute(
        UploadProductDocumentCommand(
            file=make_upload_file(
                content=VALID_DOCX,
                filename="monitor.DOCX",
                content_type=DOCX_CONTENT_TYPE,
            )
        )
    )

    assert result.created is True
    assert result.document.file_name == "monitor.DOCX"
    assert result.document.file_format is DocumentFormat.DOCX
    assert result.document.file_hash
    assert result.document.page_count is None
    assert storage.uploads == [
        (
            DocumentFormat.DOCX,
            result.document.file_hash,
            VALID_DOCX,
            len(VALID_DOCX),
        )
    ]


@pytest.mark.asyncio
async def test_upload_changed_content_with_same_file_name_increments_version() -> None:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage()
    handler = build_handler(repository, storage)

    first_result = await handler.execute(
        UploadProductDocumentCommand(file=make_upload_file())
    )
    second_result = await handler.execute(
        UploadProductDocumentCommand(file=make_upload_file(VALID_PDF + b"updated"))
    )

    assert first_result.document.version == 1
    assert second_result.created is True
    assert second_result.document.version == 2
    assert len(repository.documents) == 2


@pytest.mark.asyncio
async def test_retrying_identical_file_does_not_create_another_version() -> None:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage()
    handler = build_handler(repository, storage)

    first_result = await handler.execute(
        UploadProductDocumentCommand(file=make_upload_file())
    )
    retry_result = await handler.execute(
        UploadProductDocumentCommand(file=make_upload_file())
    )

    assert retry_result.created is False
    assert retry_result.document == first_result.document
    assert len(repository.documents) == 1
    assert len(storage.uploads) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("upload_file", "expected_exception"),
    [
        (make_upload_file(filename="monitor.doc"), InvalidDocumentError),
        (make_upload_file(content_type="application/octet-stream"), InvalidDocumentError),
        (make_upload_file(content=b"not-a-pdf"), InvalidDocumentError),
        (make_upload_file(content=b""), InvalidDocumentError),
        (
            make_upload_file(
                content=VALID_PDF,
                filename="monitor.docx",
                content_type=DOCX_CONTENT_TYPE,
            ),
            InvalidDocumentError,
        ),
        (
            make_upload_file(
                content=NON_DOCX_ZIP,
                filename="monitor.docx",
                content_type=DOCX_CONTENT_TYPE,
            ),
            InvalidDocumentError,
        ),
    ],
)
async def test_upload_rejects_invalid_document(
    upload_file: UploadFile, expected_exception: type[Exception]
) -> None:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage()
    handler = build_handler(repository, storage)

    with pytest.raises(expected_exception):
        await handler.execute(UploadProductDocumentCommand(file=upload_file))

    assert repository.documents == []
    assert storage.uploads == []


@pytest.mark.asyncio
async def test_upload_rejects_file_larger_than_configured_limit() -> None:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage()
    handler = build_handler(repository, storage, max_upload_size_bytes=len(VALID_PDF))

    with pytest.raises(FileTooLargeError):
        await handler.execute(
            UploadProductDocumentCommand(file=make_upload_file(VALID_PDF + b"x"))
        )

    assert repository.documents == []
    assert storage.uploads == []


@pytest.mark.asyncio
async def test_upload_does_not_create_metadata_when_minio_is_unavailable() -> None:
    repository = FakeOriDocumentRepository()
    storage = FakeObjectStorage(should_fail=True)
    handler = build_handler(repository, storage)

    with pytest.raises(ObjectStorageUnavailableError):
        await handler.execute(
            UploadProductDocumentCommand(file=make_upload_file())
        )

    assert repository.documents == []


@pytest.mark.asyncio
async def test_upload_surfaces_database_save_failure_after_object_upload() -> None:
    class FailingOriDocumentRepository(FakeOriDocumentRepository):
        async def add(self, document: OriDocument) -> OriDocument:
            raise PersistenceError("database is unavailable")

    repository = FailingOriDocumentRepository()
    storage = FakeObjectStorage()
    handler = build_handler(repository, storage)

    with pytest.raises(PersistenceError):
        await handler.execute(
            UploadProductDocumentCommand(file=make_upload_file())
        )

    assert repository.documents == []
    assert len(storage.uploads) == 1
