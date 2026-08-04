from __future__ import annotations

from functools import lru_cache

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.shared.constants import (
    DEFAULT_MAX_UPLOAD_SIZE_BYTES,
    DEFAULT_MINIO_BUCKET_NAME,
    DEFAULT_MINIO_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_MINIO_MAX_RETRIES,
    DEFAULT_MINIO_READ_TIMEOUT_SECONDS,
    DEFAULT_MINIO_RETRY_BACKOFF_FACTOR,
    DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
)


class Settings(BaseSettings):
    """从本地环境文件加载的运行时配置。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = Field(validation_alias="DATABASE_URL")
    minio_endpoint: str = Field(validation_alias="MINIO_ENDPOINT")
    minio_access_key: SecretStr = Field(
        validation_alias=AliasChoices("MINIO_ACCESS_KEY", "MINIO_ROOT_USER")
    )
    minio_secret_key: SecretStr = Field(
        validation_alias=AliasChoices("MINIO_SECRET_KEY", "MINIO_ROOT_PASSWORD")
    )
    minio_secure: bool = Field(default=False, validation_alias="MINIO_SECURE")
    minio_bucket_name: str = Field(
        default=DEFAULT_MINIO_BUCKET_NAME,
        validation_alias="MINIO_BUCKET_NAME",
    )
    minio_connect_timeout_seconds: float = Field(
        default=DEFAULT_MINIO_CONNECT_TIMEOUT_SECONDS,
        validation_alias="MINIO_CONNECT_TIMEOUT_SECONDS",
    )
    minio_read_timeout_seconds: float = Field(
        default=DEFAULT_MINIO_READ_TIMEOUT_SECONDS,
        validation_alias="MINIO_READ_TIMEOUT_SECONDS",
    )
    minio_max_retries: int = Field(
        default=DEFAULT_MINIO_MAX_RETRIES,
        validation_alias="MINIO_MAX_RETRIES",
        ge=0,
    )
    minio_retry_backoff_factor: float = Field(
        default=DEFAULT_MINIO_RETRY_BACKOFF_FACTOR,
        validation_alias="MINIO_RETRY_BACKOFF_FACTOR",
        ge=0,
    )
    product_document_max_upload_size_bytes: int = Field(
        default=DEFAULT_MAX_UPLOAD_SIZE_BYTES,
        validation_alias="PRODUCT_DOCUMENT_MAX_UPLOAD_SIZE_BYTES",
        gt=0,
    )
    product_document_upload_chunk_size_bytes: int = Field(
        default=DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
        validation_alias="PRODUCT_DOCUMENT_UPLOAD_CHUNK_SIZE_BYTES",
        gt=0,
    )


@lru_cache
def get_settings() -> Settings:
    """返回进程内唯一的不可变配置实例。"""
    return Settings()
