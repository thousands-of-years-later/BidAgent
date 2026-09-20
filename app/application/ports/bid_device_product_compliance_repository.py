from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from app.application.evaluate_bid_device_product_compliance import ProductComplianceWorkItem
from app.domain.bid_device_product_compliance import (
    ComplianceAnalysisView,
    ComplianceDecision,
    ComplianceFailureStage,
    ComplianceProductView,
    ComplianceRequirementHistory,
    ComplianceReviewRecord,
    ProductComplianceEvaluation,
)


class ClaimedProductComplianceWorkItem(ProductComplianceWorkItem):
    """持有租约的产品匹配输入快照。"""

    task_id: UUID
    analysis_id: UUID
    generation: int
    input_fingerprint: str


@runtime_checkable
class BidDeviceProductComplianceRepository(Protocol):
    async def start(
        self,
        document_id: UUID,
        device_id: UUID,
    ) -> ComplianceAnalysisView: ...

    async def get(
        self,
        document_id: UUID,
        device_id: UUID,
    ) -> ComplianceAnalysisView | None: ...

    async def get_product(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
    ) -> ComplianceProductView | None: ...

    async def list_requirement_history(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
        fact_id: UUID,
    ) -> ComplianceRequirementHistory | None: ...

    async def save_human_review(
        self,
        document_id: UUID,
        device_id: UUID,
        product_id: UUID,
        fact_id: UUID,
        *,
        expected_task_version: int,
        decision: ComplianceDecision,
        reason_code: str,
        product_source_ids: tuple[UUID, ...],
        product_quote: str | None,
    ) -> ComplianceAnalysisView: ...

    async def retry_failed(
        self,
        document_id: UUID,
        device_id: UUID,
    ) -> ComplianceAnalysisView | None: ...

    async def claim_next(
        self,
        worker_id: str,
        lease_until: datetime,
    ) -> ClaimedProductComplianceWorkItem | None: ...

    async def save_evaluation(
        self,
        work_item: ClaimedProductComplianceWorkItem,
        worker_id: str,
        evaluation: ProductComplianceEvaluation,
    ) -> None: ...

    async def mark_failed(
        self,
        work_item: ClaimedProductComplianceWorkItem,
        worker_id: str,
        *,
        stage: ComplianceFailureStage,
        error_code: str,
    ) -> None: ...

    async def renew_lease(
        self,
        task_id: UUID,
        worker_id: str,
        generation: int,
        lease_until: datetime,
    ) -> bool: ...
