from __future__ import annotations

import hashlib
import io
import zipfile
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from starlette.datastructures import Headers, UploadFile

from app.application.ingest_bid_document import (
    BidDocumentTypeConflictError,
    UploadBidDocumentCommand,
    UploadBidDocumentHandler,
)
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

    async def set_document_type(
        self,
        document_id: UUID,
        document_type: BidDocumentType,
    ) -> BidDocument:
        for index, document in enumerate(self.documents):
            if document.id == document_id:
                updated = replace(document, document_type=document_type)
                self.documents[index] = updated
                return updated
        raise AssertionError("test document to classify was not found")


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


class FakeBidDocumentSectionAnalysisRepository:
    def __init__(self) -> None:
        self.analyses: dict[UUID, BidDocumentSectionAnalysis] = {}

    async def create_or_get(
        self,
        document_id: UUID,
    ) -> BidDocumentSectionAnalysis:
        existing = self.analyses.get(document_id)
        if existing is not None:
            return existing
        analysis = BidDocumentSectionAnalysis(
            id=uuid4(),
            document_id=document_id,
            status=BidDocumentSectionAnalysisStatus.QUEUED,
            version=1,
            attempt_count=0,
            created_at=FIXED_UPLOAD_DATE,
            updated_at=FIXED_UPLOAD_DATE,
        )
        self.analyses[document_id] = analysis
        return analysis


class FakeBidDeviceLibraryRepository:
    def __init__(self) -> None:
        self.extractions: dict[UUID, BidDeviceLibraryExtraction] = {}

    async def create_or_get(self, document_id, document_type):
        existing = self.extractions.get(document_id)
        if existing is not None:
            return existing
        extraction = BidDeviceLibraryExtraction(
            id=uuid4(),
            document_id=document_id,
            status=(
                BidDeviceLibraryStatus.WAITING_FOR_SECTION
                if document_type is BidDocumentType.TENDER_DOCUMENT
                else BidDeviceLibraryStatus.QUEUED
            ),
            version=1,
            generation=1,
            attempt_count=0,
            created_at=FIXED_UPLOAD_DATE,
            updated_at=FIXED_UPLOAD_DATE,
        )
        self.extractions[document_id] = extraction
        return extraction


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
        analysis_repository=FakeBidDocumentSectionAnalysisRepository(),
        device_library_repository=FakeBidDeviceLibraryRepository(),
        object_storage=storage,
        max_upload_size_bytes=max_upload_size_bytes,
        upload_chunk_size_bytes=UPLOAD_CHUNK_SIZE_BYTES,
        now=lambda: FIXED_UPLOAD_DATE,
        new_id=uuid4,
    )


@pytest.mark.asyncio
async def test_upload_pdf_uses_user_selected_type_after_normalizing_file_name() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()

    result = await _build_handler(repository, storage).execute(
        UploadBidDocumentCommand(
            file=_make_upload_file(filename="上传目录\\项目招标文件.pdf"),
            document_type=BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
        )
    )

    expected_hash = hashlib.sha256(VALID_PDF).hexdigest()
    assert result.created is True
    assert result.document.file_name == "项目招标文件.pdf"
    assert result.document.file_format is DocumentFormat.PDF
    assert result.document.file_hash == expected_hash
    assert result.document.version == 1
    assert result.document.upload_date == FIXED_UPLOAD_DATE
    assert result.document.page_count is None
    assert (
        result.document.document_type
        is BidDocumentType.DEVICE_PARAMETER_DOCUMENT
    )
    assert repository.locked_names == ["项目招标文件.pdf"]
    assert result.section_analysis is None
    assert result.device_library_analysis is not None
    assert result.device_library_analysis.status is BidDeviceLibraryStatus.QUEUED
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
                filename="器械参数.DOCX",
                content_type=DOCX_CONTENT_TYPE,
            ),
            document_type=BidDocumentType.TENDER_DOCUMENT,
        )
    )

    assert result.document.file_format is DocumentFormat.DOCX
    assert result.document.document_type is BidDocumentType.TENDER_DOCUMENT
    assert result.section_analysis is not None
    assert result.device_library_analysis is not None
    assert (
        result.device_library_analysis.status
        is BidDeviceLibraryStatus.WAITING_FOR_SECTION
    )
    assert (
        result.section_analysis.status
        is BidDocumentSectionAnalysisStatus.QUEUED
    )
    assert storage.uploads[0][0] == BID_DOCUMENT_OBJECT_KEY_PREFIX


@pytest.mark.asyncio
async def test_same_name_versions_changed_content_and_deduplicates_retry() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()
    handler = _build_handler(repository, storage)

    first = await handler.execute(
        UploadBidDocumentCommand(
            file=_make_upload_file(),
            document_type=BidDocumentType.TENDER_DOCUMENT,
        )
    )
    retry = await handler.execute(
        UploadBidDocumentCommand(
            file=_make_upload_file(),
            document_type=BidDocumentType.TENDER_DOCUMENT,
        )
    )
    changed = await handler.execute(
        UploadBidDocumentCommand(
            file=_make_upload_file(VALID_PDF + b"updated"),
            document_type=BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
        )
    )

    assert first.document.version == 1
    assert retry.created is False
    assert retry.document == first.document
    assert retry.section_analysis is not None
    assert first.section_analysis is not None
    assert retry.section_analysis.id == first.section_analysis.id
    assert retry.device_library_analysis is not None
    assert first.device_library_analysis is not None
    assert retry.device_library_analysis.id == first.device_library_analysis.id
    assert changed.created is True
    assert changed.document.version == 2
    assert (
        changed.document.document_type
        is BidDocumentType.DEVICE_PARAMETER_DOCUMENT
    )
    assert changed.section_analysis is None
    assert changed.device_library_analysis is not None
    assert changed.device_library_analysis.status is BidDeviceLibraryStatus.QUEUED
    assert len(repository.documents) == 2
    assert len(storage.uploads) == 2


@pytest.mark.asyncio
async def test_idempotent_retry_backfills_legacy_null_type_without_storage_upload() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()
    file_hash = hashlib.sha256(VALID_PDF).hexdigest()
    existing = BidDocument(
        id=uuid4(),
        file_name="历史招标文件.pdf",
        file_format=DocumentFormat.PDF,
        file_hash=file_hash,
        version=1,
        upload_date=FIXED_UPLOAD_DATE,
        page_count=None,
        object_key=f"{BID_DOCUMENT_OBJECT_KEY_PREFIX}/{file_hash}.pdf",
        document_type=None,
    )
    repository.documents.append(existing)

    result = await _build_handler(repository, storage).execute(
        UploadBidDocumentCommand(
            file=_make_upload_file(filename="历史招标文件.pdf"),
            document_type=BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
        )
    )

    assert result.created is False
    assert result.document.id == existing.id
    assert (
        result.document.document_type
        is BidDocumentType.DEVICE_PARAMETER_DOCUMENT
    )
    assert repository.documents == [result.document]
    assert storage.uploads == []


@pytest.mark.asyncio
async def test_same_file_with_different_selected_type_raises_conflict_without_writes() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage()
    handler = _build_handler(repository, storage)

    first = await handler.execute(
        UploadBidDocumentCommand(
            file=_make_upload_file(filename="ambiguous.pdf"),
            document_type=BidDocumentType.DEVICE_PARAMETER_DOCUMENT,
        )
    )

    with pytest.raises(
        BidDocumentTypeConflictError,
        match="同名同内容文件已存在",
    ):
        await handler.execute(
            UploadBidDocumentCommand(
                file=_make_upload_file(filename="ambiguous.pdf"),
                document_type=BidDocumentType.TENDER_DOCUMENT,
            )
        )

    assert repository.documents == [first.document]
    assert len(storage.uploads) == 1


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
            UploadBidDocumentCommand(
                file=upload_file,
                document_type=BidDocumentType.TENDER_DOCUMENT,
            )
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
        ).execute(
            UploadBidDocumentCommand(
                file=_make_upload_file(VALID_PDF + b"x"),
                document_type=BidDocumentType.TENDER_DOCUMENT,
            )
        )

    assert repository.documents == []
    assert storage.uploads == []


@pytest.mark.asyncio
async def test_storage_failure_does_not_create_metadata() -> None:
    repository = FakeBidDocumentRepository()
    storage = FakeObjectStorage(should_fail=True)

    with pytest.raises(ObjectStorageUnavailableError):
        await _build_handler(repository, storage).execute(
            UploadBidDocumentCommand(
                file=_make_upload_file(),
                document_type=BidDocumentType.TENDER_DOCUMENT,
            )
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
            UploadBidDocumentCommand(
                file=_make_upload_file(),
                document_type=BidDocumentType.TENDER_DOCUMENT,
            )
        )

    assert repository.documents == []
    assert len(storage.uploads) == 1
