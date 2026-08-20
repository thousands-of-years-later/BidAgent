from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from starlette.datastructures import UploadFile

from app.application.document_upload import DocumentUploadValidator
from app.application.ports.object_storage import ObjectStorage
from app.application.ports.ori_document_repository import OriDocumentRepository
from app.domain.ori_document import OriDocument
from app.shared.constants import (
    DEFAULT_MAX_UPLOAD_SIZE_BYTES,
    DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
    DOCUMENT_VERSION_INCREMENT,
    INITIAL_DOCUMENT_VERSION,
)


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
        self._validator = DocumentUploadValidator(
            max_upload_size_bytes=max_upload_size_bytes,
            upload_chunk_size_bytes=upload_chunk_size_bytes,
        )
        self._now = now or (lambda: datetime.now(UTC))
        self._new_id = new_id

    async def execute(
        self, command: UploadProductDocumentCommand
    ) -> UploadProductDocumentResult:
        """为同文件名的内容变更创建下一个版本。"""
        upload = await self._validator.inspect(command.file)

        # 仓储锁避免同一逻辑文件名的并发更新分配到相同的下一版本号。
        async with self._repository.lock_document_name(upload.file_name):
            existing = await self._repository.get_by_file_name_and_hash(
                upload.file_name, upload.file_hash
            )
            if existing is not None:
                return UploadProductDocumentResult(document=existing, created=False)

            latest_version = await self._repository.get_latest_version(upload.file_name)
            version = (
                INITIAL_DOCUMENT_VERSION
                if latest_version is None
                else latest_version + DOCUMENT_VERSION_INCREMENT
            )
            object_key = await self._object_storage.put_document(
                stream=command.file,
                content_length=upload.content_length,
                file_hash=upload.file_hash,
                file_format=upload.file_format,
            )
            document = OriDocument(
                id=self._new_id(),
                file_name=upload.file_name,
                file_format=upload.file_format,
                file_hash=upload.file_hash,
                version=version,
                upload_date=self._now().astimezone(UTC),
                page_count=None,
                object_key=object_key,
            )
            persisted = await self._repository.add(document)
            return UploadProductDocumentResult(document=persisted, created=True)
