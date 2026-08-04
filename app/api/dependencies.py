from __future__ import annotations

import urllib3
from fastapi import Depends
from minio import Minio
from sqlalchemy.ext.asyncio import AsyncSession
from urllib3.util import Retry, Timeout

from app.application.ingest_document import UploadProductDocumentHandler
from app.infrastructure.db.repositories.ori_document_repository import (
    SqlAlchemyOriDocumentRepository,
)
from app.infrastructure.db.session import get_database_session
from app.infrastructure.storage.minio_storage import MinioObjectStorage
from app.shared.config import Settings, get_settings
from app.shared.constants import (
    MINIO_RETRY_HTTP_METHODS,
    MINIO_RETRY_HTTP_STATUS_CODES,
)


def build_minio_object_storage(settings: Settings) -> MinioObjectStorage:
    """使用显式超时和有限重试创建 MinIO SDK 客户端。"""
    retry = Retry(
        total=settings.minio_max_retries,
        connect=settings.minio_max_retries,
        read=settings.minio_max_retries,
        status=settings.minio_max_retries,
        backoff_factor=settings.minio_retry_backoff_factor,
        status_forcelist=MINIO_RETRY_HTTP_STATUS_CODES,
        allowed_methods=MINIO_RETRY_HTTP_METHODS,
    )
    http_client = urllib3.PoolManager(
        timeout=Timeout(
            connect=settings.minio_connect_timeout_seconds,
            read=settings.minio_read_timeout_seconds,
        ),
        retries=retry,
    )
    client = Minio(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key.get_secret_value(),
        secret_key=settings.minio_secret_key.get_secret_value(),
        secure=settings.minio_secure,
        http_client=http_client,
    )
    return MinioObjectStorage(bucket_name=settings.minio_bucket_name, client=client)


def get_upload_product_document_handler(
    session: AsyncSession = Depends(get_database_session),
    settings: Settings = Depends(get_settings),
) -> UploadProductDocumentHandler:
    """使用请求范围的基础设施组件组装上传用例。"""
    return UploadProductDocumentHandler(
        repository=SqlAlchemyOriDocumentRepository(session),
        object_storage=build_minio_object_storage(settings),
        max_upload_size_bytes=settings.product_document_max_upload_size_bytes,
        upload_chunk_size_bytes=settings.product_document_upload_chunk_size_bytes,
    )
