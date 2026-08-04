from __future__ import annotations

import urllib3
from minio import Minio
from urllib3.util import Retry, Timeout

from app.infrastructure.storage.minio_storage import MinioObjectStorage
from app.shared.config import Settings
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
