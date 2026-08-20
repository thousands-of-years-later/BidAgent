from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from starlette.datastructures import Headers, UploadFile

from app.application.ingest_bid_document import (
    UploadBidDocumentCommand,
    UploadBidDocumentHandler,
)
from app.domain.bid_document import BidDocument
from app.domain.ori_document import DocumentFormat
from app.shared.constants import BID_DOCUMENT_OBJECT_KEY_PREFIX, MAX_FILE_NAME_LENGTH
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
FIXED_UPLOAD_DATE = datetime(2026, 8, 20, 5, 0, tzinfo=UTC)
MAX_UPLOAD_SIZE_BYTES = 1024
UPLOAD_CHUNK_SIZE_BYTES = 8


def _build_docx_content(*, complete: bool = True) -> bytes:
    destination = io.BytesIO()
    with zipfile.ZipFile(destination, mode="w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        if complete:
            archive.writestr("_rels/.rels", "<Relationships/>")
            archive.writestr("word/document.xml", "<w:document/>")
    return destination.getvalue()


VALID_DOCX = _build_docx_content()
INCOMPLETE_DOCX = _build_docx_content(complete=False)


class FakeBidDocumentRepository:
    def __init__(self) -> None:
        self.documents: list[BidDocument] = []
        self.locked_names: list[str] = []

    @asynccontextmanager
    async def lock_document_name(self, file_name: str) -> AsyncIterator[None]:
        self.locked_names.append(file_name)
        yield

    async def get_by_file_name_and_hash(
        self,
        file_name: str,
        file_hash: str,
    ) -> BidDocument | None:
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

    async def add(self, document: BidDocument) -> BidDocument:
        self.documents.append(document)
        return document


class FakeObjectStorage:
    def __init__(self, *, should_fail: bool = False) -> None:
        self.should_fail = should_fail
        self.uploads: list[tuple[str, DocumentFormat, str, bytes, int]] = []

    async def put_document(
        self,
        stream: UploadFile,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
        object_key_prefix: str,
    ) -> str:
        if self.should_fail:
            raise ObjectStorageUnavailableError("MinIO is unavailable")
        content = await stream.read()
        await stream.seek(0)
        self.uploads.append(
            (object_key_prefix, file_format, file_hash, content, content_length)
        )
        suffix = ".pdf" if file_format is DocumentFormat.PDF else ".docx"
        return f"{object_key_prefix}/{file_hash[:2]}/{file_hash}{suffix}"


def _make_upload_file(
    content: bytes = VALID_PDF,
    *,
    filename: str = "tender.pdf",
    content_type: str = PDF_CONTENT_TYPE,
) -> UploadFile:
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers=Headers({"content-type": content_type}),
    )


def _build_handler(
    repository: FakeBidDocumentRepository,
    storage: FakeObjectStorage,
    *,
    max_upload_size_bytes: int = MAX_UPLOAD_SIZE_BYTES,
) -> UploadBidDocumentHandler:
    return UploadBidDocumentHandler(
        repository=repository,
        object_storage=storage,
        max_upload_size_bytes=max_upload_size_bytes,
        upload_chunk_size_bytes=UPLOAD_CHUNK_SIZE_BYTES,
        now=lambda: FIXED_UPLOAD_DATE,
        new_id=uuid4,
    )


@pytest.mark.asyncio
async def test_upload_pdf_persists_pending_metadata_under_bid_prefix() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    result = await _build_handler(repository, storage).execute(
        UploadBidDocumentCommand(file=_make_upload_file(filename="folder\\tender.pdf"))
    )

    expected_hash = hashlib.sha256(VALID_PDF).hexdigest()
    assert result.created is True
    assert result.document.file_name == "tender.pdf"
    assert result.document.file_format is DocumentFormat.PDF
    assert result.document.file_hash == expected_hash
    assert result.document.version == 1
    assert result.document.upload_date == FIXED_UPLOAD_DATE
    assert result.document.page_count is None
    assert result.document.document_type is None
    assert repository.locked_names == ["tender.pdf"]
    assert storage.uploads == [
        (
            BID_DOCUMENT_OBJECT_KEY_PREFIX,
            DocumentFormat.PDF,
            expected_hash,
            VALID_PDF,
            len(VALID_PDF),
        )
    ]


@pytest.mark.asyncio
async def test_upload_docx_uses_the_same_validation_contract() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    result = await _build_handler(repository, storage).execute(
        UploadBidDocumentCommand(
            file=_make_upload_file(
                VALID_DOCX,
                filename="parameters.DOCX",
                content_type=DOCX_CONTENT_TYPE,
            )
        )
    )

    assert result.document.file_format is DocumentFormat.DOCX
    assert result.document.document_type is None
    assert storage.uploads[0][0] == BID_DOCUMENT_OBJECT_KEY_PREFIX


@pytest.mark.asyncio
async def test_same_name_versions_changed_content_and_deduplicates_retry() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()
    handler = _build_handler(repository, storage)

    first = await handler.execute(UploadBidDocumentCommand(file=_make_upload_file()))
    retry = await handler.execute(UploadBidDocumentCommand(file=_make_upload_file()))
    changed = await handler.execute(
        UploadBidDocumentCommand(file=_make_upload_file(VALID_PDF + b"updated"))
    )

    assert first.document.version == 1
    assert retry.created is False
    assert retry.document == first.document
    assert changed.created is True
    assert changed.document.version == 2
    assert len(repository.documents) == 2
    assert len(storage.uploads) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "upload_file",
    [
        _make_upload_file(content=b""),
        _make_upload_file(content=b"not-pdf"),
        _make_upload_file(filename="tender.doc"),
        _make_upload_file(content_type="application/octet-stream"),
        _make_upload_file(
            VALID_PDF,
            filename="parameters.docx",
            content_type=DOCX_CONTENT_TYPE,
        ),
        _make_upload_file(
            INCOMPLETE_DOCX,
            filename="parameters.docx",
            content_type=DOCX_CONTENT_TYPE,
        ),
        _make_upload_file(filename=f"{'a' * MAX_FILE_NAME_LENGTH}.pdf"),
    ],
)
async def test_invalid_documents_have_no_storage_or_database_side_effects(
    upload_file: UploadFile,
) -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    with pytest.raises(InvalidDocumentError):
        await _build_handler(repository, storage).execute(
            UploadBidDocumentCommand(file=upload_file)
        )

    assert repository.documents == []
    assert storage.uploads == []


@pytest.mark.asyncio
async def test_oversized_document_has_no_side_effects() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    with pytest.raises(FileTooLargeError):
        await _build_handler(
            repository,
            storage,
            max_upload_size_bytes=len(VALID_PDF),
        ).execute(UploadBidDocumentCommand(file=_make_upload_file(VALID_PDF + b"x")))

    assert repository.documents == []
    assert storage.uploads == []


@pytest.mark.asyncio
async def test_storage_failure_does_not_create_metadata() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage(should_fail=True)

    with pytest.raises(ObjectStorageUnavailableError):
        await _build_handler(repository, storage).execute(
            UploadBidDocumentCommand(file=_make_upload_file())
        )

    assert repository.documents == []


@pytest.mark.asyncio
async def test_database_failure_surfaces_after_content_addressed_upload() -> None:
    class FailingRepository(FakeBidDocumentRepository):
        async def add(self, document: BidDocument) -> BidDocument:
            raise PersistenceError("database unavailable")

    repository = FailingRepository()
    storage = FakeObjectStorage()

    with pytest.raises(PersistenceError):
        await _build_handler(repository, storage).execute(
            UploadBidDocumentCommand(file=_make_upload_file())
        )

    assert repository.documents == []
    assert len(storage.uploads) == 1
