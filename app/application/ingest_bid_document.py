from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from starlette.datastructures import UploadFile

from app.application.document_upload import DocumentUploadValidator
from app.application.ports.bid_document_repository import BidDocumentRepository
from app.application.ports.bid_document_section_analysis_repository import (
    BidDocumentSectionAnalysisRepository,
)
from app.application.ports.bid_device_library_repository import (
    BidDeviceLibraryRepository,
)
from app.application.ports.object_storage import ObjectStorage
from app.domain.bid_document import BidDocument, BidDocumentType
from app.domain.bid_document_section import BidDocumentSectionAnalysis
from app.domain.bid_device_library import BidDeviceLibraryExtraction
from app.shared.constants import (
    BID_DOCUMENT_OBJECT_KEY_PREFIX,
    DEFAULT_MAX_UPLOAD_SIZE_BYTES,
    DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
    DOCUMENT_VERSION_INCREMENT,
    INITIAL_DOCUMENT_VERSION,
)


BID_DOCUMENT_TYPE_CONFLICT_MESSAGE = (
    "同名同内容文件已存在，且指定的 document_type 与现有记录不一致。"
)


class BidDocumentTypeConflictError(Exception):
    """同一文件的既有非空类型与本次用户选择不一致。"""


@dataclass(frozen=True, slots=True)
class UploadBidDocumentCommand:
    """统一投标输入文档上传用例的请求。"""

    file: UploadFile
    document_type: BidDocumentType


@dataclass(frozen=True, slots=True)
class UploadBidDocumentResult:
    """已持久化的文档及本次请求是否创建了新版本。"""

    document: BidDocument
    created: bool
    section_analysis: BidDocumentSectionAnalysis | None
    device_library_analysis: BidDeviceLibraryExtraction | None = None


class UploadBidDocumentHandler:
    """按用户指定类型存储招标文件或器械参数文件源文档。"""

    def __init__(
        self,
        repository: BidDocumentRepository,
        analysis_repository: BidDocumentSectionAnalysisRepository,
        object_storage: ObjectStorage,
        device_library_repository: BidDeviceLibraryRepository | None = None,
        max_upload_size_bytes: int = DEFAULT_MAX_UPLOAD_SIZE_BYTES,
        upload_chunk_size_bytes: int = DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
        now: Callable[[], datetime] | None = None,
        new_id: Callable[[], UUID] = uuid4,
    ) -> None:
        self._repository = repository
        self._analysis_repository = analysis_repository
        self._device_library_repository = device_library_repository
        self._object_storage = object_storage
        self._validator = DocumentUploadValidator(
            max_upload_size_bytes=max_upload_size_bytes,
            upload_chunk_size_bytes=upload_chunk_size_bytes,
        )
        self._now = now or (lambda: datetime.now(UTC))
        self._new_id = new_id

    async def execute(
        self,
        command: UploadBidDocumentCommand,
    ) -> UploadBidDocumentResult:
        """按规范化文件名管理版本，并校验同名同内容记录的类型。"""
        upload = await self._validator.inspect(command.file)

        # 文件名只承担版本序列与并发锁业务键，不参与 document_type 判断。
        async with self._repository.lock_document_name(upload.file_name):
            existing = await self._repository.get_by_file_name_and_hash(
                upload.file_name,
                upload.file_hash,
            )
            if existing is not None:
                # 历史空类型按本次用户选择补填；已有非空类型则必须与本次选择
                # 完全一致。冲突在任何 MinIO 或数据库写操作前终止，避免静默改类。
                if existing.document_type is None:
                    existing = await self._repository.set_document_type(
                        existing.id,
                        command.document_type,
                    )
                elif existing.document_type is not command.document_type:
                    raise BidDocumentTypeConflictError(
                        BID_DOCUMENT_TYPE_CONFLICT_MESSAGE
                    )
                section_analysis, device_library = await self._ensure_analyses(existing)
                return UploadBidDocumentResult(
                    document=existing,
                    created=False,
                    section_analysis=section_analysis,
                    device_library_analysis=device_library,
                )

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
                object_key_prefix=BID_DOCUMENT_OBJECT_KEY_PREFIX,
            )
            document = BidDocument(
                id=self._new_id(),
                file_name=upload.file_name,
                file_format=upload.file_format,
                file_hash=upload.file_hash,
                version=version,
                upload_date=self._now().astimezone(UTC),
                page_count=None,
                object_key=object_key,
                document_type=command.document_type,
            )
            persisted = await self._repository.add(document)
            section_analysis, device_library = await self._ensure_analyses(persisted)
            return UploadBidDocumentResult(
                document=persisted,
                created=True,
                section_analysis=section_analysis,
                device_library_analysis=device_library,
            )

    async def _ensure_analyses(
        self,
        document: BidDocument,
    ) -> tuple[BidDocumentSectionAnalysis | None, BidDeviceLibraryExtraction | None]:
        """按文档类型幂等创建章节任务或设备参数提取任务。"""
        if document.document_type is None:
            return None, None
        section = (
            await self._analysis_repository.create_or_get(document.id)
            if document.document_type is BidDocumentType.TENDER_DOCUMENT
            else None
        )
        device_library = (
            await self._device_library_repository.create_or_get(
                document.id,
                document.document_type,
            )
            if self._device_library_repository is not None
            else None
        )
        return section, device_library
