from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Mapping, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import hashlib
import json

from app.domain.category_profile import CategoryBoundary, CategoryVectorType
from app.domain.product import ProductSemanticText
from app.domain.product_profile import (
    ProductProfile,
    ProductProfileAspect,
    ProductProfileEmbeddingMetadata,
)


CATEGORY_SCORE_DECIMAL_PLACES = Decimal("0.000001")
EXPECTED_CLASSIFICATION_CATEGORY_COUNT = 7
CLASSIFICATION_CATEGORY_NAMES = (
    "心电采集终端",
    "动态监测设备与系统",
    "AI智能心电分析",
    "心电信息化网络平台",
    "急救与临床中心解决方案",
    "远程医疗服务体系",
    "心电数据服务与运营平台",
)

# 这组默认值是首版经业务确认的分类权重。运行时配置可以覆盖，但必须保持
# 五个方面完整、每项为正且总和严格等于 1，防止配置遗漏后静默改变分数含义。
DEFAULT_CATEGORY_SCORE_WEIGHTS: dict[ProductProfileAspect, Decimal] = {
    ProductProfileAspect.功能: Decimal("0.30"),
    ProductProfileAspect.用途: Decimal("0.25"),
    ProductProfileAspect.适用场景: Decimal("0.15"),
    ProductProfileAspect.适用对象: Decimal("0.10"),
    ProductProfileAspect.核心技术: Decimal("0.20"),
}


class ProductCategoryClassificationStatus(StrEnum):
    """一个 Product 当前分类任务的可观察状态。"""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class ProductCategoryProjectionStatus(StrEnum):
    """Product 两个 ES 投影中的冗余类别字段是否已与 PG 对齐。"""

    DONE = "DONE"
    NOT_DONE = "NOT_DONE"


class ProductCategoryDecision(StrEnum):
    """机器或人工对 Product 类别归属作出的结论。"""

    CATEGORY = "CATEGORY"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class ProductCategoryDecisionSource(StrEnum):
    """最终类别结论来自哪条确定性决策路径。"""

    KNN_TOP1 = "KNN_TOP1"
    BOUNDARY_LLM = "BOUNDARY_LLM"
    HUMAN_REVIEW = "HUMAN_REVIEW"


class ProductCategoryFailureStage(StrEnum):
    """技术失败阶段；语义证据不足不能写入这些值。"""

    PROFILE_VECTOR_LOAD = "PROFILE_VECTOR_LOAD"
    CATEGORY_RETRIEVAL = "CATEGORY_RETRIEVAL"
    RAG_RETRIEVAL = "RAG_RETRIEVAL"
    RERANK = "RERANK"
    LLM = "LLM"
    PROJECTION = "PROJECTION"


class ProductCategoryHumanReviewReason(StrEnum):
    """机器无法形成类别结论时交给人工的受限原因。"""

    INCOMPLETE_PRODUCT_PROFILE = "INCOMPLETE_PRODUCT_PROFILE"
    LOW_SCORE = "LOW_SCORE"
    MISSING_BOUNDARY = "MISSING_BOUNDARY"
    INSUFFICIENT_RAG_EVIDENCE = "INSUFFICIENT_RAG_EVIDENCE"
    LLM_UNKNOWN = "LLM_UNKNOWN"


class CategoryScoringRoute(StrEnum):
    """仅由五画像分数决定的下一步路由。"""

    HUMAN_REVIEW_LOW_SCORE = "HUMAN_REVIEW_LOW_SCORE"
    DIRECT_TOP1 = "DIRECT_TOP1"
    BOUNDARY_DISAMBIGUATION = "BOUNDARY_DISAMBIGUATION"


def _as_finite_decimal(value: Decimal | float | str) -> Decimal:
    """统一把外部浮点分数转成有限 Decimal，避免二进制浮点边界漂移。"""
    try:
        converted = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError("category score must be a finite decimal") from error
    if not converted.is_finite():
        raise ValueError("category score must be a finite decimal")
    return converted


def _quantize_score(value: Decimal) -> Decimal:
    return value.quantize(CATEGORY_SCORE_DECIMAL_PLACES)


class CategoryAspectSimilarity(BaseModel):
    """ES 返回的一个类别在一个同名画像方面上的原始 cosine。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str = Field(min_length=1)
    aspect: ProductProfileAspect
    cosine_similarity: Decimal = Field(ge=Decimal("-1"), le=Decimal("1"))

    @field_validator("category_name")
    @classmethod
    def require_category_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("category name must not be blank")
        return normalized

    @field_validator("cosine_similarity", mode="before")
    @classmethod
    def normalize_similarity(cls, value: object) -> Decimal:
        return _as_finite_decimal(value)  # type: ignore[arg-type]


class WeightedCategoryAspectScore(BaseModel):
    """一个类别单项画像的权重、相似度和分数贡献。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspect: ProductProfileAspect
    cosine_similarity: Decimal
    weight: Decimal
    contribution: Decimal


class CategoryScore(BaseModel):
    """一个类别五个方面的完整明细及最终加权分。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str
    aspect_scores: tuple[WeightedCategoryAspectScore, ...] = Field(min_length=5)
    total_score: Decimal


class CategoryScoringDecision(BaseModel):
    """评分阶段的 Top1/Top2 及下一步路由。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: CategoryScoringRoute
    top1: CategoryScore
    top2: CategoryScore
    score_gap: Decimal = Field(ge=0)


class ProductCategoryRagEvidence(BaseModel):
    """进入易混 LLM 白名单的一条 Product 原文证据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    document_id: str = Field(min_length=1)
    sequence_no: int = Field(ge=1)
    source_hash: str = Field(min_length=64, max_length=64)
    bm25_score: Decimal | None = None
    vector_similarity: Decimal | None = Field(default=None, ge=-1, le=1)
    rerank_score: Decimal = Field(ge=0, le=1)


class ClassificationCategoryVectorReference(BaseModel):
    """一个 Category 同名画像向量的 PostgreSQL 当前元数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str = Field(min_length=1)
    category_level: int = Field(ge=1)
    aspect: ProductProfileAspect
    document_id: str = Field(min_length=1)
    source_hash: str = Field(min_length=64, max_length=64)
    generation: int = Field(ge=1)
    model_name: str = Field(min_length=1)
    dimension: int = Field(gt=0)


class ProductCategoryClassificationAnalysis(BaseModel):
    """分类任务当前快照；机器运行和人工结论另有追加式历史。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    product_id: UUID
    status: ProductCategoryClassificationStatus
    machine_decision: ProductCategoryDecision = ProductCategoryDecision.UNKNOWN
    machine_category_id: UUID | None = None
    final_decision: ProductCategoryDecision = ProductCategoryDecision.UNKNOWN
    final_category_id: UUID | None = None
    decision_source: ProductCategoryDecisionSource | None = None
    review_reason: ProductCategoryHumanReviewReason | None = None
    failure_stage: ProductCategoryFailureStage | None = None
    error_code: str | None = None
    version: int = Field(ge=1)
    run_count: int = Field(ge=0)
    attempt_count: int = Field(ge=0)
    projection_status: ProductCategoryProjectionStatus
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_assignments(self) -> Self:
        if (self.machine_decision is ProductCategoryDecision.CATEGORY) != (
            self.machine_category_id is not None
        ):
            raise ValueError("machine category assignment is inconsistent")
        if (self.final_decision is ProductCategoryDecision.CATEGORY) != (
            self.final_category_id is not None
        ):
            raise ValueError("final category assignment is inconsistent")
        return self


class ProductCategoryClassificationWorkItem(BaseModel):
    """持有租约的分类任务及其不可变数据库与向量元数据快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    analysis: ProductCategoryClassificationAnalysis
    product_profile: ProductProfile
    semantic_texts: tuple[ProductSemanticText, ...]
    product_profile_embeddings: tuple[ProductProfileEmbeddingMetadata, ...]
    category_vectors: tuple[ClassificationCategoryVectorReference, ...]
    boundaries: tuple[CategoryBoundary, ...]
    product_profile_fingerprint: str = Field(min_length=64, max_length=64)
    taxonomy_fingerprint: str = Field(min_length=64, max_length=64)
    claimed_at: datetime


class ProductCategoryProjectionWorkItem(BaseModel):
    """把 PostgreSQL 权威类别投影到 ES 时使用的条件更新快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    analysis_id: UUID
    analysis_version: int = Field(ge=1)
    product_id: UUID
    category_id: UUID | None = None
    semantic_texts: tuple[ProductSemanticText, ...]
    product_profile_embeddings: tuple[ProductProfileEmbeddingMetadata, ...]


class ProductCategoryProjectionWorkItem(BaseModel):
    """把 PostgreSQL 权威类别投影到 ES 时使用的条件更新快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    analysis_id: UUID
    analysis_version: int = Field(ge=1)
    product_id: UUID
    category_id: UUID | None = None
    semantic_texts: tuple[ProductSemanticText, ...]
    product_profile_embeddings: tuple[ProductProfileEmbeddingMetadata, ...]


class ProductCategoryMachineRunData(BaseModel):
    """应用层完成一次评分/消歧后提交给仓储的不可变运行数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scoring: CategoryScoringDecision
    scores: tuple[CategoryScore, ...] = Field(min_length=2)
    weights: dict[ProductProfileAspect, Decimal]
    score_threshold: Decimal
    ambiguity_margin: Decimal
    machine_decision: ProductCategoryDecision
    machine_category_id: UUID | None = None
    decision_source: ProductCategoryDecisionSource | None = None
    review_reason: ProductCategoryHumanReviewReason | None = None
    boundary: CategoryBoundary | None = None
    rag_evidence: tuple[ProductCategoryRagEvidence, ...] = ()
    llm_decision: str | None = None
    llm_model: str | None = None
    prompt_version: str | None = None

    @model_validator(mode="after")
    def validate_machine_assignment(self) -> Self:
        if (self.machine_decision is ProductCategoryDecision.CATEGORY) != (
            self.machine_category_id is not None
        ):
            raise ValueError("machine run category assignment is inconsistent")
        if self.machine_decision is ProductCategoryDecision.OTHER:
            raise ValueError("machine classification cannot decide OTHER")
        return self


class ProductCategoryClassificationRun(BaseModel):
    """数据库中一次不可变机器运行的查询快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    analysis_id: UUID
    run_number: int = Field(ge=1)
    product_profile_generation: int = Field(ge=1)
    product_profile_fingerprint: str
    taxonomy_fingerprint: str
    data: ProductCategoryMachineRunData
    created_at: datetime


class ProductCategoryHumanReview(BaseModel):
    """人工复核历史查询快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    analysis_id: UUID
    run_id: UUID | None = None
    analysis_version: int = Field(ge=1)
    decision: ProductCategoryDecision
    category_id: UUID | None = None
    created_at: datetime

    @model_validator(mode="after")
    def validate_human_assignment(self) -> Self:
        if self.decision not in {
            ProductCategoryDecision.CATEGORY,
            ProductCategoryDecision.OTHER,
        }:
            raise ValueError("human review must decide CATEGORY or OTHER")
        if (self.decision is ProductCategoryDecision.CATEGORY) != (
            self.category_id is not None
        ):
            raise ValueError("human category assignment is inconsistent")
        return self


def build_product_classification_profile_fingerprint(
    profile: ProductProfile,
    embeddings: tuple[ProductProfileEmbeddingMetadata, ...],
) -> str:
    """摘要五类 Product 画像和向量元数据，阻止过期评分结果写回。"""
    by_type = {item.vector_type.value: item for item in embeddings}
    payload = {
        "profile_id": str(profile.id),
        "generation": profile.generation,
        "source_fingerprint": profile.source_fingerprint,
        "features": [
            {
                "aspect": feature.aspect.value,
                "content": feature.content,
                "has_content": feature.has_content,
                "source_hash": by_type[feature.aspect.value].source_hash,
            }
            for feature in sorted(profile.features, key=lambda item: item.aspect.value)
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_category_taxonomy_fingerprint(
    vectors: tuple[ClassificationCategoryVectorReference, ...],
) -> str:
    """摘要七类五方面当前向量元数据；边界按实际 Top1/Top2 独立复核。"""
    payload = [
        {
            "category_id": str(item.category_id),
            "category_name": item.category_name,
            "category_level": item.category_level,
            "aspect": item.aspect.value,
            "source_hash": item.source_hash,
            "generation": item.generation,
            "model_name": item.model_name,
            "dimension": item.dimension,
        }
        for item in sorted(
            vectors,
            key=lambda value: (value.category_name, value.aspect.value),
        )
    ]
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_weights(
    weights: Mapping[ProductProfileAspect, Decimal | float | str],
) -> dict[ProductProfileAspect, Decimal]:
    if set(weights) != set(ProductProfileAspect):
        raise ValueError("category score weights must contain all five aspects")
    normalized = {
        aspect: _as_finite_decimal(weights[aspect]) for aspect in ProductProfileAspect
    }
    if any(value <= 0 for value in normalized.values()):
        raise ValueError("category score weights must be positive")
    if sum(normalized.values()) != Decimal("1"):
        raise ValueError("category score weights must sum to one")
    return normalized


def calculate_category_scores(
    similarities: tuple[CategoryAspectSimilarity, ...],
    *,
    weights: Mapping[ProductProfileAspect, Decimal | float | str],
    expected_category_count: int = EXPECTED_CLASSIFICATION_CATEGORY_COUNT,
) -> tuple[CategoryScore, ...]:
    """校验五乘七矩阵并按已确认权重计算稳定、可审计的类别排序。"""
    if expected_category_count <= 1:
        raise ValueError("classification requires at least two categories")
    normalized_weights = _validate_weights(weights)
    by_key: dict[tuple[UUID, ProductProfileAspect], CategoryAspectSimilarity] = {}
    names_by_id: dict[UUID, str] = {}
    for item in similarities:
        key = (item.category_id, item.aspect)
        if key in by_key:
            raise ValueError("category similarity matrix contains a duplicate aspect")
        previous_name = names_by_id.setdefault(item.category_id, item.category_name)
        if previous_name != item.category_name:
            raise ValueError("category similarity matrix contains inconsistent names")
        by_key[key] = item

    if len(names_by_id) != expected_category_count or len(by_key) != (
        expected_category_count * len(ProductProfileAspect)
    ):
        raise ValueError("classification requires a complete five-aspect matrix")

    scores: list[CategoryScore] = []
    for category_id, category_name in names_by_id.items():
        if any((category_id, aspect) not in by_key for aspect in ProductProfileAspect):
            raise ValueError("classification requires a complete five-aspect matrix")
        aspect_scores: list[WeightedCategoryAspectScore] = []
        raw_total = Decimal("0")
        for aspect in ProductProfileAspect:
            similarity = by_key[(category_id, aspect)].cosine_similarity
            weight = normalized_weights[aspect]
            raw_contribution = similarity * weight
            raw_total += raw_contribution
            aspect_scores.append(
                WeightedCategoryAspectScore(
                    aspect=aspect,
                    cosine_similarity=_quantize_score(similarity),
                    weight=weight,
                    contribution=_quantize_score(raw_contribution),
                )
            )
        scores.append(
            CategoryScore(
                category_id=category_id,
                category_name=category_name,
                aspect_scores=tuple(aspect_scores),
                total_score=_quantize_score(raw_total),
            )
        )
    return tuple(
        sorted(scores, key=lambda item: (-item.total_score, item.category_id.int))
    )


def decide_scoring_route(
    scores: tuple[CategoryScore, ...],
    *,
    score_threshold: Decimal | float | str,
    ambiguity_margin: Decimal | float | str,
) -> CategoryScoringDecision:
    """严格按“低分优先、再判断 Top1/Top2 分差”的顺序选择路由。"""
    if len(scores) < 2:
        raise ValueError("category scoring decision requires top one and top two")
    threshold = _as_finite_decimal(score_threshold)
    margin = _as_finite_decimal(ambiguity_margin)
    if not Decimal("-1") <= threshold <= Decimal("1"):
        raise ValueError("category score threshold must be between -1 and 1")
    if not Decimal("0") <= margin <= Decimal("2"):
        raise ValueError("category ambiguity margin must be between zero and two")
    top1, top2 = scores[:2]
    gap = _quantize_score(top1.total_score - top2.total_score)
    if top1.total_score < threshold:
        route = CategoryScoringRoute.HUMAN_REVIEW_LOW_SCORE
    elif gap <= margin:
        route = CategoryScoringRoute.BOUNDARY_DISAMBIGUATION
    else:
        route = CategoryScoringRoute.DIRECT_TOP1
    return CategoryScoringDecision(route=route, top1=top1, top2=top2, score_gap=gap)
