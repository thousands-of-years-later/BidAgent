from __future__ import annotations

from typing import Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryDecision,
    BidDeviceCategoryReviewReason,
)
from app.domain.category_profile import CategorySemanticAspect


LLM_DEVICE_CATEGORY_REVIEW_REASONS = frozenset(
    {
        BidDeviceCategoryReviewReason.INSUFFICIENT_EVIDENCE,
        BidDeviceCategoryReviewReason.CONFLICTING_SEMANTICS,
        BidDeviceCategoryReviewReason.LLM_UNKNOWN,
    }
)


class BidDeviceSemanticFeatureMapping(BaseModel):
    """LLM 对一个语义方面返回的原始设备事实白名单引用。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    aspect: CategorySemanticAspect
    fact_ids: tuple[UUID, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def require_distinct_fact_ids(self) -> Self:
        if len(set(self.fact_ids)) != len(self.fact_ids):
            raise ValueError("semantic mapping fact ids must be distinct")
        return self


class BidDeviceSemanticFeatureMappingOutput(BaseModel):
    """允许缺少部分乃至全部方面的严格稀疏映射输出。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    features: tuple[BidDeviceSemanticFeatureMapping, ...] = ()

    @model_validator(mode="after")
    def require_distinct_aspects(self) -> Self:
        aspects = tuple(item.aspect for item in self.features)
        if len(set(aspects)) != len(aspects):
            raise ValueError("semantic mapping contains duplicate aspects")
        return self


class BidDeviceCategoryAgentOutput(BaseModel):
    """LLM 只能在给定 Top1、Top2 和 UNKNOWN 之间返回结构化结论。"""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: BidDeviceCategoryDecision
    category_id: UUID | None = None
    evidence_fact_ids: tuple[UUID, ...] = ()
    matched_aspects: tuple[CategorySemanticAspect, ...] = ()
    review_reason: BidDeviceCategoryReviewReason | None = None

    @model_validator(mode="after")
    def validate_decision_contract(self) -> Self:
        if len(set(self.evidence_fact_ids)) != len(self.evidence_fact_ids):
            raise ValueError("category evidence fact ids must be distinct")
        if len(set(self.matched_aspects)) != len(self.matched_aspects):
            raise ValueError("matched semantic aspects must be distinct")
        if self.decision is BidDeviceCategoryDecision.CATEGORY:
            if (
                self.category_id is None
                or not self.evidence_fact_ids
                or not self.matched_aspects
                or self.review_reason is not None
            ):
                raise ValueError(
                    "category decision requires assignment and evidence without review reason"
                )
        elif self.decision is BidDeviceCategoryDecision.UNKNOWN:
            if (
                self.category_id is not None
                or self.review_reason is None
                or self.evidence_fact_ids
                or self.matched_aspects
            ):
                raise ValueError(
                    "unknown decision forbids assignment and evidence and requires review reason"
                )
            if self.review_reason not in LLM_DEVICE_CATEGORY_REVIEW_REASONS:
                raise ValueError("unknown decision contains an invalid LLM review reason")
        else:
            raise ValueError("machine agent cannot decide OTHER")
        return self
