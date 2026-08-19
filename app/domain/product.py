from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    computed_field,
    field_validator,
    model_validator,
)

from app.domain.category_profile import (
    CATEGORY_EMBEDDING_DIMENSION,
    CATEGORY_EMBEDDING_MODEL,
)
from app.shared.constants import (
    INITIAL_EMBEDDING_GENERATION,
    OBJECT_KEY_MAX_LENGTH,
    SHA256_HEX_DIGEST_LENGTH,
)


PRODUCT_NAME_MAX_LENGTH = 255
PRODUCT_MODEL_MAX_LENGTH = 255
PRODUCT_SOURCE_OBJECT_KEY_MAX_LENGTH = OBJECT_KEY_MAX_LENGTH
PRODUCT_SPEC_NAME_MAX_LENGTH = 255
PRODUCT_ERROR_CODE_MAX_LENGTH = 128
PRODUCT_ES_DOCUMENT_ID_MAX_LENGTH = 255
PRODUCT_EMBEDDING_MODEL_MAX_LENGTH = 128
PRODUCT_SEMANTIC_ES_DOCUMENT_PREFIX = "product-semantic"
PRODUCT_TEXT_WHITESPACE_PATTERN = re.compile(r"\s+")
SHA256_HEX_PATTERN = re.compile(
    rf"^[0-9a-f]{{{SHA256_HEX_DIGEST_LENGTH}}}$"
)


class ProductStatus(StrEnum):
    """具体文档版本下产品记录是否完成的人工业务状态。"""

    DONE = "DONE"
    NOT_DONE = "NOT_DONE"


class ProductEmbeddingStatus(StrEnum):
    """产品及单个语义块的向量同步是否完成；失败由错误码保留。"""

    DONE = "DONE"
    NOT_DONE = "NOT_DONE"


class ProductFactStatus(StrEnum):
    """结构化参数是否具有确定证据，冲突值不得被静默覆盖。"""

    CONFIRMED = "CONFIRMED"
    CONFLICT = "CONFLICT"
    UNKNOWN = "UNKNOWN"


def normalize_product_text(value: str) -> str:
    """对产品名称、型号和参数名执行 NFKC 与连续空白折叠。"""
    normalized = unicodedata.normalize("NFKC", value)
    return PRODUCT_TEXT_WHITESPACE_PATTERN.sub(" ", normalized).strip()


def calculate_source_hash(value: str) -> str:
    """计算已确定输入文本的 UTF-8 SHA-256，用于 ES 写回一致性校验。"""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def build_product_semantic_es_document_id(product_id: UUID, sequence_no: int) -> str:
    """按产品和产品内连续块序号生成可幂等覆盖的 Elasticsearch 文档 ID。"""
    return f"{PRODUCT_SEMANTIC_ES_DOCUMENT_PREFIX}:{product_id}:{sequence_no}"


def _require_sha256(value: str) -> str:
    """统一校验数据库和领域对象使用的小写 SHA-256 十六进制文本。"""
    normalized = value.strip().lower()
    if SHA256_HEX_PATTERN.fullmatch(normalized) is None:
        raise ValueError("source hash must be a 64-character SHA-256 hexadecimal value")
    return normalized


class ProductSourceReference(BaseModel):
    """语义文本或 KV 参数指向 MinIO 派生产物中的确定性来源位置。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    block_id: str = Field(min_length=1)
    source_pointer: str = Field(min_length=1)
    physical_page_number: int | None = Field(default=None, ge=1)
    table_row: int | None = Field(default=None, ge=0)
    table_column: int | None = Field(default=None, ge=0)

    @field_validator("block_id", "source_pointer")
    @classmethod
    def require_reference_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("source reference text must not be blank")
        return normalized


def _validate_distinct_source_references(
    references: tuple[ProductSourceReference, ...],
) -> tuple[ProductSourceReference, ...]:
    """拒绝完全重复的来源位置，同时允许同一块引用不同表格单元格。"""
    keys = tuple(
        (
            item.block_id,
            item.source_pointer,
            item.table_row,
            item.table_column,
        )
        for item in references
    )
    if len(set(keys)) != len(keys):
        raise ValueError("source references must be distinct")
    return references


class ProductData(BaseModel):
    """从一个不可变原始文档版本创建具体产品所需的当前数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: UUID
    name: str = Field(min_length=1, max_length=PRODUCT_NAME_MAX_LENGTH)
    model: str | None = Field(default=None, max_length=PRODUCT_MODEL_MAX_LENGTH)
    source_object_key: str = Field(
        min_length=1,
        max_length=PRODUCT_SOURCE_OBJECT_KEY_MAX_LENGTH,
    )
    source_hash: str
    status: ProductStatus = ProductStatus.NOT_DONE

    @field_validator("name")
    @classmethod
    def require_product_name(cls, value: str) -> str:
        normalized = normalize_product_text(value)
        if not normalized:
            raise ValueError("product name must not be blank")
        return normalized

    @field_validator("model")
    @classmethod
    def normalize_optional_model(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = normalize_product_text(value)
        if not normalized:
            raise ValueError("product model must be null or non-blank")
        return normalized

    @field_validator("source_object_key")
    @classmethod
    def require_source_object_key(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("source object key must not be blank")
        return normalized

    @field_validator("source_hash")
    @classmethod
    def validate_source_hash(cls, value: str) -> str:
        return _require_sha256(value)

class Product(ProductData):
    """从 PostgreSQL 读取的产品当前快照。"""

    id: UUID
    # 当前产品创建流程不执行分类，因此两个字段均为空；成对校验为未来恢复关联预留边界。
    category_id: UUID | None = None
    category_level: int | None = Field(default=None, ge=1)
    embedding_status: ProductEmbeddingStatus
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def require_complete_category_assignment(self) -> Self:
        """禁止只保存类别 ID 或只保存层级，避免形成无法验证的半关联快照。"""
        if (self.category_id is None) != (self.category_level is None):
            raise ValueError("product category id and level must both be null or non-null")
        return self


class ProductSemanticTextData(BaseModel):
    """一个待向量化语义块；批量保存时序号在产品内从一开始连续排列。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sequence_no: int = Field(ge=1)
    semantic_text: str = Field(min_length=1)
    source_refs: tuple[ProductSourceReference, ...] = Field(min_length=1)
    embedding_model: str = CATEGORY_EMBEDDING_MODEL
    embedding_dimension: int = CATEGORY_EMBEDDING_DIMENSION

    @field_validator("semantic_text")
    @classmethod
    def require_semantic_text(cls, value: str) -> str:
        # 保留正文内部换行和表格渲染格式，只清理首尾空白。
        normalized = value.strip()
        if not normalized:
            raise ValueError("semantic text must not be blank")
        return normalized

    @field_validator("source_refs")
    @classmethod
    def validate_source_references(
        cls,
        references: tuple[ProductSourceReference, ...],
    ) -> tuple[ProductSourceReference, ...]:
        return _validate_distinct_source_references(references)

    @model_validator(mode="after")
    def validate_embedding_contract(self) -> Self:
        if self.embedding_model != CATEGORY_EMBEDDING_MODEL:
            raise ValueError("unsupported product embedding model")
        if self.embedding_dimension != CATEGORY_EMBEDDING_DIMENSION:
            raise ValueError(
                f"product embedding dimension must be {CATEGORY_EMBEDDING_DIMENSION}"
            )
        return self

    @computed_field
    @property
    def source_hash(self) -> str:
        """返回实际写入 Elasticsearch 的语义文本摘要。"""
        return calculate_source_hash(self.semantic_text)


class ProductSemanticText(ProductSemanticTextData):
    """已持久化的单个产品语义块及其 Elasticsearch 同步状态。"""

    id: UUID
    product_id: UUID
    es_document_id: str = Field(
        min_length=1,
        max_length=PRODUCT_ES_DOCUMENT_ID_MAX_LENGTH,
    )
    embedding_status: ProductEmbeddingStatus
    embedding_generation: int = Field(default=INITIAL_EMBEDDING_GENERATION, ge=1)
    error_code: str | None = Field(default=None, max_length=PRODUCT_ERROR_CODE_MAX_LENGTH)
    embedded_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class ProductSpecificationData(BaseModel):
    """产品的一个 KV 结构参数；同名冲突值分别保存并携带各自证据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    spec_name: str = Field(min_length=1, max_length=PRODUCT_SPEC_NAME_MAX_LENGTH)
    value_text: str | None = None
    value_json: JsonValue | None = None
    fact_status: ProductFactStatus = ProductFactStatus.CONFIRMED
    source_refs: tuple[ProductSourceReference, ...] = Field(min_length=1)

    @field_validator("spec_name")
    @classmethod
    def require_specification_name(cls, value: str) -> str:
        normalized = normalize_product_text(value)
        if not normalized:
            raise ValueError("specification name must not be blank")
        return normalized

    @field_validator("value_text")
    @classmethod
    def normalize_optional_value_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        return normalized or None

    @field_validator("source_refs")
    @classmethod
    def validate_source_references(
        cls,
        references: tuple[ProductSourceReference, ...],
    ) -> tuple[ProductSourceReference, ...]:
        return _validate_distinct_source_references(references)

    @model_validator(mode="after")
    def require_a_value(self) -> Self:
        if self.value_text is None and self.value_json is None:
            raise ValueError("specification requires value_text or value_json")
        return self


class ProductSpecification(ProductSpecificationData):
    """已持久化的产品 KV 参数。"""

    id: UUID
    product_id: UUID
    created_at: datetime
    updated_at: datetime


class ProductKnowledgeData(BaseModel):
    """一次为一个产品原子保存的有序语义块和确定性结构化参数。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    product_id: UUID
    semantic_texts: tuple[ProductSemanticTextData, ...] = Field(min_length=1)
    specifications: tuple[ProductSpecificationData, ...] = ()

    @model_validator(mode="after")
    def order_and_validate_product_local_sequences(self) -> Self:
        """序号是产品内最终分块顺序，必须从一开始连续且不得重复。"""
        ordered = tuple(sorted(self.semantic_texts, key=lambda item: item.sequence_no))
        expected = tuple(range(1, len(ordered) + 1))
        actual = tuple(item.sequence_no for item in ordered)
        if actual != expected:
            raise ValueError(
                "product semantic text sequences must be contiguous and start at one"
            )
        object.__setattr__(self, "semantic_texts", ordered)
        return self
