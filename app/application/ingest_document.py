from __future__ import annotations

import hashlib
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath
from uuid import UUID, uuid4

from starlette.datastructures import UploadFile

from app.application.ports.object_storage import ObjectStorage
from app.application.ports.ori_document_repository import OriDocumentRepository
from app.domain.ori_document import DocumentFormat, OriDocument
from app.shared.constants import (
    DEFAULT_MAX_UPLOAD_SIZE_BYTES,
    DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
    DOCUMENT_VERSION_INCREMENT,
    DOCX_FILE_EXTENSION,
    DOCX_MEDIA_TYPE,
    DOCX_REQUIRED_ARCHIVE_MEMBERS,
    INITIAL_DOCUMENT_VERSION,
    MAX_FILE_NAME_LENGTH,
    PDF_FILE_EXTENSION,
    PDF_MEDIA_TYPE,
    PDF_SIGNATURE,
)
from app.shared.exceptions import FileTooLargeError, InvalidDocumentError


@dataclass(frozen=True, slots=True)
class UploadProductDocumentCommand:
    """产品文档上传用例接收的文件。"""

    file: UploadFile


@dataclass(frozen=True, slots=True)
class UploadProductDocumentResult:
    """已存储文档及本次请求是否创建新版本。"""

    document: OriDocument
    created: bool


class UploadProductDocumentHandler:
    """校验、存储并管理原始产品文档的版本。"""

    def __init__(
        self,
        repository: OriDocumentRepository,
        object_storage: ObjectStorage,
        max_upload_size_bytes: int = DEFAULT_MAX_UPLOAD_SIZE_BYTES,
        upload_chunk_size_bytes: int = DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
        now: Callable[[], datetime] | None = None,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._repository = repository
        self._object_storage = object_storage
        self._max_upload_size_bytes = max_upload_size_bytes
        self._upload_chunk_size_bytes = upload_chunk_size_bytes
        self._now = now or (lambda: datetime.now(UTC))
        self._new_id = new_id

    async def execute(
        self, command: UploadProductDocumentCommand
    ) -> UploadProductDocumentResult:
        """为同文件名的内容变更创建下一个版本。"""
        file_name, file_format = self._validate_upload_metadata(command.file)
        file_hash, content_length = await self._hash_and_validate_document(
            command.file,
            file_format,
        )

        # 仓储锁避免同一逻辑文件名的并发更新分配到相同的下一版本号。
        async with self._repository.lock_document_name(file_name):
            existing = await self._repository.get_by_file_name_and_hash(
                file_name, file_hash
            )
            if existing is not None:
                return UploadProductDocumentResult(document=existing, created=False)

            latest_version = await self._repository.get_latest_version(file_name)
            version = (
                INITIAL_DOCUMENT_VERSION
                if latest_version is None
                else latest_version + DOCUMENT_VERSION_INCREMENT
            )
            object_key = await self._object_storage.put_document(
                stream=command.file,
                content_length=content_length,
                file_hash=file_hash,
                file_format=file_format,
            )
            document = OriDocument(
                id=self._new_id(),
                file_name=file_name,
                file_format=file_format,
                file_hash=file_hash,
                version=version,
                upload_date=self._now().astimezone(UTC),
                page_count=None,
                object_key=object_key,
            )
            persisted = await self._repository.add(document)
            return UploadProductDocumentResult(document=persisted, created=True)

    def _validate_upload_metadata(
        self,
        upload_file: UploadFile,
    ) -> tuple[str, DocumentFormat]:
        if upload_file.filename is None:
            raise InvalidDocumentError("Missing document file name")

        file_name = PurePath(upload_file.filename.replace("\\", "/")).name
        if not file_name or len(file_name) > MAX_FILE_NAME_LENGTH:
            raise InvalidDocumentError("Invalid document file name")

        file_format = self._file_format_for_name(file_name)
        expected_media_type = self._media_type_for_format(file_format)
        if upload_file.content_type != expected_media_type:
            raise InvalidDocumentError("Invalid document media type")
        return file_name, file_format

    async def _hash_and_validate_document(
        self,
        upload_file: UploadFile,
        file_format: DocumentFormat,
    ) -> tuple[str, int]:
        digest = hashlib.sha256()
        content_length = 0
        signature = bytearray()

        await upload_file.seek(0)
        while chunk := await upload_file.read(self._upload_chunk_size_bytes):
            content_length += len(chunk)
            if content_length > self._max_upload_size_bytes:
                raise FileTooLargeError("Document exceeds the configured size limit")
            digest.update(chunk)
            if len(signature) < len(PDF_SIGNATURE):
                signature.extend(chunk[: len(PDF_SIGNATURE) - len(signature)])

        if content_length == 0:
            raise InvalidDocumentError("Document is empty")
        if file_format is DocumentFormat.PDF and bytes(signature) != PDF_SIGNATURE:
            raise InvalidDocumentError("PDF signature is invalid")
        if file_format is DocumentFormat.DOCX:
            self._validate_docx_container(upload_file)

        # 计算哈希后将同一临时文件流交给 MinIO，避免再次整体载入进程内存。
        await upload_file.seek(0)
        return digest.hexdigest(), content_length

    @staticmethod
    def _file_format_for_name(file_name: str) -> DocumentFormat:
        suffix = PurePath(file_name).suffix.lower()
        if suffix == PDF_FILE_EXTENSION:
            return DocumentFormat.PDF
        if suffix == DOCX_FILE_EXTENSION:
            return DocumentFormat.DOCX
        raise InvalidDocumentError("Only PDF and DOCX files are accepted")

    @staticmethod
    def _media_type_for_format(file_format: DocumentFormat) -> str:
        if file_format is DocumentFormat.PDF:
            return PDF_MEDIA_TYPE
        if file_format is DocumentFormat.DOCX:
            return DOCX_MEDIA_TYPE
        raise InvalidDocumentError("Unsupported document format")

    @staticmethod
    def _validate_docx_container(upload_file: UploadFile) -> None:
        """只检查 DOCX ZIP 目录，避免解压不可信的用户文件。"""
        try:
            with zipfile.ZipFile(upload_file.file) as archive:
                archive_members = frozenset(archive.namelist())
        except (OSError, zipfile.BadZipFile) as error:
            raise InvalidDocumentError("DOCX container is invalid") from error

        if not DOCX_REQUIRED_ARCHIVE_MEMBERS.issubset(archive_members):
            raise InvalidDocumentError("DOCX required parts are missing")
