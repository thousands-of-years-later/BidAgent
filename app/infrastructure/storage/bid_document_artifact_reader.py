from __future__ import annotations

import json
import tempfile
from typing import BinaryIO

from pydantic import ValidationError

from app.application.ports.object_storage import ObjectStorage
from app.domain.document_ir import DocumentIR
from app.shared.constants import (
    DEFAULT_BID_DEVICE_MAX_ARTIFACT_BYTES,
    DEFAULT_BID_DEVICE_SPOOLED_MEMORY_BYTES,
)


class _SizeLimitedDestination:
    """在 MinIO 流式下载阶段执行字节上限，避免超限后才校验。"""

    def __init__(self, stream: BinaryIO, max_bytes: int) -> None:
        self._stream = stream
        self._max_bytes = max_bytes
        self._written = 0

    def write(self, content: bytes) -> int:
        if self._written + len(content) > self._max_bytes:
            raise ValueError("bid device artifact exceeds configured size limit")
        written = self._stream.write(content)
        self._written += written
        return written

    def seek(self, offset: int, whence: int = 0) -> int:
        return self._stream.seek(offset, whence)


class MinioBidDocumentArtifactReader:
    """受限加载已持久化 DocumentIR 和源文档，不触发任何重新解析。"""

    def __init__(
        self,
        *,
        storage: ObjectStorage,
        spooled_memory_bytes: int = DEFAULT_BID_DEVICE_SPOOLED_MEMORY_BYTES,
        max_artifact_bytes: int = DEFAULT_BID_DEVICE_MAX_ARTIFACT_BYTES,
    ) -> None:
        if spooled_memory_bytes <= 0 or max_artifact_bytes <= 0:
            raise ValueError("artifact limits must be positive")
        self._storage = storage
        self._spooled_memory_bytes = spooled_memory_bytes
        self._max_artifact_bytes = max_artifact_bytes

    async def load_document_ir(self, object_key: str) -> DocumentIR:
        stream = await self._open(object_key)
        try:
            try:
                payload = json.load(stream)
            except (json.JSONDecodeError, UnicodeDecodeError) as error:
                raise ValueError("DocumentIR artifact must contain valid JSON") from error
            try:
                return DocumentIR.model_validate(payload)
            except ValidationError as error:
                raise ValueError("DocumentIR artifact contract is invalid") from error
        finally:
            stream.close()

    async def open_source(self, object_key: str) -> BinaryIO:
        return await self._open(object_key)

    async def _open(self, object_key: str) -> BinaryIO:
        stream = tempfile.SpooledTemporaryFile(
            max_size=self._spooled_memory_bytes,
            mode="w+b",
        )
        destination = _SizeLimitedDestination(stream, self._max_artifact_bytes)
        try:
            await self._storage.download_to(object_key, destination)  # type: ignore[arg-type]
            stream.seek(0)
            return stream
        except Exception:
            stream.close()
            raise
