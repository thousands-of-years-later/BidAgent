from __future__ import annotations

import math
import re
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from app.domain.category_profile import (
    CategoryEmbeddingSource,
    CategoryProfile,
    CategoryStatus,
    CategoryVectorType,
    validate_complete_embedding_source_set,
)
from app.domain.product import (
    Product,
    ProductSemanticText,
    ProductSourceReference,
    ProductStatus,
)
from app.domain.product_profile import ProductProfileVectorType
from app.shared.constants import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    SHA256_HEX_DIGEST_LENGTH,
)


VECTOR_DOCUMENT_ID_MAX_LENGTH = 255
VECTOR_SOURCE_HASH_PATTERN = re.compile(
    rf"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"
)


def _require_non_blank(value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError("vector document text must not be blank")
    return normalized


def _require_source_hash(value: str) -> str:
    normalized = value.strip().lower()
    if VECTOR_SOURCE_HASH_PATTERN.fullmatch(normalized) is None:
        raise ValueError("vector source hash must be a SHA-256 hexadecimal value")
    return normalized


def _require_finite_embedding(values: tuple[float, ...]) -> tuple[float, ...]:
    normalized = tuple(float(value) for value in values)
    if len(normalized) != DEFAULT_EMBEDDING_DIMENSION:
        raise ValueError(
            f"embedding dimension must be {DEFAULT_EMBEDDING_DIMENSION}"
        )
    if any(not math.isfinite(value) for value in normalized):
        raise ValueError("embedding values must be finite")
    return normalized


class CategoryVectorDocument(BaseModel):
    """类别单个语义面的 ES 文档，同时承载全文检索原文和稠密向量。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1, max_length=VECTOR_DOCUMENT_ID_MAX_LENGTH)
    category_id: UUID
    parent_id: UUID | None = None
    category_level: int = Field(ge=1)
    category_status: CategoryStatus
    category_name: str = Field(min_length=1)
    keywords: tuple[str, ...] = ()
    search_boost_terms: tuple[str, ...] = ()
    vector_type: CategoryVectorType
    source_text: str = Field(min_length=1)
    source_hash: str
    model_name: str = DEFAULT_EMBEDDING_MODEL
    dimension: int = DEFAULT_EMBEDDING_DIMENSION
    generation: int = Field(ge=1)
    embedding: tuple[float, ...]

    @field_validator("document_id", "category_name", "source_text")
    @classmethod
    def require_text(cls, value: str) -> str:
        return _require_non_blank(value)

    @field_validator("source_hash")
    @classmethod
    def require_hash(cls, value: str) -> str:
        return _require_source_hash(value)

    @field_validator("embedding")
    @classmethod
    def require_embedding(cls, values: tuple[float, ...]) -> tuple[float, ...]:
        return _require_finite_embedding(values)

    @model_validator(mode="after")
    def require_embedding_contract(self) -> Self:
        if self.model_name != DEFAULT_EMBEDDING_MODEL:
            raise ValueError("unsupported category vector model")
        if self.dimension != DEFAULT_EMBEDDING_DIMENSION:
            raise ValueError("unsupported category vector dimension")
        return self

    @computed_field
    @property
    def is_active(self) -> bool:
        return self.category_status is CategoryStatus.DONE


class ProductVectorDocument(BaseModel):
    """Product 单个语义块的 ES 文档，保留可回溯的原文和来源定位。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1, max_length=VECTOR_DOCUMENT_ID_MAX_LENGTH)
    product_id: UUID
    # 产品在完成类别关联前也必须能够建立可检索投影，因此该字段允许为空。
    category_id: UUID | None = None
    source_document_id: UUID
    product_name: str = Field(min_length=1)
    product_model: str | None = None
    product_status: ProductStatus
    sequence_no: int = Field(ge=1)
    semantic_text: str = Field(min_length=1)
    source_hash: str
    source_refs: tuple[ProductSourceReference, ...] = Field(min_length=1)
    model_name: str = DEFAULT_EMBEDDING_MODEL
    dimension: int = DEFAULT_EMBEDDING_DIMENSION
    generation: int = Field(ge=1)
    embedding: tuple[float, ...]

    @field_validator("document_id", "product_name", "semantic_text")
    @classmethod
    def require_text(cls, value: str) -> str:
        return _require_non_blank(value)

    @field_validator("product_model")
    @classmethod
    def normalize_model(cls, value: str | None) -> str | None:
        return None if value is None else _require_non_blank(value)

    @field_validator("source_hash")
    @classmethod
    def require_hash(cls, value: str) -> str:
        return _require_source_hash(value)

    @field_validator("embedding")
    @classmethod
    def require_embedding(cls, values: tuple[float, ...]) -> tuple[float, ...]:
        return _require_finite_embedding(values)

    @model_validator(mode="after")
    def require_embedding_contract(self) -> Self:
        if self.model_name != DEFAULT_EMBEDDING_MODEL:
            raise ValueError("unsupported product vector model")
        if self.dimension != DEFAULT_EMBEDDING_DIMENSION:
            raise ValueError("unsupported product vector dimension")
        return self


class ProductProfileVectorDocument(BaseModel):
    """Product 单个画像面的独立 ES 文档，不与原全文语义块混存。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1, max_length=VECTOR_DOCUMENT_ID_MAX_LENGTH)
    product_id: UUID
    category_id: UUID | None = None
    source_document_id: UUID
    product_name: str = Field(min_length=1)
    product_model: str | None = None
    product_status: ProductStatus
    vector_type: ProductProfileVectorType
    source_text: str = Field(min_length=1)
    source_hash: str
    has_content: bool
    model_name: str = DEFAULT_EMBEDDING_MODEL
    dimension: int = DEFAULT_EMBEDDING_DIMENSION
    generation: int = Field(ge=1)
    embedding: tuple[float, ...]

    @field_validator("document_id", "product_name", "source_text")
    @classmethod
    def require_text(cls, value: str) -> str:
        return _require_non_blank(value)

    @field_validator("product_model")
    @classmethod
    def normalize_model(cls, value: str | None) -> str | None:
        return None if value is None else _require_non_blank(value)

    @field_validator("source_hash")
    @classmethod
    def require_hash(cls, value: str) -> str:
        return _require_source_hash(value)

    @field_validator("embedding")
    @classmethod
    def require_embedding(cls, values: tuple[float, ...]) -> tuple[float, ...]:
        return _require_finite_embedding(values)

    @model_validator(mode="after")
    def require_embedding_contract(self) -> Self:
        if self.model_name != DEFAULT_EMBEDDING_MODEL:
            raise ValueError("unsupported product profile vector model")
        if self.dimension != DEFAULT_EMBEDDING_DIMENSION:
            raise ValueError("unsupported product profile vector dimension")
        return self

    @computed_field
    @property
    def is_active(self) -> bool:
        return self.product_status is ProductStatus.DONE


class VectorWriteResult(BaseModel):
    """ES Bulk 单条动作的外部可观察结果，不携带原文或上游响应。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1, max_length=VECTOR_DOCUMENT_ID_MAX_LENGTH)
    succeeded: bool
    retryable: bool = False
    error_code: str | None = None

    @model_validator(mode="after")
    def require_consistent_result(self) -> Self:
        if self.succeeded and (self.retryable or self.error_code is not None):
            raise ValueError("successful vector write cannot contain an error")
        if not self.succeeded and not self.error_code:
            raise ValueError("failed vector write requires an error code")
        return self


class CategoryEmbeddingWorkItem(BaseModel):
    """持有数据库租约的单个类别及其特征表向量原文。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: CategoryProfile
    sources: tuple[CategoryEmbeddingSource, ...] = ()

    @model_validator(mode="after")
    def require_complete_sources_for_done_category(self) -> Self:
        """完成类别必须携带六条来源；非完成类别只执行 ES 去激活。"""
        if self.category.status is CategoryStatus.DONE or self.sources:
            validated = validate_complete_embedding_source_set(self.sources)
            object.__setattr__(self, "sources", validated)
        return self


class ProductEmbeddingWorkItem(BaseModel):
    """持有数据库租约的单个 Product 语义块同步输入。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    product: Product
    semantic_text: ProductSemanticText

    @model_validator(mode="after")
    def require_matching_product(self) -> Self:
        if self.product.id != self.semantic_text.product_id:
            raise ValueError("embedding work item product does not match semantic text")
        return self
