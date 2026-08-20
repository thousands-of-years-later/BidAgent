from __future__ import annotations

import io
import json
from typing import BinaryIO, Iterable, Protocol

import anyio
from minio.error import MinioException, S3Error
from starlette.datastructures import UploadFile
from urllib3.exceptions import HTTPError

from app.domain.ori_document import DocumentFormat
from app.shared.constants import (
    DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES,
    DOCX_FILE_EXTENSION,
    DOCX_MEDIA_TYPE,
    OBJECT_KEY_HASH_PREFIX_LENGTH,
    OBJECT_KEY_PREFIX,
    PDF_FILE_EXTENSION,
    PDF_MEDIA_TYPE,
)
from app.shared.exceptions import ObjectStorageUnavailableError


MINIO_BUCKET_ALREADY_EXISTS_ERRORS = frozenset(
    {"BucketAlreadyExists", "BucketAlreadyOwnedByYou"}
)


class MinioClient(Protocol):
    """此适配器使用的 MinIO 客户端能力子集。"""

    def bucket_exists(self, bucket_name: str) -> bool: ...

    def make_bucket(self, bucket_name: str) -> None: ...

    def put_object(
        self,
        bucket_name: str,
        object_key: str,
        stream: BinaryIO,
        content_length: int,
        content_type: str,
    ) -> object: ...

    def get_object(self, bucket_name: str, object_key: str) -> "MinioResponse": ...


class MinioResponse(Protocol):
    """MinIO 下载响应在本适配器中使用的最小能力。"""

    def stream(self, amt: int) -> Iterable[bytes]: ...

    def close(self) -> None: ...

    def release_conn(self) -> None: ...


class MinioObjectStorage:
    """原始产品文档的内容寻址存储实现。"""

    def __init__(self, bucket_name: str, client: MinioClient) -> None:
        self._bucket_name = bucket_name
        self._client = client

    async def download_to(self, object_key: str, destination: BinaryIO) -> None:
        """在线程池中流式读取对象，避免阻塞 FastAPI 事件循环。"""
        await anyio.to_thread.run_sync(self._download_to_sync, object_key, destination)

    async def put_json(self, object_key: str, payload: object) -> str:
        """使用无多余空白的 UTF-8 JSON 保存解析产物。"""
        content = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return await anyio.to_thread.run_sync(
            self._put_bytes_sync,
            object_key,
            content,
            "application/json",
        )

    async def put_document(
        self,
        stream: UploadFile | BinaryIO,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
        object_key_prefix: str = OBJECT_KEY_PREFIX,
    ) -> str:
        """将临时上传文档写入 MinIO，且不阻塞事件循环。"""
        source_stream = stream.file if isinstance(stream, UploadFile) else stream
        return await anyio.to_thread.run_sync(
            self._put_document_sync,
            source_stream,
            content_length,
            file_hash,
            file_format,
            object_key_prefix,
        )

    def _put_document_sync(
        self,
        stream: BinaryIO,
        content_length: int,
        file_hash: str,
        file_format: DocumentFormat,
        object_key_prefix: str,
    ) -> str:
        file_extension, media_type = self._storage_attributes(file_format)
        object_key = self._build_object_key(
            file_hash,
            file_extension,
            object_key_prefix,
        )
        try:
            self._ensure_bucket()
            # 基于哈希的对象键使相同字节内容的重试具备幂等性。
            self._client.put_object(
                self._bucket_name,
                object_key,
                stream,
                content_length,
                content_type=media_type,
            )
        except (MinioException, HTTPError, OSError) as error:
            raise ObjectStorageUnavailableError("MinIO upload failed") from error
        return object_key

    def _put_bytes_sync(
        self,
        object_key: str,
        content: bytes,
        content_type: str,
    ) -> str:
        try:
            self._ensure_bucket()
            self._client.put_object(
                self._bucket_name,
                object_key,
                io.BytesIO(content),
                len(content),
                content_type=content_type,
            )
        except (MinioException, HTTPError, OSError) as error:
            raise ObjectStorageUnavailableError("MinIO artifact upload failed") from error
        return object_key

    def _download_to_sync(self, object_key: str, destination: BinaryIO) -> None:
        response: MinioResponse | None = None
        try:
            response = self._client.get_object(self._bucket_name, object_key)
            for chunk in response.stream(amt=DEFAULT_DOWNLOAD_CHUNK_SIZE_BYTES):
                destination.write(chunk)
            destination.seek(0)
        except (MinioException, HTTPError, OSError, KeyError) as error:
            raise ObjectStorageUnavailableError("MinIO object download failed") from error
        finally:
            if response is not None:
                response.close()
                response.release_conn()

    def _ensure_bucket(self) -> None:
        if self._client.bucket_exists(self._bucket_name):
            return
        try:
            self._client.make_bucket(self._bucket_name)
        except S3Error as error:
            if error.code not in MINIO_BUCKET_ALREADY_EXISTS_ERRORS:
                raise

    @staticmethod
    def _storage_attributes(file_format: DocumentFormat) -> tuple[str, str]:
        if file_format is DocumentFormat.PDF:
            return PDF_FILE_EXTENSION, PDF_MEDIA_TYPE
        if file_format is DocumentFormat.DOCX:
            return DOCX_FILE_EXTENSION, DOCX_MEDIA_TYPE
        raise ValueError(f"Unsupported document format: {file_format}")

    @staticmethod
    def _build_object_key(
        file_hash: str,
        file_extension: str,
        object_key_prefix: str = OBJECT_KEY_PREFIX,
    ) -> str:
        return (
            f"{object_key_prefix}/{file_hash[:OBJECT_KEY_HASH_PREFIX_LENGTH]}/"
            f"{file_hash}{file_extension}"
        )
