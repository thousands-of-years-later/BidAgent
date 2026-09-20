from __future__ import annotations

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.bid_device_product_compliance import (
    ComplianceAnalysisView,
    ComplianceDecision,
    ComplianceProductView,
    ComplianceRequirementHistory,
)


class BidDeviceProductComplianceResponse(ComplianceAnalysisView):
    """设备级当前结论、全部候选产品及逐要求证据。"""


class BidDeviceProductComplianceProductResponse(ComplianceProductView):
    """单个候选产品的全部要求结论。"""


class BidDeviceProductComplianceHistoryResponse(ComplianceRequirementHistory):
    """当前要求、不可变机器运行/步骤与人工复核历史。"""


class BidDeviceProductComplianceReviewRequest(BaseModel):
    """逐要求人工覆盖；明确结论必须引用当前产品来源。"""

    model_config = ConfigDict(extra="forbid")

    expected_task_version: int = Field(ge=1)
    decision: ComplianceDecision
    reason_code: str = Field(min_length=1, max_length=128)
    product_source_ids: tuple[UUID, ...] = ()
    product_quote: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_evidence_shape(self):
        if self.decision is ComplianceDecision.UNKNOWN:
            if self.product_source_ids or self.product_quote is not None:
                raise ValueError("UNKNOWN review cannot attach conclusive evidence")
        elif not self.product_source_ids or not self.product_quote:
            raise ValueError("conclusive review requires product evidence")
        return self
