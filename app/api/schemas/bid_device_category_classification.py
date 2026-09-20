from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.bid_device_category_classification import (
    BidDeviceCategoryAnalysis,
    BidDeviceCategoryClassificationStatus,
    BidDeviceCategoryDecision,
    BidDeviceCategoryDecisionSource,
    BidDeviceCategoryFailureStage,
    BidDeviceCategoryHumanReview,
    BidDeviceCategoryReviewReason,
    BidDeviceCategoryRun,
)


class BidDeviceCategoryClassificationResponse(BaseModel):
    """一台招标设备的当前类别结论及最近一次机器运行。"""

    analysis_id: UUID
    device_id: UUID
    status: BidDeviceCategoryClassificationStatus
    machine_decision: BidDeviceCategoryDecision
    machine_category_id: UUID | None
    final_decision: BidDeviceCategoryDecision
    final_category_id: UUID | None
    decision_source: BidDeviceCategoryDecisionSource | None
    review_reason: BidDeviceCategoryReviewReason | None
    failure_stage: BidDeviceCategoryFailureStage | None
    error_code: str | None
    version: int
    generation: int
    run_count: int
    attempt_count: int
    latest_run: BidDeviceCategoryRun | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(
        cls,
        analysis: BidDeviceCategoryAnalysis,
        latest_run: BidDeviceCategoryRun | None = None,
    ) -> "BidDeviceCategoryClassificationResponse":
        return cls(
            analysis_id=analysis.id,
            device_id=analysis.device_id,
            status=analysis.status,
            machine_decision=analysis.machine_decision,
            machine_category_id=analysis.machine_category_id,
            final_decision=analysis.final_decision,
            final_category_id=analysis.final_category_id,
            decision_source=analysis.decision_source,
            review_reason=analysis.review_reason,
            failure_stage=analysis.failure_stage,
            error_code=analysis.error_code,
            version=analysis.version,
            generation=analysis.generation,
            run_count=analysis.run_count,
            attempt_count=analysis.attempt_count,
            latest_run=latest_run,
            created_at=analysis.created_at,
            updated_at=analysis.updated_at,
        )


class BidDeviceCategoryClassificationPageResponse(BaseModel):
    """一个招标文件内设备类别当前状态的有界分页。"""

    document_id: UUID
    total: int = Field(ge=0)
    offset: int = Field(ge=0)
    limit: int = Field(gt=0)
    items: tuple[BidDeviceCategoryClassificationResponse, ...]


class BidDeviceCategoryClassificationHistoryResponse(BaseModel):
    """不可变机器运行和追加式人工复核记录。"""

    runs: tuple[BidDeviceCategoryRun, ...]
    human_reviews: tuple[BidDeviceCategoryHumanReview, ...]


class BidDeviceCategoryHumanReviewRequest(BaseModel):
    """人工只能选择数据库类别或 OTHER，并携带当前乐观锁版本。"""

    model_config = ConfigDict(extra="forbid")

    analysis_version: int = Field(ge=1)
    decision: BidDeviceCategoryDecision
    category_id: UUID | None = None

    @model_validator(mode="after")
    def validate_decision_pair(self) -> "BidDeviceCategoryHumanReviewRequest":
        if self.decision not in {
            BidDeviceCategoryDecision.CATEGORY,
            BidDeviceCategoryDecision.OTHER,
        }:
            raise ValueError("human review only accepts CATEGORY or OTHER")
        if (self.decision is BidDeviceCategoryDecision.CATEGORY) != (
            self.category_id is not None
        ):
            raise ValueError("human review category assignment is inconsistent")
        return self
