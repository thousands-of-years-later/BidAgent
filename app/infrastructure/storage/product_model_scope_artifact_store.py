from __future__ import annotations

import hashlib
import json
import tempfile
from typing import BinaryIO
from uuid import UUID

from pydantic import ValidationError

from app.application.ports.object_storage import ObjectStorage
from app.application.ports.product_model_scope_artifact_store import (
    LoadedScopedDocument,
)
from app.domain.document_ir import DocumentIR
from app.domain.product_model_scope import ScopedDocumentIR
from app.shared.constants import (
    DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES,
    DEFAULT_MODEL_SCOPE_MAX_ARTIFACT_BYTES,
    DEFAULT_MODEL_SCOPE_SPOOLED_MEMORY_BYTES,
    MODEL_SCOPE_ARTIFACT_PREFIX,
    MODEL_SCOPE_ARTIFACT_VERSION,
)


MODEL_SCOPE_RESULT_FILE_NAME = (
    f"document_ir-model-scope-v{MODEL_SCOPE_ARTIFACT_VERSION}.json"
)


class SizeLimitedBinaryDestination:
    """在对象存储下载过程中执行字节上限校验，避免先写入超大临时文件。"""

    def __init__(self, stream: BinaryIO, max_bytes: int) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._written_bytes = 0

    def write(self, content: bytes) -> int:
        next_size = self._written_bytes + len(content)
        if next_size > self._max_bytes:
            raise ValueError("model scope artifact exceeds configured size limit")
        written = self._stream.write(content)
        self._written_bytes += written
        return written

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._stream.seek(offset, whence)


class MinioProductModelScopeArtifactStore:
    """通过通用对象存储端口读写原始和逐块型号范围 JSON。"""

    def __init__(
        self,
        *,
        storage: ObjectStorage,
        spooled_memory_bytes: int = DEFAULT_MODEL_SCOPE_SPOOLED_MEMORY_BYTES,
        max_artifact_bytes: int = DEFAULT_MODEL_SCOPE_MAX_ARTIFACT_BYTES,
    ) -> None:
        if spooled_memory_bytes <= 0 or max_artifact_bytes <= 0:
            raise ValueError("artifact stream limits must be positive")
        self._storage = storage
        self._spooled_memory_bytes = spooled_memory_bytes
        self._max_artifact_bytes = max_artifact_bytes

    async def load_document_ir(self, object_key: str) -> DocumentIR:
        stream = await self.open_result(object_key)
        try:
            try:
                payload = json.load(stream)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise ValueError("DocumentIR artifact must contain valid JSON") from error
            return DocumentIR.model_validate(payload)
        except ValidationError as error:
            raise ValueError("DocumentIR artifact contract is invalid") from error
        finally:
            stream.close()

    async def load_scoped_document(
        self,
        object_key: str,
    ) -> LoadedScopedDocument:
        """受限下载型号范围 JSON，并返回实际 MinIO 对象字节摘要。"""
        stream = await self.open_result(object_key)
        try:
            source_hash = self._calculate_stream_hash(stream)
            stream.seek(0)
            try:
                payload = json.load(stream)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise ValueError(
                    "ScopedDocumentIR artifact must contain valid JSON"
                ) from error
            try:
                document = ScopedDocumentIR.model_validate(payload)
            except ValidationError as error:
                raise ValueError("ScopedDocumentIR artifact contract is invalid") from error
            return LoadedScopedDocument(document=document, source_hash=source_hash)
        finally:
            stream.close()

    async def save_scoped_document(
        self,
        *,
        document_id: UUID,
        attempt_number: int,
        document: ScopedDocumentIR,
    ) -> str:
        if attempt_number < 1:
            raise ValueError("model scope artifact attempt must be positive")
        object_key = (
            f"{MODEL_SCOPE_ARTIFACT_PREFIX}/{document_id}/"
            f"model-scope-{MODEL_SCOPE_ARTIFACT_VERSION}/"
            f"attempt-{attempt_number}/{MODEL_SCOPE_RESULT_FILE_NAME}"
        )
        return await self._storage.put_json(
            object_key,
            document.model_dump(mode="json"),
        )

    async def open_result(self, object_key: str) -> BinaryIO:
        stream = tempfile.SpooledTemporaryFile(
            max_size=self._spooled_memory_bytes,
            mode="w+b",
        )
        destination = SizeLimitedBinaryDestination(
            stream,
            self._max_artifact_bytes,
        )
        try:
            await self._storage.download_to(object_key, destination)  # type: ignore[arg-type]
            stream.seek(0)
            return stream
        except Exception:
            stream.close()
            raise

    @staticmethod
    def _calculate_stream_hash(stream: BinaryIO) -> str:
        digest = hashlib.sha256()
        stream.seek(0)
        while content := stream.read(DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES):
            digest.update(content)
        return digest.hexdigest()
