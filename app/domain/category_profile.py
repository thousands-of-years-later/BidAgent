from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from app.shared.constants import (
    DEFAULT_EMBEDDING_DIMENSION,
    DEFAULT_EMBEDDING_MODEL,
    INITIAL_EMBEDDING_GENERATION,
)


# Elasticsearch 中类别向量使用的模型契约。PostgreSQL 仅保存生成该向量时的元数据。
CATEGORY_EMBEDDING_DIMENSION = DEFAULT_EMBEDDING_DIMENSION
CATEGORY_EMBEDDING_MODEL = DEFAULT_EMBEDDING_MODEL
CATEGORY_EMBEDDING_ERROR_CODE_MAX_LENGTH = 128
CATEGORY_VECTOR_ES_DOCUMENT_PREFIX = "category-vector"
CATEGORY_TEXT_WHITESPACE_PATTERN = re.compile(r"\s+")


class CategoryStatus(StrEnum):
    """类别画像是否已完成并可用于检索的人工状态。"""

    DONE = "DONE"
    NOT_DONE = "NOT_DONE"


class CategoryEmbeddingStatus(StrEnum):
    """类别向量同步是否已结束；永久失败由错误码另行保留。"""

    DONE = "DONE"
    NOT_DONE = "NOT_DONE"


class CategorySemanticAspect(StrEnum):
    """类别与 Product 画像对齐的五类人工语义方面。"""

    功能 = "功能"
    用途 = "用途"
    适用场景 = "适用场景"
    适用对象 = "适用对象"
    核心技术 = "核心技术"


class BoundaryStatus(StrEnum):
    """类别边界是否已完成的人工状态。"""

    DONE = "DONE"
    NOT_DONE = "NOT_DONE"


class CategoryVectorType(StrEnum):
    """一个类别固定生成并写入 Elasticsearch 的六类向量。"""

    功能 = "功能"
    用途 = "用途"
    适用场景 = "适用场景"
    适用对象 = "适用对象"
    核心技术 = "核心技术"
    综合画像 = "综合画像"


REQUIRED_DONE_SEMANTIC_FEATURE_TYPES = frozenset(
    {
        CategorySemanticAspect.功能,
        CategorySemanticAspect.用途,
        CategorySemanticAspect.适用场景,
        CategorySemanticAspect.适用对象,
        CategorySemanticAspect.核心技术,
    }
)

# Product 归类只比较双方同名的五类画像；综合画像不参与计分，避免与五类事实重复。
CATEGORY_VECTOR_SCORE_WEIGHTS = {
    CategoryVectorType.功能: Decimal("0.30"),
    CategoryVectorType.用途: Decimal("0.25"),
    CategoryVectorType.适用场景: Decimal("0.15"),
    CategoryVectorType.适用对象: Decimal("0.10"),
    CategoryVectorType.核心技术: Decimal("0.20"),
}


def normalize_category_text(value: str) -> str:
    """按 NFKC 和空白折叠规范文本，保留类别名称的展示大小写。"""
    normalized = unicodedata.normalize("NFKC", value)
    return CATEGORY_TEXT_WHITESPACE_PATTERN.sub(" ", normalized).strip()


def normalize_category_term(value: str) -> str:
    """生成数组去重及特征比较使用的大小写无关文本。"""
    return normalize_category_text(value).casefold()


def normalize_category_semantic_content(value: str) -> str:
    """规范化编号语义的每一行，同时保留换行以承载多条融合事实。"""
    # NFKC 会将中文全角冒号转成半角；内容格式将其作为事实与描述的固定分隔符。
    normalized = unicodedata.normalize("NFKC", value).replace(":", "：")
    lines = tuple(
        CATEGORY_TEXT_WHITESPACE_PATTERN.sub(" ", line).strip()
        for line in normalized.splitlines()
    )
    if not lines or any(not line for line in lines):
        raise ValueError("category semantic content must not contain blank lines")
    return "\n".join(lines)


def _normalize_unique_terms(values: tuple[str, ...]) -> tuple[str, ...]:
    """规范化检索数组，并按首次出现顺序去除大小写无关的重复项。"""
    normalized_values: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = normalize_category_term(value)
        if not normalized:
            raise ValueError("category term must not be blank")
        if normalized not in seen:
            normalized_values.append(normalized)
            seen.add(normalized)
    return tuple(normalized_values)


def _normalize_unique_display_values(values: tuple[str, ...]) -> tuple[str, ...]:
    """规范化边界数组，并保留首个值的展示形式。"""
    normalized_values: list[str] = []
    seen: set[str] = set()
    for value in values:
        normalized = normalize_category_text(value)
        if not normalized:
            raise ValueError("boundary item must not be blank")
        normalized_key = normalized.casefold()
        if normalized_key not in seen:
            normalized_values.append(normalized)
            seen.add(normalized_key)
    return tuple(normalized_values)


class CategorySemantic(BaseModel):
    """类别某一语义方面的完整人工内容；每个方面只保存一条当前数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspect: CategorySemanticAspect
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def normalize_content(cls, value: str) -> str:
        return normalize_category_semantic_content(value)


class CategoryProfileData(BaseModel):
    """创建或整体覆盖一个人工类别画像所需的最新数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    parent_id: UUID | None = None
    category_level: int = Field(ge=1)
    definition: str = ""
    keywords: tuple[str, ...] = ()
    search_boost_terms: tuple[str, ...] = ()
    status: CategoryStatus = CategoryStatus.NOT_DONE
    semantics: tuple[CategorySemantic, ...] = ()

    @field_validator("name", "definition")
    @classmethod
    def normalize_profile_text(cls, value: str) -> str:
        return normalize_category_text(value)

    @field_validator("name")
    @classmethod
    def require_name(cls, value: str) -> str:
        if not value:
            raise ValueError("category name must not be blank")
        return value

    @field_validator("keywords", "search_boost_terms")
    @classmethod
    def normalize_terms(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _normalize_unique_terms(values)

    @model_validator(mode="after")
    def validate_profile_contract(self) -> Self:
        """在落库前完成层级、五类语义唯一性和完成状态完整性检查。"""
        if self.parent_id is None and self.category_level != 1:
            raise ValueError("root category level must be 1")
        if self.parent_id is not None and self.category_level == 1:
            raise ValueError("a level-1 category must not have a parent")

        aspects = tuple(semantic.aspect for semantic in self.semantics)
        if len(set(aspects)) != len(aspects):
            raise ValueError("category semantics contain duplicate aspects")

        if self.status is CategoryStatus.DONE:
            if not self.definition:
                raise ValueError("done category requires a definition")
            present_aspects = set(aspects)
            missing = REQUIRED_DONE_SEMANTIC_FEATURE_TYPES - present_aspects
            if missing:
                missing_values = ", ".join(sorted(item.value for item in missing))
                raise ValueError(
                    f"done category is missing semantic features: {missing_values}"
                )
        return self


class CategoryProfile(CategoryProfileData):
    """从数据库读取的类别当前快照；不包含任何历史版本信息。"""

    id: UUID
    embedding_status: CategoryEmbeddingStatus
    # 状态已统一为两值，永久失败原因单独保存以阻止其被工作线程无限领取。
    embedding_error_code: str | None = Field(
        default=None,
        max_length=CATEGORY_EMBEDDING_ERROR_CODE_MAX_LENGTH,
    )
    embedding_generation: int = Field(default=INITIAL_EMBEDDING_GENERATION, ge=1)
    created_at: datetime
    updated_at: datetime

    @property
    def data(self) -> CategoryProfileData:
        """剥离持久化元数据，供整体覆盖和向量源文本生成复用。"""
        return CategoryProfileData.model_validate(
            self.model_dump(
                exclude={
                    "id",
                    "embedding_status",
                    "embedding_error_code",
                    "embedding_generation",
                    "created_at",
                    "updated_at",
                }
            )
        )


def build_category_vector_es_document_id(
    category_id: UUID,
    vector_type: CategoryVectorType,
) -> str:
    """生成类别和向量类型稳定对应的 Elasticsearch 文档 ID。"""
    return f"{CATEGORY_VECTOR_ES_DOCUMENT_PREFIX}:{category_id}:{vector_type.value}"


class CategoryBoundaryData(BaseModel):
    """一对易混淆类别的最新边界说明，只保存双方各自的特征。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_a_id: UUID
    category_b_id: UUID
    category_a_features: tuple[str, ...] = ()
    category_b_features: tuple[str, ...] = ()
    status: BoundaryStatus = BoundaryStatus.NOT_DONE

    @field_validator(
        "category_a_features",
        "category_b_features",
    )
    @classmethod
    def normalize_items(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        return _normalize_unique_display_values(values)

    @model_validator(mode="after")
    def canonicalize_pair(self) -> Self:
        """固定 UUID 较小者为 A，避免同一类别对以两个方向重复存储。"""
        if self.category_a_id == self.category_b_id:
            raise ValueError("boundary categories must be distinct")
        if self.category_a_id.int < self.category_b_id.int:
            return self

        category_a_id = self.category_a_id
        category_a_features = self.category_a_features
        object.__setattr__(self, "category_a_id", self.category_b_id)
        object.__setattr__(self, "category_b_id", category_a_id)
        object.__setattr__(self, "category_a_features", self.category_b_features)
        object.__setattr__(self, "category_b_features", category_a_features)
        return self


class CategoryBoundary(CategoryBoundaryData):
    """已持久化的类别边界当前快照。"""

    id: UUID
    created_at: datetime
    updated_at: datetime


class CategoryEmbeddingMetadata(BaseModel):
    """Elasticsearch 向量的生成元数据；向量值本身绝不写入 PostgreSQL。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    vector_type: CategoryVectorType
    source_text: str = Field(min_length=1)
    model_name: str = CATEGORY_EMBEDDING_MODEL
    dimension: int = CATEGORY_EMBEDDING_DIMENSION

    @field_validator("source_text")
    @classmethod
    def require_source_text(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("embedding source text must not be blank")
        return normalized

    @model_validator(mode="after")
    def validate_embedding_metadata_contract(self) -> Self:
        if self.model_name != CATEGORY_EMBEDDING_MODEL:
            raise ValueError("unsupported category embedding model")
        if self.dimension != CATEGORY_EMBEDDING_DIMENSION:
            raise ValueError("category embedding dimension must be 1024")
        return self

    @computed_field
    @property
    def source_hash(self) -> str:
        """记录源文本 SHA-256，支持 Elasticsearch 写入与数据库元数据的一致性审计。"""
        return hashlib.sha256(self.source_text.encode("utf-8")).hexdigest()


class CategoryEmbeddingSource(BaseModel):
    """从类别特征表读取的一条当前向量原文，不包含任何生成结果。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    vector_type: CategoryVectorType
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def require_content(cls, value: str) -> str:
        """拒绝首尾空白，确保哈希和向量严格对应数据库中的原始 content。"""
        normalized = value.strip()
        if not normalized:
            raise ValueError("category embedding source content must not be blank")
        if normalized != value:
            raise ValueError(
                "category embedding source content must not contain surrounding whitespace"
            )
        return value


def validate_complete_embedding_source_set(
    sources: tuple[CategoryEmbeddingSource, ...],
) -> tuple[CategoryEmbeddingSource, ...]:
    """确保完成类别恰好携带六条特征行，并按领域枚举固定顺序返回。"""
    by_type: dict[CategoryVectorType, CategoryEmbeddingSource] = {}
    for item in sources:
        if item.vector_type in by_type:
            raise ValueError("category embedding source set contains duplicate vector types")
        by_type[item.vector_type] = item
    if set(by_type) != set(CategoryVectorType):
        raise ValueError(
            "category embedding source set must contain the complete six vector types"
        )
    return tuple(by_type[vector_type] for vector_type in CategoryVectorType)


def _semantic_content(
    profile: CategoryProfileData,
    aspect: CategorySemanticAspect,
) -> str:
    """读取某一方面唯一的完整内容，缺失或重复都不得生成类别向量。"""
    matched = tuple(
        semantic.content for semantic in profile.semantics if semantic.aspect is aspect
    )
    if len(matched) != 1:
        raise ValueError(f"category semantic aspect {aspect.value} must appear once")
    return matched[0]


def _render_section(label: str, content: str) -> str:
    """以与 Product 画像一致的标签换行格式渲染单项语义。"""
    return f"{label}：\n{content}"


def build_category_composite_profile(profile: CategoryProfileData) -> str:
    """按固定格式汇总类名、概述和五类语义，供数据库与 ES 共同复用。"""
    if not profile.definition:
        raise ValueError("category composite profile requires a definition")

    功能文本 = _render_section(
        CategorySemanticAspect.功能.value,
        _semantic_content(profile, CategorySemanticAspect.功能),
    )
    用途文本 = _render_section(
        CategorySemanticAspect.用途.value,
        _semantic_content(profile, CategorySemanticAspect.用途),
    )
    场景文本 = _render_section(
        CategorySemanticAspect.适用场景.value,
        _semantic_content(profile, CategorySemanticAspect.适用场景),
    )
    对象文本 = _render_section(
        CategorySemanticAspect.适用对象.value,
        _semantic_content(profile, CategorySemanticAspect.适用对象),
    )
    技术文本 = _render_section(
        CategorySemanticAspect.核心技术.value,
        _semantic_content(profile, CategorySemanticAspect.核心技术),
    )
    return "\n".join(
        (
            f"类名：{profile.name}",
            f"概述：{profile.definition}",
            "5类语义画像：",
            功能文本,
            用途文本,
            场景文本,
            对象文本,
            技术文本,
        )
    )


def build_category_embedding_sources(
    profile: CategoryProfileData,
) -> dict[CategoryVectorType, str]:
    """生成将被写入六条特征行的 content；该 content 也是唯一向量原文。"""
    综合画像文本 = build_category_composite_profile(profile)
    功能文本 = _semantic_content(profile, CategorySemanticAspect.功能)
    用途文本 = _semantic_content(profile, CategorySemanticAspect.用途)
    场景文本 = _semantic_content(profile, CategorySemanticAspect.适用场景)
    对象文本 = _semantic_content(profile, CategorySemanticAspect.适用对象)
    技术文本 = _semantic_content(profile, CategorySemanticAspect.核心技术)

    return {
        CategoryVectorType.功能: 功能文本,
        CategoryVectorType.用途: 用途文本,
        CategoryVectorType.适用场景: 场景文本,
        CategoryVectorType.适用对象: 对象文本,
        CategoryVectorType.核心技术: 技术文本,
        CategoryVectorType.综合画像: 综合画像文本,
    }


def validate_complete_embedding_metadata_set(
    metadata: tuple[CategoryEmbeddingMetadata, ...],
) -> tuple[CategoryEmbeddingMetadata, ...]:
    """确保一次写回恰含六类最新 Elasticsearch 向量元数据，并返回稳定顺序。"""
    by_type: dict[CategoryVectorType, CategoryEmbeddingMetadata] = {}
    for item in metadata:
        if item.vector_type in by_type:
            raise ValueError("embedding metadata set contains duplicate vector types")
        by_type[item.vector_type] = item
    if set(by_type) != set(CategoryVectorType):
        raise ValueError(
            "embedding metadata set must contain the complete six vector types"
        )
    return tuple(by_type[vector_type] for vector_type in CategoryVectorType)
