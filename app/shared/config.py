from __future__ import annotations

from functools import lru_cache
from pathlib import Path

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
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
    DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
    DEFAULT_DEEPSEEK_MAX_RETRIES,
    DEFAULT_DEEPSEEK_MODEL,
    DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
    DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
    DEFAULT_MINERU_BASE_URL,
    DEFAULT_MINERU_BACKEND,
    DEFAULT_MINERU_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_MINERU_MAX_RESULT_BYTES,
    DEFAULT_MINERU_POLL_INTERVAL_SECONDS,
    DEFAULT_MINERU_READ_TIMEOUT_SECONDS,
    DEFAULT_MINERU_TASK_TIMEOUT_SECONDS,
    DEFAULT_MODEL_SCOPE_MAX_ARTIFACT_BYTES,
    DEFAULT_MODEL_SCOPE_SPOOLED_MEMORY_BYTES,
    DEFAULT_MODEL_SCOPE_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_MODEL_SCOPE_WORKER_LEASE_SECONDS,
    DEFAULT_MODEL_SCOPE_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_SCOPE_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_SCOPE_WORKER_LEASE_SECONDS,
    DEFAULT_SCOPE_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_PRODUCT_CHUNK_TOKENIZER_PATH,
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
    mineru_base_url: str = Field(
        default=DEFAULT_MINERU_BASE_URL,
        validation_alias="MINERU_BASE_URL",
    )
    mineru_backend: str = Field(
        default=DEFAULT_MINERU_BACKEND,
        validation_alias="MINERU_BACKEND",
    )
    mineru_connect_timeout_seconds: float = Field(
        default=DEFAULT_MINERU_CONNECT_TIMEOUT_SECONDS,
        validation_alias="MINERU_CONNECT_TIMEOUT_SECONDS",
        gt=0,
    )
    mineru_read_timeout_seconds: float = Field(
        default=DEFAULT_MINERU_READ_TIMEOUT_SECONDS,
        validation_alias="MINERU_READ_TIMEOUT_SECONDS",
        gt=0,
    )
    mineru_poll_interval_seconds: float = Field(
        default=DEFAULT_MINERU_POLL_INTERVAL_SECONDS,
        validation_alias="MINERU_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    mineru_task_timeout_seconds: float = Field(
        default=DEFAULT_MINERU_TASK_TIMEOUT_SECONDS,
        validation_alias="MINERU_TASK_TIMEOUT_SECONDS",
        gt=0,
    )
    mineru_max_result_bytes: int = Field(
        default=DEFAULT_MINERU_MAX_RESULT_BYTES,
        validation_alias="MINERU_MAX_RESULT_BYTES",
        gt=0,
    )
    deepseek_base_url: str = Field(
        default=DEFAULT_DEEPSEEK_BASE_URL,
        validation_alias="DEEPSEEK_BASE_URL",
    )
    deepseek_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="DEEPSEEK_API_KEY",
    )
    deepseek_model: str = Field(
        default=DEFAULT_DEEPSEEK_MODEL,
        validation_alias="DEEPSEEK_MODEL",
    )
    deepseek_timeout_seconds: float = Field(
        default=DEFAULT_DEEPSEEK_TIMEOUT_SECONDS,
        validation_alias="DEEPSEEK_TIMEOUT_SECONDS",
        gt=0,
    )
    deepseek_max_retries: int = Field(
        default=DEFAULT_DEEPSEEK_MAX_RETRIES,
        validation_alias="DEEPSEEK_MAX_RETRIES",
        ge=0,
    )
    deepseek_retry_backoff_seconds: float = Field(
        default=DEFAULT_DEEPSEEK_RETRY_BACKOFF_SECONDS,
        validation_alias="DEEPSEEK_RETRY_BACKOFF_SECONDS",
        ge=0,
    )
    deepseek_max_output_tokens: int = Field(
        default=DEFAULT_DEEPSEEK_MAX_OUTPUT_TOKENS,
        validation_alias="DEEPSEEK_MAX_OUTPUT_TOKENS",
        gt=0,
    )
    deepseek_max_input_characters: int = Field(
        default=DEFAULT_DEEPSEEK_MAX_INPUT_CHARACTERS,
        validation_alias="DEEPSEEK_MAX_INPUT_CHARACTERS",
        gt=0,
    )
    scope_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_SCOPE_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="SCOPE_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    scope_worker_lease_seconds: float = Field(
        default=DEFAULT_SCOPE_WORKER_LEASE_SECONDS,
        validation_alias="SCOPE_WORKER_LEASE_SECONDS",
        gt=0,
    )
    scope_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_SCOPE_WORKER_HEARTBEAT_SECONDS,
        validation_alias="SCOPE_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    model_scope_spooled_memory_bytes: int = Field(
        default=DEFAULT_MODEL_SCOPE_SPOOLED_MEMORY_BYTES,
        validation_alias="MODEL_SCOPE_SPOOLED_MEMORY_BYTES",
        gt=0,
    )
    model_scope_max_artifact_bytes: int = Field(
        default=DEFAULT_MODEL_SCOPE_MAX_ARTIFACT_BYTES,
        validation_alias="MODEL_SCOPE_MAX_ARTIFACT_BYTES",
        gt=0,
    )
    model_scope_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_MODEL_SCOPE_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="MODEL_SCOPE_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    model_scope_worker_lease_seconds: float = Field(
        default=DEFAULT_MODEL_SCOPE_WORKER_LEASE_SECONDS,
        validation_alias="MODEL_SCOPE_WORKER_LEASE_SECONDS",
        gt=0,
    )
    model_scope_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_MODEL_SCOPE_WORKER_HEARTBEAT_SECONDS,
        validation_alias="MODEL_SCOPE_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    product_chunk_tokenizer_path: Path = Field(
        default=Path(DEFAULT_PRODUCT_CHUNK_TOKENIZER_PATH),
        validation_alias="PRODUCT_CHUNK_TOKENIZER_PATH",
    )


@lru_cache
def get_settings() -> Settings:
    """返回进程内唯一的不可变配置实例。"""
    return Settings()
