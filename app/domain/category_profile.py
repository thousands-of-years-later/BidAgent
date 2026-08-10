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
CATEGORY_VECTOR_ES_DOCUMENT_PREFIX = "category-vector"
# 语义特征的重要度仅表示人工维护的相对重要性，不能为零或负数。
MINIMUM_SEMANTIC_FEATURE_WEIGHT = Decimal("0")
MAXIMUM_SEMANTIC_FEATURE_WEIGHT = Decimal("1")
CATEGORY_TEXT_WHITESPACE_PATTERN = re.compile(r"\s+")


class CategoryStatus(StrEnum):
    """类别画像的人工维护状态。"""

    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class CategoryEmbeddingStatus(StrEnum):
    """类别在 Elasticsearch 中的六类向量元数据是否齐全且可用。"""

    DIRTY = "DIRTY"
    READY = "READY"
    FAILED = "FAILED"
    NOT_APPLICABLE = "NOT_APPLICABLE"


class CategoryFeatureType(StrEnum):
    """人工维护的五类语义特征；分类规则不再作为类别画像数据保存。"""

    PURPOSE = "PURPOSE"
    SCENARIO = "SCENARIO"
    TARGET_OBJECT = "TARGET_OBJECT"
    FUNCTION = "FUNCTION"
    TECHNOLOGY = "TECHNOLOGY"


class BoundaryStatus(StrEnum):
    """类别边界的人工维护状态。"""

    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    INACTIVE = "INACTIVE"


class CategoryVectorType(StrEnum):
    """一个类别固定生成并写入 Elasticsearch 的六类向量。"""

    IDENTITY = "IDENTITY"
    PURPOSE = "PURPOSE"
    FUNCTION = "FUNCTION"
    TECHNOLOGY = "TECHNOLOGY"
    SCENARIO = "SCENARIO"
    FULL_PROFILE = "FULL_PROFILE"


REQUIRED_ACTIVE_SEMANTIC_FEATURE_TYPES = frozenset(
    {
        CategoryFeatureType.PURPOSE,
        CategoryFeatureType.SCENARIO,
        CategoryFeatureType.FUNCTION,
        CategoryFeatureType.TECHNOLOGY,
    }
)

# IDENTITY 只用于候选召回，避免在最终加权阶段与 FULL_PROFILE 重复计分。
CATEGORY_VECTOR_SCORE_WEIGHTS = {
    CategoryVectorType.FUNCTION: Decimal("0.35"),
    CategoryVectorType.PURPOSE: Decimal("0.25"),
    CategoryVectorType.SCENARIO: Decimal("0.10"),
    CategoryVectorType.TECHNOLOGY: Decimal("0.15"),
    CategoryVectorType.FULL_PROFILE: Decimal("0.15"),
}


def normalize_category_text(value: str) -> str:
    """按 NFKC 和空白折叠规范文本，保留类别名称的展示大小写。"""
    normalized = unicodedata.normalize("NFKC", value)
    return CATEGORY_TEXT_WHITESPACE_PATTERN.sub(" ", normalized).strip()


def normalize_category_term(value: str) -> str:
    """生成数组去重及特征比较使用的大小写无关文本。"""
    return normalize_category_text(value).casefold()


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


class CategoryExample(BaseModel):
    """正例或反例中的最小人工审核信息。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    product_model: str = Field(min_length=1)
    reason: str = Field(min_length=1)

    @field_validator("product_model", "reason")
    @classmethod
    def normalize_text_fields(cls, value: str) -> str:
        normalized = normalize_category_text(value)
        if not normalized:
            raise ValueError("example text must not be blank")
        return normalized


class CategoryBorderlineExample(CategoryExample):
    """需与另一类别比较的边界示例，使用类别名称而非已删除的类别编码。"""

    candidate_category_name: str = Field(min_length=1)

    @field_validator("candidate_category_name")
    @classmethod
    def normalize_candidate_name(cls, value: str) -> str:
        normalized = normalize_category_text(value)
        if not normalized:
            raise ValueError("candidate category name must not be blank")
        return normalized


class CategoryExamples(BaseModel):
    """类别表 JSONB 字段允许的固定示例结构。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    positive: tuple[CategoryExample, ...] = ()
    negative: tuple[CategoryExample, ...] = ()
    borderline: tuple[CategoryBorderlineExample, ...] = ()


class CategoryFeature(BaseModel):
    """一条人工维护的语义特征，不承载正负向或硬排除分类规则。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature_type: CategoryFeatureType
    feature_text: str = Field(min_length=1)
    description: str | None = None
    weight: Decimal | None = Field(
        default=None,
        gt=MINIMUM_SEMANTIC_FEATURE_WEIGHT,
        le=MAXIMUM_SEMANTIC_FEATURE_WEIGHT,
    )

    @field_validator("feature_text")
    @classmethod
    def normalize_feature_text(cls, value: str) -> str:
        normalized = normalize_category_text(value)
        if not normalized:
            raise ValueError("feature text must not be blank")
        return normalized

    @field_validator("description")
    @classmethod
    def normalize_description(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = normalize_category_text(value)
        return normalized or None


class CategoryProfileData(BaseModel):
    """创建或整体覆盖一个人工类别画像所需的最新数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    parent_id: UUID | None = None
    category_level: int = Field(ge=1)
    definition: str = ""
    keywords: tuple[str, ...] = ()
    search_boost_terms: tuple[str, ...] = ()
    examples: CategoryExamples = Field(default_factory=CategoryExamples)
    status: CategoryStatus = CategoryStatus.DRAFT
    features: tuple[CategoryFeature, ...] = ()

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
        """在落库前完成层级、特征去重和启用状态的完整性检查。"""
        if self.parent_id is None and self.category_level != 1:
            raise ValueError("root category level must be 1")
        if self.parent_id is not None and self.category_level == 1:
            raise ValueError("a level-1 category must not have a parent")

        feature_keys = [
            (feature.feature_type, normalize_category_term(feature.feature_text))
            for feature in self.features
        ]
        if len(set(feature_keys)) != len(feature_keys):
            raise ValueError("category features must be unique after normalization")

        if self.status is CategoryStatus.ACTIVE:
            if not self.definition:
                raise ValueError("active category requires a definition")
            present_types = {feature.feature_type for feature in self.features}
            missing = REQUIRED_ACTIVE_SEMANTIC_FEATURE_TYPES - present_types
            if missing:
                missing_values = ", ".join(sorted(item.value for item in missing))
                raise ValueError(
                    f"active category is missing semantic features: {missing_values}"
                )
        return self


class CategoryProfile(CategoryProfileData):
    """从数据库读取的类别当前快照；不包含任何历史版本信息。"""

    id: UUID
    embedding_status: CategoryEmbeddingStatus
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
    """一对易混淆类别的最新边界说明，不再存储拆分的决策规则。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_a_id: UUID
    category_b_id: UUID
    key_difference: str = Field(min_length=1)
    shared_features: tuple[str, ...] = ()
    category_a_features: tuple[str, ...] = ()
    category_b_features: tuple[str, ...] = ()
    status: BoundaryStatus = BoundaryStatus.DRAFT

    @field_validator("key_difference")
    @classmethod
    def normalize_summary(cls, value: str) -> str:
        normalized = normalize_category_text(value)
        if not normalized:
            raise ValueError("boundary summary must not be blank")
        return normalized

    @field_validator(
        "shared_features",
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


def _semantic_feature_texts(
    profile: CategoryProfileData,
    feature_type: CategoryFeatureType,
) -> tuple[str, ...]:
    """在内存中按规范化文本稳定排序，替代已删除的 sort_order 字段。"""
    features = sorted(
        (
            feature
            for feature in profile.features
            if feature.feature_type is feature_type
        ),
        key=lambda feature: normalize_category_term(feature.feature_text),
    )
    return tuple(feature.feature_text for feature in features)


def _render_section(label: str, values: tuple[str, ...]) -> str:
    """渲染非空语义段，缺失必需段时阻止生成不完整的类别向量。"""
    if not values:
        raise ValueError(f"embedding section {label} must not be empty")
    return f"{label}：{'；'.join(values)}"


def build_category_embedding_sources(
    profile: CategoryProfileData,
) -> dict[CategoryVectorType, str]:
    """由当前人工类别数据生成六类确定性 Elasticsearch embedding 输入文本。"""
    if not profile.definition:
        raise ValueError("embedding identity requires a definition")

    identity = "\n".join(
        (
            f"类别名称：{profile.name}",
            f"类别定义：{profile.definition}",
        )
    )
    purposes = _semantic_feature_texts(profile, CategoryFeatureType.PURPOSE)
    functions = _semantic_feature_texts(profile, CategoryFeatureType.FUNCTION)
    technologies = _semantic_feature_texts(profile, CategoryFeatureType.TECHNOLOGY)
    scenarios = _semantic_feature_texts(profile, CategoryFeatureType.SCENARIO)
    targets = _semantic_feature_texts(profile, CategoryFeatureType.TARGET_OBJECT)

    purpose_text = _render_section("用途", purposes)
    function_text = _render_section("功能", functions)
    technology_text = _render_section("技术", technologies)
    scenario_text = _render_section("场景", scenarios)
    full_sections = [
        identity,
        purpose_text,
        function_text,
        technology_text,
        scenario_text,
    ]
    if targets:
        full_sections.append(_render_section("目标对象", targets))

    return {
        CategoryVectorType.IDENTITY: identity,
        CategoryVectorType.PURPOSE: purpose_text,
        CategoryVectorType.FUNCTION: function_text,
        CategoryVectorType.TECHNOLOGY: technology_text,
        CategoryVectorType.SCENARIO: scenario_text,
        CategoryVectorType.FULL_PROFILE: "\n".join(full_sections),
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
