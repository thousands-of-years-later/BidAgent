from __future__ import annotations

from typing import BinaryIO, Protocol

import anyio
from minio.error import MinioException, S3Error
from starlette.datastructures import UploadFile
from urllib3.exceptions import HTTPError

from app.shared.constants import (
    OBJECT_KEY_HASH_PREFIX_LENGTH,
    OBJECT_KEY_PREFIX,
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


class MinioObjectStorage:
    """原始产品 PDF 的内容寻址存储实现。"""

    def __init__(self, bucket_name: str, client: MinioClient) -> None:
        self._bucket_name = bucket_name
        self._client = client

    async def put_pdf(
        self,
        stream: UploadFile | BinaryIO,
        content_length: int,
        file_hash: str,
    ) -> str:
        """将临时上传文件写入 MinIO，且不阻塞事件循环。"""
        source_stream = stream.file if isinstance(stream, UploadFile) else stream
        return await anyio.to_thread.run_sync(
            self._put_pdf_sync,
            source_stream,
            content_length,
            file_hash,
        )

    def _put_pdf_sync(
        self,
        stream: BinaryIO,
        content_length: int,
        file_hash: str,
    ) -> str:
        object_key = self._build_object_key(file_hash)
        try:
            self._ensure_bucket()
            # 基于哈希的对象键使相同字节内容的重试具备幂等性。
            self._client.put_object(
                self._bucket_name,
                object_key,
                stream,
                content_length,
                content_type=PDF_MEDIA_TYPE,
            )
        except (MinioException, HTTPError, OSError) as error:
            raise ObjectStorageUnavailableError("MinIO upload failed") from error
        return object_key

    def _ensure_bucket(self) -> None:
        if self._client.bucket_exists(self._bucket_name):
            return
        try:
            self._client.make_bucket(self._bucket_name)
        except S3Error as error:
            if error.code not in MINIO_BUCKET_ALREADY_EXISTS_ERRORS:
                raise

    @staticmethod
    def _build_object_key(file_hash: str) -> str:
        return (
            f"{OBJECT_KEY_PREFIX}/{file_hash[:OBJECT_KEY_HASH_PREFIX_LENGTH]}/"
            f"{file_hash}.pdf"
        )
