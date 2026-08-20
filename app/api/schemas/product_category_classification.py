from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.product_category_classification import (
    ProductCategoryClassificationAnalysis,
    ProductCategoryClassificationRun,
    ProductCategoryClassificationStatus,
    ProductCategoryDecision,
    ProductCategoryDecisionSource,
    ProductCategoryFailureStage,
    ProductCategoryHumanReview,
    ProductCategoryHumanReviewReason,
    ProductCategoryProjectionStatus,
)


class ProductCategoryClassificationResponse(BaseModel):
    """当前分类任务，以及最近一次完整机器评分与消歧审计。"""

    analysis_id: UUID
    product_id: UUID
    status: ProductCategoryClassificationStatus
    machine_decision: ProductCategoryDecision
    machine_category_id: UUID | None
    final_decision: ProductCategoryDecision
    final_category_id: UUID | None
    decision_source: ProductCategoryDecisionSource | None
    review_reason: ProductCategoryHumanReviewReason | None
    failure_stage: ProductCategoryFailureStage | None
    error_code: str | None
    version: int
    run_count: int
    attempt_count: int
    projection_status: ProductCategoryProjectionStatus
    latest_run: ProductCategoryClassificationRun | None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(cls, analysis: ProductCategoryClassificationAnalysis, latest_run: ProductCategoryClassificationRun | None) -> "ProductCategoryClassificationResponse":
        return cls(
            analysis_id=analysis.id, product_id=analysis.product_id, status=analysis.status,
            machine_decision=analysis.machine_decision, machine_category_id=analysis.machine_category_id,
            final_decision=analysis.final_decision, final_category_id=analysis.final_category_id,
            decision_source=analysis.decision_source, review_reason=analysis.review_reason,
            failure_stage=analysis.failure_stage, error_code=analysis.error_code,
            version=analysis.version, run_count=analysis.run_count,
            attempt_count=analysis.attempt_count, projection_status=analysis.projection_status,
            latest_run=latest_run, created_at=analysis.created_at, updated_at=analysis.updated_at,
        )


class ProductCategoryClassificationHistoryResponse(BaseModel):
    """有界分页返回不可变机器运行和追加式人工复核记录。"""

    runs: tuple[ProductCategoryClassificationRun, ...]
    human_reviews: tuple[ProductCategoryHumanReview, ...]


class ProductCategoryHumanReviewRequest(BaseModel):
    """人工只能选择当前七类之一或 OTHER，并必须携带乐观锁版本。"""

    model_config = ConfigDict(extra="forbid")

    analysis_version: int = Field(ge=1)
    decision: ProductCategoryDecision
    category_id: UUID | None = None

    @model_validator(mode="after")
    def validate_decision_pair(self) -> "ProductCategoryHumanReviewRequest":
        if self.decision not in {ProductCategoryDecision.CATEGORY, ProductCategoryDecision.OTHER}:
            raise ValueError("human review only accepts CATEGORY or OTHER")
        if (self.decision is ProductCategoryDecision.CATEGORY) != (self.category_id is not None):
            raise ValueError("human review category assignment is inconsistent")
        return self
