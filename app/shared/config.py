from __future__ import annotations

from functools import lru_cache
from decimal import Decimal
from pathlib import Path

from pydantic import AliasChoices, Field, HttpUrl, SecretStr, model_validator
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
    DEFAULT_EMBEDDING_BATCH_SIZE,
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MAX_RETRIES,
    DEFAULT_EMBEDDING_MODEL,
    DEFAULT_EMBEDDING_RETRY_BACKOFF_SECONDS,
    DEFAULT_EMBEDDING_TIMEOUT_SECONDS,
    DEFAULT_ELASTICSEARCH_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_ELASTICSEARCH_MAX_RETRIES,
    DEFAULT_ELASTICSEARCH_READ_TIMEOUT_SECONDS,
    DEFAULT_ELASTICSEARCH_RETRY_BACKOFF_SECONDS,
    DEFAULT_ELASTICSEARCH_URL,
    DEFAULT_EMBEDDING_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_EMBEDDING_WORKER_LEASE_SECONDS,
    DEFAULT_EMBEDDING_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_PRODUCT_PROFILE_RERANK_MIN_SCORE,
    DEFAULT_PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY,
    DEFAULT_PRODUCT_PROFILE_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_PRODUCT_PROFILE_WORKER_LEASE_SECONDS,
    DEFAULT_PRODUCT_PROFILE_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_PRODUCT_CATEGORY_FUNCTION_WEIGHT,
    DEFAULT_PRODUCT_CATEGORY_PURPOSE_WEIGHT,
    DEFAULT_PRODUCT_CATEGORY_SCENARIO_WEIGHT,
    DEFAULT_PRODUCT_CATEGORY_AUDIENCE_WEIGHT,
    DEFAULT_PRODUCT_CATEGORY_TECHNOLOGY_WEIGHT,
    DEFAULT_PRODUCT_CATEGORY_SCORE_THRESHOLD,
    DEFAULT_PRODUCT_CATEGORY_AMBIGUITY_MARGIN,
    DEFAULT_PRODUCT_CATEGORY_RAG_RETRIEVAL_TOP_K,
    DEFAULT_PRODUCT_CATEGORY_RAG_RERANK_TOP_N,
    DEFAULT_PRODUCT_CATEGORY_RAG_VECTOR_MIN_SIMILARITY,
    DEFAULT_PRODUCT_CATEGORY_RAG_RERANK_MIN_SCORE,
    DEFAULT_PRODUCT_CATEGORY_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_PRODUCT_CATEGORY_WORKER_LEASE_SECONDS,
    DEFAULT_PRODUCT_CATEGORY_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_BID_DEVICE_CATEGORY_AUDIENCE_WEIGHT,
    DEFAULT_BID_DEVICE_CATEGORY_AMBIGUITY_MARGIN,
    DEFAULT_BID_DEVICE_CATEGORY_FUNCTION_WEIGHT,
    DEFAULT_BID_DEVICE_CATEGORY_MAX_OUTPUT_TOKENS,
    DEFAULT_BID_DEVICE_CATEGORY_PURPOSE_WEIGHT,
    DEFAULT_BID_DEVICE_CATEGORY_SCENARIO_WEIGHT,
    DEFAULT_BID_DEVICE_CATEGORY_SCORE_THRESHOLD,
    DEFAULT_BID_DEVICE_CATEGORY_TECHNOLOGY_WEIGHT,
    DEFAULT_BID_DEVICE_CATEGORY_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_BID_DEVICE_CATEGORY_WORKER_LEASE_SECONDS,
    DEFAULT_BID_DEVICE_CATEGORY_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_PRODUCT_COMPLIANCE_AGENT_MAX_SEARCHES,
    DEFAULT_PRODUCT_COMPLIANCE_AGENT_MAX_STEPS,
    DEFAULT_PRODUCT_COMPLIANCE_MAX_OUTPUT_TOKENS,
    DEFAULT_PRODUCT_COMPLIANCE_RETRIEVAL_TOP_K,
    DEFAULT_PRODUCT_COMPLIANCE_VECTOR_MIN_SIMILARITY,
    DEFAULT_PRODUCT_COMPLIANCE_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_PRODUCT_COMPLIANCE_WORKER_LEASE_SECONDS,
    DEFAULT_PRODUCT_COMPLIANCE_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_MCP_UNITS_MAX_RETRIES,
    DEFAULT_MCP_UNITS_RETRY_BACKOFF_SECONDS,
    DEFAULT_MCP_UNITS_TIMEOUT_SECONDS,
    MAX_PRODUCT_COMPLIANCE_AGENT_SEARCHES,
    DEFAULT_RERANK_MAX_RETRIES,
    DEFAULT_RERANK_RETRY_BACKOFF_SECONDS,
    DEFAULT_RERANK_TIMEOUT_SECONDS,
    DEFAULT_MINERU_BASE_URL,
    DEFAULT_MINERU_CONNECT_TIMEOUT_SECONDS,
    DEFAULT_MINERU_ENABLE_FORMULA,
    DEFAULT_MINERU_ENABLE_TABLE,
    DEFAULT_MINERU_IS_OCR,
    DEFAULT_MINERU_LANGUAGE,
    DEFAULT_MINERU_MAX_RETRIES,
    DEFAULT_MINERU_MAX_RESULT_BYTES,
    DEFAULT_MINERU_MODEL_VERSION,
    DEFAULT_MINERU_POLL_INTERVAL_SECONDS,
    DEFAULT_MINERU_READ_TIMEOUT_SECONDS,
    DEFAULT_MINERU_RETRY_BACKOFF_SECONDS,
    DEFAULT_MINERU_TASK_TIMEOUT_SECONDS,
    DEFAULT_MINERU_UPLOAD_TIMEOUT_SECONDS,
    DEFAULT_MODEL_SCOPE_MAX_ARTIFACT_BYTES,
    DEFAULT_MODEL_SCOPE_SPOOLED_MEMORY_BYTES,
    DEFAULT_MODEL_SCOPE_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_MODEL_SCOPE_WORKER_LEASE_SECONDS,
    DEFAULT_MODEL_SCOPE_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_SCOPE_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_SCOPE_WORKER_LEASE_SECONDS,
    DEFAULT_SCOPE_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_BID_SECTION_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_BID_SECTION_WORKER_LEASE_SECONDS,
    DEFAULT_BID_SECTION_WORKER_POLL_INTERVAL_SECONDS,
    DEFAULT_BID_DEVICE_API_PAGE_SIZE,
    DEFAULT_BID_DEVICE_MAX_ARTIFACT_BYTES,
    DEFAULT_BID_DEVICE_MAX_OUTPUT_TOKENS,
    DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
    DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
    DEFAULT_BID_DEVICE_SPOOLED_MEMORY_BYTES,
    DEFAULT_BID_DEVICE_WORKER_HEARTBEAT_SECONDS,
    DEFAULT_BID_DEVICE_WORKER_LEASE_SECONDS,
    DEFAULT_BID_DEVICE_WORKER_POLL_INTERVAL_SECONDS,
    MAX_BID_DEVICE_API_PAGE_SIZE,
    DEFAULT_VISION_MAX_IMAGE_BYTES,
    DEFAULT_VISION_MAX_IMAGES_PER_REQUEST,
    DEFAULT_VISION_MAX_OUTPUT_TOKENS,
    DEFAULT_VISION_MAX_RETRIES,
    DEFAULT_VISION_RENDER_DPI,
    DEFAULT_VISION_RETRY_BACKOFF_SECONDS,
    DEFAULT_VISION_TIMEOUT_SECONDS,
    DEFAULT_DOCX_TABLE_CONVERTER_EXECUTABLE,
    DEFAULT_DOCX_TABLE_CONVERSION_TIMEOUT_SECONDS,
    DEFAULT_DOCX_TABLE_PDF_MAX_BYTES,
    DEFAULT_PRODUCT_CHUNK_TOKENIZER_PATH,
    MAX_EMBEDDING_BATCH_SIZE,
    SUPPORTED_EMBEDDING_DIMENSIONS,
    SUPPORTED_MINERU_MODEL_VERSIONS,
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
    bid_document_max_upload_size_bytes: int = Field(
        default=DEFAULT_MAX_UPLOAD_SIZE_BYTES,
        validation_alias="BID_DOCUMENT_MAX_UPLOAD_SIZE_BYTES",
        gt=0,
    )
    bid_document_upload_chunk_size_bytes: int = Field(
        default=DEFAULT_UPLOAD_CHUNK_SIZE_BYTES,
        validation_alias="BID_DOCUMENT_UPLOAD_CHUNK_SIZE_BYTES",
        gt=0,
    )
    mineru_base_url: str = Field(
        default=DEFAULT_MINERU_BASE_URL,
        validation_alias="MINERU_BASE_URL",
    )
    mineru_api_token: SecretStr | None = Field(
        default=None,
        validation_alias="MINERU_API_TOKEN",
    )
    mineru_model_version: str = Field(
        default=DEFAULT_MINERU_MODEL_VERSION,
        validation_alias="MINERU_MODEL_VERSION",
    )
    mineru_language: str = Field(
        default=DEFAULT_MINERU_LANGUAGE,
        validation_alias="MINERU_LANGUAGE",
        min_length=1,
    )
    mineru_is_ocr: bool = Field(
        default=DEFAULT_MINERU_IS_OCR,
        validation_alias="MINERU_IS_OCR",
    )
    mineru_enable_formula: bool = Field(
        default=DEFAULT_MINERU_ENABLE_FORMULA,
        validation_alias="MINERU_ENABLE_FORMULA",
    )
    mineru_enable_table: bool = Field(
        default=DEFAULT_MINERU_ENABLE_TABLE,
        validation_alias="MINERU_ENABLE_TABLE",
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
    mineru_upload_timeout_seconds: float = Field(
        default=DEFAULT_MINERU_UPLOAD_TIMEOUT_SECONDS,
        validation_alias="MINERU_UPLOAD_TIMEOUT_SECONDS",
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
    mineru_max_retries: int = Field(
        default=DEFAULT_MINERU_MAX_RETRIES,
        validation_alias="MINERU_MAX_RETRIES",
        ge=0,
    )
    mineru_retry_backoff_seconds: float = Field(
        default=DEFAULT_MINERU_RETRY_BACKOFF_SECONDS,
        validation_alias="MINERU_RETRY_BACKOFF_SECONDS",
        ge=0,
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
    embedding_base_url: HttpUrl | None = Field(
        default=None,
        validation_alias="EMBEDDING_BASE_URL",
    )
    embedding_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="EMBEDDING_API_KEY",
    )
    embedding_model: str = Field(
        default=DEFAULT_EMBEDDING_MODEL,
        validation_alias="EMBEDDING_MODEL",
        min_length=1,
    )
    embedding_dimension: int = Field(
        default=DEFAULT_EMBEDDING_DIMENSION,
        validation_alias="EMBEDDING_DIMENSION",
    )
    embedding_batch_size: int = Field(
        default=DEFAULT_EMBEDDING_BATCH_SIZE,
        validation_alias="EMBEDDING_BATCH_SIZE",
        ge=1,
        le=MAX_EMBEDDING_BATCH_SIZE,
    )
    embedding_timeout_seconds: float = Field(
        default=DEFAULT_EMBEDDING_TIMEOUT_SECONDS,
        validation_alias="EMBEDDING_TIMEOUT_SECONDS",
        gt=0,
    )
    embedding_max_retries: int = Field(
        default=DEFAULT_EMBEDDING_MAX_RETRIES,
        validation_alias="EMBEDDING_MAX_RETRIES",
        ge=0,
    )
    embedding_retry_backoff_seconds: float = Field(
        default=DEFAULT_EMBEDDING_RETRY_BACKOFF_SECONDS,
        validation_alias="EMBEDDING_RETRY_BACKOFF_SECONDS",
        ge=0,
    )
    elasticsearch_url: HttpUrl = Field(
        default=DEFAULT_ELASTICSEARCH_URL,
        validation_alias="ELASTICSEARCH_URL",
    )
    elasticsearch_connect_timeout_seconds: float = Field(
        default=DEFAULT_ELASTICSEARCH_CONNECT_TIMEOUT_SECONDS,
        validation_alias="ELASTICSEARCH_CONNECT_TIMEOUT_SECONDS",
        gt=0,
    )
    elasticsearch_read_timeout_seconds: float = Field(
        default=DEFAULT_ELASTICSEARCH_READ_TIMEOUT_SECONDS,
        validation_alias="ELASTICSEARCH_READ_TIMEOUT_SECONDS",
        gt=0,
    )
    elasticsearch_max_retries: int = Field(
        default=DEFAULT_ELASTICSEARCH_MAX_RETRIES,
        validation_alias="ELASTICSEARCH_MAX_RETRIES",
        ge=0,
    )
    elasticsearch_retry_backoff_seconds: float = Field(
        default=DEFAULT_ELASTICSEARCH_RETRY_BACKOFF_SECONDS,
        validation_alias="ELASTICSEARCH_RETRY_BACKOFF_SECONDS",
        ge=0,
    )
    embedding_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_EMBEDDING_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="EMBEDDING_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    embedding_worker_lease_seconds: float = Field(
        default=DEFAULT_EMBEDDING_WORKER_LEASE_SECONDS,
        validation_alias="EMBEDDING_WORKER_LEASE_SECONDS",
        gt=0,
    )
    embedding_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_EMBEDDING_WORKER_HEARTBEAT_SECONDS,
        validation_alias="EMBEDDING_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    rerank_base_url: HttpUrl | None = Field(
        default=None,
        validation_alias="RERANK_BASE_URL",
    )
    rerank_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="RERANK_API_KEY",
    )
    rerank_model: str | None = Field(
        default=None,
        validation_alias="RERANK_MODEL",
    )
    rerank_timeout_seconds: float = Field(
        default=DEFAULT_RERANK_TIMEOUT_SECONDS,
        validation_alias="RERANK_TIMEOUT_SECONDS",
        gt=0,
    )
    rerank_max_retries: int = Field(
        default=DEFAULT_RERANK_MAX_RETRIES,
        validation_alias="RERANK_MAX_RETRIES",
        ge=0,
    )
    rerank_retry_backoff_seconds: float = Field(
        default=DEFAULT_RERANK_RETRY_BACKOFF_SECONDS,
        validation_alias="RERANK_RETRY_BACKOFF_SECONDS",
        ge=0,
    )
    product_profile_vector_min_similarity: float = Field(
        default=DEFAULT_PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY,
        validation_alias="PRODUCT_PROFILE_VECTOR_MIN_SIMILARITY",
        ge=-1,
        le=1,
    )
    product_profile_rerank_min_score: float = Field(
        default=DEFAULT_PRODUCT_PROFILE_RERANK_MIN_SCORE,
        validation_alias="PRODUCT_PROFILE_RERANK_MIN_SCORE",
        ge=0,
        le=1,
    )
    product_profile_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_PRODUCT_PROFILE_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="PRODUCT_PROFILE_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    product_profile_worker_lease_seconds: float = Field(
        default=DEFAULT_PRODUCT_PROFILE_WORKER_LEASE_SECONDS,
        validation_alias="PRODUCT_PROFILE_WORKER_LEASE_SECONDS",
        gt=0,
    )
    product_profile_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_PRODUCT_PROFILE_WORKER_HEARTBEAT_SECONDS,
        validation_alias="PRODUCT_PROFILE_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    product_category_function_weight: Decimal = Field(default=DEFAULT_PRODUCT_CATEGORY_FUNCTION_WEIGHT, validation_alias="PRODUCT_CATEGORY_FUNCTION_WEIGHT", gt=0, le=1)
    product_category_purpose_weight: Decimal = Field(default=DEFAULT_PRODUCT_CATEGORY_PURPOSE_WEIGHT, validation_alias="PRODUCT_CATEGORY_PURPOSE_WEIGHT", gt=0, le=1)
    product_category_scenario_weight: Decimal = Field(default=DEFAULT_PRODUCT_CATEGORY_SCENARIO_WEIGHT, validation_alias="PRODUCT_CATEGORY_SCENARIO_WEIGHT", gt=0, le=1)
    product_category_audience_weight: Decimal = Field(default=DEFAULT_PRODUCT_CATEGORY_AUDIENCE_WEIGHT, validation_alias="PRODUCT_CATEGORY_AUDIENCE_WEIGHT", gt=0, le=1)
    product_category_technology_weight: Decimal = Field(default=DEFAULT_PRODUCT_CATEGORY_TECHNOLOGY_WEIGHT, validation_alias="PRODUCT_CATEGORY_TECHNOLOGY_WEIGHT", gt=0, le=1)
    product_category_score_threshold: Decimal = Field(default=DEFAULT_PRODUCT_CATEGORY_SCORE_THRESHOLD, validation_alias="PRODUCT_CATEGORY_SCORE_THRESHOLD", ge=-1, le=1)
    product_category_ambiguity_margin: Decimal = Field(default=DEFAULT_PRODUCT_CATEGORY_AMBIGUITY_MARGIN, validation_alias="PRODUCT_CATEGORY_AMBIGUITY_MARGIN", ge=0, le=2)
    product_category_rag_retrieval_top_k: int = Field(default=DEFAULT_PRODUCT_CATEGORY_RAG_RETRIEVAL_TOP_K, validation_alias="PRODUCT_CATEGORY_RAG_RETRIEVAL_TOP_K", gt=0)
    product_category_rag_rerank_top_n: int = Field(default=DEFAULT_PRODUCT_CATEGORY_RAG_RERANK_TOP_N, validation_alias="PRODUCT_CATEGORY_RAG_RERANK_TOP_N", gt=0)
    product_category_rag_vector_min_similarity: float = Field(default=DEFAULT_PRODUCT_CATEGORY_RAG_VECTOR_MIN_SIMILARITY, validation_alias="PRODUCT_CATEGORY_RAG_VECTOR_MIN_SIMILARITY", ge=-1, le=1)
    product_category_rag_rerank_min_score: float = Field(default=DEFAULT_PRODUCT_CATEGORY_RAG_RERANK_MIN_SCORE, validation_alias="PRODUCT_CATEGORY_RAG_RERANK_MIN_SCORE", ge=0, le=1)
    product_category_worker_poll_interval_seconds: float = Field(default=DEFAULT_PRODUCT_CATEGORY_WORKER_POLL_INTERVAL_SECONDS, validation_alias="PRODUCT_CATEGORY_WORKER_POLL_INTERVAL_SECONDS", ge=0)
    product_category_worker_lease_seconds: float = Field(default=DEFAULT_PRODUCT_CATEGORY_WORKER_LEASE_SECONDS, validation_alias="PRODUCT_CATEGORY_WORKER_LEASE_SECONDS", gt=0)
    product_category_worker_heartbeat_seconds: float = Field(default=DEFAULT_PRODUCT_CATEGORY_WORKER_HEARTBEAT_SECONDS, validation_alias="PRODUCT_CATEGORY_WORKER_HEARTBEAT_SECONDS", gt=0)
    bid_device_category_function_weight: Decimal = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_FUNCTION_WEIGHT,
        validation_alias="BID_DEVICE_CATEGORY_FUNCTION_WEIGHT",
        gt=0,
        le=1,
    )
    bid_device_category_purpose_weight: Decimal = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_PURPOSE_WEIGHT,
        validation_alias="BID_DEVICE_CATEGORY_PURPOSE_WEIGHT",
        gt=0,
        le=1,
    )
    bid_device_category_scenario_weight: Decimal = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_SCENARIO_WEIGHT,
        validation_alias="BID_DEVICE_CATEGORY_SCENARIO_WEIGHT",
        gt=0,
        le=1,
    )
    bid_device_category_audience_weight: Decimal = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_AUDIENCE_WEIGHT,
        validation_alias="BID_DEVICE_CATEGORY_AUDIENCE_WEIGHT",
        gt=0,
        le=1,
    )
    bid_device_category_technology_weight: Decimal = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_TECHNOLOGY_WEIGHT,
        validation_alias="BID_DEVICE_CATEGORY_TECHNOLOGY_WEIGHT",
        gt=0,
        le=1,
    )
    bid_device_category_score_threshold: Decimal = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_SCORE_THRESHOLD,
        validation_alias="BID_DEVICE_CATEGORY_SCORE_THRESHOLD",
        ge=-1,
        le=1,
    )
    bid_device_category_ambiguity_margin: Decimal = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_AMBIGUITY_MARGIN,
        validation_alias="BID_DEVICE_CATEGORY_AMBIGUITY_MARGIN",
        ge=0,
        le=2,
    )
    bid_device_category_max_output_tokens: int = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_MAX_OUTPUT_TOKENS,
        validation_alias="BID_DEVICE_CATEGORY_MAX_OUTPUT_TOKENS",
        gt=0,
    )
    bid_device_category_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="BID_DEVICE_CATEGORY_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    bid_device_category_worker_lease_seconds: float = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_WORKER_LEASE_SECONDS,
        validation_alias="BID_DEVICE_CATEGORY_WORKER_LEASE_SECONDS",
        gt=0,
    )
    bid_device_category_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_BID_DEVICE_CATEGORY_WORKER_HEARTBEAT_SECONDS,
        validation_alias="BID_DEVICE_CATEGORY_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    product_compliance_agent_max_steps: int = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_AGENT_MAX_STEPS,
        validation_alias="PRODUCT_COMPLIANCE_AGENT_MAX_STEPS",
        gt=0,
    )
    product_compliance_agent_max_searches: int = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_AGENT_MAX_SEARCHES,
        validation_alias="PRODUCT_COMPLIANCE_AGENT_MAX_SEARCHES",
        ge=0,
        le=MAX_PRODUCT_COMPLIANCE_AGENT_SEARCHES,
    )
    product_compliance_max_output_tokens: int = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_MAX_OUTPUT_TOKENS,
        validation_alias="PRODUCT_COMPLIANCE_MAX_OUTPUT_TOKENS",
        gt=0,
    )
    product_compliance_retrieval_top_k: int = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_RETRIEVAL_TOP_K,
        validation_alias="PRODUCT_COMPLIANCE_RETRIEVAL_TOP_K",
        gt=0,
    )
    product_compliance_vector_min_similarity: float = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_VECTOR_MIN_SIMILARITY,
        validation_alias="PRODUCT_COMPLIANCE_VECTOR_MIN_SIMILARITY",
        ge=-1,
        le=1,
    )
    product_compliance_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="PRODUCT_COMPLIANCE_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    product_compliance_worker_lease_seconds: float = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_WORKER_LEASE_SECONDS,
        validation_alias="PRODUCT_COMPLIANCE_WORKER_LEASE_SECONDS",
        gt=0,
    )
    product_compliance_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_PRODUCT_COMPLIANCE_WORKER_HEARTBEAT_SECONDS,
        validation_alias="PRODUCT_COMPLIANCE_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    mcp_units_url: HttpUrl | None = Field(
        default=None,
        validation_alias="MCP_UNITS_URL",
    )
    mcp_units_token: SecretStr | None = Field(
        default=None,
        validation_alias="MCP_UNITS_TOKEN",
    )
    mcp_units_timeout_seconds: float = Field(
        default=DEFAULT_MCP_UNITS_TIMEOUT_SECONDS,
        validation_alias="MCP_UNITS_TIMEOUT_SECONDS",
        gt=0,
    )
    mcp_units_max_retries: int = Field(
        default=DEFAULT_MCP_UNITS_MAX_RETRIES,
        validation_alias="MCP_UNITS_MAX_RETRIES",
        ge=0,
    )
    mcp_units_retry_backoff_seconds: float = Field(
        default=DEFAULT_MCP_UNITS_RETRY_BACKOFF_SECONDS,
        validation_alias="MCP_UNITS_RETRY_BACKOFF_SECONDS",
        ge=0,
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
    bid_section_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_BID_SECTION_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="BID_SECTION_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    bid_section_worker_lease_seconds: float = Field(
        default=DEFAULT_BID_SECTION_WORKER_LEASE_SECONDS,
        validation_alias="BID_SECTION_WORKER_LEASE_SECONDS",
        gt=0,
    )
    bid_section_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_BID_SECTION_WORKER_HEARTBEAT_SECONDS,
        validation_alias="BID_SECTION_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    bid_device_worker_poll_interval_seconds: float = Field(
        default=DEFAULT_BID_DEVICE_WORKER_POLL_INTERVAL_SECONDS,
        validation_alias="BID_DEVICE_WORKER_POLL_INTERVAL_SECONDS",
        ge=0,
    )
    bid_device_worker_lease_seconds: float = Field(
        default=DEFAULT_BID_DEVICE_WORKER_LEASE_SECONDS,
        validation_alias="BID_DEVICE_WORKER_LEASE_SECONDS",
        gt=0,
    )
    bid_device_worker_heartbeat_seconds: float = Field(
        default=DEFAULT_BID_DEVICE_WORKER_HEARTBEAT_SECONDS,
        validation_alias="BID_DEVICE_WORKER_HEARTBEAT_SECONDS",
        gt=0,
    )
    bid_device_spooled_memory_bytes: int = Field(
        default=DEFAULT_BID_DEVICE_SPOOLED_MEMORY_BYTES,
        validation_alias="BID_DEVICE_SPOOLED_MEMORY_BYTES",
        gt=0,
    )
    bid_device_max_artifact_bytes: int = Field(
        default=DEFAULT_BID_DEVICE_MAX_ARTIFACT_BYTES,
        validation_alias="BID_DEVICE_MAX_ARTIFACT_BYTES",
        gt=0,
    )
    bid_device_prompt_batch_characters: int = Field(
        default=DEFAULT_BID_DEVICE_PROMPT_BATCH_CHARACTERS,
        validation_alias="BID_DEVICE_PROMPT_BATCH_CHARACTERS",
        gt=0,
    )
    bid_device_fact_batch_max_fields: int = Field(
        default=DEFAULT_BID_DEVICE_FACT_BATCH_MAX_FIELDS,
        validation_alias="BID_DEVICE_FACT_BATCH_MAX_FIELDS",
        gt=0,
    )
    bid_device_max_output_tokens: int = Field(
        default=DEFAULT_BID_DEVICE_MAX_OUTPUT_TOKENS,
        validation_alias="BID_DEVICE_MAX_OUTPUT_TOKENS",
        gt=0,
    )
    bid_device_api_page_size: int = Field(
        default=DEFAULT_BID_DEVICE_API_PAGE_SIZE,
        validation_alias="BID_DEVICE_API_PAGE_SIZE",
        gt=0,
        le=MAX_BID_DEVICE_API_PAGE_SIZE,
    )
    bid_device_api_max_page_size: int = Field(
        default=MAX_BID_DEVICE_API_PAGE_SIZE,
        validation_alias="BID_DEVICE_API_MAX_PAGE_SIZE",
        gt=0,
        le=MAX_BID_DEVICE_API_PAGE_SIZE,
    )
    vision_base_url: str | None = Field(
        default=None,
        validation_alias="VISION_BASE_URL",
    )
    vision_api_key: SecretStr | None = Field(
        default=None,
        validation_alias="VISION_API_KEY",
    )
    vision_model: str | None = Field(
        default=None,
        validation_alias="VISION_MODEL",
    )
    vision_timeout_seconds: float = Field(
        default=DEFAULT_VISION_TIMEOUT_SECONDS,
        validation_alias="VISION_TIMEOUT_SECONDS",
        gt=0,
    )
    vision_max_retries: int = Field(
        default=DEFAULT_VISION_MAX_RETRIES,
        validation_alias="VISION_MAX_RETRIES",
        ge=0,
    )
    vision_retry_backoff_seconds: float = Field(
        default=DEFAULT_VISION_RETRY_BACKOFF_SECONDS,
        validation_alias="VISION_RETRY_BACKOFF_SECONDS",
        ge=0,
    )
    vision_max_output_tokens: int = Field(
        default=DEFAULT_VISION_MAX_OUTPUT_TOKENS,
        validation_alias="VISION_MAX_OUTPUT_TOKENS",
        gt=0,
    )
    vision_max_images_per_request: int = Field(
        default=DEFAULT_VISION_MAX_IMAGES_PER_REQUEST,
        validation_alias="VISION_MAX_IMAGES_PER_REQUEST",
        gt=0,
    )
    vision_max_image_bytes: int = Field(
        default=DEFAULT_VISION_MAX_IMAGE_BYTES,
        validation_alias="VISION_MAX_IMAGE_BYTES",
        gt=0,
    )
    vision_render_dpi: int = Field(
        default=DEFAULT_VISION_RENDER_DPI,
        validation_alias="VISION_RENDER_DPI",
        gt=0,
    )
    docx_table_converter_executable: str = Field(
        default=DEFAULT_DOCX_TABLE_CONVERTER_EXECUTABLE,
        validation_alias="DOCX_TABLE_CONVERTER_EXECUTABLE",
        min_length=1,
    )
    docx_table_conversion_timeout_seconds: float = Field(
        default=DEFAULT_DOCX_TABLE_CONVERSION_TIMEOUT_SECONDS,
        validation_alias="DOCX_TABLE_CONVERSION_TIMEOUT_SECONDS",
        gt=0,
    )
    docx_table_pdf_max_bytes: int = Field(
        default=DEFAULT_DOCX_TABLE_PDF_MAX_BYTES,
        validation_alias="DOCX_TABLE_PDF_MAX_BYTES",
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

    @model_validator(mode="after")
    def validate_embedding_configuration(self) -> Settings:
        """统一校验 MinerU、Embedding、Rerank 与各 Worker 的跨字段约束。"""
        if self.mineru_model_version not in SUPPORTED_MINERU_MODEL_VERSIONS:
            raise ValueError("MINERU_MODEL_VERSION is not supported")
        if not self.mineru_language.strip():
            raise ValueError("MINERU_LANGUAGE must not be blank")
        if (self.embedding_base_url is None) != (self.embedding_api_key is None):
            raise ValueError(
                "EMBEDDING_BASE_URL and EMBEDDING_API_KEY must be configured together"
            )
        if self.embedding_dimension not in SUPPORTED_EMBEDDING_DIMENSIONS:
            raise ValueError(
                "EMBEDDING_DIMENSION is not supported by text-embedding-v4"
            )
        if self.embedding_model != DEFAULT_EMBEDDING_MODEL:
            raise ValueError(
                f"EMBEDDING_MODEL must be {DEFAULT_EMBEDDING_MODEL}"
            )
        if self.embedding_worker_heartbeat_seconds >= self.embedding_worker_lease_seconds:
            raise ValueError(
                "EMBEDDING_WORKER_HEARTBEAT_SECONDS must be less than lease seconds"
            )
        rerank_values = (
            self.rerank_base_url,
            self.rerank_api_key,
            self.rerank_model,
        )
        if any(value is not None for value in rerank_values) and not all(
            value is not None for value in rerank_values
        ):
            raise ValueError(
                "RERANK_BASE_URL, RERANK_API_KEY and RERANK_MODEL must be configured together"
            )
        if self.rerank_model is not None and not self.rerank_model.strip():
            raise ValueError("RERANK_MODEL must not be blank")
        if (
            self.product_profile_worker_heartbeat_seconds
            >= self.product_profile_worker_lease_seconds
        ):
            raise ValueError(
                "PRODUCT_PROFILE_WORKER_HEARTBEAT_SECONDS must be less than lease seconds"
            )
        category_weights = (
            self.product_category_function_weight,
            self.product_category_purpose_weight,
            self.product_category_scenario_weight,
            self.product_category_audience_weight,
            self.product_category_technology_weight,
        )
        if sum(category_weights, Decimal("0")) != Decimal("1"):
            raise ValueError("PRODUCT_CATEGORY_*_WEIGHT values must sum to one")
        if self.product_category_rag_rerank_top_n > self.product_category_rag_retrieval_top_k:
            raise ValueError("PRODUCT_CATEGORY_RAG_RERANK_TOP_N must not exceed retrieval top-k")
        if self.product_category_worker_heartbeat_seconds >= self.product_category_worker_lease_seconds:
            raise ValueError("PRODUCT_CATEGORY_WORKER_HEARTBEAT_SECONDS must be less than lease seconds")
        bid_device_category_weights = (
            self.bid_device_category_function_weight,
            self.bid_device_category_purpose_weight,
            self.bid_device_category_scenario_weight,
            self.bid_device_category_audience_weight,
            self.bid_device_category_technology_weight,
        )
        if sum(bid_device_category_weights, Decimal("0")) != Decimal("1"):
            raise ValueError("BID_DEVICE_CATEGORY_*_WEIGHT values must sum to one")
        if (
            self.bid_device_category_worker_heartbeat_seconds
            >= self.bid_device_category_worker_lease_seconds
        ):
            raise ValueError(
                "BID_DEVICE_CATEGORY_WORKER_HEARTBEAT_SECONDS must be less than lease seconds"
            )
        if (
            self.product_compliance_worker_heartbeat_seconds
            >= self.product_compliance_worker_lease_seconds
        ):
            raise ValueError(
                "PRODUCT_COMPLIANCE_WORKER_HEARTBEAT_SECONDS must be less than lease seconds"
            )
        if self.mcp_units_url is None and self.mcp_units_token is not None:
            raise ValueError("MCP_UNITS_TOKEN requires MCP_UNITS_URL")
        if (
            self.mcp_units_token is not None
            and not self.mcp_units_token.get_secret_value().strip()
        ):
            raise ValueError("MCP_UNITS_TOKEN must not be blank")
        if self.bid_section_worker_heartbeat_seconds >= self.bid_section_worker_lease_seconds:
            raise ValueError(
                "BID_SECTION_WORKER_HEARTBEAT_SECONDS must be less than lease seconds"
            )
        if self.bid_device_worker_heartbeat_seconds >= self.bid_device_worker_lease_seconds:
            raise ValueError(
                "BID_DEVICE_WORKER_HEARTBEAT_SECONDS must be less than lease seconds"
            )
        if self.bid_device_api_page_size > self.bid_device_api_max_page_size:
            raise ValueError(
                "BID_DEVICE_API_PAGE_SIZE must not exceed maximum page size"
            )
        vision_values = (
            self.vision_base_url,
            self.vision_api_key,
            self.vision_model,
        )
        if any(value is not None for value in vision_values) and not all(
            value is not None for value in vision_values
        ):
            raise ValueError(
                "VISION_BASE_URL, VISION_API_KEY and VISION_MODEL must be configured together"
            )
        if self.vision_base_url is not None and not self.vision_base_url.strip():
            raise ValueError("VISION_BASE_URL must not be blank")
        if self.vision_model is not None and not self.vision_model.strip():
            raise ValueError("VISION_MODEL must not be blank")
        if (
            self.vision_api_key is not None
            and not self.vision_api_key.get_secret_value().strip()
        ):
            raise ValueError("VISION_API_KEY must not be blank")
        return self


@lru_cache
def get_settings() -> Settings:
    """返回进程内唯一的不可变配置实例。"""
    return Settings()
