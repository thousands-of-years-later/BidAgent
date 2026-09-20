from __future__ import annotations

import hashlib
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Mapping, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.category_profile import (
    CATEGORY_EMBEDDING_DIMENSION,
    CATEGORY_EMBEDDING_MODEL,
    CategorySemanticAspect,
    normalize_category_term,
)
from app.domain.bid_device_library import TenderDevice, TenderDeviceFact


BID_DEVICE_CATEGORY_SCORE_DECIMAL_PLACES = Decimal("0.000001")


class BidDeviceCategoryDecision(StrEnum):
    """设备类别机器判定或人工判定的有限结果。"""

    CATEGORY = "CATEGORY"
    OTHER = "OTHER"
    UNKNOWN = "UNKNOWN"


class BidDeviceCategoryClassificationStatus(StrEnum):
    """一台已提取设备的类别判定任务状态。"""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    NEEDS_HUMAN_REVIEW = "NEEDS_HUMAN_REVIEW"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"


class BidDeviceCategoryDecisionSource(StrEnum):
    """最终确定类别所使用的可审计路径。"""

    NAME_MATCH = "NAME_MATCH"
    KNN_TOP1 = "KNN_TOP1"
    LLM_DISAMBIGUATION = "LLM_DISAMBIGUATION"
    HUMAN_REVIEW = "HUMAN_REVIEW"


class BidDeviceCategoryFailureStage(StrEnum):
    """仅描述技术失败，业务证据不足必须进入人工复核。"""

    FEATURE_MAPPING = "FEATURE_MAPPING"
    EMBEDDING = "EMBEDDING"
    CATEGORY_RETRIEVAL = "CATEGORY_RETRIEVAL"
    LLM = "LLM"
    PERSISTENCE = "PERSISTENCE"


class BidDeviceCategoryReviewReason(StrEnum):
    """机器不能可靠归类时允许保存的业务原因。"""

    NO_SEMANTIC_FEATURE = "NO_SEMANTIC_FEATURE"
    LOW_SCORE = "LOW_SCORE"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    CONFLICTING_SEMANTICS = "CONFLICTING_SEMANTICS"
    LLM_UNKNOWN = "LLM_UNKNOWN"


class BidDeviceCategoryScoringRoute(StrEnum):
    """稀疏同语义 KNN 评分之后的确定性路由。"""

    HUMAN_REVIEW_LOW_SCORE = "HUMAN_REVIEW_LOW_SCORE"
    DIRECT_TOP1 = "DIRECT_TOP1"
    LLM_DISAMBIGUATION = "LLM_DISAMBIGUATION"


class BidDeviceCategoryCandidate(BaseModel):
    """从 PostgreSQL 读取并允许参与本次分类的类别快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str = Field(min_length=1)
    keywords: tuple[str, ...] = ()
    search_boost_terms: tuple[str, ...] = ()
    semantics: dict[CategorySemanticAspect, str]

    @field_validator("category_name")
    @classmethod
    def require_category_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("category name must not be blank")
        return normalized


class BidDeviceCategoryVectorReference(BaseModel):
    """本次 KNN 允许使用的一条数据库当前类别向量引用。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str = Field(min_length=1)
    aspect: CategorySemanticAspect
    source_hash: str = Field(min_length=64, max_length=64)
    generation: int = Field(ge=1)
    model_name: str = CATEGORY_EMBEDDING_MODEL
    dimension: int = CATEGORY_EMBEDDING_DIMENSION

    @model_validator(mode="after")
    def validate_vector_contract(self) -> Self:
        if self.model_name != CATEGORY_EMBEDDING_MODEL:
            raise ValueError("unsupported category embedding model")
        if self.dimension != CATEGORY_EMBEDDING_DIMENSION:
            raise ValueError("category embedding dimension is invalid")
        return self


class BidDeviceCategoryNameMatch(BaseModel):
    """设备名称命中的一条数据库受控词。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str
    matched_term: str = Field(min_length=1)


class BidDeviceCategoryNameResolution(BaseModel):
    """名称判定结果；冲突和未命中都使用空类别而不是猜测。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID | None = None
    category_name: str | None = None
    matched_term: str | None = None
    matches: tuple[BidDeviceCategoryNameMatch, ...] = ()

    @model_validator(mode="after")
    def validate_assignment(self) -> Self:
        assigned = self.category_id is not None
        if assigned != (self.category_name is not None):
            raise ValueError("name resolution category assignment is incomplete")
        if assigned != (self.matched_term is not None):
            raise ValueError("name resolution matched term is incomplete")
        return self


def resolve_device_category_by_name(
    device_name: str,
    categories: tuple[BidDeviceCategoryCandidate, ...],
) -> BidDeviceCategoryNameResolution:
    """使用数据库受控词执行可审计的最长唯一包含匹配。"""
    normalized_name = normalize_category_term(device_name)
    if not normalized_name:
        return BidDeviceCategoryNameResolution()

    matches: list[BidDeviceCategoryNameMatch] = []
    seen: set[tuple[UUID, str]] = set()
    for category in categories:
        for raw_term in (
            category.category_name,
            *category.keywords,
            *category.search_boost_terms,
        ):
            normalized_term = normalize_category_term(raw_term)
            key = (category.category_id, normalized_term)
            if normalized_term and normalized_term in normalized_name and key not in seen:
                matches.append(
                    BidDeviceCategoryNameMatch(
                        category_id=category.category_id,
                        category_name=category.category_name,
                        matched_term=normalized_term,
                    )
                )
                seen.add(key)

    if not matches:
        return BidDeviceCategoryNameResolution()

    longest_length = max(len(item.matched_term) for item in matches)
    strongest = tuple(
        item for item in matches if len(item.matched_term) == longest_length
    )
    strongest_category_ids = {item.category_id for item in strongest}
    if len(strongest_category_ids) != 1:
        return BidDeviceCategoryNameResolution(matches=tuple(matches))
    selected = strongest[0]
    return BidDeviceCategoryNameResolution(
        category_id=selected.category_id,
        category_name=selected.category_name,
        matched_term=selected.matched_term,
        matches=tuple(matches),
    )


def _finite_decimal(value: Decimal | float | str) -> Decimal:
    try:
        converted = Decimal(str(value))
    except (InvalidOperation, ValueError) as error:
        raise ValueError("device category score must be a finite decimal") from error
    if not converted.is_finite():
        raise ValueError("device category score must be a finite decimal")
    return converted


def _quantize_score(value: Decimal) -> Decimal:
    return value.quantize(BID_DEVICE_CATEGORY_SCORE_DECIMAL_PLACES)


class BidDeviceCategoryAspectSimilarity(BaseModel):
    """一个设备语义与一个类别同名语义的原始余弦相似度。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str = Field(min_length=1)
    aspect: CategorySemanticAspect
    cosine_similarity: Decimal = Field(ge=-1, le=1)

    @field_validator("category_name")
    @classmethod
    def normalize_category_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("category name must not be blank")
        return normalized

    @field_validator("cosine_similarity", mode="before")
    @classmethod
    def normalize_similarity(cls, value: object) -> Decimal:
        return _finite_decimal(value)  # type: ignore[arg-type]


class BidDeviceCategoryWeightedAspectScore(BaseModel):
    """稀疏语义中一个实际参与方面的分数贡献。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspect: CategorySemanticAspect
    cosine_similarity: Decimal
    original_weight: Decimal = Field(gt=0)
    normalized_weight: Decimal = Field(gt=0, le=1)
    contribution: Decimal


class BidDeviceCategoryScore(BaseModel):
    """一个类别对当前设备全部已有语义的动态归一化总分。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_id: UUID
    category_name: str
    aspect_scores: tuple[BidDeviceCategoryWeightedAspectScore, ...] = Field(
        min_length=1
    )
    total_score: Decimal


class BidDeviceCategoryScoringDecision(BaseModel):
    """Top1、Top2 及后续确定性处理路径。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    route: BidDeviceCategoryScoringRoute
    top1: BidDeviceCategoryScore
    top2: BidDeviceCategoryScore
    score_gap: Decimal


class BidDeviceSemanticFeature(BaseModel):
    """由 LLM 只做归组、程序从原始事实拼成的一个设备语义。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspect: CategorySemanticAspect
    fact_ids: tuple[UUID, ...] = Field(min_length=1)
    source_text: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_feature(self) -> Self:
        if len(set(self.fact_ids)) != len(self.fact_ids):
            raise ValueError("device semantic feature fact ids must be distinct")
        if not self.source_text.strip():
            raise ValueError("device semantic feature source text must not be blank")
        return self


class BidDeviceCategoryAnalysis(BaseModel):
    """一台设备类别判定的当前状态快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    device_id: UUID
    status: BidDeviceCategoryClassificationStatus
    machine_decision: BidDeviceCategoryDecision = BidDeviceCategoryDecision.UNKNOWN
    machine_category_id: UUID | None = None
    final_decision: BidDeviceCategoryDecision = BidDeviceCategoryDecision.UNKNOWN
    final_category_id: UUID | None = None
    decision_source: BidDeviceCategoryDecisionSource | None = None
    review_reason: BidDeviceCategoryReviewReason | None = None
    failure_stage: BidDeviceCategoryFailureStage | None = None
    error_code: str | None = None
    version: int = Field(ge=1)
    generation: int = Field(ge=1)
    run_count: int = Field(ge=0)
    attempt_count: int = Field(ge=0)
    lease_owner: str | None = None
    lease_until: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @model_validator(mode="after")
    def validate_state(self) -> Self:
        if (self.machine_decision is BidDeviceCategoryDecision.CATEGORY) != (
            self.machine_category_id is not None
        ):
            raise ValueError("machine category assignment is inconsistent")
        if (self.final_decision is BidDeviceCategoryDecision.CATEGORY) != (
            self.final_category_id is not None
        ):
            raise ValueError("final category assignment is inconsistent")
        if (self.lease_owner is None) != (self.lease_until is None):
            raise ValueError("classification lease owner and deadline must be paired")
        return self


class BidDeviceCategoryMachineRunData(BaseModel):
    """一次名称/KNN/LLM 判定所需的完整可审计业务数据。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name_resolution: BidDeviceCategoryNameResolution
    semantic_features: tuple[BidDeviceSemanticFeature, ...] = ()
    scores: tuple[BidDeviceCategoryScore, ...] = ()
    scoring: BidDeviceCategoryScoringDecision | None = None
    weights: dict[CategorySemanticAspect, Decimal]
    score_threshold: Decimal
    ambiguity_margin: Decimal
    machine_decision: BidDeviceCategoryDecision
    machine_category_id: UUID | None = None
    decision_source: BidDeviceCategoryDecisionSource | None = None
    review_reason: BidDeviceCategoryReviewReason | None = None
    evidence_fact_ids: tuple[UUID, ...] = ()
    matched_aspects: tuple[CategorySemanticAspect, ...] = ()
    semantic_mapper_model: str | None = None
    disambiguator_model: str | None = None

    @model_validator(mode="after")
    def validate_machine_result(self) -> Self:
        if (self.machine_decision is BidDeviceCategoryDecision.CATEGORY) != (
            self.machine_category_id is not None
        ):
            raise ValueError("machine run category assignment is inconsistent")
        if self.machine_decision is BidDeviceCategoryDecision.OTHER:
            raise ValueError("machine run cannot decide OTHER")
        if self.machine_decision is BidDeviceCategoryDecision.UNKNOWN:
            if self.review_reason is None or self.decision_source is not None:
                raise ValueError("unknown machine run requires only a review reason")
        elif self.decision_source is None or self.review_reason is not None:
            raise ValueError("category machine run requires only a decision source")
        return self


class BidDeviceCategoryWorkItem(BaseModel):
    """Worker 在一个设备租约内读取的设备、事实和类别向量快照。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    analysis: BidDeviceCategoryAnalysis
    device: TenderDevice
    facts: tuple[TenderDeviceFact, ...]
    categories: tuple[BidDeviceCategoryCandidate, ...] = Field(min_length=2)
    category_vectors: tuple[BidDeviceCategoryVectorReference, ...]
    device_input_fingerprint: str = Field(min_length=64, max_length=64)
    taxonomy_fingerprint: str = Field(min_length=64, max_length=64)
    claimed_at: datetime

    @model_validator(mode="after")
    def validate_snapshot(self) -> Self:
        if self.analysis.device_id != self.device.id:
            raise ValueError("classification work item contains another device")
        if any(item.device_id != self.device.id for item in self.facts):
            raise ValueError("classification work item contains another device fact")
        return self


class BidDeviceCategoryRun(BaseModel):
    """一次已经持久化且不可变的机器运行。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    analysis_id: UUID
    run_number: int = Field(ge=1)
    device_input_fingerprint: str = Field(min_length=64, max_length=64)
    taxonomy_fingerprint: str = Field(min_length=64, max_length=64)
    data: BidDeviceCategoryMachineRunData
    created_at: datetime


class BidDeviceCategoryHumanReview(BaseModel):
    """人工确定 CATEGORY 或 OTHER 的不可变审计记录。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    analysis_id: UUID
    run_id: UUID | None = None
    analysis_version: int = Field(ge=1)
    decision: BidDeviceCategoryDecision
    category_id: UUID | None = None
    created_at: datetime

    @model_validator(mode="after")
    def validate_review(self) -> Self:
        if self.decision not in {
            BidDeviceCategoryDecision.CATEGORY,
            BidDeviceCategoryDecision.OTHER,
        }:
            raise ValueError("human review must decide CATEGORY or OTHER")
        if (self.decision is BidDeviceCategoryDecision.CATEGORY) != (
            self.category_id is not None
        ):
            raise ValueError("human review category assignment is inconsistent")
        return self


def build_device_input_fingerprint(
    device: TenderDevice,
    facts: tuple[TenderDeviceFact, ...],
) -> str:
    """摘要名称和事实文本/状态，阻止过期的远程结果写回。"""
    payload = {
        "device_id": str(device.id),
        "name": device.name,
        "facts": [
            {
                "id": str(item.id),
                "sequence_no": item.sequence_no,
                "kind": item.kind.value,
                "text": item.fact_text,
                "status": item.fact_status.value,
            }
            for item in sorted(facts, key=lambda value: value.sequence_no)
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_device_category_taxonomy_fingerprint(
    categories: tuple[BidDeviceCategoryCandidate, ...],
    vectors: tuple[BidDeviceCategoryVectorReference, ...],
) -> str:
    """摘要名称词典、五类画像和类别向量元数据。"""
    payload = {
        "categories": [
            {
                "id": str(item.category_id),
                "name": item.category_name,
                "keywords": list(item.keywords),
                "search_boost_terms": list(item.search_boost_terms),
                "semantics": {
                    aspect.value: content
                    for aspect, content in sorted(
                        item.semantics.items(), key=lambda value: value[0].value
                    )
                },
            }
            for item in sorted(categories, key=lambda value: value.category_id.int)
        ],
        "vectors": [
            {
                "category_id": str(item.category_id),
                "aspect": item.aspect.value,
                "source_hash": item.source_hash,
                "generation": item.generation,
                "model_name": item.model_name,
                "dimension": item.dimension,
            }
            for item in sorted(
                vectors, key=lambda value: (value.category_id.int, value.aspect.value)
            )
        ],
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _validate_weights(
    weights: Mapping[CategorySemanticAspect, Decimal | float | str],
) -> dict[CategorySemanticAspect, Decimal]:
    if set(weights) != set(CategorySemanticAspect):
        raise ValueError("device category weights must contain all five aspects")
    normalized = {
        aspect: _finite_decimal(weights[aspect]) for aspect in CategorySemanticAspect
    }
    if any(value <= 0 for value in normalized.values()):
        raise ValueError("device category weights must be positive")
    if sum(normalized.values()) != Decimal("1"):
        raise ValueError("device category weights must sum to one")
    return normalized


def calculate_sparse_category_scores(
    similarities: tuple[BidDeviceCategoryAspectSimilarity, ...],
    *,
    present_aspects: tuple[CategorySemanticAspect, ...],
    weights: Mapping[CategorySemanticAspect, Decimal | float | str],
    expected_category_count: int,
) -> tuple[BidDeviceCategoryScore, ...]:
    """只对设备实际存在的同名语义比较，并重新归一化五类原始权重。"""
    if expected_category_count <= 1:
        raise ValueError("device classification requires at least two categories")
    if not present_aspects or len(set(present_aspects)) != len(present_aspects):
        raise ValueError("present semantic aspects must be non-empty and distinct")
    normalized_weights = _validate_weights(weights)
    active_weight_total = sum(normalized_weights[aspect] for aspect in present_aspects)

    by_key: dict[
        tuple[UUID, CategorySemanticAspect], BidDeviceCategoryAspectSimilarity
    ] = {}
    names_by_id: dict[UUID, str] = {}
    for item in similarities:
        if item.aspect not in present_aspects:
            raise ValueError("similarity contains an absent device aspect")
        key = (item.category_id, item.aspect)
        if key in by_key:
            raise ValueError("same-aspect similarity matrix contains a duplicate")
        previous_name = names_by_id.setdefault(item.category_id, item.category_name)
        if previous_name != item.category_name:
            raise ValueError("similarity matrix contains inconsistent category names")
        by_key[key] = item

    expected_size = expected_category_count * len(present_aspects)
    if len(names_by_id) != expected_category_count or len(by_key) != expected_size:
        raise ValueError("classification requires a complete same-aspect matrix")

    scores: list[BidDeviceCategoryScore] = []
    for category_id, category_name in names_by_id.items():
        if any((category_id, aspect) not in by_key for aspect in present_aspects):
            raise ValueError("classification requires a complete same-aspect matrix")
        aspect_scores: list[BidDeviceCategoryWeightedAspectScore] = []
        total = Decimal("0")
        for aspect in present_aspects:
            item = by_key[(category_id, aspect)]
            original_weight = normalized_weights[aspect]
            dynamic_weight = original_weight / active_weight_total
            contribution = item.cosine_similarity * dynamic_weight
            total += contribution
            aspect_scores.append(
                BidDeviceCategoryWeightedAspectScore(
                    aspect=aspect,
                    cosine_similarity=_quantize_score(item.cosine_similarity),
                    original_weight=original_weight,
                    normalized_weight=dynamic_weight,
                    contribution=_quantize_score(contribution),
                )
            )
        scores.append(
            BidDeviceCategoryScore(
                category_id=category_id,
                category_name=category_name,
                aspect_scores=tuple(aspect_scores),
                total_score=_quantize_score(total),
            )
        )
    return tuple(sorted(scores, key=lambda item: (-item.total_score, item.category_id.int)))


def decide_bid_device_category_scoring_route(
    scores: tuple[BidDeviceCategoryScore, ...],
    *,
    score_threshold: Decimal | float | str,
    ambiguity_margin: Decimal | float | str,
) -> BidDeviceCategoryScoringDecision:
    """低分先进入人工，再根据 Top1/Top2 分差选择直判或 LLM。"""
    if len(scores) < 2:
        raise ValueError("device category scoring requires top one and top two")
    threshold = _finite_decimal(score_threshold)
    margin = _finite_decimal(ambiguity_margin)
    if not Decimal("-1") <= threshold <= Decimal("1"):
        raise ValueError("device category score threshold must be between -1 and 1")
    if not Decimal("0") <= margin <= Decimal("2"):
        raise ValueError("device category ambiguity margin must be between zero and two")
    top1, top2 = scores[:2]
    gap = _quantize_score(top1.total_score - top2.total_score)
    if top1.total_score < threshold:
        route = BidDeviceCategoryScoringRoute.HUMAN_REVIEW_LOW_SCORE
    elif gap <= margin:
        route = BidDeviceCategoryScoringRoute.LLM_DISAMBIGUATION
    else:
        route = BidDeviceCategoryScoringRoute.DIRECT_TOP1
    return BidDeviceCategoryScoringDecision(
        route=route,
        top1=top1,
        top2=top2,
        score_gap=gap,
    )
